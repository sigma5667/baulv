"""Schnitt: jede erkannte Höhe wird mit Zuordnung bzw. Grund protokolliert.

Live-Befund 2026-11-30 (EP-08 Schnitte, Projekt "Umzug-Test"): 5 Höhen
erkannt, 0 von 27 Räumen zugeordnet — und nirgends sichtbar, welche
Höhen erkannt wurden und warum nichts passte. Das Protokoll landet im
Job-Ergebnis (``heights``) und wird in der Oberfläche angezeigt. Die
Zuordnungslogik selbst ist hier unverändert.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.project import Building, Floor, Project, Room, Unit
from app.db.models.user import User
from app.plan_analysis.pipeline import _apply_schnitt_heights_to_rooms


async def _seed_multi_unit(db: AsyncSession):
    user = User(id=uuid.uuid4(), email=f"u-{uuid.uuid4()}@example.com",
                password_hash="x", full_name="T")
    db.add(user)
    await db.flush()
    project = Project(id=uuid.uuid4(), user_id=user.id, name="P")
    db.add(project)
    await db.flush()
    b = Building(id=uuid.uuid4(), project_id=project.id, name="Gebäude 1")
    db.add(b)
    await db.flush()
    og = Floor(id=uuid.uuid4(), building_id=b.id, name="OG")
    db.add(og)
    await db.flush()
    top5 = Unit(id=uuid.uuid4(), floor_id=og.id, name="TOP 5")
    top6 = Unit(id=uuid.uuid4(), floor_id=og.id, name="TOP 6")
    allg = Unit(id=uuid.uuid4(), floor_id=og.id, name="Allgemein")
    db.add_all([top5, top6, allg])
    await db.flush()
    db.add_all([
        Room(id=uuid.uuid4(), unit_id=top5.id, name="Wohnen", height_m=Decimal("2.5")),
        Room(id=uuid.uuid4(), unit_id=top6.id, name="Wohnen", height_m=Decimal("2.5")),
        Room(id=uuid.uuid4(), unit_id=top5.id, name="Bad", height_m=Decimal("2.5")),
        Room(id=uuid.uuid4(), unit_id=allg.id, name="Laubengang", height_m=Decimal("2.5")),
    ])
    await db.commit()
    return project.id


async def test_report_lists_every_height_with_assignment_or_reason(db_session: AsyncSession):
    project_id = await _seed_multi_unit(db_session)
    extracted = [
        {"raumname": "WOHNEN", "geschoss": "1.OG", "hoehe_m": 2.52},
        {"raumname": "Laubengang", "geschoss": "OG", "hoehe_m": 2.52},
        {"raumname": "Bad", "geschoss": "OG", "hoehe_m": 2.40},
        {"raumname": "Tiefgarage", "geschoss": "UG", "hoehe_m": 2.80},
    ]
    report: list[dict] = []

    matched = await _apply_schnitt_heights_to_rooms(
        extracted, project_id, db_session, report=report
    )

    assert matched == 2
    assert len(report) == 4
    by_name = {e["raumname"]: e for e in report}

    wohnen = by_name["WOHNEN"]
    assert wohnen["zugeordnet"] == []
    assert wohnen["hoehe_m"] == 2.52 and wohnen["geschoss"] == "1.OG"
    assert "2×" in wohnen["grund"] and "nicht eindeutig" in wohnen["grund"]
    assert "Geschoß „1.OG“ gibt es im Projekt nicht (vorhanden: OG)" in wohnen["grund"]

    # Einheit ohne Wohnungsbezeichnung → nur Raumname; mit → "TOP 5 · Bad".
    assert by_name["Laubengang"]["zugeordnet"] == ["Laubengang"]
    assert by_name["Laubengang"]["grund"] is None
    assert by_name["Bad"]["zugeordnet"] == ["TOP 5 · Bad"]

    tg = by_name["Tiefgarage"]
    assert tg["zugeordnet"] == []
    assert tg["grund"].startswith("Kein Raum „Tiefgarage“ im Projekt.")
    assert "Geschoß „UG“" in tg["grund"]


async def test_report_is_optional(db_session: AsyncSession):
    """Ohne ``report`` verhält sich die Funktion wie bisher (nur Anzahl)."""
    project_id = await _seed_multi_unit(db_session)
    matched = await _apply_schnitt_heights_to_rooms(
        [{"raumname": "Laubengang", "geschoss": "OG", "hoehe_m": 2.52}],
        project_id, db_session,
    )
    assert matched == 1
