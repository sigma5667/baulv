import { Link } from "react-router-dom";
import { Clock } from "lucide-react";
import { useAuth } from "../hooks/useAuth";

/**
 * 2026-12 — Hinweis zum 14-Tage-Test.
 *
 * * Test läuft:   "Ihr Testzeitraum endet am 16.12.2026 …"
 * * Test vorbei, kein bezahlter Plan: "Ihr Testzeitraum ist am … beendet"
 *
 * Solange der Beta-Modus alles freischaltet, bleibt der Hinweis aus —
 * sonst stünde dort ein Enddatum, nach dem sich nichts ändert.
 */
function formatDate(iso: string): string {
  return new Date(iso).toLocaleDateString("de-AT", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    timeZone: "Europe/Vienna",
  });
}

export function TrialBanner() {
  const { user, features } = useAuth();
  if (!user || !features || features.beta_unlock_active) return null;
  if (!user.trial_ends_at) return null;

  // Ende ist exklusiv gespeichert (z. B. 16.12. 00:00) → letzter
  // voller Tag ist eine Millisekunde davor.
  const lastDay = formatDate(
    new Date(new Date(user.trial_ends_at).getTime() - 1).toISOString(),
  );

  if (user.plan_source === "trial") {
    return (
      <div className="border-b border-sky-200 bg-sky-50 text-sky-900">
        <div className="flex flex-wrap items-center gap-3 px-6 py-2 text-sm">
          <Clock className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span className="flex-1">
            Testzeitraum mit vollem Zugang – endet am{" "}
            <strong>{lastDay}</strong>. Danach stehen KI-Funktionen und
            Excel-Export nur mit einem Abonnement zur Verfügung; Ihre
            Projekte bleiben erhalten.
          </span>
          <Link
            to="/app/subscription"
            className="rounded-md border border-sky-300 bg-white px-3 py-1 text-xs font-medium hover:bg-sky-100"
          >
            Abonnement
          </Link>
        </div>
      </div>
    );
  }

  if (user.plan_source === "free") {
    return (
      <div className="border-b border-amber-200 bg-amber-50 text-amber-900">
        <div className="flex flex-wrap items-center gap-3 px-6 py-2 text-sm">
          <Clock className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span className="flex-1">
            Ihr Testzeitraum ist am <strong>{lastDay}</strong> beendet. Ihre
            Projekte bleiben erhalten; für KI-Funktionen und Excel-Export
            brauchen Sie ein Abonnement.
          </span>
          <Link
            to="/app/subscription"
            className="rounded-md border border-amber-300 bg-white px-3 py-1 text-xs font-medium hover:bg-amber-100"
          >
            Abonnement
          </Link>
        </div>
      </div>
    );
  }
  return null;
}
