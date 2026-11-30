"""Aktive Abrechnungsregeln für die Anzeige (Erklärtext Wandberechnung).

Die Oberfläche nennt Grenzwerte und Faktoren nicht mehr fest im Text,
sondern liest sie hier — aus derselben Datei, mit der gerechnet wird
(``app/services/abrechnungsregeln.py``). Ändert der Baumeister eine
Regel, ändert sich Rechnung und Text zugleich.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.auth import get_current_user
from app.db.models.user import User
from app.services import abrechnungsregeln as regeln

router = APIRouter()


class AbrechnungsregelnResponse(BaseModel):
    oeffnungsabzug_wand_ab_m2: float
    hoehenzuschlag_stufe1_ab_m: float
    hoehenzuschlag_stufe1_faktor: float
    hoehenzuschlag_stufe2_ueber_m: float
    hoehenzuschlag_stufe2_faktor: float
    treppenhaus_faktor: float
    standard_raumhoehe_m: float
    vorlaeufig: bool = True


@router.get("", response_model=AbrechnungsregelnResponse)
async def get_abrechnungsregeln(
    user: User = Depends(get_current_user),
) -> AbrechnungsregelnResponse:
    return AbrechnungsregelnResponse(
        oeffnungsabzug_wand_ab_m2=regeln.OEFFNUNGSABZUG_WAND_AB_M2,
        hoehenzuschlag_stufe1_ab_m=regeln.HOEHENZUSCHLAG_STUFE1_AB_M,
        hoehenzuschlag_stufe1_faktor=regeln.HOEHENZUSCHLAG_STUFE1_FAKTOR,
        hoehenzuschlag_stufe2_ueber_m=regeln.HOEHENZUSCHLAG_STUFE2_UEBER_M,
        hoehenzuschlag_stufe2_faktor=regeln.HOEHENZUSCHLAG_STUFE2_FAKTOR,
        treppenhaus_faktor=regeln.TREPPENHAUS_FAKTOR,
        standard_raumhoehe_m=regeln.STANDARD_RAUMHOEHE_M,
    )
