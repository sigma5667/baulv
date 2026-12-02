"""Landing-Bot (öffentlicher Chat-Button): Prompt-Regeln + Antwort-Aufbereitung.

Überarbeitung 2026-11-25. Der Landing-Bot (support_chat, ohne Login) und
der KI-Berater in der App (chat/assistant.py) haben getrennte Prompts —
dieser Test pinnt den Landing-Prompt und lässt den Berater-Prompt in Ruhe.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.api.support_chat import (
    HINT_CONTACT,
    HINT_WAITLIST,
    SYSTEM_PROMPT,
    finalize_reply,
    system_prompt,
)

PROMPTS = Path(__file__).resolve().parents[2] / "app" / "chat" / "prompts"


# --- Antwort-Aufbereitung --------------------------------------------------

# 2026-12 (Block D3) — KI-Hinweis nur noch einmal: im Widget (Kopfzeile +
# Begrüßung). Die erste Antwort wiederholt ihn nicht mehr.

WIDGET = Path(__file__).resolve().parents[3] / "frontend" / "src" / "components" / "SupportChat.tsx"


def test_first_reply_is_not_prefixed_anymore():
    assert finalize_reply("BauLV liest Grundrisse.", first_reply=True) == "BauLV liest Grundrisse."


@pytest.mark.parametrize("raw", [
    "Ich bin ein KI-Assistent. BauLV liest Grundrisse.",
    "Ich bin der KI-Assistent von BauLV. BauLV liest Grundrisse.",
])
def test_model_written_disclosure_is_removed_from_first_reply(raw):
    assert finalize_reply(raw, first_reply=True) == "BauLV liest Grundrisse."


def test_widget_still_discloses_ai_in_greeting_and_header():
    """AI Act Art. 50 — der Hinweis steht jetzt nur im Widget; der darf
    nicht still verschwinden."""
    src = WIDGET.read_text(encoding="utf-8")
    assert "Sie schreiben mit einem KI-System, nicht mit einem Menschen" in src
    assert "KI-Assistent · automatische Antworten" in src


def test_prompt_does_not_ask_for_disclosure_sentence_anymore():
    assert "beginnt mit dem Satz" not in SYSTEM_PROMPT
    assert "Wiederhole das nicht" in SYSTEM_PROMPT


# 2026-12 (Block D2) — Schluss-Hinweis folgt WAITLIST_ENABLED.

def test_waitlist_hint_only_when_waitlist_enabled():
    on = system_prompt(True)
    off = system_prompt(False)
    assert HINT_WAITLIST in on and HINT_CONTACT not in on
    assert HINT_CONTACT in off and "Warteliste" not in off
    assert "{SCHLUSS_HINWEIS}" not in on + off


def test_system_prompt_reads_setting(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "waitlist_enabled", False)
    assert HINT_CONTACT in system_prompt()
    monkeypatch.setattr(settings, "waitlist_enabled", True)
    assert HINT_WAITLIST in system_prompt()


def test_later_replies_are_not_prefixed():
    assert finalize_reply("BauLV liest Grundrisse.", first_reply=False) == "BauLV liest Grundrisse."


@pytest.mark.parametrize("raw,expected", [
    ("**Wichtig:** bitte prüfen", "Wichtig: bitte prüfen"),
    ("## Export\nPDF oder Excel", "Export\nPDF oder Excel"),
    ("`baulv.at/datenschutz`", "baulv.at/datenschutz"),
])
def test_markdown_is_stripped_for_plain_text_widget(raw, expected):
    assert finalize_reply(raw, first_reply=False) == expected


# --- Prompt-Regeln -----------------------------------------------------------

def test_prompt_has_no_prices_or_plan_names():
    assert not re.search(r"(?i)€|\beur\b|\d+\s*euro|basis|enterprise|\bpro-plan\b|/monat", SYSTEM_PROMPT)


def test_prompt_contains_required_statements():
    for needle in (
        "BauLV ist in der Testphase, der Test ist kostenlos. Preise stehen noch nicht fest.",
        "baulv.at/datenschutz",
        "baulv.at/impressum",
        "Das kann ich nicht sicher sagen.",
        "2,50 m",
        "Region EU (europe-west4)",  # seit cef9947 so in /datenschutz
    ):
        assert needle in SYSTEM_PROMPT, needle


def test_prompt_never_claims_norm_conformity_or_unbuilt_features():
    assert "ÖNORM-konform\" oder Normnummern" in SYSTEM_PROMPT  # nur als Verbot
    for gone in ("KI-Fachberater", "Positionsvorschläge", "Positionsgenerator", "Angebotsvergleich", "API-Zugang"):
        assert gone not in SYSTEM_PROMPT, gone


def test_in_app_advisor_keeps_its_own_prompt():
    berater = (PROMPTS / "construction_assistant.txt").read_text(encoding="utf-8")
    assert berater.strip() and berater != SYSTEM_PROMPT


def test_create_call_uses_only_kwargs_known_to_the_locked_sdk():
    """Produktion installiert anthropic aus requirements.lock; das lokale
    venv kann älter sein. ``temperature`` existiert in der gesperrten
    Version nicht mehr (TypeError → 503, 2026-11-25). Der Aufruf darf
    nur Parameter nutzen, die überall gelten."""
    src = (Path(__file__).resolve().parents[2] / "app" / "api" / "support_chat.py").read_text(encoding="utf-8")
    call = src.split("await client.messages.create(", 1)[1]
    call = re.split(r"^\s*\)\s*$", call, maxsplit=1, flags=re.MULTILINE)[0]  # bis zur schließenden Zeile
    kwargs = set(re.findall(r"^\s*(\w+)=", call, re.MULTILINE))
    assert kwargs == {"model", "max_tokens", "system", "messages"}, kwargs
