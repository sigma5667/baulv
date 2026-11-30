"""Firmendaten — die EINE zentrale Stelle.

Alles, was Impressum, AGB, Datenschutzerklärung und der E-Mail-Footer
(§ 14 UGB) über das Unternehmen sagen, kommt von hier:

* Backend: ``app/services/email_footer.py`` importiert die Werte.
* Frontend: Impressum/AGB/Datenschutz holen sie über den öffentlichen
  Endpoint ``GET /api/legal/company`` (``app/api/legal.py``). Das
  Frontend wird im Docker-Build getrennt gebaut und kann diese Datei
  nicht direkt lesen — daher der Endpoint statt einer Kopie.

Bestätigung
===========

Jedes Feld trägt ``confirmed``. Vorbefüllt am 2026-11-17 aus der
Vorgabe des Betreibers bzw. dem Firmenbuchauszug (Stichtag
16.09.2026) — ALLES unbestätigt. Unbekannte Werte sind ``None`` und
erscheinen nach außen als ``[ZU KLÄREN: …]``.

``COMPANY_DATA_CONFIRMED`` bleibt ``False``, bis der Betreiber alle
Werte geprüft hat. Davon hängt der Boot-Guard der Warteliste ab
(``email_footer._COMPANY_DATA_IS_PLACEHOLDER``): solange False, startet
die App mit ``WAITLIST_ENABLED=true`` nicht.

Hinweis Umsetzung, keine Rechtsberatung.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CompanyField:
    label: str
    value: str | None
    confirmed: bool
    source: str

    @property
    def display(self) -> str:
        """Text für Seiten und Mails — nie leer, nie stillschweigend
        erfunden: fehlende Werte werden sichtbar markiert."""
        if self.value:
            return self.value
        return f"[ZU KLÄREN: {self.label}]"


_SRC_OWNER = "Vorgabe Betreiber 2026-11-17"
_SRC_FB = "Firmenbuchauszug FN 543178 t, Stichtag 16.09.2026"

# Wachhund für die Warteliste — erst auf True, wenn ALLE Felder geprüft
# sind (und dann die einzelnen ``confirmed`` mit umstellen).
COMPANY_DATA_CONFIRMED: bool = False

COMPANY: dict[str, CompanyField] = {
    "name": CompanyField(
        "Firmenwortlaut", "HS Baumanagement GmbH", False,
        f"{_SRC_OWNER}; {_SRC_FB}",
    ),
    "legal_form": CompanyField(
        "Rechtsform", "Gesellschaft mit beschränkter Haftung", False, _SRC_FB,
    ),
    "street": CompanyField(
        "Straße", "Innsbrucker Bundesstraße 111", False,
        f"{_SRC_OWNER}; {_SRC_FB}",
    ),
    "postal_code": CompanyField("PLZ", "5020", False, f"{_SRC_OWNER}; {_SRC_FB}"),
    "city": CompanyField("Ort", "Salzburg", False, f"{_SRC_OWNER}; {_SRC_FB}"),
    "country": CompanyField("Land", "Österreich", False, _SRC_OWNER),
    "seat": CompanyField(
        "Sitz", "Salzburg", False, f"{_SRC_FB} (politische Gemeinde Salzburg)",
    ),
    "register_no": CompanyField(
        "Firmenbuchnummer", "FN 543178 t", False, f"{_SRC_OWNER}; {_SRC_FB}",
    ),
    "register_court": CompanyField(
        "Firmenbuchgericht", "Landesgericht Salzburg", False, _SRC_FB,
    ),
    "vat_id": CompanyField("UID-Nummer", "ATU76047369", False, _SRC_OWNER),
    "managing_director": CompanyField(
        "Geschäftsführer", "Markus Höll", False, f"{_SRC_OWNER}; {_SRC_FB}",
    ),
    "chamber": CompanyField(
        "Kammer / Fachgruppe", None, False, "offen",
    ),
    "trade_licence": CompanyField(
        # Firmenbuch nennt Geschäftszweig „Bauprojektabwicklung“ — ob
        # die Gewerbeberechtigung den Betrieb einer Software (SaaS)
        # abdeckt, ist offen; deshalb hier NICHT vorbefüllt.
        "Gewerbe / Berufsbezeichnung", None, False, "offen",
    ),
    "trade_authority": CompanyField(
        "Gewerbebehörde", None, False, "offen",
    ),
    "contact_email": CompanyField("Kontakt-E-Mail", None, False, "offen"),
    "phone": CompanyField("Telefon", None, False, "offen"),
    "jurisdiction": CompanyField(
        "Gerichtsstand", None, False, "offen (AGB, Anwalt)",
    ),
}


def field(key: str) -> CompanyField:
    return COMPANY[key]


def display(key: str) -> str:
    return COMPANY[key].display


def address_line() -> str:
    """„Straße, PLZ Ort“ — fehlende Teile bleiben sichtbar markiert."""
    return f"{display('street')}, {display('postal_code')} {display('city')}"


def public_payload() -> dict:
    """Antwort für ``GET /api/legal/company``. Bewusst nur die Werte,
    die ohnehin öffentlich ins Impressum gehören — keine Quellen-
    Notizen, keine internen Felder."""
    return {
        "confirmed": COMPANY_DATA_CONFIRMED,
        "fields": {
            key: {
                "label": f.label,
                "value": f.value,
                "display": f.display,
                "confirmed": f.confirmed,
            }
            for key, f in COMPANY.items()
        },
    }
