import { useQuery } from "@tanstack/react-query";

import {
  fetchCompanyData,
  type CompanyData,
  type CompanyFieldKey,
} from "../api/legal";

/*
  Firmendaten für Impressum / AGB / Datenschutz — EINE Quelle
  (backend/app/company_data.py). Solange die Antwort noch lädt oder
  fehlschlägt, zeigen wir einen sichtbaren Platzhalter statt leerer
  Stellen oder erfundener Werte.
*/

export function useCompanyData() {
  const query = useQuery<CompanyData>({
    queryKey: ["legal", "company"],
    queryFn: fetchCompanyData,
    staleTime: 5 * 60_000,
  });

  const get = (key: CompanyFieldKey): string => {
    const f = query.data?.fields?.[key];
    if (f) return f.display;
    return query.isError ? "[nicht verfügbar]" : "…";
  };

  const address = (): string =>
    `${get("street")}, ${get("postal_code")} ${get("city")}`;

  return { ...query, get, address };
}
