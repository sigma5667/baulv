"""Tests for the Malerarbeiten calculation engine.

These tests verify the deterministic, traceable calculation of
quantities for painter work according to standard Austrian
construction-industry measurement rules.
"""

import uuid
from decimal import Decimal

import pytest

from app.calculation_engine.trades.malerarbeiten import MalerarbeitenCalculator
from app.calculation_engine.types import RoomWithOpenings, OpeningData


@pytest.fixture
def calculator():
    return MalerarbeitenCalculator()


def _make_room(
    name: str = "Wohnzimmer",
    area: float = 20.0,
    perimeter: float = 18.0,
    height: float = 2.7,
    openings: list[OpeningData] | None = None,
    is_wet_room: bool = False,
    is_staircase: bool = False,
    has_dachschraege: bool = False,
    deductions_enabled: bool = True,
    wall_type: str = "putz",
) -> RoomWithOpenings:
    return RoomWithOpenings(
        id=uuid.uuid4(),
        name=name,
        room_type="wohnzimmer",
        area_m2=Decimal(str(area)),
        perimeter_m=Decimal(str(perimeter)),
        height_m=Decimal(str(height)),
        floor_type="parkett",
        wall_type=wall_type,
        ceiling_type=None,
        is_wet_room=is_wet_room,
        has_dachschraege=has_dachschraege,
        is_staircase=is_staircase,
        unit_name="Top 1",
        deductions_enabled=deductions_enabled,
        openings=openings or [],
    )


class TestMalerarbeitenBasic:
    """Basic wall and ceiling calculations."""

    def test_simple_room_wall_area(self, calculator):
        """Wall area = perimeter × height."""
        room = _make_room(perimeter=18.0, height=2.7)
        results = calculator.calculate([room])

        wall_pos = next(p for p in results if "Wand" in p.short_text)
        # 18.0 × 2.7 = 48.6
        assert wall_pos.total_quantity == Decimal("48.600")

    def test_simple_room_ceiling_area(self, calculator):
        """Ceiling area = floor area."""
        room = _make_room(area=20.0)
        results = calculator.calculate([room])

        ceiling_pos = next(p for p in results if "Decken" in p.short_text)
        assert ceiling_pos.total_quantity == Decimal("20.000")

    def test_multiple_rooms_sum(self, calculator):
        """Quantities from multiple rooms are summed."""
        rooms = [
            _make_room(name="Zimmer 1", area=15.0, perimeter=16.0, height=2.5),
            _make_room(name="Zimmer 2", area=20.0, perimeter=18.0, height=2.5),
        ]
        results = calculator.calculate(rooms)

        wall_pos = next(p for p in results if "Wand" in p.short_text)
        # (16.0 × 2.5) + (18.0 × 2.5) = 40.0 + 45.0 = 85.0
        assert wall_pos.total_quantity == Decimal("85.000")

        ceiling_pos = next(p for p in results if "Decken" in p.short_text)
        assert ceiling_pos.total_quantity == Decimal("35.000")


class TestMalerarbeitenDeductions:
    """Opening deductions following standard Austrian measurement rules."""

    def test_small_opening_not_deducted(self, calculator):
        """Openings below the central threshold (2,5 m², abrechnungsregeln.py) are NOT deducted."""
        room = _make_room(
            perimeter=18.0, height=2.7,
            openings=[OpeningData(opening_type="fenster", width_m=Decimal("1.2"), height_m=Decimal("1.5"))]
        )
        results = calculator.calculate([room])

        wall_pos = next(p for p in results if "Wand" in p.short_text)
        # 18.0 × 2.7 = 48.6 — no deduction (1.2 × 1.5 = 1.8 < 2.5)
        assert wall_pos.total_quantity == Decimal("48.600")

        # Check deduction detail says "not deducted"
        line = wall_pos.measurement_lines[0]
        assert len(line.deductions) == 1
        assert line.deductions[0].deducted is False

    def test_large_opening_deducted(self, calculator):
        """Openings at/above the central threshold ARE deducted."""
        room = _make_room(
            perimeter=18.0, height=2.7,
            openings=[OpeningData(opening_type="fenster", width_m=Decimal("2.5"), height_m=Decimal("2.2"))]
        )
        results = calculator.calculate([room])

        wall_pos = next(p for p in results if "Wand" in p.short_text)
        # 18.0 × 2.7 = 48.6, deduction: 2.5 × 2.2 = 5.5 → net = 43.1
        assert wall_pos.total_quantity == Decimal("43.100")


