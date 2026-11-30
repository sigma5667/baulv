"""PDF-Export der Mengenermittlung für ein Projekt.

Sister of ``pdf_exporter.py`` (which is for LVs). Same reportlab
toolchain, A4 portrait, conservative margins. Built on top of the
calculation-engine's room data — no AI calls, no DB writes.

Layout (v24.3 — nach Profi-Feedback überarbeitet)
==================================================

  1. Header — Logo (oder "BauLV"-Text-Fallback) oben links, Titel
     und Untertitel rechts daneben.
  2. Disclaimer-Kasten — dezent gerahmter Hinweis "Diese
     Mengenermittlung ist eine Vorabkalkulation und ersetzt keine
     geprüfte Berechnung."
  3. Metadaten-Block — Projekt, Adresse, Auftraggeber etc. Leere
     Felder werden komplett weggelassen (statt em-dash).
  4. Übersichts-Tabelle — eine Zeile pro Raum (Name, Geschoss,
     Fläche, Umfang, Höhe, Wand brutto/netto, Volumen).
  5. Detail-Nachweis pro Raum — Formel-Block + kleine Skizze.
  6. Summen — Anzahl Räume, Σ Boden / Decke / Wand brutto / netto,
     Σ Volumen.
  7. Footer (jede Seite) — "Erstellt mit BauLV" links, Disclaimer
     mittig, "Seite X von N" rechts. KEINE internen Versions-
     Strings (Build-Tags, Branch-Namen) im Footer — Profi-Feedback
     v24.3 hatte solche Marker als unprofessionell markiert.

Privacy / DSGVO
===============

Das PDF enthält nur die Daten, die der User selbst eingegeben oder
über die KI-Plananalyse erfasst hat. Es werden keine personen-
bezogenen Daten Dritter geladen. Der Footer trägt einen expliziten
Hinweis: "Vorabkalkulations-Standards — keine rechtsverbindliche
Mengenermittlung".
"""

from __future__ import annotations

import io
import logging
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Iterable
from uuid import UUID

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    Image,
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.services.unit_label import room_display, unit_label
from app.services.wall_calculator import OPENING_DEDUCTION_THRESHOLD_M2
from app.db.models.plan import Plan
from app.db.models.project import (
    Building,
    Floor,
    Opening,
    Project,
    Room,
    Unit,
)
from app.db.models.user import User
from app.services.floor_covering import (
    display_label as _floor_covering_label,
    normalise_floor_covering,
)


logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# v24.3 — Branding/Logo constants
# ---------------------------------------------------------------------------
#
# Logo-Box im Header. 40 mm × 20 mm folgt der Spec ("max 4 cm × 2 cm,
# Aspect-Ratio erhalten"). reportlab's Image kann mit ``preserveAspectRatio``
# unter beiden Werten skalieren — kürzere Seite wird volle Box-Höhe/Breite,
# die andere proportional reduziert.
_LOGO_MAX_WIDTH_MM = 40.0
_LOGO_MAX_HEIGHT_MM = 20.0


# ---------------------------------------------------------------------------
# Helpers — German number formatting + safe text escape
# ---------------------------------------------------------------------------


def _safe(text: object) -> str:
    """Escape text for reportlab Paragraph (XML-like markup parser)."""
    if text is None:
        return ""
    s = str(text)
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _fmt(value: object, digits: int = 2) -> str:
    """German-style number with comma as decimal separator. None → em-dash.

    Tables (Übersicht, Summen, Detail-Formeln) call this with
    ``None`` for missing measurements and still need a visible
    placeholder — there an em-dash signals "value missing" inside
    the columnar layout. The metadata block uses ``_present_only``
    instead so unfilled rows disappear entirely; the choice is
    explicit per caller.
    """
    if value is None:
        return "—"
    try:
        n = float(value)
    except (TypeError, ValueError):
        return "—"
    formatted = f"{n:,.{digits}f}"
    # Two-step swap so "1,234.56" → "1.234,56" (German notation)
    return (
        formatted.replace(",", "")
        .replace(".", ",")
        .replace("", ".")
    )


def _floor_label(floor: Floor | None) -> str:
    """Compact German floor label for table cells.

    Maps ``level_number`` to common Austrian abbreviations when it's
    set; falls back to ``floor.name`` otherwise. Used in the
    Übersichtstabelle and in the detail header.
    """
    if floor is None:
        return "—"
    n = floor.level_number
    if n is None:
        return floor.name or "—"
    if n == 0:
        return "EG"
    if n < 0:
        return f"{abs(n)}.UG" if n != -1 else "KG"
    return f"{n}.OG"


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


async def export_mengenermittlung_pdf(
    project_id: UUID,
    db: AsyncSession,
    creator: User | None = None,
) -> bytes:
    """Render the project's Mengenermittlung as a PDF. Returns raw bytes.

    Raises ``ValueError`` if the project is missing — the route handler
    translates that into a 404.

    v24.3 — The route handler (``api/projects.py``) refuses empty
    projects with a 400 before calling here; this function still
    handles the no-rooms case gracefully by simply skipping the
    Übersicht/Detail/Summen sections (defence-in-depth, the API
    guard is the primary protection).

    ``author`` metadata is fixed to the literal ``"BauLV"`` — no
    internal version markers in PDF metadata or footer (v24.3
    Profi-Feedback explicitly called out "v23.9-claude"-style
    debug artefacts as unprofessional).
    """
    # Eager-load the building tree + plans so we render in one
    # session and don't trip async-greenlet errors.
    project_stmt = (
        select(Project)
        .where(Project.id == project_id)
        .options(
            selectinload(Project.buildings)
            .selectinload(Building.floors)
            .selectinload(Floor.units)
            .selectinload(Unit.rooms)
            .selectinload(Room.openings),
            selectinload(Project.plans),
        )
    )
    project = (await db.execute(project_stmt)).scalars().first()
    if project is None:
        raise ValueError(f"Project {project_id} not found")

    # Flatten the room tree, carrying the floor/unit context for each
    # room so the table cells can show "Wohnzimmer · EG · Top 1".
    all_rooms_with_context = list(_iter_rooms(project))

    # v24.4.3 — Split nach ``is_active``-Flag. Nur aktive Räume fließen
    # in Übersichtstabelle, Bodenflächen-Aggregation, Detail-Nachweise
    # und Summen ein. Inaktive Räume erscheinen ganz am Ende in der
    # "Aus der Berechnung ausgenommen"-Sektion mit Transparenz-Hinweis,
    # damit der PDF-Empfänger (Bauträger, Behörde) explizit sieht
    # welche Räume der Anwender ausgeklammert hat — sicherer gegen
    # "ich dachte der Raum war drin"-Disputes als unsichtbares Weglassen.
    rooms_with_context = [
        (r, f, u) for (r, f, u) in all_rooms_with_context if r.is_active
    ]
    excluded_rooms_with_context = [
        (r, f, u) for (r, f, u) in all_rooms_with_context if not r.is_active
    ]

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=20 * mm,
        bottomMargin=22 * mm,
        title=f"Mengenermittlung — {project.name}",
        # v24.3 — author stays exactly "BauLV". No build tag, no
        # version, no branch name. PDF metadata is just as user-
        # visible as the footer once the file leaves the browser.
        author="BauLV",
        creator="BauLV",
    )

    styles = _build_styles()
    story: list = []

    _append_header(story, project, creator, styles)
    _append_disclaimer_box(story, styles)
    _append_metadata_block(story, project, creator, styles)
    _append_plan_references(story, project, styles)

    if rooms_with_context:
        _append_overview_table(story, rooms_with_context, styles)
        # v24.4 — Bodenflächen-Aggregation nach Belag und Geschoss.
        # Steht zwischen Übersichtstabelle und Detail-Nachweisen
        # (so wie im Plan zugesagt). Funktion selbst entscheidet ob
        # die Sektion gerendert wird (skippt nur wenn KEIN Raum
        # einen Belag hat).
        _append_floor_covering_section(story, rooms_with_context, styles)
        _append_room_details(story, rooms_with_context, styles)
        _append_summary(story, rooms_with_context, styles)

    # v24.4.3 — "Aus der Berechnung ausgenommen"-Sektion. Bewusst NACH
    # den Summen platziert: der primäre Inhalt (Aggregation, Detail,
    # Summen) steht oben, die Transparenz-Notiz unten als
    # Footnote-artige Information. Funktion entscheidet selbst, ob
    # die Sektion gerendert wird (skippt komplett, wenn keine
    # inaktiven Räume existieren — das ist der Normalfall).
    _append_excluded_rooms_section(
        story, excluded_rooms_with_context, styles
    )

    # v24.3 — Two-pass page numbering via NumberedCanvas so the
    # footer can render "Seite X von N" instead of the bare
    # "Seite X" of the old build.
    doc.build(
        story,
        canvasmaker=_NumberedCanvas,
    )
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Tree walk — flatten Project → Building → Floor → Unit → Room
# ---------------------------------------------------------------------------


