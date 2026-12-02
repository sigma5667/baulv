import api from "./client";

/** 2026-12 — B2B-Pflichtangaben (Firmenname, UID oder ausdrücklich
 * keine UID). Das Backend prüft das Format und gibt beides an Stripe. */
export interface CheckoutDetails {
  company_name: string;
  vat_id: string | null;
  no_vat_id: boolean;
}

export async function createCheckoutSession(
  plan: string,
  details: CheckoutDetails,
): Promise<{ checkout_url: string }> {
  const res = await api.post(
    `/stripe/checkout?plan=${encodeURIComponent(plan)}`,
    details,
  );
  return res.data;
}

export async function createPortalSession(): Promise<{ portal_url: string }> {
  const res = await api.post("/stripe/portal");
  return res.data;
}
