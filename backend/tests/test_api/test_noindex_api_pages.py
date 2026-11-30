"""Entwickler-API ist vorerst versteckt (2026-11-30): /developers und
/api-pricing bleiben per Link erreichbar, tragen aber ``X-Robots-Tag:
noindex`` — andere Seiten nicht."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import app.main as main_mod


@pytest.fixture()
def client(tmp_path, monkeypatch):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>BauLV</title>")
    monkeypatch.setattr(main_mod, "STATIC_DIR", tmp_path)
    return TestClient(main_mod.create_app())


@pytest.mark.parametrize("path", ["/developers", "/api-pricing", "/developers/"])
def test_hidden_api_pages_are_noindex(client, path):
    r = client.get(path)
    assert r.status_code == 200
    assert r.headers.get("x-robots-tag") == "noindex, nofollow"


@pytest.mark.parametrize("path", ["/", "/datenschutz", "/impressum"])
def test_other_pages_stay_indexable(client, path):
    r = client.get(path)
    assert r.status_code == 200
    assert "x-robots-tag" not in r.headers