def _iter_rooms(
    project: Project,
) -> Iterable[tuple[Room, Floor | None, Unit | None]]:
    """Yield every room with its floor/unit context, ordered for
    natural reading: building.sort_order → floor.level_number →
    unit.sort_order → room.name. Returned tuples carry ``floor`` and
    ``unit`` references because the room table cells need them for
    labels."""
    buildings = sorted(
        project.buildings or [],
        key=lambda b: (b.sort_order if b.sort_order is not None else 0, b.name or ""),
    )
    for building in buildings:
        floors = sorted(
            building.floors or [],
            key=lambda f: (
                # Lowest level (Keller) first, then EG, then upper floors.
                # NULL level_number sorts last so unconventional floors
                # don't break the order.
                (f.level_number is None, f.level_number or 0),
                f.name or "",
            ),
        )
        for floor in floors:
            units = sorted(
                floor.units or [],
                key=lambda u: (
                    u.sort_order if u.sort_order is not None else 0,
                    u.name or "",
                ),
            )
            for unit in units:
                rooms = sorted(
                    unit.rooms or [],
                    key=lambda r: r.name or "",
                )
                for room in rooms:
                    yield room, floor, unit


# ---------------------------------------------------------------------------
# Styles — keep close to ``pdf_exporter`` so docs read like a family
# ---------------------------------------------------------------------------


def _build_styles():
    base = getSampleStyleSheet()
    base.add(
        ParagraphStyle(
            name="METitle",
            parent=base["Heading1"],
            fontSize=16,
            spaceAfter=4,
            textColor=colors.HexColor("#1f2937"),
        )
    )
    base.add(
        ParagraphStyle(
            name="MESubtitle",
            parent=base["Normal"],
            fontSize=10,
            leading=12,
            spaceAfter=10,
            textColor=colors.HexColor("#6b7280"),
        )
    )
    base.add(
        ParagraphStyle(
            name="MEMeta",
            parent=base["Normal"],
            fontSize=9,
            leading=12,
        )
    )
    base.add(
        ParagraphStyle(
            name="MESection",
            parent=base["Heading3"],
            fontSize=11,
            spaceBefore=10,
            spaceAfter=4,
            textColor=colors.HexColor("#1e40af"),
        )
    )
    base.add(
        ParagraphStyle(
            name="MERoomTitle",
            parent=base["Heading4"],
            fontSize=10,
            spaceBefore=6,
            spaceAfter=2,
            textColor=colors.HexColor("#1f2937"),
        )
    )
    base.add(
        ParagraphStyle(
            name="MEFormula",
            parent=base["Normal"],
            fontName="Courier",
            fontSize=8,
            leading=10,
            leftIndent=4,
            textColor=colors.HexColor("#374151"),
        )
    )
    base.add(
        ParagraphStyle(
            name="MEFormulaLabel",
            parent=base["Normal"],
            fontSize=8,
            leading=10,
            leftIndent=4,
            textColor=colors.HexColor("#6b7280"),
        )
    )
    base.add(
        ParagraphStyle(
            name="MESummaryLabel",
            parent=base["Normal"],
            fontSize=10,
            leading=14,
        )
    )
    # v24.3 — Disclaimer-Box auf Seite 1. Etwas kleiner als der
    # Metadaten-Block damit der Kasten dezent wirkt, aber gross
    # genug zum tatsaechlichen Lesen (im Footer-7.5pt wurde der
    # Hinweis verlaesslich uebersehen).
    base.add(
        ParagraphStyle(
            name="MEDisclaimer",
            parent=base["Normal"],
            fontSize=9,
            leading=12,
            textColor=colors.HexColor("#1f2937"),
        )
    )
    return base


# ---------------------------------------------------------------------------
# v24.3 — Header (Logo + Titel) + Disclaimer-Box + Metadata + Plan-Refs
# ---------------------------------------------------------------------------


def _format_creator_label(creator: User | None) -> str:
    """Build the "Erstellt von" string per v24.3 spec.

    Priority:

      1. ``full_name`` + ``company_name`` → "Max Mustermann, Bau GmbH"
      2. ``full_name`` alone               → "Max Mustermann"
      3. Email fallback                    → "max@example.com"

    The username (the part before the @ in the email) is **never**
    used as a display label — Profi-Feedback v24.3 explicitly
    flagged "Erstellt von: kafjd" as unprofessional.

    ``role`` (Funktion, e.g. "Bautraeger") is appended in
    parentheses when set so a small architect office can identify
    itself as "Erika Beispiel, Beispiel Architekten ZT GmbH
    (Planverfasserin)" without re-using the company field.
    """
    if creator is None:
        return ""
    parts: list[str] = []
    name = (creator.full_name or "").strip()
    company = (creator.company_name or "").strip() if creator.company_name else ""
    role = (creator.role or "").strip() if creator.role else ""
    email = (creator.email or "").strip()

    if name and company:
        parts.append(f"{name}, {company}")
    elif name:
        parts.append(name)
    elif email:
        parts.append(email)
    # No silent username fallback. If somehow nothing's set, the
    # "Erstellt von" row simply isn't rendered (see
    # ``_append_metadata_block``).

    if parts and role:
        parts[0] = f"{parts[0]} ({role})"

    return parts[0] if parts else ""


