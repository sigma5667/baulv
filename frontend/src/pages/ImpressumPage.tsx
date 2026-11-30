import { Link } from "react-router-dom";
import { Building2, ArrowLeft } from "lucide-react";
import { Footer } from "../components/layout/Footer";
import { useCompanyData } from "../hooks/useCompanyData";

/*
  Firmendaten kommen ausschließlich aus backend/app/company_data.py
  (GET /api/legal/company) — dort pflegen, nicht hier.
  Offene Werte erscheinen als [ZU KLÄREN: …].
  Erforderliche Angaben nach § 5 ECG und § 25 MedienG (Österreich):
    - Firmenwortlaut, Rechtsform, Sitz
    - Firmenbuchnummer und Firmenbuchgericht
    - UID-Nummer (sofern vorhanden)
    - Unternehmensgegenstand
    - Zuständige Aufsichtsbehörde bzw. anwendbare berufsrechtliche Vorschriften
    - Kontakt (E-Mail, Telefon)
    - Geschäftsführer / vertretungsbefugte Personen
    - Offenlegung der grundlegenden Richtung (Blattlinie) für Online-Dienste
  Vor Veröffentlichung zwingend durch Rechtsanwalt / WKO Österreich prüfen lassen.
*/

export function ImpressumPage() {
  const company = useCompanyData();
  const c = company.get;
  return (
    <div className="min-h-screen bg-white">
      <header className="border-b">
        <div className="mx-auto flex h-16 max-w-4xl items-center justify-between px-6">
          <Link to="/" className="flex items-center gap-2 font-bold text-primary">
            <Building2 className="h-6 w-6" />
            <span className="text-lg">BauLV</span>
          </Link>
          <Link
            to="/"
            className="flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
          >
            <ArrowLeft className="h-4 w-4" />
            Zur Startseite
          </Link>
        </div>
      </header>

      <main className="mx-auto max-w-3xl px-6 py-12">
        <h1 className="mb-2 text-3xl font-bold">Impressum</h1>
        <p className="mb-8 text-sm text-muted-foreground">
          Offenlegung gemäß § 5 E-Commerce-Gesetz (ECG) und § 25
          Mediengesetz (MedienG)
        </p>

        <section className="space-y-6 text-sm leading-relaxed">
          <div>
            <h2 className="mb-2 text-lg font-semibold">Medieninhaber und Betreiber</h2>
            <p>
              {c("name")}
              <br />
              {c("street")}
              <br />
              {c("postal_code")} {c("city")}
              <br />
              {c("country")}
            </p>
          </div>

          <div>
            <h2 className="mb-2 text-lg font-semibold">Kontakt</h2>
            <p>
              E-Mail: {c("contact_email")}
              <br />
              Telefon: {c("phone")}
            </p>
          </div>

          <div>
            <h2 className="mb-2 text-lg font-semibold">Vertretungsbefugte Personen</h2>
            <p>Geschäftsführer: {c("managing_director")}</p>
          </div>

          <div>
            <h2 className="mb-2 text-lg font-semibold">Unternehmensdaten</h2>
            <p>
              Rechtsform: {c("legal_form")}
              <br />
              Sitz: {c("seat")}
              <br />
              Firmenbuchnummer: {c("register_no")}
              <br />
              Firmenbuchgericht: {c("register_court")}
              <br />
              UID-Nummer: {c("vat_id")}
              <br />
              Unternehmensgegenstand: [ZU KLÄREN: Unternehmensgegenstand —
              Firmenbuch nennt den Geschäftszweig „Bauprojektabwicklung“;
              ob der Betrieb der Software BauLV davon gedeckt ist, offen]
              <br />
              Mitglied der: {c("chamber")}
            </p>
          </div>

          <div>
            <h2 className="mb-2 text-lg font-semibold">
              Anwendbare Rechtsvorschriften und Aufsichtsbehörde
            </h2>
            <p>
              Gewerbeordnung (GewO), abrufbar unter{" "}
              <a
                href="https://www.ris.bka.gv.at"
                target="_blank"
                rel="noopener noreferrer"
                className="text-primary hover:underline"
              >
                www.ris.bka.gv.at
              </a>
              .
              <br />
              Aufsichtsbehörde/Gewerbebehörde: {c("trade_authority")}
            </p>
          </div>

          <div>
            <h2 className="mb-2 text-lg font-semibold">
              Berufsbezeichnung und berufsrechtliche Vorschriften
            </h2>
            <p>
              Berufsbezeichnung / Gewerbe: {c("trade_licence")}
              <br />
              Verliehen in: Österreich
            </p>
          </div>

          <div>
            <h2 className="mb-2 text-lg font-semibold">
              Offenlegung gemäß § 25 MedienG
            </h2>
            <p>
              Grundlegende Richtung: Information über die Software-Plattform
              BauLV zur KI-gestützten Erstellung von Leistungsverzeichnissen
              für den österreichischen Baumarkt.
            </p>
          </div>

          <div>
            <h2 className="mb-2 text-lg font-semibold">Haftungsausschluss</h2>
            <p>
              Die Inhalte dieser Website wurden mit größtmöglicher Sorgfalt
              erstellt. Für die Richtigkeit, Vollständigkeit und Aktualität der
              Inhalte können wir jedoch keine Gewähr übernehmen. BauLV befindet
              sich in der Beta-Phase und ist nicht für den produktiven Einsatz
              freigegeben.
            </p>
          </div>

          <div>
            <h2 className="mb-2 text-lg font-semibold">Urheberrecht</h2>
            <p>
              Die durch die Betreiber erstellten Inhalte und Werke auf dieser
              Website unterliegen dem österreichischen Urheberrecht.
              Vervielfältigung, Bearbeitung, Verbreitung und jede Art der
              Verwertung außerhalb der Grenzen des Urheberrechts bedürfen der
              schriftlichen Zustimmung des jeweiligen Autors bzw. Erstellers.
            </p>
          </div>
        </section>
      </main>

      <Footer />
    </div>
  );
}
