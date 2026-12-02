/**
 * /app/admin/kunden — Kundenübersicht + Freischaltung von Hand (2026-12).
 *
 * Erste Kunden zahlen per Rechnung der GmbH, nicht über Stripe. Hier
 * setzt ein Admin je Konto Plan + "bezahlt bis" + Notiz (z. B.
 * Rechnungsnummer) und kann den 14-Tage-Test verlängern oder beenden.
 * Jede Änderung schreibt das Backend ins Audit-Log des Kontos.
 *
 * Gleiche Doppel-Absicherung wie /admin/warteliste: das Backend
 * antwortet Nicht-Admins mit 403, die Seite zeigt zusätzlich einen
 * lokalen "Zugriff verweigert"-Hinweis.
 */
import { Fragment, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Loader2, Lock, RefreshCw, Users } from "lucide-react";
import { useAuth } from "../hooks/useAuth";
import { fetchCustomers, setManualPlan, setTrialUntil } from "../api/admin";
import { PLAN_LABELS, type AdminCustomer } from "../types/user";

const SOURCE_LABELS: Record<string, string> = {
  manual: "von Hand",
  stripe: "Stripe",
  bestand: "Bestand (vor 12/2026)",
  trial: "Test",
  free: "–",
};

function fmtDate(iso: string | null): string {
  if (!iso) return "–";
  // Reine Datumswerte (YYYY-MM-DD) nicht durch Zeitzonen verschieben.
  if (/^\d{4}-\d{2}-\d{2}$/.test(iso)) {
    const [y, m, d] = iso.split("-");
    return `${d}.${m}.${y}`;
  }
  return new Date(iso).toLocaleDateString("de-AT", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    timeZone: "Europe/Vienna",
  });
}

/** Letzter voller Test-Tag (Ende ist exklusiv gespeichert). */
function trialLastDay(iso: string | null): string {
  if (!iso) return "–";
  return fmtDate(new Date(new Date(iso).getTime() - 1).toISOString());
}

function EditRow({
  customer,
  onDone,
}: {
  customer: AdminCustomer;
  onDone: () => void;
}) {
  const [plan, setPlan] = useState<string>(customer.manual_plan ?? "pro");
  const [paidUntil, setPaidUntil] = useState<string>(
    customer.manual_paid_until ?? "",
  );
  const [note, setNote] = useState<string>(customer.manual_plan_note ?? "");
  const [trialUntil, setTrialUntilValue] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
      onDone();
    } catch (err: any) {
      const detail = err?.response?.data?.detail;
      setError(
        typeof detail === "string"
          ? detail
          : "Speichern fehlgeschlagen. Bitte Eingaben prüfen.",
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4 rounded-md border bg-muted/30 p-4 text-sm">
      <div>
        <p className="mb-2 font-medium">Freischaltung von Hand (Rechnung GmbH)</p>
        <div className="flex flex-wrap items-end gap-3">
          <label className="flex flex-col gap-1">
            <span className="text-xs text-muted-foreground">Plan</span>
            <select
              value={plan}
              onChange={(e) => setPlan(e.target.value)}
              className="rounded-md border px-2 py-1.5"
            >
              <option value="basis">Basis</option>
              <option value="pro">Pro</option>
              <option value="enterprise">Enterprise</option>
            </select>
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-xs text-muted-foreground">
              bezahlt bis (einschließlich)
            </span>
            <input
              type="date"
              value={paidUntil}
              onChange={(e) => setPaidUntil(e.target.value)}
              className="rounded-md border px-2 py-1.5"
            />
          </label>
          <label className="flex min-w-[14rem] flex-1 flex-col gap-1">
            <span className="text-xs text-muted-foreground">
              Notiz (z. B. Rechnungsnummer)
            </span>
            <input
              value={note}
              maxLength={255}
              onChange={(e) => setNote(e.target.value)}
              className="rounded-md border px-2 py-1.5"
            />
          </label>
          <button
            type="button"
            disabled={busy || !paidUntil}
            onClick={() =>
              run(() =>
                setManualPlan(customer.id, {
                  plan,
                  paid_until: paidUntil,
                  note: note || null,
                }),
              )
            }
            className="rounded-md bg-primary px-3 py-1.5 font-medium text-primary-foreground disabled:opacity-50"
          >
            Speichern
          </button>
          {customer.manual_plan && (
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                run(() =>
                  setManualPlan(customer.id, {
                    plan: null,
                    paid_until: null,
                    note: note || null,
                  }),
                )
              }
              className="rounded-md border px-3 py-1.5 font-medium hover:bg-accent disabled:opacity-50"
            >
              Freischaltung entfernen
            </button>
          )}
        </div>
      </div>

      <div>
        <p className="mb-2 font-medium">Testzeitraum</p>
        <div className="flex flex-wrap items-end gap-3">
          <label className="flex flex-col gap-1">
            <span className="text-xs text-muted-foreground">
              Test bis (einschließlich)
            </span>
            <input
              type="date"
              value={trialUntil}
              onChange={(e) => setTrialUntilValue(e.target.value)}
              className="rounded-md border px-2 py-1.5"
            />
          </label>
          <button
            type="button"
            disabled={busy || !trialUntil}
            onClick={() => run(() => setTrialUntil(customer.id, trialUntil))}
            className="rounded-md border px-3 py-1.5 font-medium hover:bg-accent disabled:opacity-50"
          >
            Test setzen
          </button>
          {customer.trial_active && (
            <button
              type="button"
              disabled={busy}
              onClick={() => run(() => setTrialUntil(customer.id, null))}
              className="rounded-md border px-3 py-1.5 font-medium hover:bg-accent disabled:opacity-50"
            >
              Test jetzt beenden
            </button>
          )}
        </div>
      </div>

      {error && <p className="text-destructive">{error}</p>}
      {busy && (
        <p className="flex items-center gap-2 text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" /> wird gespeichert …
        </p>
      )}
    </div>
  );
}