def _build_logo_flowable(creator: User | None) -> Image | Paragraph:
    """Top-left header flowable. Returns the user's logo image if
    one is uploaded; otherwise a small "BauLV" text-logo.

    The reportlab ``Image`` is created with explicit width/height
    so the cell-layout knows its bounds — ``preserveAspectRatio``
    keeps the upload's aspect ratio inside the 40×20 mm box.

    Any error reading the logo (file missing, decoder rejected the
    bytes) falls back to the text-logo silently. We log a warning
    but don't surface to the user — a PDF that still renders is
    better than a 500 because someone deleted an image file
    behind the server's back.
    """
    if creator is not None and creator.logo_path:
        try:
            path = Path(creator.logo_path)
            if path.is_file():
                img = Image(
                    str(path),
                    width=_LOGO_MAX_WIDTH_MM * mm,
                    height=_LOGO_MAX_HEIGHT_MM * mm,
                    kind="proportional",
                )
                # ``hAlign`` left-anchors the image inside the
                # outer container so a square logo doesn't drift
                # to centre when the box width is wider than the
                # scaled image.
                img.hAlign = "LEFT"
                return img
        except Exception as e:  # noqa: BLE001
            # Image() can raise on corrupt files, missing PIL, or
            # unreadable bytes — degrade to the text-logo rather
            # than fail the whole render.
            logger.warning(
                "logo embed failed user=%s path=%s err=%s",
                getattr(creator, "id", "?"),
                creator.logo_path,
                e,
            )

    # Fallback "BauLV" wordmark. Small, discreet — the spec calls
    # this "klein, unauffällig".
    return Paragraph(
        "<font size=14 color='#1f2937'><b>BauLV</b></font>",
        ParagraphStyle("MELogoText", fontSize=14, leading=16),
    )


def _append_header(
    story: list,
    project: Project,
    creator: User | None,
    styles,
) -> None:
    """Top of page 1: logo on the left, title block on the right.

    Two-column Table so the logo and title sit side-by-side at
    consistent vertical alignment regardless of the logo's actual
    height. The right column carries the title + subtitle stack.
    """
    logo_flowable = _build_logo_flowable(creator)
    title_block = [
        Paragraph("MENGENERMITTLUNG", styles["METitle"]),
        Paragraph(
            "Vorabkalkulation nach branchenüblichen Mengenermittlungs-Standards",
            styles["MESubtitle"],
        ),
    ]

    header_row = Table(
        [[logo_flowable, title_block]],
        colWidths=[45 * mm, 120 * mm],
    )
    header_row.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    story.append(header_row)


def _append_disclaimer_box(story: list, styles) -> None:
    """Single-cell bordered box right under the header.

    Pre-v24.3 the disclaimer lived only in the footer's 7.5pt grey
    font — easy to overlook. Profi-Feedback marked this as a risk
    ("Subunternehmer könnte das versehentlich erhalten und gegen
    den Bauträger verwenden"). The box raises visibility without
    being shouty: 1px dezent-graue Linie, 5mm Padding.
    """
    story.append(Spacer(1, 4 * mm))
    disclaimer = Paragraph(
        "<b>Hinweis:</b> Diese Mengenermittlung ist eine "
        "Vorabkalkulation und ersetzt keine geprüfte Berechnung. "
        "Die Werte basieren auf den im Projekt erfassten Räumen "
        "und sind als Anhaltspunkt für die Kalkulation gedacht.",
        styles["MEDisclaimer"],
    )
    box = Table(
        [[disclaimer]],
        colWidths=[165 * mm],
    )
    box.setStyle(
        TableStyle(
            [
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#9ca3af")),
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f9fafb")),
                ("LEFTPADDING", (0, 0), (-1, -1), 5 * mm),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5 * mm),
                ("TOPPADDING", (0, 0), (-1, -1), 3 * mm),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3 * mm),
            ]
        )
    )
    story.append(box)


def _append_metadata_block(
    story: list,
    project: Project,
    creator: User | None,
    styles,
) -> None:
    """Two-column Projekt-Metadaten table. Empty fields are
    **omitted**, not rendered with em-dash placeholders.

    v24.3 — pre-v24.3 unfilled rows showed "Adresse: —" /
    "Auftraggeber: —" which Profi-Feedback marked as visual noise
    in a cover document. Skipping the entire row keeps the block
    tight on projects that only have a name + creator filled in.
    """
    story.append(Spacer(1, 4 * mm))
    today = datetime.now(timezone.utc).strftime("%d.%m.%Y")
    creator_label = _format_creator_label(creator)
    # Tuples of (label, value). Empty/None values are filtered out
    # below so unfilled rows simply don't render.
    raw_rows: list[tuple[str, str | None]] = [
        ("Projekt", project.name),
        ("Adresse", project.address),
        ("Auftraggeber", project.client_name),
        ("Projektnummer", project.project_number),
        ("Grundstücksnr.", project.grundstuecksnr),
        ("Planverfasser", project.planverfasser),
        ("Erstellt am", today),
        ("Erstellt von", creator_label or None),
    ]
    rows = [(label, value) for label, value in raw_rows if value]
    if not rows:
        return

    meta_rows = [
        [
            Paragraph(f"<b>{_safe(label)}:</b>", styles["MEMeta"]),
            Paragraph(_safe(value), styles["MEMeta"]),
        ]
        for label, value in rows
    ]
    meta_table = Table(meta_rows, colWidths=[35 * mm, 130 * mm])
    meta_table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ("TOPPADDING", (0, 0), (-1, -1), 1),
            ]
        )
    )
    story.append(meta_table)


def _append_plan_references(
    story: list,
    project: Project,
    styles,
) -> None:
    """Plan-Referenzen-Tabelle (falls Plaene hochgeladen wurden).

    Separat vom Metadaten-Block weil das eine richtige Tabelle ist,
    keine Key-Value-Liste.
    """
    plans = list(project.plans or [])
    if not plans:
        return
    story.append(Spacer(1, 4 * mm))
    story.append(Paragraph("Plan-Referenzen", styles["MESection"]))
    plan_rows = [["#", "Dateiname", "Seiten", "Status"]]
    for idx, plan in enumerate(plans, start=1):
        plan_rows.append(
            [
                str(idx),
                _safe(plan.filename or "—")[:80],
                str(plan.page_count) if plan.page_count is not None else "—",
                _safe(plan.analysis_status or "—"),
            ]
        )
    plan_table = Table(
        plan_rows,
        colWidths=[10 * mm, 100 * mm, 25 * mm, 30 * mm],
        repeatRows=1,
    )
    plan_table.setStyle(_compact_table_style())
    story.append(plan_table)


