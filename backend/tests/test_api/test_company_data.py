"""Firmendaten — EINE zentrale Stelle (app/company_data.py).

Pinnt:
  * Vorbefüllte Werte sind da, aber ALLE unbestätigt.
  * Fehlende Werte werden nie still leer, sondern ``[ZU KLÄREN: …]``.
  * Der E-Mail-Footer liest aus derselben Quelle.
  * Der Boot-Guard der Warteliste hängt an COMPANY_DATA_CONFIRMED.
  * ``GET /api/legal/company`` ist öffentlich und liefert die Werte.
"""

from __future__ import annotations

import pytest

from app import company_data
from app.services import email_footer


def test_company_data_not_confirmed_yet():
    assert company_data.COMPANY_DATA_CONFIRMED is False
    assert all(not f.confirmed for f in company_data.COMPANY.values())


def test_prefilled_values():
    d = company_data.display
    assert d("name") == "HS Baumanagement GmbH"
    assert d("register_no") == "FN 543178 t"
    assert d("vat_id") == "ATU76047369"
    assert d("managing_director") == "Markus Höll"
    assert company_data.address_line() == (
        "Innsbrucker Bundesstraße 111, 5020 Salzburg"
    )


@pytest.mark.parametrize(
    "key", ["chamber", "trade_licence", "contact_email", "phone", "jurisdiction"]
)
def test_unknown_values_are_marked_not_invented(key):
    f = company_data.field(key)
    assert f.value is None
    assert f.display.startswith("[ZU KLÄREN:")


def test_email_footer_reads_central_source():
    assert email_footer.COMPANY_NAME == company_data.display("name")
    assert email_footer.COMPANY_REGISTER_NO == company_data.display("register_no")
    assert "HS Baumanagement GmbH" in email_footer.footer_text()
    assert "HS Baumanagement GmbH" in email_footer.footer_html()


def test_boot_guard_flag_follows_confirmation():
    assert email_footer._COMPANY_DATA_IS_PLACEHOLDER is (
        not company_data.COMPANY_DATA_CONFIRMED
    )


def test_public_endpoint_returns_company_data():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.legal import router

    app = FastAPI()
    app.include_router(router, prefix="/api/legal")
    r = TestClient(app).get("/api/legal/company")
    assert r.status_code == 200
    body = r.json()
    assert body["confirmed"] is False
    assert body["fields"]["name"]["display"] == "HS Baumanagement GmbH"
    assert body["fields"]["phone"]["display"].startswith("[ZU KLÄREN:")
    # keine internen Quellen-Notizen nach außen
    assert "source" not in body["fields"]["name"]


def test_legal_router_is_mounted_without_auth():
    """Verdrahtungs-Pin: der Router hängt unter /api/legal im Haupt-
    Router und hat keine Auth-/Beta-Dependency."""
    from app.api.router import api_router

    paths = {getattr(r, "path", "") for r in api_router.routes}
    assert "/legal/company" in paths
    route = next(r for r in api_router.routes if getattr(r, "path", "") == "/legal/company")
    assert route.dependant.dependencies == []
