"""EIN Rechenweg für Wandflächen: "LV berechnen" == "Wandflächen übernehmen".

Live-Befund 2026-11-30 (Projekt "Umzug-Test", Plan 260220 GWM EP-05 OG):
"LV berechnen" lieferte für Wand 01.01 678,285 m², "Wandflächen
übernehmen" 665,99 m². Ursache: die Maler-Engine zog Öffnungen erst ab
5,0 m² ab, die Wandberechnung schon ab 2,5 m² — genau die vier Fenster
zwischen 2,5 und 5 m² (2,64 + 2,52 + 2,52 + 4,62 = 12,30 m²).

Seit beide über ``wall_calculator`` mit den Werten aus
``app/services/abrechnungsregeln.py`` rechnen, müssen beide Knöpfe auf
denselben Raumdaten dieselbe Menge liefern. Die Raumdaten unten sind die
echten 27 Räume aus dem Live-Projekt (Stand 30.11.2026).
"""

from __future__ import annotations

import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.lv import run_calculation, sync_wall_areas
from app.db.models.lv import Leistungsgruppe, Leistungsverzeichnis, Position
from app.db.models.project import Building, Floor, Opening, Project, Room, Unit
from app.db.models.user import User
from app.services.wall_calculator import (
    OpeningInput,
    calculate_wall_areas,
)

T = "tuer"
F = "fenster"

# (Einheit, Name, Raumtyp, Fläche, Umfang, Höhe, [(Typ, Breite, Höhe), …])
EP05_ROOMS = [
    ("TOP 8", "Abstellr.", "abstellraum", 2.54, 7.01, 2.5, [(T, 0.8, 2.0)]),
    ("TOP 7", "A.fläche", "abstellraum", 2.00, 6.22, 2.5, [(T, 0.8, 2.0)]),
    ("TOP 6", "Ar", "abstellraum", 2.05, 6.30, 2.5, [(T, 0.8, 2.0)]),
    ("TOP 5", "Ar", "abstellraum", 2.22, 6.56, 2.5, [(T, 0.8, 2.0)]),
    ("Allgemein", "Aufzug (Monospace)", "sonstiges", None, None, 2.5, []),
    ("TOP 6", "Bad", "bad", 4.70, 9.54, 2.5, [(T, 0.8, 2.0)]),
    ("TOP 8", "Bad", "bad", 6.39, 11.12, 2.5, [(F, 1.0, 2.2), (T, 0.8, 2.0)]),
    ("TOP 7", "Bad", "bad", 4.13, 8.94, 2.5, [(T, 0.8, 2.0)]),
    ("TOP 5", "Bad", "bad", 4.63, 9.47, 2.5, [(T, 0.8, 2.0)]),
    ("TOP 5", "Balkon TOP 5", "balkon", 14.26, 16.62, 2.5, []),
    ("TOP 6", "Balkon TOP 6", "balkon", 14.25, 16.61, 2.5, []),
    ("TOP 7", "Balkon TOP 7", "balkon", 6.57, 11.28, 2.5, []),
    ("TOP 8", "Balkon TOP 8", "balkon", 11.64, 15.01, 2.5, []),
    ("TOP 8", "Kind", "schlafzimmer", 10.45, 14.22, 2.5, [(F, 1.0, 2.2), (T, 0.8, 2.0)]),
    ("TOP 5", "Kind", "schlafzimmer", 12.12, 15.32, 2.5, [(F, 2.1, 1.2), (T, 0.8, 2.0)]),
    ("Allgemein", "Laubengang/Stg verglast", "stiegenhaus", 17.93, 18.63, 2.5, []),
    ("TOP 5", "Schlafen", "schlafzimmer", 12.09, 15.30, 2.5, [(F, 2.1, 1.2), (T, 0.8, 2.0)]),
    ("TOP 8", "Schlafen", "schlafzimmer", 13.70, 16.29, 2.5, [(F, 2.1, 2.2), (T, 0.8, 2.0)]),
    ("TOP 5", "Vorraum", "vorraum", 3.00, 7.62, 2.5, [(T, 0.9, 2.2)]),
    ("TOP 6", "Vorraum", "vorraum", 2.93, 7.53, 2.5, [(T, 0.8, 2.2)]),
    ("TOP 8", "Vorraum", "vorraum", 8.64, 12.93, 2.5, [(T, 0.9, 2.2)]),
    ("TOP 7", "Vorraum", "vorraum", 2.93, 7.53, 2.5, [(T, 0.9, 2.2)]),
    ("TOP 7", "Wohnen", "wohnzimmer", 19.01, 19.18, 2.52, [(F, 2.4, 2.2)]),
    ("TOP 6", "Wohnen", "wohnzimmer", 11.54, 14.95, 2.5, [(F, 1.2, 2.2), (F, 2.4, 2.2)]),
    ("TOP 8", "Wohnen", "wohnzimmer", 27.76, 23.18, 2.52, [(F, 1.0, 2.2), (F, 2.6, 2.2)]),
    ("TOP 6", "Wohnen", "wohnzimmer", 19.55, 19.45, 2.52, [(F, 2.4, 2.2), (T, 0.8, 2.0)]),
    ("TOP 5", "Wohnen", "wohnzimmer", 31.37, 24.64, 2.52, [(F, 3.05, 2.2)]),
]


