export interface User {
  id: string;
  email: string;
  full_name: string;
  company_name: string | null;
  /** v24.3 — User-Profil-Branding fuer das Mengenermittlungs-PDF.
   * ``role`` ist die freie Funktionsbezeichnung ("Bautraeger",
   * "Architekt"); ``has_logo`` wird vom Backend aus dem nullable
   * Logo-Pfad abgeleitet (der Pfad selbst bleibt server-only).
   * Die ProfilePage fragt den Logo-Inhalt ueber
   * ``GET /auth/me/logo`` ab. */
  role: string | null;
  has_logo: boolean;
  /** 2026-12 — WIRKSAMER Plan (von Hand / Stripe / Bestand / Test /
   * free). "free" = ohne Bezahlung und ohne laufenden Test. */
  subscription_plan: "free" | "basis" | "pro" | "enterprise";
  /** Woher der Plan kommt. Optional für ältere Backends. */
  plan_source?: PlanSource;
  /** Ende des 14-Tage-Tests (ISO). Auch nach Ablauf gesetzt. */
  trial_ends_at?: string | null;
  /** "Bezahlt bis" (ISO-Datum), nur bei aktiver Freischaltung von Hand. */
  paid_until?: string | null;
  stripe_customer_id: string | null;
  marketing_email_opt_in: boolean;
  /** Version strings the user has CURRENTLY accepted. NULL for
   * grandfathered pre-v23.2 accounts — those see no refresh
   * modal until a separate retroactive-consent campaign runs.
   * The DSGVO Art. 7 evidence trail itself lives in the backend
   * ``consent_snapshots`` table; these two fields are just the
   * "latest known state" for fast comparison against
   * ``required_*`` below. */
  accepted_privacy_version: string | null;
  accepted_terms_version: string | null;
  /** Versions the server is currently serving — what the user
   * needs to accept to be "up to date". Refresh modal fires when
   * ``accepted_*`` is non-null AND ``accepted_* !== required_*``.
   * Always populated; comes from ``app/legal_versions.py``. */
  required_privacy_version: string;
  required_terms_version: string;
  /** v24.4.8 — Unternehmer-Bestätigung iSd § 1 UGB (B2B-Abgrenzung
   * gegen FAGG/KSchG). ``accepted_business_terms_version`` ist NULL
   * für grandfathered Bestandsuser (Konto vor v24.4.8 registriert).
   * Für die müssen wir den Modal anzeigen UND ihre erste Bestätigung
   * einholen — siehe ``needsConsentRefresh`` weiter unten, die NULL
   * im Business-Feld jetzt aktiv als "refresh nötig" wertet. */
  accepted_business_terms_version: string | null;
  required_business_terms_version: string;
  /** v23.8 — anonymised analytics opt-in. Default false. The
   * privacy-settings page exposes a toggle; see
   * ``/app/settings/datenschutz``. */
  analytics_consent: boolean;
  /** v23.8 — user-self-selected branch (architect / builder /
   * subcontractor / unknown). NULL = user hasn't picked one. */
  industry_segment: IndustrySegment | null;
  /** v23.8 — admin flag. Drives the "Admin-Analytics" nav entry
   * visibility. Falls back to the email allow-list on the server,
   * but the frontend reads only this flag. */
  is_admin: boolean;
  /** Audit 2026-11 — Konto-E-Mail über den Link aus der
   * Bestätigungs-Mail bestätigt. Ohne Bestätigung sperrt das Backend
   * die KI-Funktionen. Optional, damit ein älteres Backend (Feld
   * fehlt) keinen Banner auslöst. */
  email_verified?: boolean;
  created_at: string;
}

export type PlanSource = "manual" | "stripe" | "bestand" | "trial" | "free";

export const PLAN_LABELS: Record<string, string> = {
  free: "Frei",
  basis: "Basis",
  pro: "Pro",
  enterprise: "Enterprise",
};

/** Admin-Übersicht (``GET /api/admin/customers``). */
export interface AdminCustomer {
  id: string;
  email: string;
  full_name: string;
  company_name: string | null;
  created_at: string | null;
  email_verified: boolean;
  is_admin: boolean;
  effective_plan: string;
  plan_source: PlanSource;
  stored_plan: string;
  has_stripe_subscription: boolean;
  manual_plan: string | null;
  manual_paid_until: string | null;
  manual_active: boolean;
  manual_plan_note: string | null;
  trial_ends_at: string | null;
  trial_active: boolean;
  project_count: number;
}

