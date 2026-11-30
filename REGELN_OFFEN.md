# Offene Abrechnungsregeln Wandflächen – zur Entscheidung (Baumeister)

Stand 30.11.2026. Alle Werte sind **vorläufig**. BauLV rechnet Wandflächen
seit diesem Stand an **einer** Stelle (`backend/app/services/abrechnungsregeln.py`);
„LV berechnen“, „Wandflächen übernehmen“, die Wandberechnungs-Tabelle und
das Mengenermittlungs-PDF liefern damit dieselbe Zahl. Eine Entscheidung
ändert genau eine Zahl in dieser Datei; der Erklärtext über der
Wandberechnungs-Tabelle liest die Werte automatisch mit.

| # | Regel | Gilt jetzt (aktiv) | Alternative | Unterschied am Beispiel |
|---|---|---|---|---|
| 1 | Öffnungsabzug Wand | Einzelne Öffnung **ab 2,5 m²** wird abgezogen, kleinere werden übermessen | **ab 5,0 m²** abziehen (Putz/Beton) | EP-05 (TOP 5–8, OG): 665,99 m² mit 2,5 · 678,28 m² mit 5,0 (die vier Fenster 2,64 / 2,52 / 2,52 / 4,62 m² würden übermessen) |
| 2 | Öffnungsabzug auf Holz/Metall | **greift nicht** (gleiche Grenze wie Nr. 1) – nur dokumentiert | auf Holz-/Metalluntergrund schon **ab 0,5 m²** abziehen | Tür 0,8 × 2,0 = 1,6 m² auf Holz: heute übermessen, mit Alternative abgezogen |
| 3 | Höhenzuschlag | Raumhöhe **ab 3,00 m → × 1,12**, **über 4,00 m → × 1,16** | **über 3,20 m → × 1,12**, **über 5,00 m → × 1,16** | Raum 3,10 m hoch, 10 m Umfang: 34,72 m² (aktiv) · 31,00 m² (Alternative) |
| 4 | Treppenhaus | **nur × 1,5** (Höhenzuschlag kommt nicht dazu) | **1,5 × Höhenfaktor** (z. B. 1,5 × 1,12 = 1,68) | Treppenhaus 3,50 m, 10 m Umfang: 52,50 m² (aktiv) · 58,80 m² (Alternative) |
| 5 | Standard-Raumhöhe (wenn nichts bekannt) | **2,50 m**, Raum wird als „Schätzung“ markiert | 2,70 m (früher nur in „LV berechnen“) | 10 m Umfang: 25,00 m² · 27,00 m² |

Nicht Teil dieser Liste (separat offen): Balkone im Deckenanstrich (heute
mitgezählt, EP-05: 46,72 m² von 268,40 m²).

**Entscheidung bitte je Zeile:** aktiv lassen / Alternative / anderer Wert: ______
