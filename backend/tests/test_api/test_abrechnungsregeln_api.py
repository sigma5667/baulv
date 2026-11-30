"""GET /api/abrechnungsregeln liefert genau die Werte, mit denen gerechnet
wird — der Erklärtext über der Wandberechnung liest sie von hier."""

from __future__ import annotations

from fastapi.testclient import TestClient

import app.main as main_mod
from app.auth import get_current_user
from app.services import abrechnungsregeln as regeln


def test_requires_login():
    client = TestClient(main_mod.create_app())
    assert client.get("/api/abrechnungsregeln").status_code in (401, 403)


def test_returns_the_active_rule_values():
    app = main_mod.create_app()
    app.dependency_overrides[get_current_user] = lambda: object()
    data = TestClient(app).get("/api/abrechnungsregeln").json()
    assert data == {
        "oeffnungsabzug_wand_ab_m2": regeln.OEFFNUNGSABZUG_WAND_AB_M2,
        "hoehenzuschlag_stufe1_ab_m": regeln.HOEHENZUSCHLAG_STUFE1_AB_M,
        "hoehenzuschlag_stufe1_faktor": regeln.HOEHENZUSCHLAG_STUFE1_FAKTOR,
        "hoehenzuschlag_stufe2_ueber_m": regeln.HOEHENZUSCHLAG_STUFE2_UEBER_M,
        "hoehenzuschlag_stufe2_faktor": regeln.HOEHENZUSCHLAG_STUFE2_FAKTOR,
        "treppenhaus_faktor": regeln.TREPPENHAUS_FAKTOR,
        "standard_raumhoehe_m": regeln.STANDARD_RAUMHOEHE_M,
        "vorlaeufig": True,
    }
    assert data["oeffnungsabzug_wand_ab_m2"] == 2.5
