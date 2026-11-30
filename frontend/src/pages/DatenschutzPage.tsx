import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { Building2, ArrowLeft } from "lucide-react";
import { Footer } from "../components/layout/Footer";
import { useCompanyData } from "../hooks/useCompanyData";

/*
  ENTWURF 2026-11-17 — vor Veröffentlichung durch Rechtsanwalt prüfen
  lassen. Alles in [ZU KLÄREN: …] ist bewusst offen und darf nicht
  durch Annahmen ersetzt werden.

  Grundsatz: diese Seite beschreibt nur, was der Code tatsächlich tut.
  Speicherdauern stehen nur dort fest, wo eine Löschung im Code
  umgesetzt ist (app/dsgvo_retention.py, app/services/audit_cleanup.py,
  Konto-/Projekt-/Plan-Löschung). Alles andere ist [ZU KLÄREN].

  Firmendaten aus backend/app/company_data.py (GET /api/legal/company).
  Versionsnummer (legal_versions.PRIVACY_POLICY_VERSION) wird erst bei
  der Freigabe angehoben — dann erscheint allen Nutzern der
  ConsentRefreshModal.
*/

function Processing({
  title,
  data,
  purpose,
  basis,
  retention,
  children,
}: {
  title: string;
  data: ReactNode;
  purpose: ReactNode;
  basis: ReactNode;
  retention: ReactNode;
  children?: ReactNode;
}) {
  return (
    <div className="rounded-md border p-4">
      <h3 className="mb-2 text-base font-semibold">{title}</h3>
      <dl className="space-y-1">
        <div>
          <dt className="inline font-medium">Daten: </dt>
          <dd className="inline">{data}</dd>
        </div>
        <div>
          <dt className="inline font-medium">Zweck: </dt>
          <dd className="inline">{purpose}</dd>
        </div>
        <div>
          <dt className="inline font-medium">Rechtsgrundlage: </dt>
          <dd className="inline">{basis}</dd>
        </div>
        <div>
          <dt className="inline font-medium">Speicherdauer: </dt>
          <dd className="inline">{retention}</dd>
        </div>
      </dl>
      {children && <div className="mt-2">{children}</div>}
    </div>
  );
}

