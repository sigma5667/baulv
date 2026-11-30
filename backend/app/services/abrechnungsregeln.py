"""Abrechnungsregeln für Wandflächen — EINE Stelle für alle Grenzwerte.

VORLÄUFIG – Entscheidung Baumeister offen.

Jeder Rechenweg für Wandflächen (Wandberechnungs-Tabelle, "Wandflächen
übernehmen", "LV berechnen" der Maler-Engine, Mengenermittlungs-PDF)
liest seine Grenzwerte und Faktoren aus diesem Modul. Wird eine Regel
entschieden, ändert man hier genau eine Zahl — sonst nichts.

Die Alternativen, über die noch entschieden werden muss, stehen als
Kommentar direkt bei der aktiven Regel und als Tabelle in
``REGELN_OFFEN.md`` im Repo-Wurzelverzeichnis.

Hinweis für Änderungen: Der Erklärtext über der Wandberechnungs-Tabelle
(``frontend/src/pages/PlanAnalysisPage.tsx``, "Automatische Berechnung
nach österreichischen Baustandards …") nennt die Werte im Klartext und
muss bei einer Änderung mitgezogen werden.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Öffnungsabzug Wand
# ---------------------------------------------------------------------------
# AKTIV. Einzelne Öffnung (Breite × Höhe, je Stück) ab dieser Fläche wird
# von der Wandfläche abgezogen; kleinere werden übermessen. Inklusive:
# genau 2,5 m² wird abgezogen.
OEFFNUNGSABZUG_WAND_AB_M2: float = 2.5
# Alternative (bis 2026-11 nur in "LV berechnen" der Maler-Engine aktiv):
# OEFFNUNGSABZUG_WAND_AB_M2: float = 5.0   # Putz/Beton: erst ab 5,0 m² abziehen

# NUR DOKUMENTIERT, NICHT VERDRAHTET. Früher in der Maler-Engine: auf
# Holz-/Metalluntergrund (Raum.wall_type "holz"/"metall") schon ab 0,5 m²
# abziehen. Die Wandberechnung hat diese Unterscheidung nie gekannt; seit
# es nur noch einen Rechenweg gibt, greift sie nirgends. Soll sie gelten,
# muss sie in ``wall_calculator.calculate_wall_areas`` eingebaut werden.
OEFFNUNGSABZUG_HOLZ_METALL_AB_M2: float = 0.5

# ---------------------------------------------------------------------------
# Höhenzuschlag (Gerüst-/Mehraufwand bei hohen Wänden)
# ---------------------------------------------------------------------------
# AKTIV. Stufe 1: Raumhöhe ab 3,00 m (inklusive) → × 1,12.
#        Stufe 2: Raumhöhe über 4,00 m (exklusive) → × 1,16.
HOEHENZUSCHLAG_STUFE1_AB_M: float = 3.0
HOEHENZUSCHLAG_STUFE1_FAKTOR: float = 1.12
HOEHENZUSCHLAG_STUFE2_UEBER_M: float = 4.0
HOEHENZUSCHLAG_STUFE2_FAKTOR: float = 1.16
# Alternative (bis 2026-11 nur in "LV berechnen" der Maler-Engine aktiv,
# dort beide Grenzen exklusiv, also "über"):
# HOEHENZUSCHLAG_STUFE1_AB_M: float = 3.2     # über 3,20 m → × 1,12
# HOEHENZUSCHLAG_STUFE2_UEBER_M: float = 5.0  # über 5,00 m → × 1,16
# Achtung: Stufe 1 vergleicht heute mit "≥". Für die Alternative müsste
# der Vergleich in ``wall_calculator._resolve_factor`` auf ">" gehen.

# ---------------------------------------------------------------------------
# Treppenhaus
# ---------------------------------------------------------------------------
# AKTIV. Treppenhaus (Raum.is_staircase) → × 1,5, und zwar NUR 1,5: der
# Höhenzuschlag wird nicht zusätzlich angewendet (der Treppenhaus-
# Zuschlag deckt den Mehraufwand über mehrere Geschoße schon ab).
TREPPENHAUS_FAKTOR: float = 1.5
# Dokumentierte Alternative (bis 2026-11 nur in "LV berechnen" der
# Maler-Engine aktiv): 1,5 × Höhenfaktor, also z. B. 1,5 × 1,12 = 1,68
# bei einem Treppenhaus ab 3,00 m. Nicht verdrahtet — dafür müsste
# ``wall_calculator._resolve_factor`` die Faktoren multiplizieren.

# ---------------------------------------------------------------------------
# Standard-Raumhöhe
# ---------------------------------------------------------------------------
# AKTIV. Wenn keine Raumhöhe bekannt ist (kein Schnitt, nichts eingetragen),
# wird mit 2,50 m gerechnet; der Raum wird als Schätzung markiert.
# (Bis 2026-11 nahm "LV berechnen" der Maler-Engine hier 2,70 m.)
STANDARD_RAUMHOEHE_M: float = 2.5
