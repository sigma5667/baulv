import logging
import re
from datetime import datetime, timezone

import stripe
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.config import settings
from app.db.models.billing import StripeWebhookEvent
from app.db.models.user import User
from app.db.session import get_db
from app.legal_versions import BUSINESS_TERMS_VERSION
from app.services.audit import log_event
from app.services.consent import record_business_status_confirmation

logger = logging.getLogger(__name__)

router = APIRouter()

PRICE_MAP = {
    "basis": settings.stripe_price_basis,
    "pro": settings.stripe_price_pro,
}

PLAN_FROM_PRICE: dict[str, str] = {}


def _init_stripe():
    stripe.api_key = settings.stripe_secret_key
    if settings.stripe_price_basis:
        PLAN_FROM_PRICE[settings.stripe_price_basis] = "basis"
    if settings.stripe_price_pro:
        PLAN_FROM_PRICE[settings.stripe_price_pro] = "pro"


_init_stripe()


# ---------------------------------------------------------------------------
# 2026-12 — B2B-Angaben im Checkout: Firmenname + UID-Nummer
# ---------------------------------------------------------------------------

# EU-UID: 2 Buchstaben Ländercode + 2–13 Zeichen. Österreich streng:
# "ATU" + 8 Ziffern. Die echte Gültigkeit (VIES) prüft Stripe
# asynchron, sobald die Steuer-ID am Kunden hängt.
_EU_VAT_RE = re.compile(r"^[A-Z]{2}[0-9A-Z+*.]{2,13}$")
_AT_VAT_RE = re.compile(r"^ATU[0-9]{8}$")


def normalize_vat_id(raw: str | None) -> str | None:
    if raw is None:
        return None
    value = re.sub(r"[\s.\-/]", "", raw).upper()
    return value or None


def vat_id_is_plausible(value: str) -> bool:
    if value.startswith("AT"):
        return bool(_AT_VAT_RE.match(value))
    # Griechenland nutzt "EL" statt "GR" — beides als Format zulassen.
    return bool(_EU_VAT_RE.match(value))


class CheckoutDetails(BaseModel):
    """Pflichtangaben vor dem Kauf (B2B).

    ``vat_id`` darf nur fehlen, wenn ``no_vat_id`` ausdrücklich gesetzt
    ist (z. B. Kleinunternehmer ohne UID).
    """

    company_name: str = Field(min_length=2, max_length=255)
    vat_id: str | None = Field(default=None, max_length=30)
    no_vat_id: bool = False


def _validated_details(details: CheckoutDetails) -> tuple[str, str | None]:
    company = details.company_name.strip()
    if len(company) < 2:
        raise HTTPException(422, "Bitte den Firmennamen angeben.")
    vat = normalize_vat_id(details.vat_id)
    if vat is None and not details.no_vat_id:
        raise HTTPException(
            422,
            "Bitte die UID-Nummer angeben oder bestätigen, dass Ihr "
            "Unternehmen keine UID-Nummer hat.",
        )
    if vat is not None and not vat_id_is_plausible(vat):
        raise HTTPException(
            422,
            "Die UID-Nummer hat kein gültiges Format (Österreich: "
            "ATU gefolgt von 8 Ziffern).",
        )
    return company, vat


async def _ensure_stripe_customer(
    user: User, db: AsyncSession, company_name: str | None = None
) -> str:
    if user.stripe_customer_id:
        return user.stripe_customer_id
    if not settings.stripe_secret_key:
        raise HTTPException(503, "Stripe ist noch nicht konfiguriert.")
    customer = stripe.Customer.create(
        email=user.email,
        name=company_name or user.company_name or user.full_name,
        metadata={"user_id": str(user.id)},
    )
    user.stripe_customer_id = customer.id
    await db.flush()
    return customer.id