# ---------------------------------------------------------------------------
# Übersichts-Tabelle — eine Zeile pro Raum
# ---------------------------------------------------------------------------


def _append_overview_table(
    story: list,
    rooms_with_context: list[tuple[Room, Floor | None, Unit | None]],
    styles,
) -> None:
    story.append(Spacer(1, 4 * mm))
    story.append(Paragraph("Übersicht aller Räume", styles["MESection"]))

    # v24.3.1 — Aggregierter Hinweis wenn mindestens ein Raum
    # unvollständig ist (Fläche oder Umfang fehlt). Pre-v24.3.1
    # zeigte die Tabelle Em-Dashes in den betroffenen Spalten
    # ohne Erklärung, was Leser (Profi-Feedback Vater, 2026-05-11)
    # als "Höhen fehlen" missdeuten konnten — weil die fehlenden
    # Eingangsgrößen die Brutto-Formel mit der Höhe verschwinden
    # liessen.
    #
    # Visuelle Gewichtung: gerahmter Callout-Block mit amber
    # Hintergrund + Border, gleicher Bauart wie die Disclaimer-
    # Box auf Seite 1 (siehe ``_append_disclaimer_box``). Bewusst
    # auffällig genug damit der Bauträger den Mängelstand nicht
    # auf der vollen Tabelle daneben übersieht — die hellgraue
    # Em-Dash-Spalte zieht sonst zu wenig Blick auf sich. Nur
    # einmal pro PDF (ganz oben über der Übersicht), nicht pro
    # Raum, deshalb kann der Stil hier stärker sein als der
    # Detail-Block-Hinweis unten.
    incomplete_count = sum(
        1 for room, _, _ in rooms_with_context
        if room.area_m2 is None or room.perimeter_m is None
    )
    if incomplete_count:
        total = len(rooms_with_context)
        hint = Paragraph(
            f"<b>Hinweis:</b> {incomplete_count} von {total} "
            f"Räumen unvollständig — Fläche oder Umfang fehlt. "
            f"Details siehe Berechnungs-Nachweise unten.",
            styles["MEDisclaimer"],
        )
        box = Table([[hint]], colWidths=[165 * mm])
        box.setStyle(
            TableStyle(
                [
                    ("BOX", (0, 0), (-1, -1), 0.75, colors.HexColor("#b45309")),
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#fef3c7")),
                    ("LEFTPADDING", (0, 0), (-1, -1), 4 * mm),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 4 * mm),
                    ("TOPPADDING", (0, 0), (-1, -1), 2.5 * mm),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5 * mm),
                ]
            )
        )
        story.append(box)
        story.append(Spacer(1, 3 * mm))

    header = [
        "Raum",
        "Geschoss",
        "Fläche\n(m²)",
        "Umfang\n(m)",
        "Höhe\n(m)",
        "Wand brutto\n(m²)",
        "Wand netto\n(m²)",
        "Volumen\n(m³)",
    ]
    rows: list[list[str]] = [header]
    for room, floor, unit in rooms_with_context:
        volume = _volume(room)
        rows.append(
            [
                # "TOP 5 · Bad" wie am Bildschirm; Einheiten ohne echte
                # Wohnungsbezeichnung ("Allgemein") → nur der Raumname.
                _safe(
                    room_display(room.name, unit_label(unit.name if unit else None))
                    or "—"
                ),
                _safe(_floor_label(floor)),
                _fmt(room.area_m2, 2),
                _fmt(room.perimeter_m, 2),
                _fmt(room.height_m, 2),
                _fmt(room.wall_area_gross_m2, 2),
                _fmt(room.wall_area_net_m2, 2),
                _fmt(volume, 2),
            ]
        )
    table = Table(
        rows,
        colWidths=[
            42 * mm,  # Raum
            16 * mm,  # Geschoss
            16 * mm,  # Fläche
            16 * mm,  # Umfang
            14 * mm,  # Höhe
            22 * mm,  # Wand brutto
            22 * mm,  # Wand netto
            18 * mm,  # Volumen
        ],
        repeatRows=1,
    )
    table.setStyle(_overview_table_style())
    story.append(table)


# ---------------------------------------------------------------------------
# v24.4 — Bodenflächen-Aggregation nach Belag und Geschoss
# ---------------------------------------------------------------------------
#
# Profi-Feedback (Vater, HS Baumanagement, 2026-05-12): die
# Mengenermittlung braucht eine Aufschlüsselung der Bodenflächen pro
# Belag und Geschoss als Grundlage für die Belag-Mengenermittlung
# in der Vorabkalkulation. Pre-v24.4 gab es eine "Bodenbelag"-Spalte
# in der Übersichtstabelle aber keine Aggregation — der Bauträger
# musste Excel öffnen.
#
# Aggregations-Regeln (aus dem v24.4-Plan, Tobi-Entscheidungen):
#
#   * Belag-Sortierung: nach Fläche absteigend (größte Posten zuerst).
#   * Geschoss-Sortierung: ``level_number`` aufsteigend (KG → EG →
#     1.OG → DG). Räume ohne erkennbares Geschoss landen in einer
#     Sondergruppe "Nicht zugeordnet" (kommt am Ende). Wichtige
#     Empirie aus dem Musterhaus-Projekt: Vaters Räume haben aktuell
#     keine Geschoss-Info; wir wollen die Aggregation trotzdem
#     sichtbar machen, deshalb existiert der Fallback.
#   * "Nicht klassifiziert": Räume mit area_m2 gesetzt aber
#     floor_type NULL — separat ausgewiesen pro Geschoss + im
#     Gesamttotal mit drin. So weiß der User wie viel m² aktuell
#     ungetaggt sind.
#   * "Räume ohne Fläche" (area_m2 NULL): KOMPLETT aus der
#     Aggregation raus — die sind bereits durch die v24.3.2-
#     Mängelbanner-Sektion ausgewiesen, in einer Belag-Aggregation
#     mit area NULL würden sie nur als 0-Beiträge mitlaufen.
#   * Sektion wird ÜBERHAUPT NICHT gerendert wenn keiner der Räume
#     einen ``floor_type`` hat — dann ist die Aggregation per
#     Definition leer und ein leerer "Nicht klassifiziert"-Block
#     würde nur verwirren.