def _d(v):
    return None if v is None else Decimal(str(v))


async def _seed_ep05(db: AsyncSession) -> dict:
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
    f = Floor(id=uuid.uuid4(), building_id=b.id, name="OG", level_number=1)
    db.add(f)
    await db.flush()
    units: dict[str, Unit] = {}
    for name in sorted({r[0] for r in EP05_ROOMS}):
        units[name] = Unit(id=uuid.uuid4(), floor_id=f.id, name=name)
        db.add(units[name])
    await db.flush()

    for unit, name, rtype, area, peri, height, openings in EP05_ROOMS:
        # Wandflächen-Cache genau so, wie die App ihn nach der
        # Plananalyse / "Wandflächen berechnen" schreibt.
        wc = calculate_wall_areas(
            perimeter_m=peri, height_m=height, is_staircase=False,
            deductions_enabled=True,
            openings=[OpeningInput(width_m=w, height_m=h) for _, w, h in openings],
            ceiling_height_source="default",
        )
        room = Room(id=uuid.uuid4(), unit_id=units[unit].id, name=name,
                    room_type=rtype, area_m2=_d(area), perimeter_m=_d(peri),
                    height_m=_d(height), wall_area_gross_m2=_d(wc.wall_area_gross_m2),
                    wall_area_net_m2=_d(wc.wall_area_net_m2),
                    applied_factor=_d(wc.applied_factor), deductions_enabled=True,
                    is_active=True)
        db.add(room)
        await db.flush()
        for typ, w, h in openings:
            db.add(Opening(id=uuid.uuid4(), room_id=room.id, opening_type=typ,
                           width_m=_d(w), height_m=_d(h), count=1))
    await db.flush()

    lv = Leistungsverzeichnis(id=uuid.uuid4(), project_id=project.id,
                              name="LV Malerarbeiten", trade="malerarbeiten")
    db.add(lv)
    await db.commit()
    return {"user": user, "lv": lv.id}


async def _menge(db: AsyncSession, lv_id, nummer: str) -> Decimal:
    res = await db.execute(
        select(Position)
        .execution_options(populate_existing=True)
        .join(Leistungsgruppe, Position.gruppe_id == Leistungsgruppe.id)
        .where(Leistungsgruppe.lv_id == lv_id)
        .where(Position.positions_nummer == nummer)
    )
    pos = res.scalars().one()
    return Decimal(str(pos.menge)).quantize(Decimal("0.01"))


async def test_ep05_calculate_and_sync_give_the_same_wall_quantity(db_session: AsyncSession):
    s = await _seed_ep05(db_session)

    await run_calculation(lv_id=s["lv"], user=s["user"], db=db_session)
    await db_session.commit()
    wand_berechnen = await _menge(db_session, s["lv"], "01.01")
    decke_berechnen = await _menge(db_session, s["lv"], "02.01")

    await sync_wall_areas(lv_id=s["lv"], user=s["user"], db=db_session)
    await db_session.commit()
    wand_uebernehmen = await _menge(db_session, s["lv"], "01.01")
    decke_uebernehmen = await _menge(db_session, s["lv"], "02.01")

    # Wert der Wandberechnung live (Summe ohne Balkone).
    assert wand_uebernehmen == Decimal("665.99")
    assert wand_berechnen == wand_uebernehmen, (
        f"LV berechnen {wand_berechnen} != Wandflächen übernehmen {wand_uebernehmen}"
    )
    # Decke war schon vorher gleich — darf es bleiben (inkl. Balkone,
    # fachlich offen, bewusst nicht geändert).
    assert decke_berechnen == decke_uebernehmen == Decimal("268.40")