export function AdminKundenPage() {
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const [openId, setOpenId] = useState<string | null>(null);

  const q = useQuery({
    queryKey: ["admin-customers"],
    queryFn: fetchCustomers,
    enabled: !!user?.is_admin,
  });

  if (user && !user.is_admin) {
    return (
      <div className="p-6">
        <div className="flex items-start gap-3 rounded-md border border-amber-300 bg-amber-50 p-4 text-sm text-amber-900">
          <Lock className="mt-0.5 h-5 w-5 shrink-0" />
          <div>
            <p className="font-medium">Zugriff verweigert</p>
            <p className="mt-1">Diese Seite ist nur für Administratoren zugänglich.</p>
            <Link to="/app" className="mt-2 inline-flex font-medium text-primary hover:underline">
              Zurück zum Dashboard
            </Link>
          </div>
        </div>
      </div>
    );
  }

  const refresh = () =>
    queryClient.invalidateQueries({ queryKey: ["admin-customers"] });

  return (
    <div className="p-6">
      <div className="mb-6 flex items-center gap-3">
        <Users className="h-6 w-6 text-primary" />
        <h1 className="text-2xl font-bold">Kunden</h1>
        <button
          type="button"
          onClick={refresh}
          className="ml-auto inline-flex items-center gap-2 rounded-md border px-3 py-1.5 text-sm hover:bg-accent"
        >
          <RefreshCw className="h-4 w-4" /> Aktualisieren
        </button>
      </div>

      <p className="mb-4 max-w-3xl text-sm text-muted-foreground">
        Wirksamer Plan = höchster aus: Freischaltung von Hand (bis „bezahlt
        bis“ einschließlich), Stripe-Abo, Bestand (Konten vor 12/2026),
        14-Tage-Test. Sonst „Frei“. Abgelaufene Freischaltungen fallen sofort
        zurück; der Nachtlauf protokolliert das im Audit-Log.
      </p>

      {q.isLoading && (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" /> lädt …
        </p>
      )}
      {q.isError && (
        <p className="text-sm text-destructive">
          Kundenliste konnte nicht geladen werden.
        </p>
      )}

      {q.data && (
        <div className="overflow-x-auto rounded-lg border">
          <table className="w-full text-sm">
            <thead className="bg-muted/50 text-left text-xs uppercase text-muted-foreground">
              <tr>
                <th className="px-3 py-2">Konto</th>
                <th className="px-3 py-2">Plan</th>
                <th className="px-3 py-2">Quelle</th>
                <th className="px-3 py-2">bezahlt bis</th>
                <th className="px-3 py-2">Notiz</th>
                <th className="px-3 py-2">Test-Ende</th>
                <th className="px-3 py-2 text-right">Projekte</th>
                <th className="px-3 py-2" />
              </tr>
            </thead>
            <tbody>
              {q.data.map((c) => (
                <Fragment key={c.id}>
                  <tr className="border-t align-top">
                    <td className="px-3 py-2">
                      <div className="font-medium">{c.full_name}</div>
                      <div className="text-xs text-muted-foreground">
                        {c.email}
                        {c.company_name ? ` · ${c.company_name}` : ""}
                        {!c.email_verified ? " · E-Mail unbestätigt" : ""}
                        {c.is_admin ? " · Admin" : ""}
                      </div>
                      <div className="text-xs text-muted-foreground">
                        seit {fmtDate(c.created_at)}
                      </div>
                    </td>
                    <td className="px-3 py-2 font-medium">
                      {PLAN_LABELS[c.effective_plan] ?? c.effective_plan}
                    </td>
                    <td className="px-3 py-2">{SOURCE_LABELS[c.plan_source]}</td>
                    <td className="px-3 py-2">
                      {c.manual_paid_until ? (
                        <span className={c.manual_active ? "" : "text-destructive"}>
                          {fmtDate(c.manual_paid_until)}
                          {!c.manual_active ? " (abgelaufen)" : ""}
                        </span>
                      ) : (
                        "–"
                      )}
                    </td>
                    <td className="px-3 py-2 text-xs">{c.manual_plan_note ?? "–"}</td>
                    <td className="px-3 py-2">
                      {c.trial_ends_at ? (
                        <span className={c.trial_active ? "" : "text-muted-foreground"}>
                          {trialLastDay(c.trial_ends_at)}
                          {!c.trial_active ? " (vorbei)" : ""}
                        </span>
                      ) : (
                        "–"
                      )}
                    </td>
                    <td className="px-3 py-2 text-right">{c.project_count}</td>
                    <td className="px-3 py-2 text-right">
                      <button
                        type="button"
                        onClick={() => setOpenId(openId === c.id ? null : c.id)}
                        className="rounded-md border px-2 py-1 text-xs hover:bg-accent"
                      >
                        {openId === c.id ? "Schließen" : "Bearbeiten"}
                      </button>
                    </td>
                  </tr>
                  {openId === c.id && (
                    <tr className="border-t">
                      <td colSpan={8} className="px-3 py-3">
                        <EditRow
                          customer={c}
                          onDone={() => {
                            refresh();
                          }}
                        />
                      </td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
