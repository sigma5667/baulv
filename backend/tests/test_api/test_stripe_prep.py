"""Block B (2026-12) — Stripe vorbereiten (alles gemockt, kein Netz).

1. §132 BAO: Kontolöschung ruft ``stripe.Customer.delete`` NICHT mehr auf,
   kündigt nur das Abo und bewahrt die Zuordnung frühere Konto-ID ↔
   Stripe-Kunde 7 Jahre auf (ohne E-Mail/Name).
2. Webhook: idempotent (Event-ID), Herabstufung nach Stripe-Status
   (past_due je Schalter, unpaid/canceled → free), veraltete Events
   werden verworfen, Zahlungsausfall im Audit-Log.
3. Checkout: Firmenname + UID Pflicht (UID oder ausdrücklich "keine"),
   Format-Prüfung, Übergabe an Stripe.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import stripe_api
from app.api.stripe_api import (
    CheckoutDetails,
    create_checkout_session,
    normalize_vat_id,
    stripe_webhook,
    vat_id_is_plausible,
)
from app.config import settings
from app.db.models.audit import AuditLogEntry
from app.db.models.billing import BillingRetention, StripeWebhookEvent
from app.db.models.user import User
from app.legal_versions import BUSINESS_TERMS_VERSION
from app.services import dsgvo
from app.subscriptions import plan_status


# ---------------------------------------------------------------------------
# Hilfen
# ---------------------------------------------------------------------------


async def _user(db: AsyncSession, **kw) -> User:
    data = dict(
        id=uuid.uuid4(),
        email=f"s-{uuid.uuid4().hex[:8]}@example.com",
        password_hash="x",
        full_name="Stripe Kunde",
        subscription_plan="free",
        current_business_terms_version=BUSINESS_TERMS_VERSION,
        stripe_customer_id=f"cus_{uuid.uuid4().hex[:10]}",
    )
    data.update(kw)
    u = User(**data)
    db.add(u)
    await db.commit()
    return u


@pytest.fixture
def stripe_on(monkeypatch):
    monkeypatch.setattr(settings, "stripe_secret_key", "sk_test_dummy")
    monkeypatch.setattr(settings, "stripe_webhook_secret", "whsec_dummy")
    monkeypatch.setattr(settings, "stripe_past_due_keeps_access", True)
    monkeypatch.setattr(
        stripe_api, "PLAN_FROM_PRICE",
        {"price_basis_test": "basis", "price_pro_test": "pro"},
    )
    monkeypatch.setattr(
        stripe_api, "PRICE_MAP", {"basis": "price_basis_test", "pro": "price_pro_test"}
    )


class _FakeRequest:
    def __init__(self, event: dict):
        self._body = json.dumps(event).encode()
        self.headers = {"stripe-signature": "t=1,v1=fake"}
        self.client = None

    async def body(self) -> bytes:
        return self._body


@pytest.fixture
def fake_construct(monkeypatch):
    """``Webhook.construct_event`` gibt ein echtes StripeObject zurück —
    genau wie stripe-python 16 (kein dict!)."""
    from stripe import StripeObject

    def _construct(payload, sig, secret):
        assert secret == "whsec_dummy"
        return StripeObject.construct_from(json.loads(payload), "sk_test_dummy")

    monkeypatch.setattr(stripe_api.stripe.Webhook, "construct_event", _construct)


_EVT_COUNTER = iter(range(1, 10_000))


def _sub_event(customer: str, status: str, *, price="price_pro_test",
               etype="customer.subscription.updated", created=1_800_000_000,
               event_id: str | None = None) -> dict:
    return {
        "id": event_id or f"evt_{next(_EVT_COUNTER)}",
        "type": etype,
        "created": created,
        "data": {
            "object": {
                "id": "sub_123",
                "customer": customer,
                "status": status,
                "items": {"data": [{"price": {"id": price}}]},
            }
        },
    }


async def _send(db, event):
    return await stripe_webhook(_FakeRequest(event), db=db)


# ---------------------------------------------------------------------------
# 1. §132 BAO
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_account_delete_keeps_stripe_customer_and_retains_link(
    db_session: AsyncSession, monkeypatch
):
    monkeypatch.setattr(settings, "stripe_secret_key", "sk_test_dummy")
    calls: list[str] = []
    monkeypatch.setattr(
        "stripe.Subscription.delete", lambda sid: calls.append(f"sub:{sid}")
    )
    monkeypatch.setattr(
        "stripe.Customer.delete", lambda cid: calls.append(f"cus:{cid}")
    )
    user = await _user(
        db_session, subscription_plan="pro", stripe_subscription_id="sub_9"
    )
    uid, cus = user.id, user.stripe_customer_id

    await dsgvo.delete_user_account(user, db_session)
    await db_session.commit()

    assert calls == ["sub:sub_9"]  # nur Abo gekündigt, Kunde bleibt
    assert await db_session.get(User, uid) is None
    row = (await db_session.execute(select(BillingRetention))).scalar_one()
    assert row.former_user_id == uid
    assert row.stripe_customer_id == cus
    assert row.last_plan == "pro"
    assert row.retain_until == date(datetime.now(timezone.utc).year + 7, 12, 31)
    # keine personenbezogenen Stammdaten in der Tabelle
    assert not {"email", "full_name", "company_name"} & set(
        BillingRetention.__table__.columns.keys()
    )


@pytest.mark.asyncio
async def test_account_delete_without_stripe_writes_no_retention(
    db_session: AsyncSession,
):
    user = await _user(db_session, stripe_customer_id=None)
    await dsgvo.delete_user_account(user, db_session)
    await db_session.commit()
    assert (await db_session.execute(select(BillingRetention))).first() is None


@pytest.mark.asyncio
async def test_retention_purge_after_deadline(db_session: AsyncSession):
    db_session.add_all([
        BillingRetention(
            former_user_id=uuid.uuid4(), stripe_customer_id="cus_old",
            account_deleted_at=datetime(2018, 5, 1, tzinfo=timezone.utc),
            retain_until=date(2025, 12, 31),
        ),
        BillingRetention(
            former_user_id=uuid.uuid4(), stripe_customer_id="cus_new",
            account_deleted_at=datetime(2026, 5, 1, tzinfo=timezone.utc),
            retain_until=date(2033, 12, 31),
        ),
    ])
    await db_session.commit()
    assert await dsgvo.purge_expired_billing_retention(
        db_session, today=date(2026, 12, 2)
    ) == 1
    left = (await db_session.execute(select(BillingRetention))).scalars().all()
    assert [r.stripe_customer_id for r in left] == ["cus_new"]


def test_dsgvo_source_no_longer_deletes_stripe_customer():
    import inspect

    assert "Customer.delete" not in inspect.getsource(dsgvo)


# ---------------------------------------------------------------------------
# 2. Webhook
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_webhook_activation_then_duplicate_is_ignored(
    db_session, stripe_on, fake_construct
):
    user = await _user(db_session)
    evt = _sub_event(user.stripe_customer_id, "active", event_id="evt_dup")
    assert (await _send(db_session, evt))["status"] == "ok"
    await db_session.refresh(user)
    assert user.subscription_plan == "pro"
    assert user.stripe_subscription_status == "active"
    assert plan_status(user).source == "stripe"

    # gleiches Event nochmal → nichts passiert
    user.subscription_plan = "basis"
    await db_session.commit()
    assert (await _send(db_session, evt))["status"] == "duplicate"
    await db_session.refresh(user)
    assert user.subscription_plan == "basis"
    assert (await db_session.get(StripeWebhookEvent, "evt_dup")) is not None


@pytest.mark.asyncio
async def test_past_due_keeps_access_by_default_then_unpaid_downgrades(
    db_session, stripe_on, fake_construct
):
    user = await _user(db_session, subscription_plan="pro", stripe_subscription_id="sub_123")
    await _send(db_session, _sub_event(user.stripe_customer_id, "past_due", created=1_800_000_100))
    await db_session.refresh(user)
    assert user.subscription_plan == "pro"
    assert user.stripe_subscription_status == "past_due"

    await _send(db_session, _sub_event(user.stripe_customer_id, "unpaid", created=1_800_000_200))
    await db_session.refresh(user)
    assert user.subscription_plan == "free"
    assert plan_status(user).plan == "free"
    events = (
        await db_session.execute(
            select(AuditLogEntry).where(AuditLogEntry.user_id == user.id)
        )
    ).scalars().all()
    changed = [e for e in events if e.event_type == "billing.plan_changed"]
    assert changed and changed[-1].meta["to"] == "free"


@pytest.mark.asyncio
async def test_past_due_downgrades_immediately_when_switch_off(
    db_session, stripe_on, fake_construct, monkeypatch
):
    monkeypatch.setattr(settings, "stripe_past_due_keeps_access", False)
    user = await _user(db_session, subscription_plan="pro", stripe_subscription_id="sub_123")
    await _send(db_session, _sub_event(user.stripe_customer_id, "past_due"))
    await db_session.refresh(user)
    assert user.subscription_plan == "free"


@pytest.mark.asyncio
async def test_subscription_deleted_goes_free_not_basis(
    db_session, stripe_on, fake_construct
):
    user = await _user(db_session, subscription_plan="pro", stripe_subscription_id="sub_123")
    await _send(db_session, _sub_event(
        user.stripe_customer_id, "canceled", etype="customer.subscription.deleted"
    ))
    await db_session.refresh(user)
    assert user.subscription_plan == "free"
    assert user.stripe_subscription_id is None


@pytest.mark.asyncio
async def test_stale_event_is_ignored(db_session, stripe_on, fake_construct):
    user = await _user(db_session)
    await _send(db_session, _sub_event(user.stripe_customer_id, "canceled", created=1_800_000_500))
    # älteres "active" kommt verspätet an → darf nicht wieder freischalten
    await _send(db_session, _sub_event(user.stripe_customer_id, "active", created=1_800_000_100))
    await db_session.refresh(user)
    assert user.subscription_plan == "free"


@pytest.mark.asyncio
async def test_unknown_price_grants_nothing(db_session, stripe_on, fake_construct):
    user = await _user(db_session)
    await _send(db_session, _sub_event(user.stripe_customer_id, "active", price="price_x"))
    await db_session.refresh(user)
    assert user.subscription_plan == "free"


@pytest.mark.asyncio
async def test_payment_failed_is_audit_logged(db_session, stripe_on, fake_construct):
    user = await _user(db_session, subscription_plan="pro")
    await _send(db_session, {
        "id": "evt_pf", "type": "invoice.payment_failed", "created": 1_800_000_000,
        "data": {"object": {
            "id": "in_1", "number": "BAULV-0001", "customer": user.stripe_customer_id,
            "amount_due": 14900, "attempt_count": 1, "next_payment_attempt": 1_800_086_400,
        }},
    })
    await db_session.refresh(user)
    assert user.subscription_plan == "pro"  # Plan ändert erst das Abo-Event
    entry = (
        await db_session.execute(
            select(AuditLogEntry).where(AuditLogEntry.event_type == "billing.payment_failed")
        )
    ).scalar_one()
    assert entry.user_id == user.id
    assert entry.meta["invoice_number"] == "BAULV-0001"


@pytest.mark.asyncio
async def test_webhook_off_without_secret(db_session, monkeypatch):
    monkeypatch.setattr(settings, "stripe_webhook_secret", "")
    with pytest.raises(HTTPException) as exc:
        await _send(db_session, _sub_event("cus_x", "active"))
    assert exc.value.status_code == 503


# ---------------------------------------------------------------------------
# 3. Checkout B2B
# ---------------------------------------------------------------------------


def test_vat_id_format():
    assert normalize_vat_id(" atu 1234 5678 ") == "ATU12345678"
    assert vat_id_is_plausible("ATU12345678")
    assert not vat_id_is_plausible("ATU1234567")
    assert not vat_id_is_plausible("AT12345678")
    assert vat_id_is_plausible("DE123456789")
    assert not vat_id_is_plausible("123")


@pytest.fixture
def stripe_calls(monkeypatch, stripe_on):
    calls: dict = {"modify": [], "tax": [], "session": None}
    monkeypatch.setattr(
        stripe_api.stripe.Customer, "modify",
        lambda cid, **kw: calls["modify"].append((cid, kw)),
    )
    monkeypatch.setattr(
        stripe_api.stripe.Customer, "list_tax_ids",
        lambda cid, **kw: {"data": [{"value": "DE999999999"}]},
    )
    monkeypatch.setattr(
        stripe_api.stripe.Customer, "create_tax_id",
        lambda cid, **kw: calls["tax"].append((cid, kw)),
    )

    def _session(**kw):
        calls["session"] = kw
        return SimpleNamespace(url="https://stripe.test/c")

    monkeypatch.setattr(stripe_api.stripe.checkout.Session, "create", _session)
    return calls


def _req():
    r = MagicMock()
    r.headers = {}
    r.client = None
    return r


@pytest.mark.asyncio
async def test_checkout_passes_company_and_vat_to_stripe(db_session, stripe_calls):
    user = await _user(db_session)
    out = await create_checkout_session(
        plan="pro", request=_req(),
        details=CheckoutDetails(company_name=" Bau GmbH ", vat_id="atu12345678"),
        user=user, db=db_session,
    )
    assert out["checkout_url"] == "https://stripe.test/c"
    cid, kw = stripe_calls["modify"][0]
    assert cid == user.stripe_customer_id and kw["name"] == "Bau GmbH"
    assert stripe_calls["tax"] == [
        (user.stripe_customer_id, {"type": "eu_vat", "value": "ATU12345678"})
    ]
    s = stripe_calls["session"]
    assert s["billing_address_collection"] == "required"
    assert s["metadata"]["vat_id"] == "ATU12345678"
    assert s["metadata"]["company_name"] == "Bau GmbH"
    assert user.vat_id == "ATU12345678" and user.company_name == "Bau GmbH"


@pytest.mark.asyncio
async def test_checkout_requires_vat_or_explicit_none(db_session, stripe_calls):
    user = await _user(db_session)
    with pytest.raises(HTTPException) as exc:
        await create_checkout_session(
            plan="pro", request=_req(),
            details=CheckoutDetails(company_name="Bau GmbH"),
            user=user, db=db_session,
        )
    assert exc.value.status_code == 422
    assert stripe_calls["session"] is None

    await create_checkout_session(
        plan="pro", request=_req(),
        details=CheckoutDetails(company_name="Bau GmbH", no_vat_id=True),
        user=user, db=db_session,
    )
    assert stripe_calls["tax"] == []  # keine Steuer-ID angelegt
    assert stripe_calls["session"]["metadata"]["vat_id"] == ""


@pytest.mark.asyncio
async def test_checkout_rejects_bad_vat_format(db_session, stripe_calls):
    user = await _user(db_session)
    with pytest.raises(HTTPException) as exc:
        await create_checkout_session(
            plan="pro", request=_req(),
            details=CheckoutDetails(company_name="Bau GmbH", vat_id="ATU123"),
            user=user, db=db_session,
        )
    assert exc.value.status_code == 422
    assert stripe_calls["modify"] == []


@pytest.mark.asyncio
async def test_checkout_still_off_without_stripe_key(db_session, monkeypatch):
    monkeypatch.setattr(settings, "stripe_secret_key", "")
    user = await _user(db_session)
    with pytest.raises(HTTPException) as exc:
        await create_checkout_session(
            plan="pro", request=_req(),
            details=CheckoutDetails(company_name="Bau GmbH", vat_id="ATU12345678"),
            user=user, db=db_session,
        )
    assert exc.value.status_code == 503
