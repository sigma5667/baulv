"""Block C (2026-12) — Beta-Modus AUS: greifen die Plan-Grenzen?

Lokal mit ``BETA_UNLOCK_ALL_FEATURES=false`` durchgespielt, je Kontoart:

  free (Test vorbei) · Test läuft · Bestand basis · von Hand basis ·
  von Hand pro · Stripe pro · abgelaufene Freischaltung

geprüft über die echten Endpunkt-Funktionen: Feature-Matrix
(``/auth/me/features``), Projektlimit (``/auth/me/usage`` +
``POST /projects``), KI-Gate (``require_feature``), Excel-Export
(``POST /lv/{id}/export?format=xlsx``). Gegenprobe: Beta AN schaltet
Pro-Funktionen für alle frei, Enterprise-Funktionen nicht.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_my_features, get_my_usage
from app.api.lv import export_lv
from app.api.projects import create_project
from app.config import settings
from app.db.models.lv import Leistungsverzeichnis
from app.db.models.project import Project
from app.db.models.user import User
from app.schemas.project import ProjectCreate
from app.subscriptions import require_feature, today_vienna

AI = ("ai_plan_analysis", "ai_position_generator", "ai_chat")


def _kontoarten():
    now = datetime.now(timezone.utc)
    today = today_vienna()
    return {
        "free_test_vorbei": dict(trial_ends_at=now - timedelta(days=1)),
        "test_laeuft": dict(trial_ends_at=now + timedelta(days=5)),
        "bestand_basis": dict(subscription_plan="basis"),
        "hand_basis": dict(manual_plan="basis", manual_paid_until=today + timedelta(days=30)),
        "hand_pro": dict(manual_plan="pro", manual_paid_until=today + timedelta(days=30)),
        "stripe_pro": dict(subscription_plan="pro", stripe_subscription_id="sub_1"),
        "hand_abgelaufen": dict(manual_plan="pro", manual_paid_until=today - timedelta(days=1)),
    }


# erwartet: (KI erlaubt, Excel erlaubt, Projektlimit)
ERWARTET = {
    "free_test_vorbei": (False, False, 1),
    "test_laeuft": (True, True, None),
    "bestand_basis": (False, False, 3),
    "hand_basis": (False, False, 3),
    "hand_pro": (True, True, None),
    "stripe_pro": (True, True, None),
    "hand_abgelaufen": (False, False, 1),
}


@pytest.fixture(autouse=True)
def _beta_off(monkeypatch):
    monkeypatch.setattr(settings, "beta_unlock_all_features", False)
    monkeypatch.setattr(settings, "email_verification_required", True)
    monkeypatch.setattr(settings, "ai_daily_limit_per_user", 0)


async def _user(db: AsyncSession, **kw) -> User:
    data = dict(
        id=uuid.uuid4(),
        email=f"m-{uuid.uuid4().hex[:8]}@example.com",
        password_hash="x",
        full_name="Matrix",
        subscription_plan="free",
        email_verified_at=datetime.now(timezone.utc),
    )
    data.update(kw)
    u = User(**data)
    db.add(u)
    await db.commit()
    return u


async def _ai_allowed(user, db) -> bool:
    results = set()
    for f in AI:
        try:
            await require_feature(f)(user=user, db=db)
            results.add(True)
        except HTTPException as e:
            assert e.status_code == 403
            results.add(False)
    assert len(results) == 1  # alle KI-Funktionen gleich
    return results.pop()


async def _excel_allowed(user, db) -> bool:
    project = Project(user_id=user.id, name="Excel")
    db.add(project)
    await db.flush()
    lv = Leistungsverzeichnis(project_id=project.id, name="LV", trade="malerarbeiten")
    db.add(lv)
    await db.commit()
    try:
        await export_lv(lv.id, format="xlsx", user=user, db=db)
        return True
    except HTTPException as e:
        if e.status_code == 403:
            return False
        raise
    finally:
        await db.delete(project)
        await db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("art", list(ERWARTET))
async def test_beta_off_plan_limits(art, db_session: AsyncSession):
    user = await _user(db_session, **_kontoarten()[art])
    ki, excel, limit = ERWARTET[art]

    features = await get_my_features(user=user)
    assert features["beta_unlock_active"] is False
    assert all(features[f] == ki for f in AI)
    assert features["excel_export"] == excel
    assert features["pdf_export"] is True
    assert features["manual_lv_editor"] is True
    assert features["project_limit"] == limit
    assert features["angebotsvergleich"] is False
    assert features["api_access"] is False

    assert await _ai_allowed(user, db_session) == ki
    assert await _excel_allowed(user, db_session) == excel

    usage = await get_my_usage(user=user, db=db_session)
    assert usage["project_limit"] == limit

    # Projektlimit: bis zum Limit anlegen, eins mehr → 403
    n = limit if limit is not None else 5
    for i in range(n):
        await create_project(ProjectCreate(name=f"P{i}"), user=user, db=db_session)
    if limit is not None:
        with pytest.raises(HTTPException) as exc:
            await create_project(ProjectCreate(name="zu viel"), user=user, db=db_session)
        assert exc.value.status_code == 403
        assert f"maximal {limit} Projekt" in exc.value.detail


@pytest.mark.asyncio
async def test_unverified_email_blocks_ai_even_with_paid_plan(db_session):
    user = await _user(
        db_session, email_verified_at=None,
        manual_plan="pro", manual_paid_until=today_vienna() + timedelta(days=3),
    )
    with pytest.raises(HTTPException) as exc:
        await require_feature("ai_chat")(user=user, db=db_session)
    assert exc.value.status_code == 403
    assert "E-Mail" in exc.value.detail


@pytest.mark.asyncio
async def test_beta_on_unlocks_pro_for_free_but_not_enterprise(db_session, monkeypatch):
    monkeypatch.setattr(settings, "beta_unlock_all_features", True)
    user = await _user(db_session, **_kontoarten()["free_test_vorbei"])
    features = await get_my_features(user=user)
    assert all(features[f] for f in AI)
    assert features["excel_export"] is True
    assert features["project_limit"] == 999
    assert features["api_access"] is False
    assert await _ai_allowed(user, db_session) is True
