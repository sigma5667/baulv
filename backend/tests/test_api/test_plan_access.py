"""Block A (2026-12) — erste Kunden ohne Stripe.

* wirksamer Plan: von Hand (bezahlt bis) / Stripe / Bestand / Test / free
* neue Konten: "free" + 14-Tage-Test statt Gratis-"basis"
* Admin: Plan von Hand setzen, Test ändern, Übersicht; nur is_admin
* Nachtlauf: abgelaufene Freischaltung → Audit "plan.manual_expired"
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import auth_rate_limit
from app.api import admin as admin_api
from app.api import auth as auth_api
from app.api.auth import register
from app.auth import hash_password
from app.config import settings
from app.db.models.audit import AuditLogEntry
from app.db.models.project import Project
from app.db.models.user import User
from app.legal_versions import (
    BUSINESS_TERMS_VERSION,
    PRIVACY_POLICY_VERSION,
    TERMS_VERSION,
)
from app.schemas.user import UserRegister
from app.services.plan_access import expire_manual_plans
from app.subscriptions import (
    check_project_limit,
    get_feature_matrix,
    has_feature,
    plan_status,
    project_limit_message,
    require_feature,
    today_vienna,
)

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)


def _req():
    r = MagicMock()
    r.headers = {}
    r.client = None
    return r


@pytest.fixture(autouse=True)
def _no_beta(monkeypatch):
    monkeypatch.setattr(settings, "beta_unlock_all_features", False)
    monkeypatch.setattr(settings, "registration_requires_beta", False)
    monkeypatch.setattr(settings, "email_verification_required", False)
    monkeypatch.setattr(settings, "ai_daily_limit_per_user", 0)
    monkeypatch.setattr(settings, "trial_days", 14)
    auth_rate_limit.reset_for_tests()
    yield
    auth_rate_limit.reset_for_tests()


async def _user(db: AsyncSession, **kw) -> User:
    data = dict(
        id=uuid.uuid4(),
        email=f"u-{uuid.uuid4().hex[:8]}@example.com",
        password_hash=hash_password("originalpass123"),
        full_name="Test User",
        subscription_plan="free",
        email_verified_at=datetime.now(timezone.utc),
    )
    data.update(kw)
    u = User(**data)
    db.add(u)
    await db.commit()
    return u


# ---------------------------------------------------------------------------
# plan_status
# ---------------------------------------------------------------------------


def _bare(**kw):
    u = User(subscription_plan=kw.pop("subscription_plan", "free"))
    for k, v in kw.items():
        setattr(u, k, v)
    return u


def test_new_style_account_without_anything_is_free():
    st = plan_status(_bare(), NOW)
    assert (st.plan, st.source) == ("free", "free")


def test_trial_gives_pro_until_end():
    u = _bare(trial_ends_at=NOW + timedelta(days=3))
    assert (plan_status(u, NOW).plan, plan_status(u, NOW).source) == ("pro", "trial")
    after = NOW + timedelta(days=4)
    st = plan_status(u, after)
    assert (st.plan, st.source, st.trial_active) == ("free", "free", False)
    # Test-Ende bleibt sichtbar (SPA: "Test beendet am …")
    assert st.trial_ends_at == u.trial_ends_at


def test_manual_plan_valid_through_paid_until_inclusive():
    today = today_vienna(NOW)
    u = _bare(manual_plan="basis", manual_paid_until=today)
    st = plan_status(u, NOW)
    assert (st.plan, st.source, st.manual_active) == ("basis", "manual", True)
    tomorrow = NOW + timedelta(days=1)
    assert plan_status(u, tomorrow).plan == "free"


def test_legacy_basis_account_keeps_basis():
    # Konten von vor 2026-12 (z. B. Vater-Konto) werden nicht angefasst.
    st = plan_status(_bare(subscription_plan="basis"), NOW)
    assert (st.plan, st.source) == ("basis", "bestand")


def test_stripe_subscription_source():
    st = plan_status(
        _bare(subscription_plan="pro", stripe_subscription_id="sub_1"), NOW
    )
    assert (st.plan, st.source) == ("pro", "stripe")


def test_highest_plan_wins_manual_beats_trial_on_tie():
    today = today_vienna(NOW)
    u = _bare(
        manual_plan="pro",
        manual_paid_until=today + timedelta(days=30),
        trial_ends_at=NOW + timedelta(days=3),
    )
    assert plan_status(u, NOW).source == "manual"
    u2 = _bare(
        manual_plan="basis",
        manual_paid_until=today + timedelta(days=30),
        trial_ends_at=NOW + timedelta(days=3),
    )
    # Test (pro) liegt über manuell basis, bis er endet
    assert plan_status(u2, NOW).plan == "pro"
    assert plan_status(u2, NOW + timedelta(days=5)).plan == "basis"


def test_free_plan_limits_proposal():
    assert not has_feature("free", "ai_plan_analysis")
    assert not has_feature("free", "excel_export")
    assert check_project_limit("free", 0)
    assert not check_project_limit("free", 1)
    assert check_project_limit("basis", 2)
    m = get_feature_matrix("free")
    assert m["pdf_export"] and m["manual_lv_editor"]
    assert m["project_limit"] == 1
    assert "maximal 1 Projekt." in project_limit_message("free")
    assert "maximal 3 Projekte." in project_limit_message("basis")


# ---------------------------------------------------------------------------
# Registrierung: kein Gratis-Basis, 14-Tage-Test
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_register_gives_free_plus_14_day_trial(db_session: AsyncSession):
    payload = UserRegister(
        email=f"neu-{uuid.uuid4().hex[:8]}@example.com",
        password="Sehr-sicheres-Passwort-2026",
        full_name="Neu Kunde",
        company_name="Bau GmbH",
        accepted_privacy_version=PRIVACY_POLICY_VERSION,
        accepted_terms_version=TERMS_VERSION,
        accepted_business_terms_version=BUSINESS_TERMS_VERSION,
        marketing_optin=False,
    )
    with patch.object(auth_api, "send_email_verification_email"):
        resp = await register(payload, _req(), db=db_session, x_beta_token=None)

    row = (
        await db_session.execute(select(User).where(User.email == payload.email))
    ).scalar_one()
    assert row.subscription_plan == "free"
    assert row.trial_ends_at is not None
    end = row.trial_ends_at
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    delta = end - datetime.now(timezone.utc)
    assert timedelta(days=13, hours=23) < delta <= timedelta(days=14)
    # API zeigt den wirksamen Plan + Quelle
    assert resp.user.subscription_plan == "pro"
    assert resp.user.plan_source == "trial"
    assert resp.user.trial_ends_at is not None


@pytest.mark.asyncio
async def test_require_feature_uses_effective_plan(db_session: AsyncSession):
    expired = await _user(
        db_session, trial_ends_at=datetime.now(timezone.utc) - timedelta(days=1)
    )
    with pytest.raises(HTTPException) as exc:
        await require_feature("ai_chat")(user=expired, db=db_session)
    assert exc.value.status_code == 403
    assert "Pro-Plan" in exc.value.detail

    running = await _user(
        db_session, trial_ends_at=datetime.now(timezone.utc) + timedelta(days=1)
    )
    assert await require_feature("ai_chat")(user=running, db=db_session) is running


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_non_admin_is_rejected(db_session: AsyncSession):
    normal = await _user(db_session)
    with pytest.raises(HTTPException) as exc:
        await admin_api.require_admin(user=normal)
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_admin_sets_manual_plan_and_audit_logs(db_session: AsyncSession):
    admin = await _user(db_session, is_admin=True)
    kunde = await _user(db_session)
    until = today_vienna() + timedelta(days=30)

    row = await admin_api.admin_set_manual_plan(
        kunde.id,
        admin_api.ManualPlanUpdate(plan="pro", paid_until=until, note="RE-2026-001"),
        _req(),
        admin=admin,
        db=db_session,
    )
    assert row["effective_plan"] == "pro"
    assert row["plan_source"] == "manual"
    assert row["manual_paid_until"] == until.isoformat()
    assert row["manual_plan_note"] == "RE-2026-001"

    entries = (
        await db_session.execute(
            select(AuditLogEntry).where(AuditLogEntry.user_id == kunde.id)
        )
    ).scalars().all()
    assert [e.event_type for e in entries] == ["admin.plan_set"]
    assert entries[0].meta["admin_user_id"] == str(admin.id)
    assert entries[0].meta["after"]["plan"] == "pro"

    # entfernen
    row = await admin_api.admin_set_manual_plan(
        kunde.id, admin_api.ManualPlanUpdate(plan=None), _req(),
        admin=admin, db=db_session,
    )
    assert row["effective_plan"] == "free"


@pytest.mark.asyncio
async def test_admin_plan_needs_future_paid_until(db_session: AsyncSession):
    admin = await _user(db_session, is_admin=True)
    kunde = await _user(db_session)
    for bad in (None, today_vienna() - timedelta(days=1)):
        with pytest.raises(HTTPException) as exc:
            await admin_api.admin_set_manual_plan(
                kunde.id,
                admin_api.ManualPlanUpdate(plan="basis", paid_until=bad),
                _req(), admin=admin, db=db_session,
            )
        assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_admin_unknown_user_404(db_session: AsyncSession):
    admin = await _user(db_session, is_admin=True)
    with pytest.raises(HTTPException) as exc:
        await admin_api.admin_set_manual_plan(
            uuid.uuid4(),
            admin_api.ManualPlanUpdate(plan=None),
            _req(), admin=admin, db=db_session,
        )
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_admin_trial_extend_and_end(db_session: AsyncSession):
    admin = await _user(db_session, is_admin=True)
    kunde = await _user(db_session, trial_ends_at=datetime.now(timezone.utc))
    until = today_vienna() + timedelta(days=7)
    row = await admin_api.admin_set_trial(
        kunde.id, admin_api.TrialUpdate(trial_until=until), _req(),
        admin=admin, db=db_session,
    )
    assert row["trial_active"] is True
    assert row["effective_plan"] == "pro"
    row = await admin_api.admin_set_trial(
        kunde.id, admin_api.TrialUpdate(trial_until=None), _req(),
        admin=admin, db=db_session,
    )
    assert row["trial_active"] is False
    assert row["effective_plan"] == "free"
    events = (
        await db_session.execute(
            select(AuditLogEntry.event_type).where(AuditLogEntry.user_id == kunde.id)
        )
    ).scalars().all()
    assert events == ["admin.trial_set", "admin.trial_set"]


@pytest.mark.asyncio
async def test_customer_overview_lists_everyone(db_session: AsyncSession):
    admin = await _user(db_session, is_admin=True)
    alt = await _user(db_session, subscription_plan="basis")
    test = await _user(
        db_session, trial_ends_at=datetime.now(timezone.utc) + timedelta(days=5)
    )
    db_session.add(Project(user_id=test.id, name="P1"))
    await db_session.commit()

    data = await admin_api.admin_list_customers(admin=admin, db=db_session)
    by_id = {r["id"]: r for r in data["customers"]}
    assert len(by_id) == 3
    assert by_id[str(alt.id)]["plan_source"] == "bestand"
    assert by_id[str(test.id)]["plan_source"] == "trial"
    assert by_id[str(test.id)]["project_count"] == 1
    assert by_id[str(admin.id)]["effective_plan"] == "free"


# ---------------------------------------------------------------------------
# Nachtlauf
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_expire_manual_plans_logs_once(db_session: AsyncSession):
    yesterday = today_vienna() - timedelta(days=1)
    abgelaufen = await _user(
        db_session, manual_plan="pro", manual_paid_until=yesterday,
        manual_plan_note="RE-1",
    )
    laufend = await _user(
        db_session, manual_plan="pro",
        manual_paid_until=today_vienna() + timedelta(days=3),
    )
    assert plan_status(abgelaufen).plan == "free"  # wirkt sofort

    assert await expire_manual_plans(db_session) == 1
    await db_session.commit()
    assert await expire_manual_plans(db_session) == 0  # nur einmal

    await db_session.refresh(abgelaufen)
    await db_session.refresh(laufend)
    assert abgelaufen.manual_plan is None
    assert abgelaufen.manual_paid_until == yesterday  # bleibt zur Ansicht
    assert laufend.manual_plan == "pro"
    entries = (
        await db_session.execute(
            select(AuditLogEntry).where(
                AuditLogEntry.event_type == "plan.manual_expired"
            )
        )
    ).scalars().all()
    assert len(entries) == 1
    assert entries[0].user_id == abgelaufen.id
    assert entries[0].meta["note"] == "RE-1"
