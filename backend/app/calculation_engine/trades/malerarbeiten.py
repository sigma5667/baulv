"""Maler- und Beschichtungsarbeiten — Mengenermittlung.

Deterministic calculation of all quantities for painter work
according to standard Austrian construction-industry measurement
rules. The rule references in this module are deliberately neutral —
``rule_ref`` strings carry internal slugs (e.g. ``wandbeschichtung``)
and ``rule_paragraph`` strings carry plain-language section labels.

Key rules implemented:
- Wall painting: EIN Rechenweg mit der Wandberechnung —
  ``app.services.wall_calculator.calculate_wall_areas`` mit den
  Grenzwerten aus ``app/services/abrechnungsregeln.py`` (Öffnungsabzug,
  Höhenzuschlag, Treppenhaus, Standardhöhe; vorläufig – Entscheidung
  Baumeister offen). "LV berechnen" und "Wandflächen übernehmen"
  liefern damit dieselbe Menge.
- Wall+ceiling combined: factor 1.2 when ceiling strip ≤ 1m
- Ceiling painting: floor area
- Staircase surcharge on ceilings: factor 1.5
- Wet room preparation surcharge
- Leibung (reveals): opening perimeter × depth
- Multiple colors: factor 1.1 per additional color
"""

from app.services.wall_scope import is_aussenflaeche
from app.services import abrechnungsregeln as regeln
from app.services.wall_calculator import (
    OpeningInput,
    calculate_wall_areas,
    deduction_details,
)
from decimal import Decimal

from app.calculation_engine.base_trade import TradeCalculator
from app.calculation_engine.registry import TradeRegistry
from app.calculation_engine.types import (
    DeductionDetail,
    RoomWithOpenings,
    MeasurementLine,
    PositionQuantity,
)