def _sync_customer_b2b(customer_id: str, company: str, vat: str | None) -> None:
    """Firmenname + UID am Stripe-Kunden hinterlegen (erscheint auf der
    Rechnung). Steuer-ID nur anlegen, wenn sie dort noch fehlt."""
    stripe.Customer.modify(
        customer_id,
        name=company,
        metadata={"vat_id": vat or "", "no_vat_id": "1" if vat is None else ""},
    )
    if vat is None:
        return
    existing = stripe.Customer.list_tax_ids(customer_id, limit=100)
    values = {
        (t["value"] if isinstance(t, dict) else t.value)
        for t in (existing["data"] if isinstance(existing, dict) else existing.data)
    }
    if vat not in values:
        stripe.Customer.create_tax_id(customer_id, type="eu_vat", value=vat)


@router.post("/checkout")
async def create_checkout_session(
    plan: str,
    request: Request,
    details: CheckoutDetails,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Erzeugt eine Stripe-Hosted-Checkout-Session für das gewählte Plan.

    v24.4.8 — B2B-Absicherung gegen FAGG/KSchG:
      * Bevor wir Stripe überhaupt anrufen, prüfen wir dass der User
        die aktuelle Unternehmer-Bestätigung (BUSINESS_TERMS_VERSION)
        akzeptiert hat. Grandfathered Bestandsuser (NULL) oder User
        mit veralteter Version werden mit 400 abgewiesen — das
        Frontend zeigt ihnen den ConsentRefreshModal und sie können
        es danach erneut versuchen.
      * Nach erfolgreicher Validierung schreiben wir einen frischen
        ``business_status_confirmed``-Snapshot mit IP+UA des aktuellen
        Requests — pro Kauf ein neuer Beweis-Eintrag am tatsächlichen
        Vertragsschluss-Moment.
      * In die Stripe-Customer-Metadata legen wir Versionstring +
        Bestätigungs-Zeitstempel, sodass die Beweiskette auch in der
        Stripe-Console direkt sichtbar ist (wichtig für
        Charge-Disputes).
    """
    if not settings.stripe_secret_key:
        raise HTTPException(503, "Stripe ist noch nicht konfiguriert.")

    if plan == "enterprise":
        raise HTTPException(400, "Enterprise-Plan: Bitte kontaktieren Sie uns direkt.")

    price_id = PRICE_MAP.get(plan)
    if not price_id:
        raise HTTPException(400, f"Ungültiger Plan: {plan}")

    # v24.4.8 — B2B-Abgrenzung enforced server-side. NIE auf
    # Client-State allein vertrauen. Auch wenn die SubscriptionPage
    # die Checkbox als Pflicht rendert, muss das Backend die
    # Bestätigung im DB-Zustand des Users haben — sonst lehnt es ab.
    if user.current_business_terms_version != BUSINESS_TERMS_VERSION:
        raise HTTPException(
            status_code=400,
            detail=(
                "Bitte zuerst auf der Plattform die Unternehmer-"
                "Bestätigung in der aktuellen Fassung erteilen. "
                "Laden Sie die Seite neu — der Dialog wird "
                "automatisch erscheinen."
            ),
        )

    # 2026-12 — B2B-Pflichtangaben prüfen, lokal speichern, an Stripe.
    company, vat = _validated_details(details)
    user.company_name = company
    user.vat_id = vat
    customer_id = await _ensure_stripe_customer(user, db, company)
    try:
        _sync_customer_b2b(customer_id, company, vat)
    except stripe.error.InvalidRequestError as e:
        logger.warning("stripe.tax_id_rejected user=%s: %s", user.id, e)
        raise HTTPException(
            422,
            "Stripe hat die UID-Nummer nicht angenommen. Bitte prüfen.",
        )

    # v24.4.8 — frischer Beweis-Snapshot pro Checkout. Trifft auch
    # zu wenn der User schon bei Registrierung bestätigt hatte —
    # Defense in Depth gegen die OGH-"hätte-wissen-müssen"-Linie.
    confirmed_at = datetime.now(timezone.utc).isoformat()
    await record_business_status_confirmation(
        db,
        user_id=user.id,
        business_terms_version=BUSINESS_TERMS_VERSION,
        marketing_optin=user.marketing_email_opt_in,
        analytics_consent=user.analytics_consent,
        request=request,
    )

    session = stripe.checkout.Session.create(
        customer=customer_id,
        payment_method_types=["card", "sepa_debit"],
        mode="subscription",
        # 2026-12 — Rechnungsadresse ist Pflicht (§11 UStG); Stripe
        # speichert sie am Kunden, damit sie auf der Rechnung steht.
        billing_address_collection="required",
        customer_update={"address": "auto"},
        line_items=[{"price": price_id, "quantity": 1}],
        success_url=f"{settings.frontend_url}/app/subscription?success=true",
        cancel_url=f"{settings.frontend_url}/app/subscription?canceled=true",
        metadata={
            "user_id": str(user.id),
            # v24.4.8 — Dispute-Defense direkt in der Stripe-Console
            # einsehbar, ohne in unsere DB schauen zu müssen.
            "business_terms_version": BUSINESS_TERMS_VERSION,
            "business_status_confirmed_at": confirmed_at,
            "company_name": company,
            "vat_id": vat or "",
        },
        subscription_data={
            "metadata": {"user_id": str(user.id), "vat_id": vat or ""},
        },
    )
    return {"checkout_url": session.url}


@router.post("/portal")
async def create_portal_session(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if not settings.stripe_secret_key:
        raise HTTPException(503, "Stripe ist noch nicht konfiguriert.")
    if not user.stripe_customer_id:
        raise HTTPException(400, "Kein aktives Abonnement gefunden.")

    session = stripe.billing_portal.Session.create(
        customer=user.stripe_customer_id,
        return_url=f"{settings.frontend_url}/app/subscription",
    )
    return {"portal_url": session.url}


# ---------------------------------------------------------------------------
# Webhook (2026-12: idempotent, Herabstufung nach Stripe-Status)
# ---------------------------------------------------------------------------
#
# Stripes Mahnlauf (Dashboard -> Billing -> "Manage failed payments")
# entscheidet, wann ein Abo nach Zahlungsausfall endet. Wir folgen nur
# dem Abo-Status, den Stripe meldet:
#
#   active, trialing          -> bezahlter Plan
#   past_due                  -> Plan bleibt, solange Stripe noch
#                                einzieht (STRIPE_PAST_DUE_KEEPS_ACCESS,
#                                Default an) - sonst sofort "free"
#   unpaid, canceled,
#   incomplete, incomplete_expired, paused -> "free"
#
# ``invoice.payment_failed`` ändert den Plan nicht selbst (Stripe setzt
# das Abo parallel auf past_due -> eigenes Event), schreibt aber einen
# Audit-Eintrag. Jedes Event wird nur einmal angewandt
# (``stripe_webhook_events``); verspätete ältere Abo-Events werden über
# ``users.stripe_status_updated_at`` verworfen.

ENTITLED_STATUSES = frozenset({"active", "trialing"})

EVENT_PAYMENT_FAILED = "billing.payment_failed"
EVENT_INVOICE_PAID = "billing.invoice_paid"
EVENT_PLAN_CHANGED = "billing.plan_changed"


def _plan_for_subscription(status: str, price_id: str | None) -> str:
    entitled = status in ENTITLED_STATUSES or (
        status == "past_due" and settings.stripe_past_due_keeps_access
    )
    if not entitled:
        return "free"
    plan = PLAN_FROM_PRICE.get(price_id or "")
    if plan is None:
        logger.error(
            "stripe.unknown_price price=%s - kein Plan zugeordnet "
            "(STRIPE_PRICE_BASIS/PRO prüfen); Konto bleibt bei free.",
            price_id,
        )
        return "free"
    return plan


async def _user_by_customer(db: AsyncSession, customer_id: str | None) -> User | None:
    if not customer_id:
        return None
    result = await db.execute(select(User).where(User.stripe_customer_id == customer_id))
    return result.scalars().first()


def _event_time(event) -> datetime:
    created = event.get("created")
    if created:
        return datetime.fromtimestamp(int(created), tz=timezone.utc)
    return datetime.now(timezone.utc)


def _is_stale(user: User, at: datetime) -> bool:
    last = user.stripe_status_updated_at
    if last is None:
        return False
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return at < last


async def _apply_subscription(
    db: AsyncSession, data, event_type: str, at: datetime
) -> None:
    user = await _user_by_customer(db, data.get("customer"))
    if user is None:
        logger.warning(
            "stripe.webhook.unknown_customer customer=%s type=%s",
            data.get("customer"), event_type,
        )
        return
    if _is_stale(user, at):
        logger.info(
            "stripe.webhook.stale_event user=%s type=%s at=%s",
            user.id, event_type, at.isoformat(),
        )
        return

    deleted = event_type == "customer.subscription.deleted"
    status = "canceled" if deleted else (data.get("status") or "")
    items = (data.get("items") or {}).get("data") or []
    price_id = items[0]["price"]["id"] if items else None
    new_plan = _plan_for_subscription(status, price_id)
    old_plan = user.subscription_plan

    if new_plan != "free" and user.current_business_terms_version is None:
        # v24.4.8 - nur WARN, kein Hard-Reject (sonst halb-bezahlter
        # Zustand: Stripe rechnet ab, wir schalten nicht frei). Ursache
        # meist ein von Hand im Stripe-Dashboard angelegtes Abo.
        logger.warning(
            "stripe.subscription_activated_without_business_terms "
            "customer=%s user=%s plan=%s subscription=%s",
            data.get("customer"), user.id, new_plan, data.get("id"),
        )

    user.subscription_plan = new_plan
    user.stripe_subscription_status = status
    user.stripe_status_updated_at = at
    user.stripe_subscription_id = None if deleted else data.get("id")
    await db.flush()
    if old_plan != new_plan:
        await log_event(
            db,
            event_type=EVENT_PLAN_CHANGED,
            user_id=user.id,
            meta={
                "from": old_plan,
                "to": new_plan,
                "stripe_status": status,
                "stripe_event": event_type,
            },
        )


async def _apply_invoice(db: AsyncSession, data, event_type: str) -> None:
    user = await _user_by_customer(db, data.get("customer"))
    if user is None:
        return
    await log_event(
        db,
        event_type=(
            EVENT_PAYMENT_FAILED
            if event_type == "invoice.payment_failed"
            else EVENT_INVOICE_PAID
        ),
        user_id=user.id,
        meta={
            "invoice_id": data.get("id"),
            "invoice_number": data.get("number"),
            "amount_due": data.get("amount_due"),
            "attempt_count": data.get("attempt_count"),
            "next_payment_attempt": data.get("next_payment_attempt"),
        },
    )


@router.post("/webhook")
async def stripe_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    payload = await request.body()
    sig = request.headers.get("stripe-signature", "")

    if not settings.stripe_webhook_secret:
        raise HTTPException(503, "Webhook secret nicht konfiguriert.")

    try:
        event = stripe.Webhook.construct_event(payload, sig, settings.stripe_webhook_secret)
    except (ValueError, stripe.error.SignatureVerificationError):
        raise HTTPException(400, "Ungültige Webhook-Signatur.")

    # stripe-python >= 8 liefert ein StripeObject, das KEIN dict mehr
    # ist (``.get`` wirft). Einmal rekursiv in ein dict umwandeln.
    if hasattr(event, "to_dict"):
        event = event.to_dict()

    event_id = event.get("id")
    event_type = event["type"]
    data = event["data"]["object"]

    # Idempotenz: ein Event nur einmal anwenden.
    if event_id:
        if await db.get(StripeWebhookEvent, event_id) is not None:
            return {"status": "duplicate"}
        db.add(
            StripeWebhookEvent(
                event_id=event_id,
                event_type=event_type,
                received_at=datetime.now(timezone.utc),
            )
        )
        await db.flush()

    if event_type in (
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
    ):
        await _apply_subscription(db, data, event_type, _event_time(event))
    elif event_type in ("invoice.payment_failed", "invoice.paid"):
        await _apply_invoice(db, data, event_type)

    await db.commit()
    return {"status": "ok"}