class TestMalerarbeitenFactors:
    """Surcharge factors (Treppenhaus, Höhenzuschlag)."""

    def test_staircase_factor(self, calculator):
        """Staircase gets factor 1.5."""
        room = _make_room(
            name="Stiegenhaus", perimeter=12.0, height=2.7, area=10.0,
            is_staircase=True,
        )
        results = calculator.calculate([room])

        wall_pos = next(p for p in results if "Wand" in p.short_text)
        # 12.0 × 2.7 × 1.5 = 48.6
        assert wall_pos.total_quantity == Decimal("48.600")

    def test_height_factor_over_320(self, calculator):
        """Height ≥ 3.00 m (≤ 4.00 m) gets factor 1.12."""
        room = _make_room(perimeter=18.0, height=4.0)
        results = calculator.calculate([room])

        wall_pos = next(p for p in results if "Wand" in p.short_text)
        # 18.0 × 4.0 × 1.12 = 80.64
        assert wall_pos.total_quantity == Decimal("80.640")

    def test_height_factor_over_500(self, calculator):
        """Height > 4.00 m gets factor 1.16."""
        room = _make_room(perimeter=18.0, height=6.0)
        results = calculator.calculate([room])

        wall_pos = next(p for p in results if "Wand" in p.short_text)
        # 18.0 × 6.0 × 1.16 = 125.28
        assert wall_pos.total_quantity == Decimal("125.280")


class TestMalerarbeitenOneCalculationPath:
    """Seit 2026-11 rechnet die Engine Wandflächen über wall_calculator
    mit den Werten aus app/services/abrechnungsregeln.py — dieselbe
    Rechnung wie die Wandberechnung und "Wandflächen übernehmen"."""

    @staticmethod
    def _wall(calculator, room):
        results = calculator.calculate([room])
        return next(p for p in results if "Wand" in p.short_text)

    def test_opening_between_2_5_and_5_is_deducted(self, calculator):
        """Live-Fall EP-05: Fenster 1,20 × 2,20 = 2,64 m² — früher in der
        Engine übermessen (Grenze 5,0), jetzt abgezogen wie in der
        Wandberechnung."""
        room = _make_room(
            perimeter=14.95, height=2.5,
            openings=[OpeningData(opening_type="fenster", width_m=Decimal("1.2"), height_m=Decimal("2.2"))],
        )
        wall = self._wall(calculator, room)
        # 14,95 × 2,5 = 37,375 → 37,38 (2 Stellen wie Wandberechnung) − 2,64
        assert wall.total_quantity == Decimal("34.740")
        assert wall.measurement_lines[0].deductions[0].deducted is True

    def test_threshold_is_inclusive(self, calculator):
        room = _make_room(
            perimeter=10.0, height=2.5,
            openings=[OpeningData(opening_type="fenster", width_m=Decimal("1.25"), height_m=Decimal("2.0"))],
        )
        assert self._wall(calculator, room).total_quantity == Decimal("22.500")

    def test_deductions_switched_off_on_room(self, calculator):
        """Raum-Schalter "Abzüge aus" wirkt jetzt auch in LV berechnen."""
        room = _make_room(
            perimeter=18.0, height=2.7, deductions_enabled=False,
            openings=[OpeningData(opening_type="fenster", width_m=Decimal("2.5"), height_m=Decimal("2.2"))],
        )
        wall = self._wall(calculator, room)
        assert wall.total_quantity == Decimal("48.600")
        assert wall.measurement_lines[0].deductions[0].deducted is False

    def test_height_exactly_3_gets_surcharge(self, calculator):
        room = _make_room(perimeter=10.0, height=3.0)
        # 10 × 3,0 × 1,12 = 33,6
        assert self._wall(calculator, room).total_quantity == Decimal("33.600")

    def test_tall_staircase_gets_only_staircase_factor(self, calculator):
        """Treppenhaus: nur 1,5 (aktive Regel), nicht 1,5 × Höhenfaktor."""
        room = _make_room(name="Stiegenhaus", perimeter=10.0, height=3.5, is_staircase=True)
        wall = self._wall(calculator, room)
        # 10 × 3,5 × 1,5 = 52,5
        assert wall.total_quantity == Decimal("52.500")
        assert wall.measurement_lines[0].onorm_factor == Decimal("1.5000")

    def test_holz_metall_threshold_is_documented_not_wired(self, calculator):
        """0,5 m² für Holz/Metall bleibt als Konstante dokumentiert, greift
        aber nicht (Entscheidung Baumeister offen)."""
        from app.services import abrechnungsregeln

        assert abrechnungsregeln.OEFFNUNGSABZUG_HOLZ_METALL_AB_M2 == 0.5
        room = _make_room(
            perimeter=10.0, height=2.5, wall_type="holz",
            openings=[OpeningData(opening_type="fenster", width_m=Decimal("1.0"), height_m=Decimal("1.0"))],
        )
        assert self._wall(calculator, room).total_quantity == Decimal("25.000")