def _append_floor_covering_section(
    story: list,
    rooms_with_context: list[tuple[Room, Floor | None, Unit | None]],
    styles,
) -> None:
    """Render the "Bodenflächen nach Belag (pro Geschoss)" section.

    Skipped entirely (no headline, no spacer) when no room in the
    project carries a ``floor_type`` value — see module docstring
    for the rationale.
    """
    # Step 1 — collect rooms that contribute to the aggregation.
    # area_m2 NULL is dropped (already flagged via incomplete-rooms
    # banner in v24.3.2; including them would add 0-area entries).
    contributing = [
        (room, floor)
        for room, floor, _unit in rooms_with_context
        if room.area_m2 is not None
    ]

    if not contributing:
        # Kein einziger Raum hat Fläche → keine Aggregation möglich.
        # In dem Fall wäre die Sektion komplett leer und ein leerer
        # Block würde nur verwirren.
        return

    # v24.4.1 — Sektion rendert auch wenn NUR unklassifizierte Räume
    # da sind. Pre-v24.4.1-Verhalten ("skip wenn kein Raum einen
    # floor_type hat") hat verhindert, dass der User in seiner
    # bestehenden Datenlage (Vater-Musterhaus: 0 klassifizierte Räume)
    # die Aggregation und den "ohne Belag-Angabe"-Bucket überhaupt
    # sah. Jetzt: Bucket "Räume ohne Belag-Angabe" wird sichtbar
    # sobald mindestens 1 Raum area>0 hat — der User sieht klar
    # was zu pflegen ist.

    # Step 2 — group by floor. ``None`` (legacy / unassigned) lives
    # under the sentinel key ``__unassigned__`` and renders as the
    # "Nicht zugeordnet"-bucket at the end of the section.
    floor_groups: dict[str, dict] = {}
    for room, floor in contributing:
        if floor is None:
            floor_key = "__unassigned__"
            floor_label = "Nicht zugeordnet"
            sort_key: tuple[int, int] = (1, 0)
        else:
            floor_key = str(floor.id)
            floor_label = _floor_label(floor)
            # Primary sort priority: known-floor (0) before
            # unassigned (1). Secondary: ``level_number`` ascending,
            # NULL last.
            lvl = floor.level_number
            sort_key = (0, lvl if lvl is not None else 9999)

        group = floor_groups.setdefault(
            floor_key,
            {"label": floor_label, "sort_key": sort_key, "by_covering": {}},
        )

        # Belag-Slug → Display-Label + akkumulierte Fläche + Raum-
        # Zähler. Slug ``None`` (NULL floor_type) wird zum
        # "Räume ohne Belag-Angabe"-Sentinel (v24.4.1, vorher
        # "Nicht klassifiziert" — auf User-Feedback umbenannt
        # damit der Wortlaut konsistent mit den anderen Lücken-
        # Hinweisen im PDF ist).
        slug = (
            normalise_floor_covering(room.floor_type)
            if room.floor_type
            else None
        )
        covering_key = slug or "__unclassified__"
        covering_label = (
            _floor_covering_label(slug) if slug else "Räume ohne Belag-Angabe"
        )
        entry = group["by_covering"].setdefault(
            covering_key,
            {"label": covering_label, "area": 0.0, "count": 0},
        )
        entry["area"] += float(room.area_m2 or 0)
        entry["count"] += 1

    # Step 3 — render. Section-Header + dezenter Untertitel.
    story.append(Spacer(1, 6 * mm))
    story.append(
        Paragraph(
            "Bodenflächen nach Belag (pro Geschoss)", styles["MESection"]
        )
    )
    story.append(
        Paragraph(
            "Aufschlüsselung der Bodenflächen nach Belagsart und "
            "Geschoss — Grundlage für die Belag-Mengenermittlung.",
            styles["MEMeta"],
        )
    )
    story.append(Spacer(1, 3 * mm))

    grand_total = 0.0

    # Step 4 — Geschoss-Sortierung. Bekannte Geschosse zuerst (sort
    # priority 0), Nicht-zugeordnete zum Schluss (priority 1).
    sorted_groups = sorted(
        floor_groups.values(), key=lambda g: g["sort_key"]
    )

    for group in sorted_groups:
        # Geschoss-Header in kleinerer Section-Style.
        story.append(
            Paragraph(
                f"<b>{_safe(group['label']).upper()}</b>",
                styles["MERoomTitle"],
            )
        )

        # Belag-Reihen, sortiert nach Fläche absteigend. "Räume ohne
        # Belag-Angabe" wird ans Ende der Geschoss-Gruppe gesetzt
        # damit die "echten" Beläge oben stehen.
        rows: list[list[str]] = []
        coverings = list(group["by_covering"].values())
        # v24.4.1 — Separation per Label-String. "Räume ohne Belag-
        # Angabe" trägt das fix verdrahtete Label; alle Slug-basierten
        # Beläge bekommen ihr Display-Label via ``_floor_covering_label``.
        regular = [
            c for c in coverings
            if c["label"] != "Räume ohne Belag-Angabe"
        ]
        unclassified = [
            c for c in coverings
            if c["label"] == "Räume ohne Belag-Angabe"
        ]
        regular.sort(key=lambda c: c["area"], reverse=True)
        ordered = regular + unclassified

        floor_total = 0.0
        for entry in ordered:
            # v24.4.1 — Beim "Räume ohne Belag-Angabe"-Bucket Raum-
            # Anzahl mit ans Label hängen ("Räume ohne Belag-Angabe
            # (5 Räume)"), damit der User sieht wie viel manuelles
            # Nachpflegen ansteht.
            if entry["label"] == "Räume ohne Belag-Angabe":
                cnt = entry["count"]
                label_text = (
                    f"{entry['label']} "
                    f"({cnt} {'Raum' if cnt == 1 else 'Räume'})"
                )
            else:
                label_text = entry["label"]
            rows.append([_safe(label_text), f"{_fmt(entry['area'], 2)} m²"])
            floor_total += entry["area"]

        # Trennlinie + Geschoss-Summe.
        rows.append([f"Summe {group['label']}", f"{_fmt(floor_total, 2)} m²"])

        table = Table(rows, colWidths=[110 * mm, 35 * mm])
        # Style: vanilla für die Belag-Zeilen, Trennstrich + bold
        # für die letzte (Summen-)Zeile.
        ts = [
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("ALIGN", (1, 0), (1, -1), "RIGHT"),
            ("FONTNAME", (1, 0), (1, -1), "Courier"),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("LINEABOVE", (0, -1), (-1, -1), 0.4, colors.HexColor("#9ca3af")),
            ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
            ("FONTNAME", (1, -1), (1, -1), "Courier-Bold"),
        ]
        # Wenn ein "Nicht klassifiziert"-Eintrag existiert, dezent
        # amber unterlegen damit der Bauträger den Reststapel sieht.
        if unclassified:
            unclass_row_idx = len(regular)  # 0-basiert
            ts.append(
                ("BACKGROUND", (0, unclass_row_idx), (-1, unclass_row_idx),
                 colors.HexColor("#fef3c7"))
            )
            ts.append(
                ("TEXTCOLOR", (0, unclass_row_idx), (-1, unclass_row_idx),
                 colors.HexColor("#92400e"))
            )

        table.setStyle(TableStyle(ts))
        story.append(table)
        story.append(Spacer(1, 4 * mm))
        grand_total += floor_total

    # Step 5 — Gesamttotal über alle Geschosse + Beläge inkl.
    # "Nicht klassifiziert". Visuell kräftiger als die Geschoss-
    # Summen, damit der Leser einen Verankerungs-Wert hat.
    total_row = Table(
        [["Gesamt-Bodenfläche", f"{_fmt(grand_total, 2)} m²"]],
        colWidths=[110 * mm, 35 * mm],
    )
    total_row.setStyle(
        TableStyle(
            [
                ("FONTSIZE", (0, 0), (-1, -1), 10),
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("FONTNAME", (0, 0), (-1, -1), "Helvetica-Bold"),
                ("FONTNAME", (1, 0), (1, -1), "Courier-Bold"),
                ("LINEABOVE", (0, 0), (-1, 0), 0.75, colors.HexColor("#1f2937")),
                ("LINEBELOW", (0, 0), (-1, 0), 0.75, colors.HexColor("#1f2937")),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(total_row)


# ---------------------------------------------------------------------------
# Detail-Nachweis pro Raum — Formel-Block + Skizze
# ---------------------------------------------------------------------------


def _append_room_details(
    story: list,
    rooms_with_context: list[tuple[Room, Floor | None, Unit | None]],
    styles,
) -> None:
    story.append(PageBreak())
    story.append(Paragraph("Berechnungs-Nachweise", styles["MESection"]))
    story.append(
        Paragraph(
            "Pro Raum: Wand- und Bodenflächen-Berechnung mit den "
            "verwendeten Eingaben und Abzügen.",
            styles["MEMeta"],
        )
    )
    story.append(Spacer(1, 3 * mm))

    for room, floor, unit in rooms_with_context:
        # Each room rendered as a KeepTogether block so a room's
        # title + sketch + formulas don't get split across page
        # breaks unless the block itself is taller than a page.
        flowables = _build_room_detail(room, floor, unit, styles)
        story.append(KeepTogether(flowables))
        story.append(Spacer(1, 4 * mm))


def _build_room_detail(
    room: Room,
    floor: Floor | None,
    unit: Unit | None,
    styles,
) -> list:
    """Return the flowables for one room's detail block."""
    title_parts = [room.name or "Unbenannt"]
    if floor is not None:
        title_parts.append(_floor_label(floor))
    if unit is not None and unit.name:
        title_parts.append(unit.name)
    title = " · ".join(_safe(p) for p in title_parts if p)
    if room.room_type:
        title += f" <font color='#6b7280'>(Typ: {_safe(room.room_type)})</font>"

    out: list = [Paragraph(title, styles["MERoomTitle"])]

    # Sketch (left) + formula list (right) as a 2-column row.
    sketch_cell = _build_sketch(room)
    formula_cell = _build_formulas(room, styles)
    side_by_side = Table(
        [[sketch_cell, formula_cell]],
        colWidths=[35 * mm, 130 * mm],
    )
    side_by_side.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    out.append(side_by_side)
    return out


def _build_sketch(room: Room) -> Table:
    """Render a small "sketch" placeholder for the room.

    Two modes:

    * ``bbox_width`` and ``bbox_height`` available → draw a
      proportional rectangle (max 25 mm in either dimension), so the
      reader sees roughly what shape the room has on the plan.
    * Otherwise → a default 22×22 mm square with the ``room_type``
      (or "Raum") as label, so every room block has visual weight
      even when there's no plan-derived shape.

    Returns a reportlab Table because raw shapes don't reflow inside
    KeepTogether — wrapping in a sized Table cell is the path of
    least resistance.
    """
    has_bbox = (
        room.bbox_width is not None
        and room.bbox_height is not None
        and room.bbox_width > 0
        and room.bbox_height > 0
    )
    label = (
        (room.room_type or "Raum")[:14]
        if not has_bbox
        else (room.name or "")[:14]
    )

    # Compute box dimensions (mm). Maintain a max-25mm bounding so
    # the cell doesn't outrun the column width.
    if has_bbox:
        bw = float(room.bbox_width)
        bh = float(room.bbox_height)
        scale = 25.0 / max(bw, bh)
        w_mm = max(8.0, bw * scale)
        h_mm = max(8.0, bh * scale)
    else:
        w_mm = 22.0
        h_mm = 22.0

    cell = Table(
        [[label]],
        colWidths=[w_mm * mm],
        rowHeights=[h_mm * mm],
    )
    cell.setStyle(
        TableStyle(
            [
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#9ca3af")),
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f3f4f6")),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("FONTSIZE", (0, 0), (-1, -1), 6.5),
                ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#374151")),
            ]
        )
    )
    return cell


def _build_formulas(room: Room, styles) -> list:
    """Return the formula paragraphs for one room.

    Five potential lines (each only emitted when the inputs are
    populated, so an empty room renders an empty stack):

      1. Bodenfläche / Deckenfläche = area_m2 (direct)
      2. Wand brutto = perimeter × height
      3. Abzüge: Σ openings ≥ minimum-area
      4. Wand netto = brutto − Σ Abzüge × applied_factor
      5. Raum-Volumen = area × height

    v24.3.1 — Wenn mindestens eines der drei Kernmaße (Fläche,
    Umfang, Höhe) fehlt, wird der Block oben mit einer kursiven
    Notiz geöffnet, die explizit benennt was fehlt. Profi-Feedback
    (Vater, 2026-05-11): pre-v24.3.1 entfielen die abhängigen
    Formel-Zeilen kommentarlos — der Leser sah z.B. nur
    "Boden-/Deckenfläche = 24,50 m²" und kein Wort dazu, warum die
    Wandfläche-brutto-Zeile mit der Höhe fehlt. Empirisch trifft
    das bei 22 von 71 Räumen in seinem Projekt (Vision konnte die
    Maße für Balkone, Stiegenhäuser und Bäder nicht extrahieren —
    confidence durchgehend ≤ 0,6). Diese Räume bekommen jetzt
    eine klare Zeile, was nachzupflegen ist.
    """
    out: list = []

    # v24.3.1 — incomplete-input notice. Voran-Block damit der
    # Leser den Mängelstatus sofort sieht, bevor die Formeln
    # darunter rendern was sie können.
    #
    # Visuelle Gewichtung: amber-700 (#b45309) als Inline-Font-
    # Farbe + MEMeta-Style (9pt Helvetica) statt MEFormulaLabel
    # (8pt grau). Das hebt die Notiz deutlich von den gleichmäßig
    # grauen Formel-Zeilen darunter ab, ohne so laut zu sein wie
    # ein eigener Kasten — angemessen für die Detail-Ebene, in
    # der bis zu 22 dieser Notizen hintereinander stehen können.
    missing: list[str] = []
    if room.area_m2 is None:
        missing.append("Fläche")
    if room.perimeter_m is None:
        missing.append("Umfang")
    if room.height_m is None:
        missing.append("Raumhöhe")
    if missing:
        out.append(
            Paragraph(
                f"<font color='#b45309'><b>Eingaben unvollständig:</b> "
                f"{' / '.join(missing)} fehlt — bitte in der App "
                f"ergänzen, damit die Berechnung vollständig läuft.</font>",
                styles["MEMeta"],
            )
        )

    if room.area_m2 is not None:
        out.append(
            Paragraph(
                f"Boden-/Deckenfläche = <b>{_fmt(room.area_m2, 2)} m²</b>",
                styles["MEFormula"],
            )
        )

    p = room.perimeter_m
    h = room.height_m
    if p is not None and h is not None:
        gross = float(p) * float(h)
        out.append(
            Paragraph(
                f"Wandfläche brutto = Umfang × Höhe = "
                f"{_fmt(p, 2)} m × {_fmt(h, 2)} m = "
                f"<b>{_fmt(gross, 2)} m²</b>",
                styles["MEFormula"],
            )
        )
    elif p is not None and h is None:
        # v24.3.1 — sichtbarer Hinweis statt stillem Skip.
        # Pre-v24.3.1 entfiel die Brutto-Formel kommentarlos wenn
        # ``height_m`` NULL war — der Leser sah eine Boden-/Decken-
        # flaeche und sonst nichts und musste raten, ob das
        # gewollt war. Jetzt rendert eine kursive Notiz, dass die
        # Berechnung uebersprungen wurde und welcher Eingabewert
        # fehlt.
        out.append(
            Paragraph(
                "<i>Wandfläche brutto = Umfang × Höhe — "
                "<b>Raumhöhe fehlt</b>; bitte ergänzen, damit der "
                "Nachweis berechnet werden kann.</i>",
                styles["MEFormulaLabel"],
            )
        )
    elif p is None and h is not None:
        out.append(
            Paragraph(
                "<i>Wandfläche brutto = Umfang × Höhe — "
                "<b>Umfang fehlt</b>; bitte ergänzen, damit der "
                "Nachweis berechnet werden kann.</i>",
                styles["MEFormulaLabel"],
            )
        )

    deductions = _deductions(room)
    if deductions["entries"]:
        line = "Abzüge: " + "; ".join(
            f"{_safe(e['label'])} ({_fmt(e['width'], 2)} × {_fmt(e['height'], 2)} m"
            f"{' × ' + str(e['count']) if e['count'] != 1 else ''}) "
            f"= {_fmt(e['area'], 2)} m²"
            for e in deductions["entries"]
        )
        line += f" → Σ <b>{_fmt(deductions['total'], 2)} m²</b>"
        out.append(Paragraph(line, styles["MEFormula"]))
    elif room.openings:
        out.append(
            Paragraph(
                "Abzüge: keine (alle Öffnungen unter Mindestabzugs-Fläche)",
                styles["MEFormulaLabel"],
            )
        )

    if room.wall_area_net_m2 is not None:
        factor_note = ""
        if room.applied_factor is not None and float(room.applied_factor) != 1.0:
            factor_note = (
                f" (mit Faktor {_fmt(room.applied_factor, 2)} für "
                f"{'Treppenhaus' if room.is_staircase else 'Höhenzuschlag'})"
            )
        out.append(
            Paragraph(
                f"Wandfläche netto = "
                f"<b>{_fmt(room.wall_area_net_m2, 2)} m²</b>{factor_note}",
                styles["MEFormula"],
            )
        )

    if room.area_m2 is not None and room.height_m is not None:
        vol = float(room.area_m2) * float(room.height_m)
        out.append(
            Paragraph(
                f"Volumen = Fläche × Höhe = {_fmt(room.area_m2, 2)} m² × "
                f"{_fmt(room.height_m, 2)} m = <b>{_fmt(vol, 3)} m³</b>",
                styles["MEFormula"],
            )
        )

    if not out:
        out.append(
            Paragraph(
                "Keine Maße erfasst — bitte Fläche, Umfang und Höhe "
                "ergänzen, damit der Nachweis berechnet werden kann.",
                styles["MEFormulaLabel"],
            )
        )
    return out


# ---------------------------------------------------------------------------
# Summen-Block am Ende
# ---------------------------------------------------------------------------


def _append_summary(
    story: list,
    rooms_with_context: list[tuple[Room, Floor | None, Unit | None]],
    styles,
) -> None:
    rooms = [r for r, _, _ in rooms_with_context]
    sum_floor = sum(
        float(r.area_m2) for r in rooms if r.area_m2 is not None
    )
    sum_ceiling = sum_floor  # Decke = Boden in der Berechnungs-Konvention
    sum_wall_gross = sum(
        float(r.wall_area_gross_m2)
        for r in rooms
        if r.wall_area_gross_m2 is not None
    )
    sum_wall_net = sum(
        float(r.wall_area_net_m2)
        for r in rooms
        if r.wall_area_net_m2 is not None
    )
    sum_volume = sum(
        float(r.area_m2) * float(r.height_m)
        for r in rooms
        if r.area_m2 is not None and r.height_m is not None
    )

    story.append(Spacer(1, 6 * mm))
    story.append(Paragraph("Summen", styles["MESection"]))
    summary_rows = [
        ["Anzahl Räume", str(len(rooms))],
        ["Σ Bodenfläche", f"{_fmt(sum_floor, 2)} m²"],
        ["Σ Deckenfläche", f"{_fmt(sum_ceiling, 2)} m²"],
        ["Σ Wandfläche brutto", f"{_fmt(sum_wall_gross, 2)} m²"],
        ["Σ Wandfläche netto", f"{_fmt(sum_wall_net, 2)} m²"],
        ["Σ Raum-Volumen", f"{_fmt(sum_volume, 3)} m³"],
    ]
    summary_table = Table(
        summary_rows,
        colWidths=[55 * mm, 50 * mm],
    )
    summary_table.setStyle(
        TableStyle(
            [
                ("FONTSIZE", (0, 0), (-1, -1), 10),
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("FONTNAME", (1, 0), (1, -1), "Courier-Bold"),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("LINEBELOW", (0, 0), (-1, -2), 0.25, colors.HexColor("#e5e7eb")),
                ("LINEABOVE", (0, -1), (-1, -1), 0.5, colors.HexColor("#1f2937")),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
            ]
        )
    )
    story.append(summary_table)


# ---------------------------------------------------------------------------
# v24.4.3 — "Aus der Berechnung ausgenommen"-Sektion
# ---------------------------------------------------------------------------
#
# Räume mit ``is_active = False`` werden nicht stillschweigend
# verschluckt, sondern am Ende des PDFs explizit aufgeführt. So sieht
# der PDF-Empfänger (Bauträger, Behörde, Sub-Unternehmer) auf einen
# Blick, was bewusst ausgeklammert wurde — und kann beim Anwender
# nachfragen, falls eine Auslassung überrascht. Bewusst KEINE Flächen/
# Volumen/Wandwerte hier — das würde suggerieren, dass die Räume doch
# in irgendeiner Summe stecken. Die Sektion ist reine Transparenz-
# Information, keine Mini-Aggregation.


def _append_excluded_rooms_section(
    story: list,
    excluded_rooms_with_context: list[tuple[Room, Floor | None, Unit | None]],
    styles,
) -> None:
    """Render the inactive-rooms transparency block.

    Skipped entirely when no room in the project has ``is_active = False``
    (the common case after a fresh Plan-Analyse). When inactive rooms
    exist, we render a section header, a single-paragraph note that
    explains what "ausgenommen" means and that no data was lost, and a
    bulleted list of room names with their floor/unit context.
    """
    if not excluded_rooms_with_context:
        return

    count = len(excluded_rooms_with_context)

    story.append(Spacer(1, 8 * mm))
    story.append(
        Paragraph(
            "Aus der Berechnung ausgenommen", styles["MESection"]
        )
    )
    story.append(
        Paragraph(
            f"Folgende {count} "
            f"{'Raum wurde' if count == 1 else 'Räume wurden'} "
            "vom Anwender bewusst aus der Mengenermittlung "
            "herausgenommen und fließen <b>nicht</b> in die obige "
            "Übersicht, die Bodenflächen-Aggregation, die Summen oder "
            "die Berechnungs-Nachweise ein. Die Räume bleiben in der "
            "Plattform gespeichert und können jederzeit re-aktiviert "
            "werden — keine Daten gehen verloren.",
            styles["MEMeta"],
        )
    )
    story.append(Spacer(1, 3 * mm))

    for room, floor, unit in excluded_rooms_with_context:
        label = _safe(room.name or "—")
        context_parts: list[str] = []
        if floor is not None:
            context_parts.append(_safe(_floor_label(floor)))
        if unit is not None and getattr(unit, "name", None):
            context_parts.append(_safe(unit.name))
        context = (
            " · ".join(context_parts)
            if context_parts
            else "ohne Geschoss-Zuordnung"
        )
        story.append(
            Paragraph(
                f"• <b>{label}</b> &nbsp; <font color='#6b7280'>({context})</font>",
                styles["MEMeta"],
            )
        )


# ---------------------------------------------------------------------------
# v24.3 — Footer via NumberedCanvas (two-pass page counting)
# ---------------------------------------------------------------------------
#
# Pre-v24.3 the footer rendered "Seite 1" — reportlab's running
# page counter is only the CURRENT page; the total isn't known
# until the document is fully laid out. The canonical reportlab
# recipe for "Seite X von N" is a Canvas subclass that buffers
# every showPage() into a state list, then on save() walks the
# list and draws the footer with len(states) as the total.
#
# Profi-Feedback (v24.3) explicitly asked for "Seite X von N";
# Feedback-Punkt 6 in the spec.


class _NumberedCanvas(Canvas):
    """Canvas subclass that defers per-page rendering until the
    total page count is known.

    Implementation pattern straight from the reportlab user-guide
    recipe for total-page numbering — we override ``showPage`` to
    snapshot the state of each page, and ``save`` to walk the
    snapshots and draw the footer with the now-known total.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict] = []

    def showPage(self) -> None:  # noqa: N802 — reportlab API spelling
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        total = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            _draw_footer(self, total)
            super().showPage()
        super().save()


def _draw_footer(canvas: Canvas, total_pages: int) -> None:
    """Three-column footer: software identifier (left), Vorab-
    kalkulations-Disclaimer (centre), "Seite X von N" (right).

    v24.3 — explicitly NO internal version strings here. The
    pre-v24.3 footer was already clean ("Erstellt mit BauLV") but
    Profi-Feedback flagged "v23.9-claude"-style markers as a
    long-running anti-pattern; this comment locks the contract so
    a future refactor doesn't reintroduce them.
    """
    canvas.saveState()
    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(colors.HexColor("#6b7280"))

    width = A4[0]
    bottom_y = 12 * mm

    canvas.drawString(18 * mm, bottom_y, "Erstellt mit BauLV")
    canvas.drawCentredString(
        width / 2,
        bottom_y,
        "Vorabkalkulation — keine rechtsverbindliche Mengenermittlung",
    )
    page_num = canvas.getPageNumber()
    canvas.drawRightString(
        width - 18 * mm, bottom_y, f"Seite {page_num} von {total_pages}",
    )
    canvas.restoreState()


# ---------------------------------------------------------------------------
# Local helpers — table styles + deduction calc
# ---------------------------------------------------------------------------


def _overview_table_style() -> TableStyle:
    return TableStyle(
        [
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f3f4f6")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#1f2937")),
            ("ALIGN", (2, 1), (-1, -1), "RIGHT"),
            ("FONTNAME", (2, 1), (-1, -1), "Courier"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.HexColor("#9ca3af")),
            ("LINEBELOW", (0, 1), (-1, -1), 0.25, colors.HexColor("#e5e7eb")),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ]
    )


def _compact_table_style() -> TableStyle:
    return TableStyle(
        [
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f3f4f6")),
            ("ALIGN", (2, 1), (2, -1), "RIGHT"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.HexColor("#9ca3af")),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
        ]
    )


# Abzugsgrenze aus EINER Stelle (app/services/abrechnungsregeln.py,
# vorläufig – Entscheidung Baumeister offen) — dieselbe Regel wie die
# Wandberechnung, deren gecachten ``wall_area_net_m2`` dieses PDF zeigt.
# Bis 2026-11 stand hier eine eigene 5,0-m²-Grenze, die zu den
# angezeigten Netto-Werten nicht passte.
_DEDUCTION_THRESHOLD_M2 = Decimal(str(OPENING_DEDUCTION_THRESHOLD_M2))


def _deductions(room: Room) -> dict:
    """Compute the deduction breakdown for the formula block.

    Gleiche Entscheidung wie ``wall_calculator.calculate_wall_areas``:
    die EINZELNE Öffnung (Breite × Höhe) wird mit der Grenze verglichen,
    abgezogen wird sie dann mit ihrer Stückzahl; ist am Raum "Abzüge"
    ausgeschaltet, wird nichts abgezogen.

    Returns ``{ "entries": [...], "total": float }`` where each
    entry is ``{ label, width, height, count, area }``.
    """
    entries: list[dict] = []
    total = Decimal("0")
    if getattr(room, "deductions_enabled", True) is False:
        return {"entries": entries, "total": 0.0}
    for o in room.openings or []:
        try:
            single = Decimal(str(o.width_m)) * Decimal(str(o.height_m))
            area = single * max(int(o.count or 1), 1)
        except (TypeError, ValueError, ArithmeticError):
            continue
        if single >= _DEDUCTION_THRESHOLD_M2:
            entries.append(
                {
                    "label": o.opening_type or "Öffnung",
                    "width": float(o.width_m),
                    "height": float(o.height_m),
                    "count": int(o.count or 1),
                    "area": float(area),
                }
            )
            total += area
    return {"entries": entries, "total": float(total)}


def _volume(room: Room) -> float | None:
    """Convenience wrapper. None when either input is missing."""
    if room.area_m2 is None or room.height_m is None:
        return None
    return float(room.area_m2) * float(room.height_m)
