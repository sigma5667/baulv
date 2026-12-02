"""Admin-only operations.

Gated behind the persistent ``users.is_admin`` flag — by default
every endpoint here returns 403, so a fresh deploy ships
locked-down. The flag can only be set server-side (SQL / migration);
there is no API that writes it.

Security-Fix (Review 2026-10): bis dahin entschied eine
E-Mail-Allowlist (``ADMIN_EMAILS``). Weil die Registrierung nicht
prüft, ob jemand die Adresse besitzt, war das übernehmbar. Migration
029 hat die zum Deploy-Zeitpunkt existierenden Konten der Liste
einmalig auf ``is_admin=TRUE`` gesetzt; danach wird die Liste nicht
mehr ausgewertet.

Why a flag on the user rather than a separate admin-token flow:
the existing JWT auth already gives us per-request user identity,
audit-log entries, IP capture, and session revocation. Layering
*another* secret on top of that buys nothing for a single-tenant
operator scenario; it just creates one more thing to leak.
"""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.db.models.user import User
from app.db.session import get_db
from app.services.audit_cleanup import run_all_cleanups
from app.services.plan_access import (
    list_customers,
    set_manual_plan,
    set_trial_end,
)
from app.subscriptions import VIENNA_TZ, today_vienna

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", tags=["Admin"])


async def require_admin(user: User = Depends(get_current_user)) -> User:
    """Auth gate for everything in this module.

    The user must be authenticated *and* carry the persistent
    ``users.is_admin`` flag. Fails closed for everyone else.

    Security-Fix (Review 2026-10): früher entschied allein die
    E-Mail-Adresse (``ADMIN_EMAILS``). Da die Registrierung nicht
    prüft, ob jemand die Adresse besitzt, hätte ein Fremder eine
    gelistete, noch unregistrierte Admin-Adresse registrieren und
    sofort Admin sein können. Das Flag lässt sich nur serverseitig
    setzen (Migration 029 hat bestehende Admin-Konten übernommen).
    """
    if not getattr(user, "is_admin", False):
        raise HTTPException(
            status_code=403, detail="Admin-Zugriff erforderlich."
        )
    return user


@router.post("/cleanup-audit-logs")
async def trigger_audit_cleanup(
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Run the DSGVO Art. 5(1)(e) audit-log retention cleanup now.

    Same code path as the nightly background loop in
    ``app/main.py``'s ``lifespan`` — call it for testing, after a
    bulk-import that created suspicious entries, or to verify the
    cleanup logic before relying on the scheduled run.

    Returns the number of rows deleted from each table. The
    structured ``dsgvo.cleanup`` log line still fires regardless,
    so the run is reflected in the canonical operations log.
    """
    logger.info(
        "admin.audit_cleanup_triggered_by user=%s",
        admin.id,
    )
    result = await run_all_cleanups(db)
    return {
        "audit_log_deleted": result.audit_log_deleted,
        "mcp_audit_log_deleted": result.mcp_audit_log_deleted,
        "waitlist_pending_deleted": result.waitlist_pending_deleted,
        "total": result.total,
    }


# ---------------------------------------------------------------------------
# 2026-12 — Kunden ohne Stripe: Übersicht + Freischaltung von Hand
# ---------------------------------------------------------------------------


class ManualPlanUpdate(BaseModel):
    """``plan=None`` entfernt die Freischaltung von Hand."""

    plan: Literal["basis", "pro", "enterprise"] | None = None
    paid_until: date | None = None
    note: str | None = Field(default=None, max_length=255)


class TrialUpdate(BaseModel):
    """Neues Test-Ende (einschließlich, Datum). ``None`` beendet den Test."""

    trial_until: date | None = None


async def _get_target(db: AsyncSession, user_id: uuid.UUID) -> User:
    target = await db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="Konto nicht gefunden.")
    return target


@router.get("/customers")
async def admin_list_customers(
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Alle Konten mit wirksamem Plan, Quelle, bezahlt bis, Test-Ende."""
    return {"customers": await list_customers(db)}


@router.put("/customers/{user_id}/plan")
async def admin_set_manual_plan(
    user_id: uuid.UUID,
    data: ManualPlanUpdate,
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Plan + "bezahlt bis" + Notiz von Hand setzen (Rechnung GmbH)."""
    if data.plan is not None:
        if data.paid_until is None:
            raise HTTPException(
                status_code=422, detail="Bitte 'bezahlt bis' angeben."
            )
        if data.paid_until < today_vienna():
            raise HTTPException(
                status_code=422,
                detail="'Bezahlt bis' liegt in der Vergangenheit.",
            )
    target = await _get_target(db, user_id)
    await set_manual_plan(
        db,
        target=target,
        plan=data.plan,
        paid_until=data.paid_until,
        note=data.note,
        admin=admin,
        request=request,
    )
    await db.commit()
    rows = [r for r in await list_customers(db) if r["id"] == str(user_id)]
    return rows[0]


@router.put("/customers/{user_id}/trial")
async def admin_set_trial(
    user_id: uuid.UUID,
    data: TrialUpdate,
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Test verlängern/verkürzen; gilt bis Ende des Tages (Österreich)."""
    target = await _get_target(db, user_id)
    ends_at: datetime | None = None
    if data.trial_until is not None:
        # Ende des Tages in Österreich (= Beginn des Folgetags).
        next_day = data.trial_until + timedelta(days=1)
        ends_at = datetime.combine(next_day, time.min, tzinfo=VIENNA_TZ)
    else:
        ends_at = datetime.now(timezone.utc)
    await set_trial_end(
        db, target=target, trial_ends_at=ends_at, admin=admin, request=request
    )
    await db.commit()
    rows = [r for r in await list_customers(db) if r["id"] == str(user_id)]
    return rows[0]
