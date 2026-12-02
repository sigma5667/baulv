"""Feature gating based on subscription plans.

When ``settings.beta_unlock_all_features`` is true, every gated
feature is treated as available and the project limit is lifted for
all users. That flag is intended for tester days: flip it on, and
a basis-plan user looks exactly like a pro-plan user everywhere
feature gating happens (API dependency, feature matrix returned to
the SPA, project creation limit). Flip it back off and normal plan
enforcement returns without any data migration.

The beta flag only gates the Pro-level features listed in
``FEATURE_REQUIREMENTS`` and the project limit. Enterprise-only
features (``angebotsvergleich``, ``team_multiuser``, ``api_access``)
are NOT unlocked by the beta flag, because they rely on
infrastructure that hasn't shipped to basis/pro tenants — turning
them on for a tester would surface half-built behavior.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.config import settings
from app.db.models.user import User
from app.db.session import get_db
from app.services import usage_counter

# 2026-12 — "free" ist der Stand ohne Bezahlung und ohne laufenden
# Test (vorher bekam jedes neue Konto "basis" gratis). Unbekannte
# Plan-Namen fallen über ``.get(plan, 0)`` auf free zurück.
PLAN_HIERARCHY = {"free": 0, "basis": 1, "pro": 2, "enterprise": 3}

# Pläne, die man bezahlen bzw. von Hand freischalten kann.
PAID_PLANS: tuple[str, ...] = ("basis", "pro", "enterprise")

# Deutsche Anzeigenamen (Fehlermeldungen, Admin-Übersicht).
PLAN_LABELS: dict[str, str] = {
    "free": "Frei",
    "basis": "Basis",
    "pro": "Pro",
    "enterprise": "Enterprise",
}

# 14-Tage-Test: welcher Plan während des Tests gilt.
TRIAL_PLAN = "pro"

FEATURE_REQUIREMENTS: dict[str, str] = {
    "ai_plan_analysis": "pro",
    "ai_position_generator": "pro",
    "ai_chat": "pro",
    "excel_export": "pro",
    # MCP write tools (create_/update_*). Read tools stay free, as the
    # API pricing page promises. Enforced in ``app.mcp.server.call_tool``;
    # deliberately not beta-unlocked (API is not part of tester days).
    "api_write_tools": "pro",
    "angebotsvergleich": "enterprise",
    "team_multiuser": "enterprise",
    "api_access": "enterprise",
}

# Features the beta unlock flag opens up. Anything NOT listed here
# (currently: the three enterprise-only features) remains gated by
# the user's real plan even during beta. This is deliberate — see
# the module docstring.
BETA_UNLOCKED_FEATURES: frozenset[str] = frozenset(
    {
        "ai_plan_analysis",
        "ai_position_generator",
        "ai_chat",
        "excel_export",
    }
)

# free 1 Projekt (VORSCHLAG 2026-12, Entscheidung offen), basis 3,
# pro/enterprise unbegrenzt. Bestehende Projekte bleiben bei jedem
# Plan les- und bearbeitbar; das Limit sperrt nur NEUE Projekte.
PROJECT_LIMITS = {"free": 1, "basis": 3, "pro": None, "enterprise": None}

# Sentinel "unlimited-looking" number surfaced in the feature matrix
# when the beta flag is on. ``None`` already means "unlimited" in the
# existing project-limit handling, but the requested contract for the
# beta override explicitly calls for 999 so tester UIs can render a
# concrete "quota" number. Both None and 999 are accepted by every
# call site — the frontend only shows the number if it's finite and
# the backend checks against the flag directly, not the number.
BETA_PROJECT_LIMIT_SENTINEL = 999


def _beta_active() -> bool:
    """Single source of truth for the beta override.

    Wrapped in a function so tests can monkeypatch the settings object
    without having to intercept every caller."""
    return bool(settings.beta_unlock_all_features)


# ---------------------------------------------------------------------------
# 2026-12 — Welcher Plan gilt gerade? (Freischaltung von Hand, Stripe,
# Bestand, 14-Tage-Test, free)
# ---------------------------------------------------------------------------

try:  # Kalendertag in Österreich für "bezahlt bis" (einschließlich)
    from zoneinfo import ZoneInfo

    _VIENNA = ZoneInfo("Europe/Vienna")
except Exception:  # pragma: no cover — Container ohne tzdata
    _VIENNA = timezone.utc

VIENNA_TZ = _VIENNA


def today_vienna(now: datetime | None = None) -> date:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(_VIENNA).date()


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def trial_end_for_new_account(now: datetime | None = None) -> datetime | None:
    """Test-Ende für ein gerade angelegtes Konto (``TRIAL_DAYS``, 0 = aus)."""
    days = int(settings.trial_days or 0)
    if days <= 0:
        return None
    return (now or datetime.now(timezone.utc)) + timedelta(days=days)


@dataclass(frozen=True)
class PlanStatus:
    """Ergebnis von :func:`plan_status`.

    ``source``: "manual" (von Hand, bezahlt bis), "stripe" (aktives
    Stripe-Abo), "bestand" (Plan aus der Zeit vor 2026-12 ohne Stripe),
    "trial" (14-Tage-Test) oder "free".
    """

    plan: str
    source: str
    trial_ends_at: datetime | None
    paid_until: date | None
    trial_active: bool
    manual_active: bool


_SOURCE_RANK = {"manual": 3, "stripe": 2, "bestand": 1, "trial": 0}


def plan_status(user, now: datetime | None = None) -> PlanStatus:
    """Der Plan, der für ``user`` JETZT gilt.

    Jede aktive Quelle liefert einen Kandidaten; es gilt der höchste
    Plan, bei Gleichstand die "stärkere" Quelle (von Hand > Stripe >
    Bestand > Test). Läuft "bezahlt bis" oder der Test ab, fällt der
    Kandidat sofort weg — ohne auf den Nachtlauf zu warten.
    """
    now = now or datetime.now(timezone.utc)
    candidates: list[tuple[str, str]] = []

    manual_plan = getattr(user, "manual_plan", None)
    paid_until = getattr(user, "manual_paid_until", None)
    manual_active = bool(
        manual_plan in PAID_PLANS
        and paid_until is not None
        and today_vienna(now) <= paid_until
    )
    if manual_active:
        candidates.append((manual_plan, "manual"))

    stored = getattr(user, "subscription_plan", None) or "free"
    if stored in PAID_PLANS:
        src = "stripe" if getattr(user, "stripe_subscription_id", None) else "bestand"
        candidates.append((stored, src))

    trial_end = _aware(getattr(user, "trial_ends_at", None))
    trial_active = trial_end is not None and now < trial_end
    if trial_active:
        candidates.append((TRIAL_PLAN, "trial"))

    if candidates:
        plan, source = max(
            candidates,
            key=lambda c: (PLAN_HIERARCHY.get(c[0], 0), _SOURCE_RANK[c[1]]),
        )
    else:
        plan, source = "free", "free"

    return PlanStatus(
        plan=plan,
        source=source,
        trial_ends_at=trial_end,
        paid_until=paid_until,
        trial_active=trial_active,
        manual_active=manual_active,
    )


def effective_plan(user, now: datetime | None = None) -> str:
    """Kurzform: nur der Plan-Name aus :func:`plan_status`."""
    return plan_status(user, now).plan


def project_limit_message(plan: str) -> str:
    limit = PROJECT_LIMITS.get(plan)
    label = PLAN_LABELS.get(plan, plan.title())
    return (
        f"Projektlimit erreicht. Ihr {label}-Plan erlaubt maximal "
        f"{limit} Projekt{'e' if limit != 1 else ''}. Bitte upgraden Sie "
        "Ihr Abonnement."
    )


def has_feature(plan: str, feature: str) -> bool:
    # Beta override: all Pro-level features are unlocked regardless
    # of the user's real plan. Enterprise-only features are NOT
    # unlocked — see BETA_UNLOCKED_FEATURES.
    if _beta_active() and feature in BETA_UNLOCKED_FEATURES:
        return True
    required = FEATURE_REQUIREMENTS.get(feature)
    if required is None:
        return True  # feature not gated
    return PLAN_HIERARCHY.get(plan, 0) >= PLAN_HIERARCHY.get(required, 0)


def check_project_limit(plan: str, current_count: int) -> bool:
    # Beta override: no project limit for anyone.
    if _beta_active():
        return True
    limit = PROJECT_LIMITS.get(plan)
    if limit is None:
        return True
    return current_count < limit


def require_feature(feature: str):
    """FastAPI dependency that checks if the user's plan allows a feature."""
    async def _check(
        user: User = Depends(get_current_user),
        db: AsyncSession = Depends(get_db),
    ):
        # Audit 2026-11 — KI-Funktionen erst nach bestätigter E-Mail.
        # Greift vor dem Plan-Check, damit auch der Beta-Override
        # (BETA_UNLOCK_ALL_FEATURES) unbestätigte Konten nicht durchlässt.
        if (
            feature.startswith("ai_")
            and settings.email_verification_required
            and getattr(user, "email_verified_at", None) is None
        ):
            raise HTTPException(
                status_code=403,
                detail=(
                    "Bitte bestätigen Sie zuerst Ihre E-Mail-Adresse "
                    "(Link in der Bestätigungs-Mail)."
                ),
            )
        if not has_feature(effective_plan(user), feature):
            plan_needed = FEATURE_REQUIREMENTS[feature]
            raise HTTPException(
                status_code=403,
                detail=f"Diese Funktion erfordert den {PLAN_LABELS.get(plan_needed, plan_needed.title())}-Plan. Bitte upgraden Sie Ihr Abonnement.",
            )
        # Audit 2026-11 — KI-Tageslimit pro Konto. Wichtig, solange
        # BETA_UNLOCK_ALL_FEATURES jedem Konto alle KI-Funktionen gibt.
        if feature.startswith("ai_") and settings.ai_daily_limit_per_user > 0:
            used = await usage_counter.increment(db, f"ai:{user.id}")
            if used > settings.ai_daily_limit_per_user:
                raise HTTPException(
                    status_code=429,
                    detail=(
                        "Tageslimit für KI-Funktionen erreicht. "
                        "Bitte morgen erneut versuchen."
                    ),
                )
        return user
    return _check


def get_feature_matrix(plan: str) -> dict:
    """Resolve every feature flag for the given plan.

    When the beta override is active, Pro-level features come back as
    true and the project limit is bumped to ``BETA_PROJECT_LIMIT_SENTINEL``
    so the frontend's "x / y projects used" counter can still render a
    finite number. The ``beta_unlock_active`` flag is included so the
    SPA can show its single tester banner without having to infer the
    state by comparing plan + features.
    """
    beta_on = _beta_active()
    return {
        "manual_lv_editor": True,
        "pdf_export": True,
        "ai_plan_analysis": has_feature(plan, "ai_plan_analysis"),
        "ai_position_generator": has_feature(plan, "ai_position_generator"),
        "ai_chat": has_feature(plan, "ai_chat"),
        "excel_export": has_feature(plan, "excel_export"),
        "angebotsvergleich": has_feature(plan, "angebotsvergleich"),
        "team_multiuser": has_feature(plan, "team_multiuser"),
        "api_access": has_feature(plan, "api_access"),
        "project_limit": (
            BETA_PROJECT_LIMIT_SENTINEL if beta_on else PROJECT_LIMITS.get(plan)
        ),
        "beta_unlock_active": beta_on,
    }
