"""Geschoß-Bezeichnungen vergleichen: "OG" = "1.OG" = "1. Obergeschoß".

Ein Schnitt nennt Geschoße anders als die Gebäudestruktur im Projekt
(Live 2026-11-30: KI liest im Schnitt EP-08 "EG", "1.OG", "2.OG", "UG",
das Projekt hat ein Stockwerk "OG"). Damit Schnitt-Höhen pro Geschoß
übernommen werden können, werden beide Seiten auf einen Schlüssel
``(art, nummer)`` gebracht:

    "EG", "Erdgeschoß", "Parterre"          → ("eg", None)
    "OG", "Obergeschoss"                     → ("og", None)
    "1.OG", "1. Obergeschoß", "1. Stock"     → ("og", 1)
    "2.OG", "OG2"                            → ("og", 2)
    "UG", "KG", "Keller", "1.UG"             → ("ug", None) / ("ug", 1)
    "DG", "Dachgeschoß"                      → ("dg", None)

Passt eine Seite ohne Nummer ("OG") zu einer mit Nummer ("1.OG"), gilt
das nur, wenn das Projekt genau EIN Stockwerk dieser Art hat — sonst
wäre unklar, welches gemeint ist (siehe ``matches``).
"""

from __future__ import annotations

import re

_ART = {
    "eg": "eg", "erdgeschoss": "eg", "parterre": "eg", "ebenerdig": "eg",
    "og": "og", "obergeschoss": "og", "stock": "og", "stockwerk": "og",
    "ug": "ug", "untergeschoss": "ug", "kg": "ug", "keller": "ug",
    "kellergeschoss": "ug",
    "dg": "dg", "dachgeschoss": "dg",
}

_RE = re.compile(r"^(\d+)?([a-z]+?)(\d+)?$")


def geschoss_key(label: str | None) -> tuple[str, int | None] | None:
    """``(art, nummer)`` oder ``None``, wenn die Bezeichnung unbekannt ist."""
    if not label:
        return None
    s = str(label).lower().replace("ß", "ss")
    s = re.sub(r"[\s.\-_/]", "", s)
    m = _RE.match(s)
    if not m:
        return None
    art = _ART.get(m.group(2))
    if art is None:
        return None
    num = m.group(1) or m.group(3)
    nummer = int(num) if num else None
    # "1. Stock" ist das 1. OG; "EG"/"DG" tragen praktisch nie eine Nummer.
    return art, nummer


def matches(
    project_key: tuple[str, int | None] | None,
    schnitt_key: tuple[str, int | None] | None,
    *,
    project_count_of_art: int,
) -> bool:
    """Gehört eine Schnitt-Angabe zu diesem Projekt-Stockwerk?

    ``project_count_of_art``: wie viele Stockwerke dieser Art (z. B. "og")
    das Projekt hat. Fehlt auf einer Seite die Nummer, passt es nur bei
    genau einem solchen Stockwerk.
    """
    if project_key is None or schnitt_key is None:
        return False
    if project_key[0] != schnitt_key[0]:
        return False
    p_num, s_num = project_key[1], schnitt_key[1]
    if p_num is not None and s_num is not None:
        return p_num == s_num
    return project_count_of_art == 1
