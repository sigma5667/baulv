"""Geschoß-Namensabgleich: "OG" = "1.OG" = "1. Obergeschoß"."""

import pytest

from app.services.geschoss import geschoss_key, matches


@pytest.mark.parametrize("label,key", [
    ("EG", ("eg", None)), ("Erdgeschoß", ("eg", None)), ("erdgeschoss", ("eg", None)),
    ("OG", ("og", None)), ("Obergeschoß", ("og", None)), ("Obergeschoss", ("og", None)),
    ("1.OG", ("og", 1)), ("1. OG", ("og", 1)), ("1. Obergeschoß", ("og", 1)),
    ("1. Stock", ("og", 1)), ("2.OG", ("og", 2)), ("OG2", ("og", 2)), ("og 3", ("og", 3)),
    ("UG", ("ug", None)), ("KG", ("ug", None)), ("Keller", ("ug", None)), ("1.UG", ("ug", 1)),
    ("DG", ("dg", None)), ("Dachgeschoß", ("dg", None)),
    ("Gebäude 1", None), ("Allgemein", None), ("", None), (None, None), ("Zwischengeschoss", None),
])
def test_geschoss_key(label, key):
    assert geschoss_key(label) == key


def test_same_number_matches():
    assert matches(("og", 1), ("og", 1), project_count_of_art=3)
    assert not matches(("og", 1), ("og", 2), project_count_of_art=3)


def test_missing_number_only_if_project_has_exactly_one_of_that_art():
    # Projekt "OG" (eins) ↔ Schnitt "1.OG": passt.
    assert matches(("og", None), ("og", 1), project_count_of_art=1)
    # Projekt hat 1.OG und 2.OG, Schnitt sagt nur "OG": unklar → nein.
    assert not matches(("og", 1), ("og", None), project_count_of_art=2)


def test_different_art_never_matches():
    assert not matches(("og", None), ("dg", None), project_count_of_art=1)
    assert not matches(None, ("eg", None), project_count_of_art=1)
