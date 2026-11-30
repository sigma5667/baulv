"""Schnitt-Höhen je GESCHOSS übernehmen (EP-05 Grundriss + EP-08 Schnitt).

Live 2026-11-30: Zuordnung nur über Raumnamen → 0 von 27 Räumen, weil
"Wohnen"/"Bad" je Wohnung mehrfach vorkommen. Neu: die KI liefert die
Raumhöhe je Geschoss ("geschosse"), das passende Stockwerk bekommt sie
als Geschoss-Höhe, alle Räume mit Standard-Höhe erben sie.

Die KI-Antwort unten ist die echte Antwort auf EP-08 mit der neuen
Anweisung (lokal gelaufen am 30.11.2026).
"""

from __future__ import annotations

import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.project import Building, Floor, Opening, Project, Room, Unit
from app.db.models.user import User
from app.plan_analysis.pipeline import (
    _apply_schnitt_floor_heights,
    _apply_schnitt_heights_to_rooms,
    _sanitize_schnitt_geschosse,
    _sanitize_schnitt_heights,
)
from app.services.wall_calculator import OpeningInput, calculate_wall_areas
from app.services.wall_scope import is_aussenflaeche
from tests.test_api.test_wall_one_calculation_path import EP05_ROOMS

EP08_VISION = {
    "rooms": [
        {"raumname": "Aufenthaltsraum", "geschoss": "EG", "hoehe_m": 2.52},
        {"raumname": "Aufenthaltsraum", "geschoss": "OG", "hoehe_m": 2.52},
        {"raumname": "Aufenthaltsraum", "geschoss": "DG", "hoehe_m": 2.52},
    ],
    "geschosse": [
        {"geschoss": "EG", "rh_m": 2.52},
        {"geschoss": "OG", "rh_m": 2.52},
        {"geschoss": "DG", "rh_m": 2.52},
    ],
}


def _d(v):
    return None if v is None else Decimal(str(v))


async def _seed_ep05(db: AsyncSession, *, floor_name: str = "OG",
                     floor_height: float | None = None) -> uuid.UUID:
    """EP-05 wie live: Wohnen-Räume mit 2,52 aus dem Grundriss, Rest
    Standard 2,50."""
    user = User(id=uuid.uuid4(), email=f"t-{uuid.uuid4()}@example.com",
                password_hash="x", full_name="T")
    db.add(user)
    await db.flush()
    project = Project(id=uuid.uuid4(), user_id=user.id, name="Umzug-Test")
    db.add(project)
    await db.flush()
    b = Building(id=uuid.uuid4(), project_id=project.id, name="Gebäude 1")
    db.add(b)
    await db.flush()
    f = Floor(id=uuid.uuid4(), building_id=b.id, name=floor_name, level_number=1,
              floor_height_m=_d(floor_height))
    db.add(f)
    await db.flush()
    units = {}
    for name in sorted({r[0] for r in EP05_ROOMS}):
        units[name] = Unit(id=uuid.uuid4(), floor_id=f.id, name=name)
        db.add(units[name])
    await db.flush()
    for unit, name, rtype, area, peri, height, openings in EP05_ROOMS:
        source = "grundriss" if height != 2.5 else "default"
        wc = calculate_wall_areas(
            perimeter_m=peri, height_m=height, is_staircase=False, deductions_enabled=True,
            openings=[OpeningInput(width_m=w, height_m=h) for _, w, h in openings],
        )
        room = Room(id=uuid.uuid4(), unit_id=units[unit].id, name=name, room_type=rtype,
                    area_m2=_d(area), perimeter_m=_d(peri), height_m=_d(height),
                    ceiling_height_source=source,
                    wall_area_gross_m2=_d(wc.wall_area_gross_m2),
                    wall_area_net_m2=_d(wc.wall_area_net_m2),
                    applied_factor=_d(wc.applied_factor), deductions_enabled=True,
                    is_active=True)
        db.add(room)
        await db.flush()
        for typ, w, h in openings:
            db.add(Opening(id=uuid.uuid4(), room_id=room.id, opening_type=typ,
                           width_m=_d(w), height_m=_d(h), count=1))
    await db.commit()
    return project.id


async def _run(db, project_id, vision=EP08_VISION):
    rooms = _sanitize_schnitt_heights(vision["rooms"])
    heights_report, floor_report = [], []
    n = await _apply_schnitt_heights_to_rooms(rooms, project_id, db, report=heights_report)
    n += await _apply_schnitt_floor_heights(
        _sanitize_schnitt_geschosse(vision["geschosse"]), rooms, project_id, db,
        report=floor_report,
    )
    await db.commit()
    return n, floor_report


