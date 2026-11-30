import api from "./client";

/*
  Firmendaten aus der EINEN zentralen Stelle im Backend
  (backend/app/company_data.py → GET /api/legal/company).
  Impressum, AGB und Datenschutzerklärung lesen ausschließlich hier.
*/

export type CompanyFieldKey =
  | "name"
  | "legal_form"
  | "street"
  | "postal_code"
  | "city"
  | "country"
  | "seat"
  | "register_no"
  | "register_court"
  | "vat_id"
  | "managing_director"
  | "chamber"
  | "trade_licence"
  | "trade_authority"
  | "contact_email"
  | "phone"
  | "jurisdiction";

export interface CompanyField {
  label: string;
  value: string | null;
  display: string;
  confirmed: boolean;
}

export interface CompanyData {
  confirmed: boolean;
  fields: Record<CompanyFieldKey, CompanyField>;
}

export async function fetchCompanyData(): Promise<CompanyData> {
  const res = await api.get<CompanyData>("/legal/company");
  return res.data;
}