export function DatenschutzPage() {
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
        <h1 className="mb-2 text-3xl font-bold">Datenschutzerklärung</h1>
        <p className="mb-8 text-sm text-muted-foreground">
          Gemäß Datenschutz-Grundverordnung (DSGVO) und
          Datenschutzgesetz (DSG, Österreich)
        </p>

        <section className="space-y-8 text-sm leading-relaxed">
          {/* 1 ------------------------------------------------------- */}
          <div>
            <h2 className="mb-2 text-lg font-semibold">
              1. Verantwortlicher
            </h2>
            <p>
              {c("name")}
              <br />
              {company.address()}
              <br />
              {c("country")}
              <br />
              E-Mail: {c("contact_email")}
              <br />
              Firmenbuch: {c("register_no")}, {c("register_court")}
            </p>
          </div>

          {/* 2 ------------------------------------------------------- */}
          <div>
            <h2 className="mb-2 text-lg font-semibold">
              2. Datenschutzbeauftragter
            </h2>
            <p>
              [ZU KLÄREN: ob ein Datenschutzbeauftragter nach Art. 37
              DSGVO bestellt werden muss. Falls nicht, entfällt dieser
              Abschnitt; Datenschutzanfragen gehen dann an{" "}
              {c("contact_email")}.]
            </p>
          </div>

          {/* 3 ------------------------------------------------------- */}
          <div>
            <h2 className="mb-2 text-lg font-semibold">
              3. Welche Daten wir wofür verarbeiten
            </h2>
            <p className="mb-4">
              Die folgende Übersicht nennt je Verarbeitung die Daten, den
              Zweck, die Rechtsgrundlage nach Art. 6 Abs. 1 DSGVO und die
              Speicherdauer.
            </p>

            <div className="space-y-4">
              <Processing
                title="3.1 Nutzerkonto"
                data={
                  <>
                    E-Mail-Adresse, Name, Firmenname (optional), Passwort
                    (nur als Hash), gebuchter Tarif, Zeitpunkt der
                    E-Mail-Bestätigung, akzeptierte Versionen von AGB und
                    Datenschutzerklärung, Marketing-Einwilligung (ja/nein),
                    Einwilligung in Nutzungsstatistik (ja/nein), selbst
                    gewählte Branche (optional), hochgeladenes Firmenlogo
                    (optional).
                  </>
                }
                purpose="Bereitstellung des Kontos und der gebuchten Leistung."
                basis="Art. 6 Abs. 1 lit. b DSGVO (Vertragserfüllung)."
                retention={
                  <>
                    Bis Sie Ihr Konto löschen. Die Löschung erfolgt sofort
                    und umfasst Ihre Projekte samt Plänen, Räumen,
                    Leistungsverzeichnissen, Chats, Plan-Dateien und
                    Firmenlogo. Ausnahmen: Einwilligungsnachweise (3.11),
                    pseudonymisierte Nutzungsstatistik (3.9) sowie
                    Sicherheits- und MCP-Protokolle, die ohne Zuordnung
                    zum Konto bis zum Ablauf ihrer 24-Monats-Frist
                    bestehen bleiben (3.2, 3.12). [ZU KLÄREN: Konten, deren
                    E-Mail-Adresse nie bestätigt wurde, werden derzeit
                    nicht automatisch gelöscht — Frist festlegen.] [ZU
                    KLÄREN: selbst gespeicherte LV-Vorlagen werden bei der
                    Kontolöschung derzeit nicht mitgelöscht (sie sind
                    danach für niemanden sichtbar, bleiben aber
                    gespeichert) — wird behoben oder hier offengelegt.]
                  </>
                }
              />

              <Processing
                title="3.2 Anmeldung, Sitzungen und Sicherheitsprotokoll"
                data={
                  <>
                    Je Anmeldung: IP-Adresse, Browser-Kennung
                    (User-Agent), Zeitpunkte. Im Sicherheitsprotokoll
                    (Audit-Log): Anmeldungen und Anmeldeversuche, Konto-
                    und Passwortänderungen, Datenexport, Kontolöschung,
                    Änderungen der Datenschutz-Einstellungen. E-Mail-
                    Adressen werden im Audit-Log nur als Hash
                    gespeichert. Passwort-Zurücksetzen: einmaliger Link,
                    1 Stunde gültig.
                  </>
                }
                purpose="Schutz Ihres Kontos, Erkennen von Missbrauch, Nachvollziehbarkeit eigener Konto-Aktivitäten."
                basis="Art. 6 Abs. 1 lit. f DSGVO (berechtigtes Interesse an IT-Sicherheit)."
                retention={
                  <>
                    Audit-Log: 24 Monate, danach automatische Löschung
                    (täglicher Lauf). Anmeldesitzungen: bis zur
                    Kontolöschung. [ZU KLÄREN: abgelaufene Sitzungen und
                    verbrauchte Passwort-Reset-Einträge werden derzeit
                    nicht automatisch gelöscht — Frist festlegen.]
                  </>
                }
              />

              <Processing
                title="3.3 Projekte, Baupläne und Raumdaten"
                data={
                  <>
                    Hochgeladene Pläne (PDF/Bild) und daraus ermittelte
                    Räume, Flächen, Höhen, Öffnungen; Projekte, Gebäude,
                    Geschosse, Leistungsverzeichnisse, eigene LV-Vorlagen.
                  </>
                }
                purpose="Erstellung von Mengenermittlungen und Leistungsverzeichnissen."
                basis="Art. 6 Abs. 1 lit. b DSGVO (Vertragserfüllung)."
                retention={
                  <>
                    Bis Sie den Plan, das Projekt oder Ihr Konto löschen.
                    [ZU KLÄREN: dass beim Löschen eines Projekts auch die
                    Plan-Dateien gelöscht werden, gilt erst mit dem Fix
                    „Plan-Dateien beim Projekt-Löschen“. Beim Löschen
                    eines einzelnen Plans oder des Kontos werden die
                    Dateien bereits entfernt.]
                  </>
                }
              >
                <p>
                  <strong>Hinweis zu Planköpfen:</strong> Baupläne
                  enthalten häufig einen Plankopf mit Namen und Adressen
                  (z.&nbsp;B. Bauherr, Planverfasser, Grundstücksadresse).
                  Diese Angaben sind Teil des Planbilds und werden bei der
                  KI-Plananalyse mit an Anthropic übertragen (siehe 5a).
                  Wenn Sie das vermeiden möchten, laden Sie Pläne ohne
                  Plankopf hoch oder schwärzen Sie ihn vorher.
                </p>
              </Processing>

              <Processing
                title="3.4 KI-Fachberater (Chat im Projekt)"
                data={
                  <>
                    Ihre Chat-Nachrichten, die Antworten und der
                    Projektkontext (siehe 5a).
                  </>
                }
                purpose="Fachliche Beratung zu Ihrem Projekt durch ein KI-System."
                basis="Art. 6 Abs. 1 lit. b DSGVO (Vertragserfüllung)."
                retention="Gespeichert, bis Sie die Chat-Sitzung oder Ihr Konto löschen. Beim Löschen eines Projekts bleiben dessen Chats ohne Projektbezug in Ihrem Konto erhalten."
              />

              <Processing
                title="3.5 Support-Chat (Startseite)"
                data={
                  <>
                    Ihre Nachrichten im Support-Chat-Fenster. Für die
                    Begrenzung der Anfragen pro Zugang wird Ihre
                    IP-Adresse kurzzeitig im Arbeitsspeicher und im
                    Server-Protokoll (3.10) verarbeitet.
                  </>
                }
                purpose="Beantwortung von Fragen zu BauLV durch ein KI-System."
                basis="Art. 6 Abs. 1 lit. f DSGVO (berechtigtes Interesse an der Beantwortung von Anfragen)."
                retention={
                  <>
                    Die Nachrichten werden nicht in unserer Datenbank
                    gespeichert. Der Verlauf liegt nur in Ihrem Browser
                    (lokaler Speicher, siehe 4) und kann dort gelöscht
                    werden.
                  </>
                }
              />

              <Processing
                title="3.6 Warteliste"
                data={
                  <>
                    E-Mail-Adresse, Firma, Name (sofern angegeben),
                    IP-Adresse und Zeitpunkt der Anmeldung und der
                    Bestätigung, Version des Einwilligungstextes,
                    Herkunft der Anmeldung (z.&nbsp;B. Kampagnen-Kennung
                    im Link), Status (unbestätigt / bestätigt /
                    abgemeldet).
                  </>
                }
                purpose="Information über den Start von BauLV."
                basis="Art. 6 Abs. 1 lit. a DSGVO (Einwilligung)."
                retention={
                  <>
                    Unbestätigte Anmeldungen: automatische Löschung 30
                    Tage nach Ablauf des Bestätigungslinks (der Link ist
                    7 Tage gültig). Bestätigte Anmeldungen: bis zur
                    Abmeldung. Nach der Abmeldung bleibt der Eintrag als
                    Nachweis der Abmeldung gespeichert. [ZU KLÄREN:
                    wie lange abgemeldete Einträge aufbewahrt werden —
                    derzeit keine automatische Löschung.]
                  </>
                }
              >
                <p>
                  <strong>Double-Opt-In:</strong> Nach der Anmeldung
                  erhalten Sie eine E-Mail mit einem Bestätigungslink.
                  Erst nach Klick auf diesen Link sind Sie eingetragen.{" "}
                  <strong>Widerruf:</strong> Jede E-Mail enthält einen
                  Abmeldelink; die Abmeldung wirkt sofort. Sie können
                  auch formlos an {c("contact_email")} schreiben.
                </p>
              </Processing>

              <Processing
                title="3.7 E-Mail-Versand"
                data="E-Mail-Adresse, Name (falls vorhanden), Inhalt der Nachricht."
                purpose="Versand von Bestätigungs-, Passwort- und Warteliste-E-Mails über den Dienst Resend (siehe 5)."
                basis="Art. 6 Abs. 1 lit. b DSGVO (Konto-E-Mails) bzw. lit. a DSGVO (Warteliste)."
                retention="[ZU KLÄREN: Aufbewahrung der Versandprotokolle bei Resend laut deren AVV]."
              />

              <Processing
                title="3.8 Zahlungen"
                data={
                  <>
                    Gebuchter Tarif, Kunden- und Abonnement-Kennung bei
                    Stripe. Zahlungsdaten (z.&nbsp;B. Kartennummer)
                    erhält nur Stripe, nicht wir.
                  </>
                }
                purpose="Abrechnung kostenpflichtiger Tarife."
                basis="Art. 6 Abs. 1 lit. b DSGVO (Vertragserfüllung); Art. 6 Abs. 1 lit. c DSGVO i. V. m. § 132 BAO für Buchhaltungsunterlagen."
                retention={
                  <>
                    Die Zahlungsabwicklung ist derzeit nicht aktiv; dieser
                    Abschnitt gilt ab ihrer Aktivierung. [ZU KLÄREN:
                    Aufbewahrung der Rechnungsdaten für 7 Jahre nach §
                    132 BAO ist technisch noch nicht umgesetzt — bei
                    einer Kontolöschung wird derzeit auch die
                    Stripe-Zuordnung entfernt.]
                  </>
                }
              />

              <Processing
                title="3.9 Nutzungsstatistik (nur mit Einwilligung)"
                data={
                  <>
                    Ereignisse wie „Projekt erstellt“ oder „Vorlage
                    benutzt“, Anzahlen, gerundete Preisbereiche, Region
                    auf Bundesland-Ebene, gewählte Branche, Zeitstempel.
                    Statt Ihrer Konto-Kennung wird ein Hash aus Kennung
                    und einem nur uns bekannten Schlüssel gespeichert
                    (Pseudonymisierung, Art. 4 Nr. 5 DSGVO). Es handelt
                    sich damit um pseudonymisierte, nicht um anonyme
                    Daten.
                  </>
                }
                purpose="Verbesserung des Produkts und zusammengefasste Branchenstatistiken."
                basis="Art. 6 Abs. 1 lit. a DSGVO (Einwilligung), jederzeit widerrufbar in den Datenschutz-Einstellungen."
                retention={
                  <>
                    [ZU KLÄREN: derzeit keine automatische Löschung; die
                    Einträge bleiben auch nach einer Kontolöschung
                    bestehen — Frist festlegen.]
                  </>
                }
              >
                <p>
                  Ihre gespeicherten Einträge können Sie jederzeit unter{" "}
                  <Link
                    to="/app/settings/datenschutz"
                    className="font-medium text-primary hover:underline"
                  >
                    Datenschutz-Einstellungen
                  </Link>{" "}
                  einsehen.
                </p>
              </Processing>

              <Processing
                title="3.10 Server-Protokolle"
                data={
                  <>
                    Technische Ereignisse des Anwendungsservers mit
                    Zeitpunkt, bei einzelnen Ereignissen die IP-Adresse
                    (z.&nbsp;B. Beta-Zugangscode, Support-Chat).
                  </>
                }
                purpose="Betrieb, Fehlersuche und Abwehr von Missbrauch."
                basis="Art. 6 Abs. 1 lit. f DSGVO (berechtigtes Interesse am sicheren Betrieb)."
                retention={
                  <>
                    [ZU KLÄREN: Aufbewahrung beim Hoster Railway hängt vom
                    Tarif ab; beobachtet wurden zuletzt etwa 7 Tage.]
                  </>
                }
              />

              <Processing
                title="3.11 Einwilligungsnachweise"
                data="Welche Version von AGB, Datenschutzerklärung und Marketing-Einwilligung Sie wann akzeptiert oder widerrufen haben."
                purpose="Nachweis Ihrer Einwilligung (Art. 7 Abs. 1 DSGVO)."
                basis="Art. 6 Abs. 1 lit. c DSGVO (rechtliche Verpflichtung zum Nachweis)."
                retention={
                  <>
                    Derzeit keine automatische Löschung, auch nicht bei
                    Kontolöschung. [ZU KLÄREN: Frist festlegen, z.&nbsp;B.
                    an Verjährungsfristen orientiert.]
                  </>
                }
              />

              <Processing
                title="3.12 Programmierschnittstelle (MCP / API-Schlüssel)"
                data="Name, Präfix und Hash Ihrer API-Schlüssel, Ablaufdatum, letzte Nutzung; Protokoll der Tool-Aufrufe je Schlüssel."
                purpose="Bereitstellung der Schnittstelle und Nachvollziehbarkeit der Zugriffe."
                basis="Art. 6 Abs. 1 lit. b DSGVO (Schlüssel), lit. f DSGVO (Protokoll)."
                retention="Schlüssel bis zum Widerruf oder zur Kontolöschung; Aufruf-Protokoll 24 Monate, danach automatische Löschung."
              />

              <Processing
                title="3.13 Anfragen per E-Mail"
                data="Ihre E-Mail-Adresse und der Inhalt Ihrer Nachricht."
                purpose="Bearbeitung Ihrer Anfrage."
                basis="Art. 6 Abs. 1 lit. b DSGVO (vertragsbezogene Anfragen) bzw. lit. f DSGVO (sonstige Anfragen)."
                retention="[ZU KLÄREN: Aufbewahrung im Postfach festlegen.]"
              />
            </div>
          </div>

          {/* 4 ------------------------------------------------------- */}
          <div>
            <h2 className="mb-2 text-lg font-semibold">
              4. Lokaler Speicher im Browser, keine Cookies
            </h2>
            <p className="mb-2">
              BauLV setzt keine Cookies und keine Tracking- oder
              Werbedienste ein. Im lokalen Speicher Ihres Browsers
              (localStorage) legen wir nur ab, was für die Funktion
              nötig ist: Ihr Anmelde-Token, den Beta-Zugang, den Verlauf
              des Support-Chats, die zuletzt geöffnete Chat-Sitzung und
              ob Sie Hinweise (z.&nbsp;B. Beta-Hinweis, App-Installation)
              ausgeblendet haben.
            </p>
            <p>
              <strong>Rechtsgrundlage:</strong> § 165 Abs. 3 TKG 2021
              (unbedingt erforderliche Speicherung) und Art. 6 Abs. 1
              lit. b bzw. f DSGVO. Sie können diese Einträge jederzeit
              über die Einstellungen Ihres Browsers löschen; danach sind
              Sie abgemeldet.
            </p>
          </div>

          {/* 5 ------------------------------------------------------- */}
          <div>
            <h2 className="mb-2 text-lg font-semibold">
              5. Auftragsverarbeiter und Übermittlung in die USA
            </h2>
            <p className="mb-3">
              Wir setzen folgende Dienstleister als Auftragsverarbeiter
              (Art. 28 DSGVO) ein. [ZU KLÄREN: Abschluss eines
              Auftragsverarbeitungsvertrags (AVV/DPA) mit jedem der
              folgenden Anbieter bestätigen.]
            </p>
            <ul className="ml-5 list-disc space-y-3">
              <li>
                <strong>Railway Corp. (USA) — Hosting:</strong> Betrieb
                des Anwendungsservers, der Datenbank und des Dateispeichers
                für hochgeladene Pläne, jeweils in der Region Westeuropa
                (Niederlande). Railway ist ein US-Unternehmen; ein Zugriff
                aus den USA (z.&nbsp;B. durch Support oder aufgrund von
                US-Recht) ist daher nicht ausgeschlossen.
              </li>
              <li>
                <strong>Anthropic PBC (USA) — KI-Verarbeitung:</strong>{" "}
                Auswertung von Plänen, KI-Fachberater, Support-Chat und
                Langtext-Generator (Details in 5a).{" "}
                <a
                  href="https://www.anthropic.com/legal/privacy"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-primary hover:underline"
                >
                  Datenschutzerklärung von Anthropic
                </a>
                .
              </li>
              <li>
                <strong>Resend (USA) — E-Mail-Versand:</strong> Zustellung
                von Bestätigungs-, Passwort- und Warteliste-E-Mails.
                [ZU KLÄREN: genaue Firmenbezeichnung und Anschrift laut
                AVV.]
              </li>
              <li>
                <strong>Stripe — Zahlungsabwicklung</strong> (sobald
                aktiv): [ZU KLÄREN: Vertragspartner laut Stripe-Konto
                (für Kunden in der EU üblicherweise Stripe Payments
                Europe Ltd., Irland) und ob Stripe insoweit
                Auftragsverarbeiter oder eigener Verantwortlicher ist.]{" "}
                <a
                  href="https://stripe.com/privacy"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-primary hover:underline"
                >
                  Datenschutzerklärung von Stripe
                </a>
                .
              </li>
              <li>
                [ZU KLÄREN: Cloudflare — die Website wird über Cloudflare
                ausgeliefert (der Server wertet die von Cloudflare
                übermittelte Besucher-IP aus). Ob Cloudflare als
                Auftragsverarbeiter aufzunehmen ist und ein AVV besteht,
                ist zu klären.]
              </li>
            </ul>
            <p className="mt-3">
              <strong>Absicherung der Übermittlung in die USA:</strong>{" "}
              Angemessenheitsbeschluss der EU-Kommission zum EU-US Data
              Privacy Framework (Art. 45 DSGVO), soweit der jeweilige
              Anbieter danach zertifiziert ist, sowie ergänzend
              EU-Standardvertragsklauseln (Art. 46 Abs. 2 lit. c DSGVO).
              [ZU KLÄREN: je Anbieter prüfen, ob er unter{" "}
              <a
                href="https://www.dataprivacyframework.gov"
                target="_blank"
                rel="noopener noreferrer"
                className="text-primary hover:underline"
              >
                dataprivacyframework.gov
              </a>{" "}
              zertifiziert ist und ob die Standardvertragsklauseln im
              jeweiligen AVV enthalten sind.]
            </p>
          </div>

          {/* 5a ------------------------------------------------------ */}
          <div>
            <h2 className="mb-2 text-lg font-semibold">
              5a. Was an Anthropic übertragen wird — je KI-Funktion
            </h2>

            <h3 className="mt-4 mb-1 text-base font-semibold">
              KI-Plananalyse (Plan-Upload)
            </h3>
            <ul className="ml-5 list-disc space-y-1">
              <li>
                Der hochgeladene Plan als Bild (eine Anfrage pro Seite,
                bei großen Plänen zusätzlich Ausschnitte davon).
              </li>
              <li>
                Alles, was im Planbild sichtbar ist — auch ein Plankopf
                mit Namen und Adressen (siehe 3.3).
              </li>
              <li>
                Nicht mitgesendet werden Projektname, Dateiname und Ihre
                Kontodaten.
              </li>
            </ul>

            <h3 className="mt-4 mb-1 text-base font-semibold">
              KI-Fachberater (Chat im Projekt)
            </h3>
            <ul className="ml-5 list-disc space-y-1">
              <li>
                Projektname, Projektadresse (falls hinterlegt), alle Räume
                des Projekts mit Maßen (Fläche, Umfang, Raumhöhe,
                Bodenbelag), Geschoss- und Einheitsbezeichnungen.
              </li>
              <li>
                Ihre Nachrichten und der bisherige Verlauf der Sitzung.
                Was Sie selbst eintippen (z.&nbsp;B. Namen Ihrer Kunden),
                wird mit jeder weiteren Antwort erneut übertragen.
              </li>
            </ul>

            <h3 className="mt-4 mb-1 text-base font-semibold">
              Langtext-Generator
            </h3>
            <ul className="ml-5 list-disc space-y-1">
              <li>Bezeichnung des Gewerks (z.&nbsp;B. „Malerarbeiten“).</li>
              <li>
                Je LV-Position: Positionsnummer, Kurztext, Einheit, Menge,
                Leistungsgruppe.
              </li>
            </ul>

            <h3 className="mt-4 mb-1 text-base font-semibold">
              Support-Chat
            </h3>
            <ul className="ml-5 list-disc space-y-1">
              <li>
                Nur die Nachrichten, die Sie in das Chat-Fenster tippen.
              </li>
            </ul>

            <h3 className="mt-4 mb-1 text-base font-semibold">
              Nicht an Anthropic übertragen
            </h3>
            <ul className="ml-5 list-disc space-y-1">
              <li>
                Ihre Kontodaten (E-Mail-Adresse, Name, Firmenname), außer
                Sie tippen sie selbst in einen Chat oder sie stehen im
                Plan.
              </li>
              <li>Ihre IP-Adresse</li>
              <li>Zahlungsdaten</li>
              <li>Anmelde-Token</li>
            </ul>

            <p className="mt-3">
              Nach Angaben von Anthropic werden über die API übermittelte
              Daten nicht standardmäßig zum Training der Modelle
              verwendet. [ZU KLÄREN: Aufbewahrungsdauer der Daten bei
              Anthropic laut aktuellen kommerziellen Bedingungen bzw.
              AVV.]
            </p>
            <p className="mt-2">
              <strong>KI-Ergebnisse sind zu prüfen:</strong> Werte aus
              der Plananalyse und Antworten der Chats werden von einem
              KI-System erzeugt und können Fehler enthalten.
            </p>
            <p className="mt-2">
              <strong>Verzicht:</strong> Sie können BauLV ohne
              KI-Funktionen nutzen (Räume und Positionen manuell anlegen,
              Berechnung mit der eingebauten Rechenlogik ohne KI). Dann
              werden keine Daten an Anthropic übertragen.
            </p>
          </div>

          {/* 6 ------------------------------------------------------- */}
          <div>
            <h2 className="mb-2 text-lg font-semibold">
              6. Ihre Rechte
            </h2>
            <p className="mb-2">Sie haben das Recht auf:</p>
            <ul className="ml-5 list-disc space-y-1">
              <li>Auskunft (Art. 15 DSGVO)</li>
              <li>Berichtigung (Art. 16 DSGVO)</li>
              <li>Löschung (Art. 17 DSGVO)</li>
              <li>Einschränkung der Verarbeitung (Art. 18 DSGVO)</li>
              <li>Datenübertragbarkeit (Art. 20 DSGVO)</li>
              <li>
                Widerspruch gegen Verarbeitungen auf Grundlage
                berechtigter Interessen (Art. 21 DSGVO)
              </li>
              <li>
                Widerruf einer Einwilligung mit Wirkung für die Zukunft
                (Art. 7 Abs. 3 DSGVO)
              </li>
            </ul>
            <p className="mt-2">
              Datenexport und Kontolöschung können Sie selbst in Ihrem
              Profil auslösen. Für alles andere genügt eine formlose
              Nachricht an {c("contact_email")}.
            </p>
          </div>

          {/* 7 ------------------------------------------------------- */}
          <div>
            <h2 className="mb-2 text-lg font-semibold">7. Beschwerderecht</h2>
            <p>
              Sie können sich bei einer Aufsichtsbehörde beschweren. In
              Österreich ist das die
            </p>
            <p className="mt-2">
              <strong>Österreichische Datenschutzbehörde</strong>
              <br />
              Barichgasse 40–42, 1030 Wien
              <br />
              Telefon: +43 1 52 152-0
              <br />
              E-Mail: dsb@dsb.gv.at
              <br />
              Web:{" "}
              <a
                href="https://www.dsb.gv.at"
                target="_blank"
                rel="noopener noreferrer"
                className="text-primary hover:underline"
              >
                www.dsb.gv.at
              </a>
            </p>
          </div>

          {/* 8 ------------------------------------------------------- */}
          <div>
            <h2 className="mb-2 text-lg font-semibold">
              8. Sicherheit
            </h2>
            <p>
              Die Verbindung zwischen Ihrem Browser und BauLV ist
              verschlüsselt (TLS). Passwörter speichern wir nur als Hash,
              API-Schlüssel nur als Hash.
            </p>
          </div>

          {/* 9 ------------------------------------------------------- */}
          <div>
            <h2 className="mb-2 text-lg font-semibold">
              9. Änderungen
            </h2>
            <p>
              Wir passen diese Datenschutzerklärung an, wenn sich unsere
              Verarbeitungen oder die Rechtslage ändern. Bei wesentlichen
              Änderungen bitten wir angemeldete Nutzer beim nächsten
              Login um erneute Bestätigung.
            </p>
          </div>

          <div>
            <h2 className="mb-2 text-lg font-semibold">Stand</h2>
            <p>
              [ZU KLÄREN: Versionsnummer und Datum — werden bei der
              Freigabe gesetzt.]
            </p>
          </div>
        </section>
      </main>

      <Footer />
    </div>
  );
}
