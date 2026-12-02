"""Zugang ohne Stripe (2026-12): Freischaltung von Hand + Test-Ende.

Die ersten Kunden zahlen per Rechnung der GmbH. Ein Admin setzt dann
für das Konto Plan + "bezahlt bis" + Notiz (z. B. Rechnungsnummer).

* Welcher Plan gerade gilt, rechnet ``subscriptions.plan_status`` bei
  jeder Anfrage aus — ein abgelaufenes "bezahlt bis" wirkt also sofort.
* Der Nachtlauf (``expire_manual_plans``) räumt danach auf: setzt
  ``manual_plan`` auf NULL und schreibt genau EINEN Audit-Eintrag
  ``plan.manual_expired``. Datum + Notiz bleiben zur Ansicht stehen.
* Jede Änderung durch einen Admin landet als ``admin.plan_set`` bzw.
  ``admin.trial_set`` im Audit-Log des betroffenen Kontos (mit der
  Admin-ID im ``meta``).
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.project import Project
from app.db.models.user import User
from app.services.audit import log_event
from app.subscriptions import PAID_PLANS, plan_status, today_vienna

logger = logging.getLogger(__name__)

EVENT_ADMIN_PLAN_SET = "admin.plan_set"
EVENT_ADMIN_TRIAL_SET = "admin.trial_set"
EVENT_MANUAL_PLAN_EXPIRED = "plan.manual_expired"


def _iso(value: date | datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


async def set_manual_plan(
    db: AsyncSession,
    *,
    target: User,
    plan: str | None,
    paid_until: date | None,
    note: str | None,
    admin: User,
    request: Request | None = None,
) -> None:
    """Plan von Hand setzen oder (``plan=None``) entfernen.

    ``plan`` muss einer aus ``PAID_PLANS`` sein und braucht ein
    ``paid_until``. Validierung der Eingabe macht der Aufrufer (API),
    hier nur die Absicherung gegen Programmierfehler.
    """
    if plan is not None:
        if plan not in PAID_PLANS:
            raise ValueError(f"Unbekannter Plan: {plan}")
        if paid_until is None:
            raise ValueError("'bezahlt bis' fehlt.")

    before = {
        "plan": target.manual_plan,
        "paid_until": _iso(target.manual_paid_until),
        "note": target.manual_plan_note,
    }
    target.manual_plan = plan
    target.manual_paid_until = paid_until if plan is not None else None
    target.manual_plan_note = (note or "").strip()[:255] or None
    await db.flush()

    await log_event(
        db,
        event_type=EVENT_ADMIN_PLAN_SET,
        user_id=target.id,
        request=request,
        meta={
            "admin_user_id": str(admin.id),
            "before": before,
            "after": {
                "plan": target.manual_plan,
                "paid_until": _iso(target.manual_paid_until),
                "note": target.manual_plan_note,
            },
        },
    )


async def set_trial_end(
    db: AsyncSession,
    *,
    target: User,
    trial_ends_at: datetime | None,
    admin: User,
    request: Request | None = None,
) -> None:
    """Test verlängern, verkürzen oder (``None``) beenden."""
    before = _iso(target.trial_ends_at)
    target.trial_ends_at = trial_ends_at
    await db.flush()
    await log_event(
        db,
        event_type=EVENT_ADMIN_TRIAL_SET,
        user_id=target.id,
        request=request,
        meta={
            "admin_user_id": str(admin.id),
            "before": before,
            "after": _iso(trial_ends_at),
        },
    )


async def expire_manual_plans(
    db: AsyncSession, now: datetime | None = None
) -> int:
    """Abgelaufene Freischaltungen von Hand aufräumen (Nachtlauf).

    Betrifft Konten mit ``manual_plan`` gesetzt und ``manual_paid_until``
    vor dem heutigen Tag (Österreich). Gibt die Anzahl zurück. Der
    Aufrufer committet.
    """
    today = today_vienna(now)
    result = await db.execute(
        select(User).where(
            User.manual_plan.is_not(None),
            User.manual_paid_until.is_not(None),
            User.manual_paid_until < today,
        )
    )
    users = list(result.scalars().all())
    for user in users:
        old_plan = user.manual_plan
        user.manual_plan = None
        await log_event(
            db,
            event_type=EVENT_MANUAL_PLAN_EXPIRED,
            user_id=user.id,
            meta={
                "plan": old_plan,
                "paid_until": _iso(user.manual_paid_until),
                "note": user.manual_plan_note,
                "now_plan": plan_status(user, now).plan,
            },
        )
    if users:
        await db.flush()
        logger.info("plan.manual_expired count=%d", len(users))
    return len(users)


async def list_customers(
    db: AsyncSession, now: datetime | None = None
) -> list[dict[str, Any]]:
    """Alle Konten mit Plan, Quelle, bezahlt bis, Test-Ende (Admin)."""
    now = now or datetime.now(timezone.utc)
    counts = dict(
        (
            await db.execute(
                select(Project.user_id, func.count(Project.id)).group_by(
                    Project.user_id
                )
            )
        ).all()
    )
    users = (
        (await db.execute(select(User).order_by(User.created_at.desc())))
        .scalars()
        .all()
    )
    rows: list[dict[str, Any]] = []
    for u in users:
        st = plan_status(u, now)
        rows.append(
            {
                "id": str(u.id),
                "email": u.email,
                "full_name": u.full_name,
                "company_name": u.company_name,
                "created_at": _iso(u.created_at),
                "email_verified": u.email_verified_at is not None,
                "is_admin": bool(u.is_admin),
                "effective_plan": st.plan,
                "plan_source": st.source,
                "stored_plan": u.subscription_plan,
                "has_stripe_subscription": bool(u.stripe_subscription_id),
                "manual_plan": u.manual_plan,
                "manual_paid_until": _iso(u.manual_paid_until),
                "manual_active": st.manual_active,
                "manual_plan_note": u.manual_plan_note,
                "trial_ends_at": _iso(st.trial_ends_at),
                "trial_active": st.trial_active,
                "project_count": int(counts.get(u.id, 0)),
            }
        )
    return rows