@TradeRegistry.register
class MalerarbeitenCalculator(TradeCalculator):

    trade_name = "malerarbeiten"
    # Internal label kept for backwards-compat with the abstract base
    # class. Surfaced nowhere user-visible. Public API only renders
    # the per-line ``rule_ref`` / ``rule_paragraph`` values.
    onorm_reference = "Maler-Beschichtung"

    # Calculation constants for wall and ceiling painting.
    # Öffnungsabzug, Höhenzuschlag, Treppenhaus-Faktor und Standardhöhe
    # für WANDFLÄCHEN stehen ausschließlich in
    # app/services/abrechnungsregeln.py (früher hier eigene Werte:
    # Abzug ab 5,0 m², Holz/Metall 0,5 m², Höhe über 3,20/5,00 m —
    # dort als Alternativen dokumentiert, siehe REGELN_OFFEN.md).
    STAIRCASE_FACTOR = Decimal(str(regeln.TREPPENHAUS_FAKTOR))  # Treppenhaus (Decke)
    WALL_CEILING_COMBINED_FACTOR = Decimal("1.2")      # Wand+Deckenstreifen ≤1m
    DEFAULT_REVEAL_DEPTH_M = Decimal("0.20")           # Standard Leibungstiefe
    MULTI_COLOR_FACTOR = Decimal("1.1")                # Factor per additional color
    MIN_AREA_CHARGE = Decimal("0.25")                  # Minimum charge area

    def calculate(self, rooms: list[RoomWithOpenings]) -> list[PositionQuantity]:
        wall_lines: list[MeasurementLine] = []
        ceiling_lines: list[MeasurementLine] = []
        leibung_lines: list[MeasurementLine] = []

        for room in rooms:
            if not room.area_m2 or not room.perimeter_m or not room.height_m:
                continue

            # --- Wall area (Wandfläche) ---
            # Außenflächen (Balkon/Terrasse/Loggia/Garten) haben keinen
            # Innenwandbezug — gleiche Regel wie Wandberechnungs-Tabelle
            # und "Wandflächen übernehmen" (app/services/wall_scope.py).
            if not is_aussenflaeche(room.name, room.room_type):
                wall_line = self._calc_wall(room)
                if wall_line:
                    wall_lines.append(wall_line)

            # --- Ceiling area (Deckenfläche) ---
            ceiling_line = self._calc_ceiling(room)
            if ceiling_line:
                ceiling_lines.append(ceiling_line)

            # --- Leibung (reveals) ---
            if room.openings:
                leibung_line = self._calc_leibung(room)
                if leibung_line:
                    leibung_lines.append(leibung_line)

        positions: list[PositionQuantity] = []

        if wall_lines:
            positions.append(PositionQuantity(
                position_code="01.01",
                short_text="Wandbeschichtung Dispersion weiß, 2× Anstrich auf vorbehandeltem Untergrund",
                unit="m2",
                total_quantity=self._round(sum(l.net_quantity for l in wall_lines)),
                measurement_lines=wall_lines,
                gruppe_name="Wandanstrich",
                gruppe_nummer="01",
            ))

        if ceiling_lines:
            positions.append(PositionQuantity(
                position_code="02.01",
                short_text="Deckenbeschichtung Dispersion weiß, 2× Anstrich auf vorbehandeltem Untergrund",
                unit="m2",
                total_quantity=self._round(sum(l.net_quantity for l in ceiling_lines)),
                measurement_lines=ceiling_lines,
                gruppe_name="Deckenanstrich",
                gruppe_nummer="02",
            ))

        if leibung_lines:
            positions.append(PositionQuantity(
                position_code="03.01",
                short_text="Leibungsbeschichtung Dispersion weiß, 2× Anstrich",
                unit="m2",
                total_quantity=self._round(sum(l.net_quantity for l in leibung_lines)),
                measurement_lines=leibung_lines,
                gruppe_name="Leibungsanstrich",
                gruppe_nummer="03",
            ))

        return positions

    def _calc_wall(self, room: RoomWithOpenings) -> MeasurementLine | None:
        """Wandfläche über denselben Rechner wie die Wandberechnung.

        Menge, Faktor und Abzugs-Begründung kommen aus
        ``calculate_wall_areas`` / ``deduction_details`` — dadurch ist
        die Zeile identisch mit der aus "Wandflächen übernehmen".
        """
        openings = [
            OpeningInput(
                width_m=float(o.width_m or 0),
                height_m=float(o.height_m or 0),
                count=int(o.count or 1),
            )
            for o in room.openings
        ]
        result = calculate_wall_areas(
            perimeter_m=float(room.perimeter_m),
            height_m=float(room.height_m) if room.height_m else None,
            is_staircase=bool(room.is_staircase),
            deductions_enabled=bool(room.deductions_enabled),
            openings=openings,
        )
        details = deduction_details(
            openings,
            deductions_enabled=bool(room.deductions_enabled),
            labels=[o.opening_type for o in room.openings],
        )

        factor = Decimal(str(result.applied_factor))
        height = room.height_m if room.height_m else Decimal(str(result.height_used_m))
        formula_parts = [f"{room.perimeter_m} × {height}"]
        description = "Umfang × Höhe"
        if factor != Decimal("1"):
            formula_parts.append(f"× {factor.normalize()}")
            description += " × Faktor"
        if result.deductions_total_m2 > 0:
            formula_parts.append(f"- {result.deductions_total_m2}")
            description += (
                f" - Abzüge (ab {regeln.OEFFNUNGSABZUG_WAND_AB_M2:g} m²)".replace(".", ",")
            )

        return MeasurementLine(
            room_id=str(room.id),
            room_name=room.name,
            description=f"Wandfläche {room.name} ({room.unit_name})",
            formula_description=description,
            formula_expression=" ".join(formula_parts),
            raw_quantity=self._round(Decimal(str(result.wall_area_gross_m2))),
            onorm_factor=self._round(factor, 4),
            onorm_rule_ref="wandbeschichtung",
            onorm_paragraph="§3.2 Wandbeschichtung",
            deductions=[DeductionDetail(**d) for d in details],
            net_quantity=self._round(Decimal(str(result.wall_area_net_m2))),
            unit="m2",
        )

    def _calc_ceiling(self, room: RoomWithOpenings) -> MeasurementLine | None:
        ceiling = self._ceiling_area(room)

        factors: list[tuple[str, Decimal]] = []
        if room.is_staircase:
            factors.append(("Treppenhaus §4.3", self.STAIRCASE_FACTOR))

        combined_factor = Decimal("1.0")
        for _, f in factors:
            combined_factor *= f

        net = ceiling * combined_factor
        factor_desc = ""
        if factors:
            factor_desc = " × ".join(f"{name} ({f})" for name, f in factors)

        formula_parts = [f"{room.area_m2}"]
        if combined_factor != Decimal("1.0"):
            formula_parts.append(f"× {combined_factor}")

        return MeasurementLine(
            room_id=str(room.id),
            room_name=room.name,
            description=f"Deckenfläche {room.name} ({room.unit_name})",
            formula_description="Grundfläche = Deckenfläche"
                + (f" × {factor_desc}" if factor_desc else ""),
            formula_expression=" ".join(formula_parts),
            raw_quantity=self._round(ceiling),
            onorm_factor=self._round(combined_factor, 4),
            onorm_rule_ref="deckenbeschichtung",
            onorm_paragraph="§3.3 Deckenbeschichtung",
            deductions=[],
            net_quantity=self._round(net),
            unit="m2",
        )

    def _calc_leibung(self, room: RoomWithOpenings) -> MeasurementLine | None:
        leibung = self._leibung_area(room, self.DEFAULT_REVEAL_DEPTH_M)
        if leibung <= 0:
            return None

        opening_desc = ", ".join(
            f"{o.opening_type} {o.width_m}×{o.height_m} ({o.count}×)"
            for o in room.openings
        )

        return MeasurementLine(
            room_id=str(room.id),
            room_name=room.name,
            description=f"Leibungen {room.name} ({room.unit_name})",
            formula_description=f"Σ Öffnungsumfang × Leibungstiefe {self.DEFAULT_REVEAL_DEPTH_M}m",
            formula_expression=f"Öffnungen: {opening_desc}",
            raw_quantity=self._round(leibung),
            onorm_factor=Decimal("1.0"),
            onorm_rule_ref="leibung",
            onorm_paragraph="§3.5 Leibungen",
            deductions=[],
            net_quantity=self._round(leibung),
            unit="m2",
        )
