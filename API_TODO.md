# Entwickler-API (MCP) – offene Punkte vor einem öffentlichen Start

Stand 30.11.2026. Die API ist **versteckt** (keine Footer-Links,
`/developers` und `/api-pricing` mit Hinweis „In Vorbereitung“ und
`noindex`). Diese Punkte werden erst angegangen, wenn ein Kunde nach der
API fragt. Grundlage: Live-Test vom 30.11.2026.

Bereits erledigt: MCP-Nachrichten-Pfad (`/mcp/mcp/messages/` → `/mcp/messages/`,
Commit 699b026), Hosting-Zeile auf `/api-pricing`, Löschfrist in
`mcp.json`/`llms.txt`.

## 1. Doku-Korrektur (`/developers`, `frontend/src/pages/DevelopersPage.tsx`)

- **cURL-Quick-Start:** Schritt 2/3 POSTen an `/mcp/messages/` ohne
  `session_id` → Server antwortet `400 session_id is required`. Richtig:
  `session_id` aus dem `endpoint`-Ereignis der SSE-Verbindung übernehmen;
  die Antwort kommt über den SSE-Kanal, nicht als HTTP-Antwort (POST → 202).
- **n8n / Make / Zapier:** „plain HTTP, kein MCP-Connector nötig“ stimmt
  nicht — das Ergebnis kommt nur über SSE. Entweder MCP-fähigen Node nennen
  oder einen einfachen HTTP-Endpunkt anbieten.
- **Claude Desktop:** Beispiel mit `url`/`transport`/`headers` in
  `claude_desktop_config.json` prüfen (nach Wissensstand 30.11. nicht das
  unterstützte Format für entfernte Server) und mit echtem Client testen.
- Danach alle Beispiele einmal gegen Produktion laufen lassen.

## 2. `isError` bei Tool-Fehlern (`backend/app/mcp/server.py`)

Fehler kommen heute als normaler Text („Fehler: Projekt nicht gefunden“,
„Fehler: Rate-Limit erreicht …“) mit `isError: false`. Agenten erkennen
sie dadurch nicht als Fehler. Tool-Results im Fehlerfall mit
`isError: true` zurückgeben; Text darf bleiben.

## 3. Nur-Lesen-Keys (Scopes)

Jeder API-Key darf heute alle 15 Tools, auch die 7 schreibenden
(`create_*`, `update_*`). Wer einen Key an n8n/einen Agenten gibt, gibt
immer Schreibrechte ab. Vorschlag: beim Anlegen „Nur lesen“ / „Lesen und
schreiben“ wählbar (Spalte am `ApiKey`, Prüfung vor Write-Tools, Anzeige
in der Key-Liste); Standard „Nur lesen“.

## Kleinere Beobachtungen (ohne Termin)

- Zahlen kommen als Text (`"2.520"`, `"669.880"`) statt als Zahl.
- Standard-Gültigkeit beim Anlegen ist „Unbegrenzt“ — evtl. 90 Tage.
- „Free: nur Read-Tools“ auf `/api-pricing` greift im Beta-Modus nicht
  (Beta schaltet alles frei).
