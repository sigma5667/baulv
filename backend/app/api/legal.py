"""Öffentliche Firmendaten für Impressum, AGB und Datenschutzerklärung.

Kein Login, kein Beta-Gate: das Impressum muss für jeden erreichbar
sein (§ 5 ECG). Quelle ist ausschließlich ``app/company_data.py``.
"""

from fastapi import APIRouter, Response

from app import company_data

router = APIRouter()


@router.get("/company")
async def get_company_data(response: Response) -> dict:
    # Kurzes Caching reicht — die Daten ändern sich nur mit einem Deploy.
    response.headers["Cache-Control"] = "public, max-age=300"
    return company_data.public_payload()
