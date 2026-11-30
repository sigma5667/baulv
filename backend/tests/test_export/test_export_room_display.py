"""Exporte zeigen "TOP x · Raum" wie der Berechnungsnachweis am Bildschirm.

Live-Befund 2026-11-30 (LV Malerarbeiten, EP-05): Excel-Blatt
"Berechnungsnachweis" zeigte nur "Wohnen" (4× gleich, Wohnung nicht
erkennbar), am Bildschirm stand "TOP 5 · Wohnen". Gleiches für die
Übersichtstabelle im Mengenermittlungs-PDF. Einheiten ohne echte
Wohnungsbezeichnung ("Allgemein") bleiben ohne Präfix — nichts erfinden.
"""

from __future__ import annotations

import io
import uuid
from decimal import Decimal

import pymupdf
from openpyxl import load_workbook
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.calculation import Berechnungsnachweis
from app.db.models.lv import Leistungsgruppe, Leistungsverzeichnis, Position
from app.db.models.project import Building, Floor, Project, Room, Unit
from app.db.models.user import User
from app.export.mengenermittlung_pdf import export_mengenermittlung_pdf
from app.export.xlsx_exporter import export_lv_xlsx


async def _seed(db: AsyncSession) -> dict:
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
    top5 = Unit(id=uuid.uuid4(), floor_id=f.id, name="TOP 5")
    allg = Unit(id=uuid.uuid4(), floor_id=f.id, name="Allgemein")
    db.add_all([top5, allg])
    await db.flush()
    wohnen = Room(id=uuid.uuid4(), unit_id=top5.id, name="Wohnen", room_type="wohnzimmer",
                  area_m2=Decimal("31.37"), perimeter_m=Decimal("24.64"),
                  height_m=Decimal("2.52"), wall_area_gross_m2=Decimal("62.09"),
                  wall_area_net_m2=Decimal("55.38"), applied_factor=Decimal("1"))
    gang = Room(id=uuid.uuid4(), unit_id=allg.id, name="Laubengang", room_type="stiegenhaus",
                area_m2=Decimal("17.93"), perimeter_m=Decimal("18.63"),
                height_m=Decimal("2.50"), wall_area_gross_m2=Decimal("46.58"),
                wall_area_net_m2=Decimal("46.58"), applied_factor=Decimal("1"))
    db.add_all([wohnen, gang])
    await db.flush()

    lv = Leistungsverzeichnis(id=uuid.uuid4(), project_id=project.id,
                              name="LV Malerarbeiten", trade="malerarbeiten")
    db.add(lv)
    await db.flush()
    g = Leistungsgruppe(id=uuid.uuid4(), lv_id=lv.id, nummer="01", bezeichnung="Wandanstrich")
    db.add(g)
    await db.flush()
    pos = Position(id=uuid.uuid4(), gruppe_id=g.id, positions_nummer="01.01",
                   kurztext="Wandbeschichtung", einheit="m2", menge=Decimal("101.96"))
    db.add(pos)
    await db.flush()
    for r in (wohnen, gang):
        db.add(Berechnungsnachweis(
            id=uuid.uuid4(), position_id=pos.id, room_id=r.id,
            raw_quantity=r.wall_area_gross_m2, formula_description="Umfang × Höhe",
            formula_expression="x", onorm_factor=Decimal("1"), deductions=[],
            net_quantity=r.wall_area_net_m2, unit="m2",
        ))
    await db.commit()
    return {"user": user, "lv": lv.id, "project": project.id}


async def test_xlsx_nachweis_room_column_shows_top(db_session: AsyncSession):
    s = await _seed(db_session)
    data = await export_lv_xlsx(s["lv"], db_session)

    ws = load_workbook(io.BytesIO(data))["Berechnungsnachweis"]
    raeume = sorted(ws.cell(row=r, column=2).value for r in range(2, ws.max_row + 1))
    assert raeume == ["Laubengang", "TOP 5 · Wohnen"]


async def test_mengenermittlung_pdf_overview_shows_top(db_session: AsyncSession):
    s = await _seed(db_session)
    pdf = await export_mengenermittlung_pdf(
        project_id=s["project"], db=db_session, creator=s["user"],
    )

    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        text = "\n".join(page.get_text() for page in doc)
    assert "TOP 5 · Wohnen" in text
    # "Allgemein" ist keine Wohnungsbezeichnung → kein Präfix.
    assert "Allgemein · Laubengang" not in text