class TestMalerarbeitenLeibung:
    """Reveal (Leibung) calculations."""

    def test_leibung_calculated(self, calculator):
        """Reveals are calculated for all openings."""
        room = _make_room(
            openings=[
                OpeningData(opening_type="fenster", width_m=Decimal("1.2"), height_m=Decimal("1.5")),
                OpeningData(opening_type="tuer", width_m=Decimal("0.9"), height_m=Decimal("2.1")),
            ]
        )
        results = calculator.calculate([room])

        leibung_pos = next((p for p in results if "Leibung" in p.short_text), None)
        assert leibung_pos is not None
        # Fenster: (1.2 + 1.5) × 2 × 0.20 = 1.08
        # Tuer: (0.9 + 2.1) × 2 × 0.20 = 1.20
        # Total: 2.28
        assert leibung_pos.total_quantity == Decimal("2.280")


class TestMalerarbeitenTraceability:
    """Every calculated quantity must be traceable."""

    def test_measurement_lines_have_room_reference(self, calculator):
        room = _make_room()
        results = calculator.calculate([room])

        for pos in results:
            for line in pos.measurement_lines:
                assert line.room_id
                assert line.room_name == "Wohnzimmer"

    def test_measurement_lines_have_rule_reference(self, calculator):
        """Every measurement line carries a non-empty rule reference
        + paragraph string. v23.7 changed the values from the old
        ``B2230-1_*`` slugs / ``§3.x ÖNORM B 2230-1`` paragraphs to
        neutral German labels (``wandbeschichtung``,
        ``§3.2 Wandbeschichtung`` etc.) — the test now asserts shape
        rather than a specific ÖNORM reference."""
        room = _make_room()
        results = calculator.calculate([room])

        for pos in results:
            for line in pos.measurement_lines:
                assert line.onorm_rule_ref
                assert line.onorm_paragraph
                # The neutralised paragraph string starts with a
                # paragraph marker and a German topic label — no
                # norm-number references.
                assert line.onorm_paragraph.startswith("§")
                # Defensive: lock that no ÖNORM reference slipped
                # back in.
                assert "ÖNORM" not in line.onorm_paragraph
                assert "ÖNORM" not in line.onorm_rule_ref

    def test_measurement_lines_have_formula(self, calculator):
        room = _make_room(perimeter=18.0, height=2.7)
        results = calculator.calculate([room])

        wall_pos = next(p for p in results if "Wand" in p.short_text)
        line = wall_pos.measurement_lines[0]
        assert "18" in line.formula_expression
        assert "2.7" in line.formula_expression
        assert "Umfang" in line.formula_description