/** Canonical industry-segment values the backend accepts. The
 * registration form, consent-refresh modal, and privacy-settings
 * page all key off this set. */
export type IndustrySegment =
  | "architect"
  | "builder"
  | "subcontractor"
  | "unknown";

/** Human-readable German labels for the dropdown UIs. Single
 * source of truth so all three forms (register, refresh modal,
 * settings) read consistently. */
export const INDUSTRY_LABELS: Record<IndustrySegment, string> = {
  architect: "Architekt / Planer",
  builder: "Bauunternehmen / Generalunternehmer",
  subcontractor: "Subunternehmen / Handwerker",
  unknown: "Andere / Sonstige",
};

/** v23.8 — Aggregated metrics for the admin analytics dashboard
 * (``/api/auth/admin/analytics``). Mirrors
 * ``app.schemas.user.AdminAnalyticsDashboard``. */
export interface AdminAnalyticsDashboard {
  active_users_30d: number;
  projects_total: number;
  projects_last_30d: number;
  avg_positions_per_lv: number;
  industry_distribution: Record<string, number>;
  top_templates: { template_id: string; use_count: number }[];
  generated_at: string;
}

/** v23.8 — single pseudonymised analytics event surfaced via
 * ``GET /api/auth/me/analytics-events``. */
export interface UserAnalyticsEvent {
  id: string;
  event_type: string;
  event_data: Record<string, unknown> | null;
  anonymous_user_id: string;
  region_code: string | null;
  industry_segment: string | null;
  created_at: string;
}

/** Convenience predicate — does this user need to re-accept the
 * legal documents?
 *
 * For privacy + terms: NULL accepted versions mean grandfathered
 * (pre-v23.2 user, separate retroactive campaign), NOT stale.
 *
 * For business_terms (v24.4.8): NULL **does** count as "refresh
 * needed". The Unternehmer-Bestätigung is a hard B2B-Abgrenzung
 * gegen FAGG — wir können einen grandfathered Bestandsuser nicht
 * stillschweigend als "hat bestätigt" behandeln, sonst hätten wir
 * keinen Beweis-Snapshot. Der ConsentRefreshModal fängt sie beim
 * nächsten Login ein und holt die erste Bestätigung. */
export function needsConsentRefresh(user: User): boolean {
  if (
    user.accepted_privacy_version !== null &&
    user.accepted_privacy_version !== user.required_privacy_version
  ) {
    return true;
  }
  if (
    user.accepted_terms_version !== null &&
    user.accepted_terms_version !== user.required_terms_version
  ) {
    return true;
  }
  // v24.4.8 — Business-Terms: NULL ist hier KEINE "grandfathered,
  // lass in Ruhe"-Markierung, sondern "noch nie bestätigt → muss
  // jetzt". Daher kein NULL-Filter wie bei Privacy/Terms.
  if (
    user.accepted_business_terms_version !== user.required_business_terms_version
  ) {
    return true;
  }
  return false;
}

export interface UserSessionSummary {
  id: string;
  user_agent: string | null;
  ip_address: string | null;
  created_at: string;
  last_used_at: string;
  expires_at: string;
  revoked_at: string | null;
  is_current: boolean;
}

export interface AuditLogEntry {
  id: string;
  event_type: string;
  meta: Record<string, unknown> | null;
  ip_address: string | null;
  user_agent: string | null;
  created_at: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  user: User;
}

export interface FeatureMatrix {
  manual_lv_editor: boolean;
  pdf_export: boolean;
  ai_plan_analysis: boolean;
  ai_position_generator: boolean;
  ai_chat: boolean;
  excel_export: boolean;
  angebotsvergleich: boolean;
  team_multiuser: boolean;
  api_access: boolean;
  project_limit: number | null;
  // True when BETA_UNLOCK_ALL_FEATURES=true on the server. The SPA
  // uses this flag to render a single tester banner — every actual
  // gating decision still goes through the individual boolean
  // flags above so there's no forked code path to maintain.
  // Optional in the type so old cached responses during a rolling
  // deploy deserialize cleanly as "banner off".
  beta_unlock_active?: boolean;
}
