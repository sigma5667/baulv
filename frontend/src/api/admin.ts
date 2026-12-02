import api from "./client";
import type { AdminCustomer } from "../types/user";

/** 2026-12 — Kundenübersicht + Freischaltung von Hand (nur Admins;
 * das Backend antwortet sonst 403). */
export async function fetchCustomers(): Promise<AdminCustomer[]> {
  const res = await api.get<{ customers: AdminCustomer[] }>("/admin/customers");
  return res.data.customers;
}

export async function setManualPlan(
  userId: string,
  body: { plan: string | null; paid_until: string | null; note: string | null },
): Promise<AdminCustomer> {
  const res = await api.put<AdminCustomer>(
    `/admin/customers/${userId}/plan`,
    body,
  );
  return res.data;
}

export async function setTrialUntil(
  userId: string,
  trial_until: string | null,
): Promise<AdminCustomer> {
  const res = await api.put<AdminCustomer>(
    `/admin/customers/${userId}/trial`,
    { trial_until },
  );
  return res.data;
}