async def _rooms(db) -> list[Room]:
    return list((await db.execute(
        select(Room).execution_options(populate_existing=True)
    )).scalars().all())


def _gewertet(r: Room) -> bool:
    return r.perimeter_m is not None and not is_aussenflaeche(r.name, r.room_type)


async def test_ep05_with_ep08_all_22_counted_rooms_get_2_52(db_session: AsyncSession):
    project_id = await _seed_ep05(db_session)

    updated, floor_report = await _run(db_session, project_id)

    rooms = await _rooms(db_session)
    gewertet = [r for r in rooms if _gewertet(r)]
    assert len(gewertet) == 22
    assert all(float(r.height_m) == 2.52 for r in gewertet)
    # 18 gewertete Räume neu (Quelle Geschoss), 4 Wohnen bleiben "grundriss";
    # zusätzlich erben 4 Balkone + Aufzug (Standard-Höhe) → 23 Räume.
    assert sum(r.ceiling_height_source == "floor" for r in gewertet) == 18
    assert sum(r.ceiling_height_source == "grundriss" for r in gewertet) == 4
    assert updated == 23

    wand = sum(Decimal(str(r.wall_area_net_m2)) for r in gewertet)
    # Unabhängig nachgerechnet: Σ (Umfang × 2,52 − Öffnungen ≥ 2,5 m²) = 669,88
    assert wand == Decimal("669.88")

    og = next(e for e in floor_report if e["geschoss_projekt"] == "OG")
    assert og["hoehe_m"] == 2.52 and og["raeume"] == 23 and og["grund"] is None
    rest = {e["geschoss_schnitt"][0]: e["grund"] for e in floor_report if e["geschoss_projekt"] is None}
    assert rest == {"EG": "Kein passendes Stockwerk im Projekt.",
                    "DG": "Kein passendes Stockwerk im Projekt."}


async def test_project_floor_named_1og_matches_schnitt_og(db_session: AsyncSession):
    project_id = await _seed_ep05(db_session, floor_name="1. Obergeschoß")
    updated, _ = await _run(db_session, project_id)
    assert updated == 23


async def test_conflicting_heights_for_one_floor_take_nothing(db_session: AsyncSession):
    project_id = await _seed_ep05(db_session)
    vision = {"rooms": [], "geschosse": [{"geschoss": "1.OG", "rh_m": 2.52},
                                         {"geschoss": "2.OG", "rh_m": 2.40}]}
    updated, report = await _run(db_session, project_id, vision)
    assert updated == 0
    og = next(e for e in report if e["geschoss_projekt"] == "OG")
    assert og["grund"] == "Uneinheitlich (2,40 m / 2,52 m) — nicht übernommen."
    assert all(float(r.height_m) in (2.5, 2.52) for r in await _rooms(db_session))
    assert not any(r.ceiling_height_source == "floor" for r in await _rooms(db_session))


async def test_existing_floor_height_is_not_overwritten(db_session: AsyncSession):
    project_id = await _seed_ep05(db_session, floor_height=2.60)
    updated, report = await _run(db_session, project_id)
    assert updated == 0
    og = next(e for e in report if e["geschoss_projekt"] == "OG")
    assert og["grund"] == "Stockwerk hat schon 2,60 m — nicht überschrieben."
    floor = (await db_session.execute(select(Floor))).scalars().one()
    assert float(floor.floor_height_m) == 2.60


async def test_falls_back_to_room_entries_when_no_geschosse(db_session: AsyncSession):
    """Ältere/abweichende KI-Antwort ohne "geschosse": Raum-Einträge mit
    Geschoss-Angabe dienen als Quelle (EP-08-Lauf vom 30.11. vor der
    Anweisungs-Änderung: "1.OG"/"2.OG" je 2,52 → passt auf Projekt "OG")."""
    project_id = await _seed_ep05(db_session)
    vision = {"rooms": [
        {"raumname": "WOHNUNG (Aufenthaltsräume)", "geschoss": "1.OG", "hoehe_m": 2.52},
        {"raumname": "WOHNUNG (Aufenthaltsräume)", "geschoss": "2.OG", "hoehe_m": 2.52},
        {"raumname": "TIEFGARAGE", "geschoss": "UG", "hoehe_m": 2.14},
    ], "geschosse": []}
    updated, _ = await _run(db_session, project_id, vision)
    assert updated == 23
