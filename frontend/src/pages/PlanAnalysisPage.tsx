import { useEffect, useMemo, useRef, useState, useCallback } from "react";
import { looksLikeUnmarkedStaircase, factorReason } from "../lib/wallFactor";
import { useParams, Link } from "react-router-dom";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Upload,
  FileText,
  Loader2,
  CheckCircle,
  AlertCircle,
  ArrowLeft,
  Search,
  Sparkles,
  Clock,
  Lock,
  Info,
  Plus,
  Ruler,
  Calculator,
  Building2,
  Trash2,
  Filter,
  X as XIcon,
} from "lucide-react";
import {
  fetchPlans,
  uploadPlan,
  analyzePlan,
  waitForAnalysis,
  fetchAnalysisStatus,
  type AnalysisProgressInfo,
  deletePlan,
  fetchPlanDeletionPreview,
  type PlanDeletionResult,
} from "../api/plans";
import {
  fetchProjectRooms,
  updateRoom,
  deleteRoom,
  createRoom,
  bulkCalculateWalls,
} from "../api/rooms";
// v24.4.4 — LV-Liste für die "LV-Sync veraltet"-Pille. Ein leeres
// Array bedeutet "noch kein LV im Projekt"; der Pille-Text wechselt
// dann von "Zum LV gehen" auf "Jetzt LV erstellen".
import { fetchProjectLVs } from "../api/lv";
import {
  useAbrechnungsregeln,
  fmtFaktor,
  fmtFlaeche,
  fmtMeter,
} from "../api/abrechnungsregeln";
import { useAuth } from "../hooks/useAuth";
import {
  normalizeError,
  isUpgradeRequired,
  type NormalizedError,
} from "../lib/errors";
import { InlineNumericEdit } from "../components/room/InlineNumericEdit";
import {
  FloorCoveringSelect,
  floorCoveringLabel,
  COVERING_OPTIONS,
} from "../components/room/FloorCoveringSelect";
import { perimeterAnnotation } from "../lib/roomHints";
import { pushDiagnostic } from "../lib/diagnostics";
import { useToast } from "../components/Toast";
import type { Plan, PlanType } from "../types/plan";
import {
  PLAN_TYPE_DESCRIPTIONS,
  PLAN_TYPE_LABELS,
  normalisePlanType,
} from "../types/plan";
import type { Room } from "../types/room";

// Kept in sync with backend config.max_plan_file_mb / max_plan_pages —
// we pre-validate on the client so obviously-wrong uploads don't
// consume backend resources and so the user gets feedback instantly.
const MAX_FILE_MB = 25;
const MAX_PAGES = 20;

// The exact German rejection copy for non-PDF uploads. Pinned here so
// the top banner, the inline row error, and the backend's 400 detail
// all say the same thing; any change here should mirror NOT_A_PDF in
// backend/app/api/plans.py.
const NOT_A_PDF_MSG =
  "Nur PDF-Dateien sind erlaubt. Bitte konvertieren Sie Ihr Bild in eine PDF oder verwenden Sie einen Bauplan im PDF-Format.";

/**
 * Return true iff ``file`` begins with the ``%PDF-`` magic bytes.
 *
 * The extension check is necessary but not sufficient — a user can
 * rename ``image.png`` to ``image.pdf`` and the browser will happily
 * hand us the bytes. Reading the file header is the authoritative
 * answer and matches what the backend does with ``file.file.read(8)``.
 */
async function isRealPdf(file: File): Promise<boolean> {
  try {
    const buf = await file.slice(0, 8).arrayBuffer();
    const bytes = new Uint8Array(buf);
    // "%PDF-" = 0x25 0x50 0x44 0x46 0x2D
    return (
      bytes.length >= 5 &&
      bytes[0] === 0x25 &&
      bytes[1] === 0x50 &&
      bytes[2] === 0x44 &&
      bytes[3] === 0x46 &&
      bytes[4] === 0x2d
    );
  } catch {
    // If we can't read the file (very large, permissions weirdness),
    // let the backend be the final judge rather than silently blocking.
    return true;
  }
}

export function PlanAnalysisPage() {
  const { id: projectId } = useParams<{ id: string }>();
  const queryClient = useQueryClient();
  const { hasFeature } = useAuth();
  const canAnalyze = hasFeature("ai_plan_analysis");

  const [uploadError, setUploadError] = useState<NormalizedError | null>(null);
  const [analyzeError, setAnalyzeError] = useState<NormalizedError | null>(
    null
  );
  // Map of ``planId -> last-error-message`` so a failed analysis stays
  // visible inline on the row even if the top banner is dismissed or
  // the user scrolls. This is the primary defense against "analyze
  // button appears to do nothing" — an error here is always rendered
  // next to the button that caused it.
  const [rowErrors, setRowErrors] = useState<Record<string, string>>({});
  const [analyzeSummary, setAnalyzeSummary] = useState<null | {
    pages_analyzed: number;
    rooms_extracted: number;
    page_errors: string[];
    /** v24.2 — Schnitt-mode discriminator. When ``"schnitt"`` the
     *  success banner switches from "Räume extrahiert" to
     *  "Höhen aktualisiert" wording and renders the X-of-Y match
     *  ratio. Defaults to ``"grundriss"`` for legacy /unknown. */
    mode: "grundriss" | "schnitt";
    heights_matched?: number;
    rooms_in_project?: number;
  }>(null);

  // Plan deletion state — when set, the confirmation dialog opens.
  // Cleared on close or after a successful delete. The dialog
  // component owns the preview-fetch and the actual delete mutation;
  // we just gate its visibility from here.
  const [deletingPlan, setDeletingPlan] = useState<Plan | null>(null);
  const [deleteResult, setDeleteResult] = useState<
    | (PlanDeletionResult & { filename: string })
    | null
  >(null);

  // Ref on the top-of-page alert region so we can scroll errors into
  // view the moment they appear. Users reported analyze failures
  // seeming to "do nothing" — one cause is the error rendering above
  // the fold; auto-scroll fixes it.
  const alertAnchorRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (uploadError || analyzeError) {
      alertAnchorRef.current?.scrollIntoView({
        behavior: "smooth",
        block: "start",
      });
    }
  }, [uploadError, analyzeError]);

  const { data: plans = [] } = useQuery({
    queryKey: ["plans", projectId],
    queryFn: () => fetchPlans(projectId!),
    enabled: !!projectId,
  });

  // v24.0 — Plan-filter for the rooms view. ``null`` = "Alle Pläne",
  // a UUID = "nur dieser Plan". Setting it from a plan-card click
  // (see PlanRow below) or from the filter dropdown above the
  // tables. Persisted into the React Query cache key so different
  // selections keep their results independently — switching back
  // to "all" doesn't burn a refetch when we already had it.
  const [selectedPlanId, setSelectedPlanId] = useState<string | null>(null);

  // v24.1 — Plan-Typ for the next upload. Toggle UI sits above the
  // dropzone; the value rides through the upload mutation as a
  // query-param. Default is ``grundriss`` because that's the
  // overwhelming majority of uploads.
  const [pendingPlanType, setPendingPlanType] = useState<PlanType>(
    "grundriss",
  );

  const { data: rooms = [] } = useQuery({
    queryKey: ["rooms", projectId, selectedPlanId],
    queryFn: () =>
      fetchProjectRooms(
        projectId!,
        selectedPlanId ? { planId: selectedPlanId } : undefined,
      ),
    enabled: !!projectId,
  });

  // v24.4.4 — LV-Liste für die "LV-Sync veraltet"-Pille in der
  // Wandberechnungs-Tabelle. Wir brauchen lediglich "gibt es ≥1 LV in
  // diesem Projekt?" um zwischen den zwei Pille-Varianten ("Zum LV
  // gehen" vs. "Jetzt LV erstellen") zu entscheiden. ``placeholderData``
  // hält das Vorgänger-Resultat während eines Refetch sichtbar, damit
  // die Pille nicht zwischen den Varianten flackert.
  const { data: lvs = [], isLoading: isLoadingLvs } = useQuery({
    queryKey: ["lvs", projectId],
    queryFn: () => fetchProjectLVs(projectId!),
    enabled: !!projectId,
  });
  const hasLvs = lvs.length > 0;

  // v24.4.4 — Shared filter "Nur aktive Räume zeigen". Lebt am Page-
  // Level statt in einer Tabelle, damit der Toggle gleichzeitig die
  // obere "Extrahierte Räume"-Tabelle UND die untere Wandberechnungs-
  // Tabelle filtert. Default: aus (alle Räume sichtbar) — inaktive
  // Räume bleiben mit dem ausgegrauten / durchgestrichenen Visual-Cue
  // in beiden Tabellen präsent, sodass der User sie nicht aus den
  // Augen verliert.
  const [showOnlyActive, setShowOnlyActive] = useState(false);

  // Plan-id → Plan lookup map for the "Plan"-Spalte the aggregation
  // tables show when no filter is active. Cheap to memoise; recomputes
  // only when the plans list mutates.
  const plansById = useMemo(
    () => new Map(plans.map((p) => [p.id, p])),
    [plans],
  );

  // Selected plan as the convenience reference for the filter banner.
  const selectedPlan = selectedPlanId ? plansById.get(selectedPlanId) ?? null : null;

  const uploadMutation = useMutation({
    // v24.1 — pass the user-selected ``pendingPlanType`` so the
    // backend persists Grundriss / Schnitt / Lageplan correctly.
    // Read on each mutate call (not captured at hook-creation
    // time) so a quick toggle-then-drop sequence picks up the
    // latest value.
    mutationFn: (file: File) =>
      uploadPlan(projectId!, file, pendingPlanType),
    onSuccess: () => {
      setUploadError(null);
      queryClient.invalidateQueries({ queryKey: ["plans", projectId] });
    },
    onError: (e) => setUploadError(normalizeError(e)),
  });

  // 2026-11 — Analyse läuft als Hintergrund-Job; hier landet der
  // Seitenfortschritt aus dem Status-Polling.
  const [analyzeProgress, setAnalyzeProgress] =
    useState<AnalysisProgressInfo | null>(null);
  // Plan-IDs, deren laufenden Job wir nur weiter abfragen (nach
  // Neuladen der Seite), statt eine neue Analyse zu starten.
  const resumeRef = useRef<Set<string>>(new Set());
  const resumeTriedRef = useRef<Set<string>>(new Set());

  const analyzeMutation = useMutation({
    mutationFn: (planId: string) => {
      // eslint-disable-next-line no-console
      console.info("[analyze] mutation starting", { planId });
      setAnalyzeProgress(null);
      // Selbst gestartete Läufe nie zusätzlich "wieder aufnehmen",
      // auch wenn der Plan-Cache noch kurz "processing" zeigt.
      resumeTriedRef.current.add(planId);
      if (resumeRef.current.delete(planId)) {
        return waitForAnalysis(planId, setAnalyzeProgress);
      }
      return analyzePlan(planId, setAnalyzeProgress);
    },
    onSuccess: (result, planId) => {
      // eslint-disable-next-line no-console
      console.info("[analyze] success", { planId, result });
      try {
        setAnalyzeError(null);
        setRowErrors((prev) => {
          const next = { ...prev };
          delete next[planId];
          return next;
        });
        // v24.2 — Discriminate Schnitt vs Grundriss results.
        // The backend's Schnitt-path is the only one that returns
        // ``heights_matched`` (numeric, possibly 0); Grundriss runs
        // omit it entirely. Falling back on ``plan.plan_type`` from
        // the cached list is the safety net for "result is missing
        // the field for some reason" — better wrong copy than
        // no toast.
        const plan = plansById.get(planId);
        const isSchnittRun =
          result.heights_matched !== undefined ||
          normalisePlanType(plan?.plan_type) === "schnitt";
        setAnalyzeSummary({
          pages_analyzed: result.pages_analyzed ?? 0,
          rooms_extracted: result.rooms_extracted ?? 0,
          page_errors: result.page_errors ?? [],
          mode: isSchnittRun ? "schnitt" : "grundriss",
          heights_matched: result.heights_matched,
          rooms_in_project: result.rooms_in_project,
        });
        queryClient.invalidateQueries({ queryKey: ["plans", projectId] });
        queryClient.invalidateQueries({ queryKey: ["rooms", projectId] });
      } catch (cbErr) {
        // If React state updates themselves throw (rare but possible
        // in production with stale closures or broken refs), surface
        // it via the diagnostic overlay so the user sees *something*.
        pushDiagnostic(
          "manual",
          "Fehler beim Verarbeiten des Analyse-Ergebnisses: " +
            (cbErr instanceof Error ? cbErr.message : String(cbErr)),
          cbErr instanceof Error ? cbErr.stack : undefined
        );
      }
    },
    onError: (e, planId) => {
      // eslint-disable-next-line no-console
      console.error("[analyze] error", { planId, error: e });
      try {
        const normalized = normalizeError(e);
        setAnalyzeError(normalized);
        setRowErrors((prev) => ({ ...prev, [planId]: normalized.message }));
        // Even on error, refresh plan status so it shows "failed" icon.
        queryClient.invalidateQueries({ queryKey: ["plans", projectId] });
      } catch (cbErr) {
        // Last-ditch fallback — if our own error handler throws, push
        // to the overlay. If even THAT fails, log to the console.
        try {
          pushDiagnostic(
            "manual",
            "KI-Analyse fehlgeschlagen (Handler-Fehler): " +
              (cbErr instanceof Error ? cbErr.message : String(cbErr)),
            cbErr instanceof Error ? cbErr.stack : undefined
          );
        } catch {
          // eslint-disable-next-line no-console
          console.error("[analyze] onError handler itself failed", cbErr, e);
        }
      }
    },
  });

  // v23.7 (Bug 1) — duplicate-upload guard. The drag-and-drop API can
  // emit multiple drop events for the same gesture on some browsers
  // (a fast double-drop, or a parent + nested DOM dropzone both
  // catching the same DataTransfer); without a lock, every event
  // fires a separate POST /plans and the file lands twice in the
  // list. ``useRef`` rather than state because a state-driven check
  // would race against the React batched update — by the time the
  // second event handler reads ``uploading``, the setState from the
  // first handler hasn't flushed yet, both pass the guard, both
  // upload. A ref's writes are synchronous so the second handler
  // sees the lock immediately. The lock releases on settled (success
  // or error) via the mutation's lifecycle.
  const uploadLockRef = useRef(false);

  // 2026-11 — Seite neu geladen, während auf dem Server noch eine
  // Analyse läuft: Fortschritt wieder anzeigen und auf das Ergebnis
  // warten. Pro Plan nur einmal versuchen (kein Endlos-Kreislauf);
  // ein toter Job kommt vom Server als "fehlgeschlagen" zurück.
  useEffect(() => {
    if (analyzeMutation.isPending) return;
    const running = plans.find(
      (p) =>
        p.analysis_status === "processing" &&
        !resumeTriedRef.current.has(p.id),
    );
    if (!running) return;
    resumeTriedRef.current.add(running.id);
    resumeRef.current.add(running.id);
    analyzeMutation.mutate(running.id);
  }, [plans, analyzeMutation]);

  const validateAndUpload = useCallback(
    async (files: File[]) => {
      // Fast bail-out: another upload is already in flight. Surfaces
      // a German hint so the user understands why the second drop
      // didn't take, but does NOT clear the existing upload state.
      if (uploadLockRef.current) {
        setUploadError({
          status: null,
          message:
            "Ein Upload läuft bereits. Bitte warten Sie, bis der erste " +
            "Plan hochgeladen ist, bevor Sie den nächsten anhängen.",
        });
        return;
      }
      setUploadError(null);
      for (const file of files) {
        // Fast extension check first (no async cost).
        if (!file.name.toLowerCase().endsWith(".pdf")) {
          setUploadError({ status: null, message: NOT_A_PDF_MSG });
          continue;
        }
        // Size check before reading the header (cheap; size is already
        // populated by the browser for any File).
        if (file.size > MAX_FILE_MB * 1024 * 1024) {
          const mb = Math.round(file.size / (1024 * 1024));
          setUploadError({
            status: null,
            message: `"${file.name}" ist ${mb} MB groß — maximal ${MAX_FILE_MB} MB pro Plan erlaubt.`,
          });
          continue;
        }
        // Magic-byte check: catches image.png renamed to image.pdf.
        const pdfOk = await isRealPdf(file);
        if (!pdfOk) {
          setUploadError({ status: null, message: NOT_A_PDF_MSG });
          continue;
        }
        // Lock. Released by the effect below when ``isPending`` flips
        // back to false (covers both success and error paths).
        uploadLockRef.current = true;
        uploadMutation.mutate(file);
      }
    },
    [uploadMutation]
  );

  // Release the upload-lock ref whenever the mutation settles. A
  // standalone effect (rather than wiring this into onSuccess /
  // onError) ensures the lock release runs after React has applied
  // the mutation state — preventing a "settled but lock still set"
  // window where the user couldn't drop a follow-up file.
  useEffect(() => {
    if (!uploadMutation.isPending && uploadLockRef.current) {
      uploadLockRef.current = false;
    }
  }, [uploadMutation.isPending]);

  const handleDrop = useCallback(
    (e: React.DragEvent) => {
      e.preventDefault();
      // Stop propagation as well — defence in depth against a parent
      // dropzone (if anything ever wraps PlanAnalysisPage) re-firing
      // the same drop. Without this we've seen browsers emit two
      // separate dropEvents for one gesture in tester logs.
      e.stopPropagation();
      void validateAndUpload(Array.from(e.dataTransfer.files));
    },
    [validateAndUpload]
  );

  const handleFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    void validateAndUpload(Array.from(e.target.files ?? []));
    // Reset so re-selecting the same file re-fires change.
    e.target.value = "";
  };

  const startAnalyze = (planId: string) => {
    // eslint-disable-next-line no-console
    console.info("[analyze] button clicked", {
      planId,
      canAnalyze,
      mutationPending: analyzeMutation.isPending,
    });
    setAnalyzeError(null);
    setAnalyzeSummary(null);
    setRowErrors((prev) => {
      const next = { ...prev };
      delete next[planId];
      return next;
    });
    analyzeMutation.mutate(planId);
  };

  return (
    <div className="p-6">
      <Link
        to={`/app/projects/${projectId}`}
        className="mb-4 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="h-4 w-4" />
        Zum Projekt
      </Link>

      <h1 className="mb-2 text-2xl font-bold">Plananalyse</h1>
      <p className="mb-6 text-sm text-muted-foreground">
        Laden Sie Ihre Grundriss-PDFs hoch und extrahieren Sie Räume,
        Flächen und Öffnungen automatisch per KI.
      </p>

      {/* Scroll anchor — any error banner below lives in this region
          and we scroll here when one appears. */}
      <div ref={alertAnchorRef} />

      {/* v24.1 / v24.2 — Plan-Typ-Wahl vor dem Upload. Drei
          Toggle-Buttons (Grundriss / Schnitt / Lageplan) bestimmen
          wie der Plan serverseitig weiterverarbeitet wird:
            - Grundriss: KI-Plananalyse extrahiert Räume
            - Schnitt: Vision-Höhen-Extraktion schreibt height_m
              auf passende Räume (v24.2)
            - Lageplan: nur Speicherung, keine Analyse
          Der State bleibt zwischen Uploads stehen — wer mehrere
          Schnitte hochlädt, muss den Toggle nur einmal flippen. */}
      <PlanTypeToggle
        value={pendingPlanType}
        onChange={setPendingPlanType}
        disabled={uploadMutation.isPending}
      />

      {/* Upload area
          v23.7 (Bug 1): the dropzone visually grays out and stops
          accepting drops while an upload is in flight. The
          ``handleDrop`` handler still runs (so we can show the
          German "Upload läuft" error if the user insists), but the
          ``aria-disabled`` + ``cursor-not-allowed`` styling makes
          the state unmistakable. The file picker label is also
          disabled — clicking it during upload would otherwise
          re-fire the same gesture path. */}
      <div
        onDragOver={(e) => e.preventDefault()}
        onDrop={handleDrop}
        aria-disabled={uploadMutation.isPending}
        className={`mb-4 rounded-lg border-2 border-dashed p-8 text-center transition-colors ${
          uploadMutation.isPending
            ? "cursor-not-allowed border-primary/50 bg-primary/5"
            : "border-border hover:border-primary/50"
        }`}
      >
        <Upload
          className={`mx-auto h-10 w-10 ${
            uploadMutation.isPending
              ? "text-primary/40"
              : "text-muted-foreground/50"
          }`}
        />
        <p className="mt-2 text-sm text-muted-foreground">
          PDF-Baupläne hierher ziehen oder{" "}
          {uploadMutation.isPending ? (
            <span className="text-muted-foreground/50">Datei auswählen</span>
          ) : (
            <label className="cursor-pointer text-primary hover:underline">
              Datei auswählen
              <input
                type="file"
                accept="application/pdf,.pdf"
                multiple
                onChange={handleFileSelect}
                className="hidden"
              />
            </label>
          )}
        </p>
        <p className="mt-2 inline-flex items-center gap-1.5 rounded-full bg-muted px-3 py-1 text-xs text-muted-foreground">
          <Info className="h-3 w-3" />
          Nur PDF-Dateien (max. {MAX_FILE_MB} MB, max. {MAX_PAGES} Seiten)
        </p>
        {uploadMutation.isPending && (
          <div
            className="mt-3 flex items-center justify-center gap-2 text-sm font-medium text-primary"
            role="status"
            aria-live="polite"
          >
            <Loader2 className="h-4 w-4 animate-spin" />
            Upload läuft… bitte warten
          </div>
        )}
      </div>

      {uploadError && (
        <ErrorBanner
          title="Upload fehlgeschlagen"
          err={uploadError}
          onDismiss={() => setUploadError(null)}
        />
      )}

      {/* Analysis progress panel — only while analysis is running */}
      {analyzeMutation.isPending && (
        <AnalysisProgress progress={analyzeProgress} />
      )}

      {analyzeError && (
        <AnalysisErrorBanner
          err={analyzeError}
          onDismiss={() => setAnalyzeError(null)}
        />
      )}

      {analyzeSummary && !analyzeMutation.isPending && (
        <div className="mb-6 flex items-start gap-3 rounded-md border border-green-200 bg-green-50 p-4">
          <CheckCircle className="mt-0.5 h-5 w-5 shrink-0 text-green-600" />
          <div className="flex-1 text-sm">
            <p className="font-medium text-green-900">
              {analyzeSummary.mode === "schnitt" ? (
                <>
                  {/* v24.2 — Schnitt success copy. "X von Y Räumen"
                      is the headline number; the rest gives context
                      so the user understands a sub-total isn't a
                      failure (manual edit fills the rest). */}
                  Höhen-Extraktion abgeschlossen —{" "}
                  {analyzeSummary.heights_matched ?? 0} von{" "}
                  {analyzeSummary.rooms_in_project ?? 0}{" "}
                  {(analyzeSummary.rooms_in_project ?? 0) === 1
                    ? "Raum"
                    : "Räumen"}{" "}
                  aktualisiert.
                  {(analyzeSummary.heights_matched ?? 0) <
                    (analyzeSummary.rooms_in_project ?? 0) && (
                    <span className="ml-1 font-normal">
                      Restliche Höhen können Sie direkt in der
                      Wandflächen-Tabelle nachpflegen.
                    </span>
                  )}
                </>
              ) : (
                <>
                  Analyse abgeschlossen —{" "}
                  {analyzeSummary.rooms_extracted} Räume aus{" "}
                  {analyzeSummary.pages_analyzed}{" "}
                  {analyzeSummary.pages_analyzed === 1 ? "Seite" : "Seiten"}{" "}
                  extrahiert.
                </>
              )}
            </p>
            {analyzeSummary.page_errors.length > 0 && (
              <details className="mt-1 text-green-800">
                <summary className="cursor-pointer">
                  {analyzeSummary.page_errors.length} Seite
                  {analyzeSummary.page_errors.length === 1 ? "" : "n"} mit
                  Warnungen
                </summary>
                <ul className="mt-1 list-inside list-disc">
                  {analyzeSummary.page_errors.map((err, i) => (
                    <li key={i}>{err}</li>
                  ))}
                </ul>
              </details>
            )}
          </div>
        </div>
      )}

      {/* Plans list */}
      {plans.length > 0 && (
        <div className="mb-8">
          <h2 className="mb-3 text-lg font-semibold">Hochgeladene Pläne</h2>
          <div className="space-y-2">
            {plans.map((plan) => (
              <PlanRow
                key={plan.id}
                plan={plan}
                canAnalyze={canAnalyze}
                onAnalyze={() => startAnalyze(plan.id)}
                isAnalyzing={
                  analyzeMutation.isPending &&
                  analyzeMutation.variables === plan.id
                }
                rowError={rowErrors[plan.id] ?? null}
                onDismissRowError={() =>
                  setRowErrors((prev) => {
                    const next = { ...prev };
                    delete next[plan.id];
                    return next;
                  })
                }
                onDelete={() => setDeletingPlan(plan)}
                isFiltered={selectedPlanId === plan.id}
                onFilterToRooms={() => setSelectedPlanId(plan.id)}
              />
            ))}
          </div>
        </div>
      )}

      {/* v24.0 — Plan-Filter banner. Shown only when there's more
          than one plan (single-plan projects don't need the filter
          UI; their rooms are already implicitly per-plan). The
          banner is the canonical filter UI; PlanRow's "Räume
          dieses Plans anzeigen" button just sets the same state. */}
      {plans.length > 1 && rooms.length > 0 && (
        <PlanFilterBanner
          plans={plans}
          selectedPlanId={selectedPlanId}
          selectedPlan={selectedPlan}
          onChange={setSelectedPlanId}
        />
      )}

      {/* Empty-state: no rooms yet. Points the user to the manual
          structure editor as an alternative to the PDF-analysis path
          — a tester without a Bauplan-PDF has no other way to get
          rooms into the project. */}
      {rooms.length === 0 && !analyzeMutation.isPending && (
        <div className="mb-8 rounded-lg border border-dashed bg-muted/20 p-6">
          <div className="flex flex-wrap items-start gap-3">
            <div className="rounded-lg bg-blue-50 p-2.5">
              <Building2 className="h-5 w-5 text-blue-600" />
            </div>
            <div className="flex-1">
              <h3 className="font-medium">Noch keine Räume im Projekt</h3>
              <p className="mt-1 text-sm text-muted-foreground">
                Laden Sie oben einen Bauplan als PDF hoch und starten Sie die
                KI-Analyse, oder legen Sie die Gebäudestruktur manuell an.
              </p>
              <Link
                to={`/app/projects/${projectId}/structure`}
                className="mt-3 inline-flex items-center gap-1.5 rounded-md border border-primary bg-card px-3 py-1.5 text-sm font-medium text-primary hover:bg-primary/5"
              >
                <Plus className="h-3.5 w-3.5" />
                Gebäudestruktur manuell anlegen
              </Link>
            </div>
          </div>
        </div>
      )}

      {/* Extracted rooms table.
       *
       * v24.4.3 — Header-Counter zeigt "X aktive Räume" und (falls
       * ausgenommene existieren) zusätzlich "Y ausgenommen" als
       * dezenter Sub-Counter. Wenn alle Räume aktiv sind, fällt der
       * Sub-Counter weg und das Label bleibt schlank.
       */}
      {rooms.length > 0 && (() => {
        const activeCount = rooms.filter((r) => r.is_active).length;
        const inactive = rooms.length - activeCount;
        const baseLabel = selectedPlan
          ? `Räume aus „${selectedPlan.filename}"`
          : "Extrahierte Räume";
        return (
          <div className="mb-8">
            {/* v24.4.4 — Header-Zeile als Flex-Row: Titel links,
                Filter-Button rechts. Der Filter steht hier (statt
                in der Wandberechnungs-Tabelle wie pre-v24.4.4),
                weil er beide Tabellen synchron filtert — die obere
                "Extrahierte Räume" UND die untere "Wandberechnung".
                Position oben macht den Toggle entdeckbar und macht
                klar dass er global wirkt. */}
            <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
              <h2 className="text-lg font-semibold">
                {baseLabel}{" "}
                <span className="text-base font-normal text-muted-foreground">
                  ({activeCount} aktiv
                  {inactive > 0 && (
                    <>
                      {" · "}
                      <span className="text-amber-700">
                        {inactive} ausgenommen
                      </span>
                    </>
                  )}
                  )
                </span>
              </h2>
              <button
                type="button"
                onClick={() => setShowOnlyActive((s) => !s)}
                className={`flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs font-medium ${
                  showOnlyActive
                    ? "border-primary bg-primary/10 text-primary"
                    : "border-input hover:bg-accent"
                }`}
                title={
                  showOnlyActive
                    ? "Filter aktiv — zurzeit werden nur aktive Räume in beiden Tabellen gezeigt. Klicken um alle (auch inaktive) wieder einzublenden."
                    : "Inaktive Räume in beiden Tabellen ausblenden (Übersicht + Wandberechnung)"
                }
              >
                <Filter className="h-3.5 w-3.5" />
                {showOnlyActive
                  ? `Nur aktive (${activeCount})`
                  : "Nur aktive zeigen"}
              </button>
            </div>
            {/* KI-Verordnung Art. 50 / Transparenz — immer sichtbar,
                sobald KI-ermittelte Werte angezeigt werden. */}
            {rooms.some((r) => r.source === "ai") && (
            <p
              role="note"
              className="mb-3 flex items-start gap-2 rounded-md border border-sky-200 bg-sky-50 px-3 py-2 text-xs text-sky-900"
            >
              <Sparkles className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>
                Diese Werte wurden von einem KI-System aus dem Plan
                ermittelt und können Fehler enthalten. Bitte Flächen,
                Höhen und Öffnungen vor der Verwendung im LV prüfen.
              </span>
            </p>
            )}
            <RoomTable
              rooms={rooms}
              projectId={projectId!}
              plansById={plansById}
              showPlanColumn={selectedPlanId === null && plans.length > 1}
              showOnlyActive={showOnlyActive}
            />
          </div>
        );
      })()}

      {/* Wall-area calculation — runs on the same rooms table but shows
          the numbers that will flow into paint/wallpaper/tiles/plaster
          LV positions. Separate section so the user can eyeball the
          gross/net values and confirm before the LV pulls them. */}
      {rooms.length > 0 && (
        <div>
          <h2 className="mb-1 text-lg font-semibold">Wandberechnung</h2>
          <WandRegelText />
          <WallCalculationTable
            rooms={rooms}
            projectId={projectId!}
            plansById={plansById}
            showPlanColumn={selectedPlanId === null && plans.length > 1}
            showOnlyActive={showOnlyActive}
            hasLvs={hasLvs}
            isLoadingLvs={isLoadingLvs}
          />
        </div>
      )}

      {/* Plan deletion — confirmation dialog and post-delete toast.
          Dialog opens when ``deletingPlan`` is set (from the trash
          button on a PlanRow). On success we clear the dialog,
          surface a green banner with the precise counts, and
          invalidate the plans + rooms queries so the UI redraws
          with the row gone. */}
      {deletingPlan && (
        <PlanDeleteDialog
          plan={deletingPlan}
          onClose={() => setDeletingPlan(null)}
          onDeleted={(result) => {
            setDeleteResult({ ...result, filename: deletingPlan.filename });
            setDeletingPlan(null);
            queryClient.invalidateQueries({ queryKey: ["plans", projectId] });
            queryClient.invalidateQueries({
              queryKey: ["rooms", projectId],
            });
            queryClient.invalidateQueries({
              queryKey: ["structure", projectId],
            });
          }}
        />
      )}

      {deleteResult && (
        <div
          role="status"
          className="fixed bottom-4 right-4 z-40 max-w-sm rounded-lg border border-green-300 bg-green-50 p-3 shadow-lg"
        >
          <div className="flex items-start gap-2">
            <CheckCircle className="mt-0.5 h-4 w-4 shrink-0 text-green-700" />
            <div className="flex-1 text-sm">
              <p className="font-medium text-green-900">
                Plan „{deleteResult.filename}" gelöscht.
              </p>
              {deleteResult.delete_rooms ? (
                <p className="mt-0.5 text-xs text-green-800">
                  {deleteResult.rooms_deleted} Raum/Räume,{" "}
                  {deleteResult.openings_deleted} Öffnung(en),{" "}
                  {deleteResult.proofs_deleted} Berechnungsnachweis(e)
                  mitgelöscht.
                </p>
              ) : (
                <p className="mt-0.5 text-xs text-green-800">
                  Verknüpfte Räume bleiben erhalten (ohne Plan-
                  Verbindung).
                </p>
              )}
              {!deleteResult.file_unlinked && (
                <p className="mt-0.5 text-xs text-amber-800">
                  Hinweis: PDF-Datei auf dem Server konnte nicht
                  entfernt werden — der Eintrag in der Datenbank ist
                  dennoch weg.
                </p>
              )}
            </div>
            <button
              type="button"
              onClick={() => setDeleteResult(null)}
              className="text-xs text-green-900 hover:underline"
              aria-label="Hinweis schließen"
            >
              ×
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Error banners
// ---------------------------------------------------------------------------

function ErrorBanner({
  title,
  err,
  onDismiss,
}: {
  title: string;
  err: NormalizedError;
  onDismiss?: () => void;
}) {
  return (
    <div
      role="alert"
      className="mb-6 flex items-start gap-3 rounded-md border border-destructive/30 bg-destructive/5 p-4"
    >
      <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-destructive" />
      <div className="flex-1 text-sm">
        <p className="font-medium text-destructive">{title}</p>
        <p className="mt-0.5 text-destructive/90">{err.message}</p>
      </div>
      {onDismiss && (
        <button
          type="button"
          onClick={onDismiss}
          className="text-xs text-destructive hover:underline"
        >
          Schließen
        </button>
      )}
    </div>
  );
}

/**
 * Analysis-specific error banner. Handles the 403 "upgrade required"
 * case with a dedicated CTA instead of just showing the raw message.
 */
function AnalysisErrorBanner({
  err,
  onDismiss,
}: {
  err: NormalizedError;
  onDismiss: () => void;
}) {
  if (isUpgradeRequired(err)) {
    return (
      <div
        role="alert"
        className="mb-6 flex items-start gap-3 rounded-md border border-amber-300 bg-amber-50 p-4"
      >
        <Lock className="mt-0.5 h-5 w-5 shrink-0 text-amber-600" />
        <div className="flex-1 text-sm">
          <p className="font-medium text-amber-900">Upgrade erforderlich</p>
          <p className="mt-0.5 text-amber-800">{err.message}</p>
          <Link
            to="/app/subscription"
            className="mt-2 inline-flex items-center gap-1.5 rounded-md bg-amber-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-700"
          >
            <Sparkles className="h-3.5 w-3.5" />
            Plan upgraden
          </Link>
        </div>
        <button
          type="button"
          onClick={onDismiss}
          className="text-xs text-amber-700 hover:underline"
        >
          Schließen
        </button>
      </div>
    );
  }
  return (
    <div
      role="alert"
      className="mb-6 flex items-start gap-3 rounded-md border border-destructive/30 bg-destructive/5 p-4"
    >
      <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-destructive" />
      <div className="flex-1 text-sm">
        <p className="font-medium text-destructive">
          KI-Analyse fehlgeschlagen
        </p>
        <p className="mt-0.5 text-destructive/90">{err.message}</p>
      </div>
      <button
        type="button"
        onClick={onDismiss}
        className="text-xs text-destructive hover:underline"
      >
        Schließen
      </button>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Analysis progress panel
// ---------------------------------------------------------------------------

const PHASES = [
  { label: "Plan wird analysiert", startAt: 0 },
  { label: "KI wertet Räume und Maße aus", startAt: 5 },
  { label: "Ergebnisse werden gespeichert", startAt: 45 },
] as const;

function AnalysisProgress({
  progress,
}: {
  progress: AnalysisProgressInfo | null;
}) {
  const [elapsed, setElapsed] = useState(0);
  const startedAt = useRef(Date.now());

  useEffect(() => {
    const id = setInterval(() => {
      setElapsed(Math.floor((Date.now() - startedAt.current) / 1000));
    }, 500);
    return () => clearInterval(id);
  }, []);

  const activeIdx = PHASES.reduce(
    (acc, p, i) => (elapsed >= p.startAt ? i : acc),
    0
  );

  return (
    <div
      role="status"
      className="mb-6 rounded-lg border border-primary/30 bg-primary/5 p-4"
    >
      <div className="flex items-center gap-2">
        <Loader2 className="h-5 w-5 animate-spin text-primary" />
        <p className="font-medium text-primary">KI-Analyse läuft…</p>
        <span className="ml-auto flex items-center gap-1 text-xs text-primary/80">
          <Clock className="h-3.5 w-3.5" />
          {elapsed}s
        </span>
      </div>
      <p className="mt-1 text-xs text-muted-foreground">
        Das dauert meist 30–60 Sekunden, bei großen Plänen auch mehrere
        Minuten. Die Analyse läuft auf dem Server weiter, auch wenn Sie
        diese Seite verlassen.
      </p>
      {progress && progress.pagesTotal !== null && progress.pagesTotal > 1 && (
        <div className="mt-3">
          <div className="flex justify-between text-xs text-muted-foreground">
            <span>
              Seite {Math.min(progress.pagesDone + 1, progress.pagesTotal)} von{" "}
              {progress.pagesTotal}
            </span>
          </div>
          <div className="mt-1 h-1.5 w-full overflow-hidden rounded bg-primary/10">
            <div
              className="h-full bg-primary transition-all"
              style={{
                width: `${Math.round(
                  (progress.pagesDone / progress.pagesTotal) * 100,
                )}%`,
              }}
            />
          </div>
        </div>
      )}
      <ul className="mt-3 space-y-1.5 text-sm">
        {PHASES.map((phase, i) => {
          const done = i < activeIdx;
          const active = i === activeIdx;
          return (
            <li key={phase.label} className="flex items-center gap-2">
              {done ? (
                <CheckCircle className="h-4 w-4 text-green-600" />
              ) : active ? (
                <Loader2 className="h-4 w-4 animate-spin text-primary" />
              ) : (
                <span className="h-2 w-2 rounded-full bg-muted-foreground/30" />
              )}
              <span
                className={
                  done
                    ? "text-muted-foreground line-through"
                    : active
                      ? "text-foreground"
                      : "text-muted-foreground"
                }
              >
                {phase.label}
              </span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Plan row
// ---------------------------------------------------------------------------

function PlanRow({
  plan,
  canAnalyze,
  onAnalyze,
  isAnalyzing,
  rowError,
  onDismissRowError,
  onDelete,
  isFiltered,
  onFilterToRooms,
}: {
  plan: Plan;
  canAnalyze: boolean;
  onAnalyze: () => void;
  isAnalyzing: boolean;
  rowError: string | null;
  onDismissRowError: () => void;
  onDelete: () => void;
  /** v24.0 — true when this plan is the currently-selected
   * filter target. The card gets a subtle ring + the filter
   * button toggles state. */
  isFiltered: boolean;
  /** v24.0 — sets the page-level plan-filter to this plan. */
  onFilterToRooms: () => void;
}) {
  const statusIcon =
    {
      pending: <FileText className="h-4 w-4 text-muted-foreground" />,
      processing: <Loader2 className="h-4 w-4 animate-spin text-primary" />,
      completed: <CheckCircle className="h-4 w-4 text-green-600" />,
      failed: <AlertCircle className="h-4 w-4 text-destructive" />,
    }[plan.analysis_status] ?? <FileText className="h-4 w-4" />;

  // v24.1 — Plan-Typ als Badge. Normalisiert pre-v24.1-Daten
  // (NULL oder unbekannte Strings) auf "grundriss", damit ältere
  // Pläne nicht ohne Badge dastehen. Drei distinct color-codes:
  //   grundriss → blue (analysierbar)
  //   schnitt   → amber (Höhen-Extraktion verfügbar, v24.2)
  //   lageplan  → grey (read-only)
  const planType = normalisePlanType(plan.plan_type);
  const isGrundriss = planType === "grundriss";
  const isSchnitt = planType === "schnitt";
  const isLageplan = planType === "lageplan";
  const fileMissing = plan.file_available === false;

  // Before analysis, the status label should reflect the user's real
  // capability. Basis users can't trigger analysis — the action button
  // is already replaced by the upgrade pill — so "Bereit zur Analyse"
  // is misleading (implies one click is missing when an upgrade is).
  const pendingLabel = canAnalyze
    ? "Bereit zur Analyse"
    : "Analyse im Pro-Plan verfügbar";

  const statusLabel: Record<string, string> = {
    pending: pendingLabel,
    processing: "Analyse läuft",
    completed: "Analysiert",
    failed: "Analyse fehlgeschlagen",
  };

  // Page count is populated as a side-effect of analysis, so for basis
  // users the "? Seiten" placeholder never fills in — hide it. Pro
  // users see "? Seiten" as a hint that analysis will populate it.
  const pageCountText =
    plan.page_count != null
      ? `${plan.page_count} Seiten`
      : canAnalyze
        ? "? Seiten"
        : null;

  // Color the pending label so plan-gating is visible at a glance:
  // amber for basis (blocked), primary for pro (actionable).
  const pendingClass =
    plan.analysis_status === "pending"
      ? canAnalyze
        ? "text-primary"
        : "text-amber-700"
      : "";

  return (
    <div
      className={`rounded-lg border bg-card transition-all ${
        isFiltered
          ? "border-primary/60 ring-2 ring-primary/20"
          : "hover:border-border"
      }`}
    >
      <div className="flex items-center justify-between px-4 py-3">
        <div className="flex items-center gap-3">
          {statusIcon}
          <div>
            <div className="flex items-center gap-2">
              <p className="text-sm font-medium">{plan.filename}</p>
              {fileMissing && (
                <span
                  className="rounded-full bg-red-100 px-2 py-0.5 text-xs font-medium text-red-800"
                  title="Die Datei ist auf dem Server nicht mehr vorhanden. Bereits erkannte Räume bleiben erhalten; für eine neue Analyse den Plan bitte erneut hochladen."
                >
                  Datei nicht mehr vorhanden
                </span>
              )}
              {/* v24.1 — Plan-Typ-Badge. Color-coded so der User
                  beim Scannen der Liste sofort sieht welcher Plan
                  Räume liefert (Grundriss) und welcher nur als
                  Referenz dient (Schnitt/Lageplan). */}
              <span
                className={`rounded-full px-2 py-0.5 text-xs font-medium ${
                  isGrundriss
                    ? "bg-blue-100 text-blue-800"
                    : isSchnitt
                      ? "bg-amber-100 text-amber-800"
                      : "bg-gray-100 text-gray-700"
                }`}
                title={PLAN_TYPE_DESCRIPTIONS[planType]}
              >
                {PLAN_TYPE_LABELS[planType]}
              </span>
            </div>
            <p className="text-xs text-muted-foreground">
              {pageCountText ? `${pageCountText} · ` : ""}
              <span className={pendingClass}>
                {statusLabel[plan.analysis_status] ?? plan.analysis_status}
              </span>
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {/* v24.0 — Filter-Button. Available when the plan has at
              least been analysed (rooms exist for it) so clicking
              never produces an empty-result-set surprise. The
              ``isFiltered`` state shows the active filter via the
              border ring above + a "Filter aktiv" indicator here. */}
          {plan.analysis_status === "completed" && (
            <button
              type="button"
              onClick={onFilterToRooms}
              disabled={isFiltered}
              className={`flex items-center gap-1 rounded-md border px-2.5 py-1.5 text-xs font-medium transition-colors ${
                isFiltered
                  ? "border-primary bg-primary/10 text-primary"
                  : "border-input hover:bg-accent"
              } disabled:cursor-default`}
              title={
                isFiltered
                  ? "Aktueller Filter — siehe Banner unten"
                  : "Räume-Tabellen unten auf diesen Plan filtern"
              }
            >
              <Filter className="h-3 w-3" />
              {isFiltered ? "Filter aktiv" : "Räume filtern"}
            </button>
          )}

          {/* v24.1 / v24.2 — Aktions-Button je nach Plan-Typ:
                - Lageplan: keine Analyse, "Nur Speicherung"-Pill
                - Schnitt: Höhen-Extraktion (Vision-API, neu in v24.2)
                  → eigene Labels "Höhen extrahieren" / "Erneut extrahieren"
                  damit der User Grundriss-Analyse und Schnitt-Höhenlauf
                  semantisch unterscheidet.
                - Grundriss: bisheriges Verhalten (Pro-Gate + Loading
                  + Retry-Label) */}
          {isLageplan && (
            <span
              className="rounded-md bg-gray-100 px-3 py-1.5 text-xs font-medium text-gray-700"
              title={PLAN_TYPE_DESCRIPTIONS.lageplan}
            >
              Nur Speicherung
            </span>
          )}
          {isSchnitt &&
            (plan.analysis_status === "pending" ||
              plan.analysis_status === "failed") &&
            (canAnalyze ? (
              <button
                onClick={onAnalyze}
                disabled={isAnalyzing || fileMissing}
                className="flex items-center gap-1.5 rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50"
                title={PLAN_TYPE_DESCRIPTIONS.schnitt}
              >
                {isAnalyzing ? (
                  <>
                    <Loader2 className="h-3 w-3 animate-spin" />
                    Extrahiere Höhen…
                  </>
                ) : (
                  <>
                    <Search className="h-3 w-3" />
                    {plan.analysis_status === "failed"
                      ? "Erneut extrahieren"
                      : "Höhen extrahieren"}
                  </>
                )}
              </button>
            ) : (
              <Link
                to="/app/subscription"
                className="flex items-center gap-1.5 rounded-md border border-amber-400 bg-amber-50 px-3 py-1.5 text-xs font-medium text-amber-900 hover:bg-amber-100"
                title="Schnitt-Analyse ist im Pro-Plan enthalten."
              >
                <Lock className="h-3 w-3" />
                Upgrade erforderlich
              </Link>
            ))}
          {isSchnitt && plan.analysis_status === "completed" && (
            // After the Schnitt Vision-Lauf erfolgreich gelaufen ist:
            // status="completed" pinnt den Pill auf eine subtile
            // grüne Bestätigung. Der User kann den Lauf jederzeit
            // über das Delete-Plan-Re-Upload-Trio neu auslösen,
            // aber ein "Erneut extrahieren"-Button neben einem
            // erfolgreichen Lauf führt zu mehr Verwirrung als Nutzen.
            <span
              className="rounded-md bg-green-50 px-3 py-1.5 text-xs font-medium text-green-800"
              title={PLAN_TYPE_DESCRIPTIONS.schnitt}
            >
              Höhen extrahiert
            </span>
          )}
          {isGrundriss &&
            (plan.analysis_status === "pending" ||
              plan.analysis_status === "failed") &&
            (canAnalyze ? (
              <button
                onClick={onAnalyze}
                disabled={isAnalyzing || fileMissing}
                className="flex items-center gap-1.5 rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50"
              >
                {isAnalyzing ? (
                  <>
                    <Loader2 className="h-3 w-3 animate-spin" />
                    Analysiere…
                  </>
                ) : (
                  <>
                    <Search className="h-3 w-3" />
                    {plan.analysis_status === "failed"
                      ? "Erneut analysieren"
                      : "AI-Analyse starten"}
                  </>
                )}
              </button>
            ) : (
              <Link
                to="/app/subscription"
                className="flex items-center gap-1.5 rounded-md border border-amber-400 bg-amber-50 px-3 py-1.5 text-xs font-medium text-amber-900 hover:bg-amber-100"
                title="KI-Plananalyse ist im Pro-Plan enthalten."
              >
                <Lock className="h-3 w-3" />
                Upgrade erforderlich
              </Link>
            ))}

          {/* Delete button — always available, even while analysis
              is running (the user might want to abort a stalled
              upload). The confirmation dialog and preview-fetch
              live in PlanDeleteDialog. */}
          <button
            type="button"
            onClick={onDelete}
            className="rounded-md p-1.5 text-muted-foreground transition-colors hover:bg-destructive/10 hover:text-destructive"
            aria-label={`Plan ${plan.filename} löschen`}
            title="Plan löschen"
          >
            <Trash2 className="h-4 w-4" />
          </button>
        </div>
      </div>

      {isSchnitt && plan.analysis_status === "completed" && (
        <SchnittHeightsPanel planId={plan.id} />
      )}

      {/* Inline error directly under the row that caused it. Stays
          visible even if the top banner is dismissed — the user always
          sees feedback next to the button they clicked. */}
      {rowError && !isAnalyzing && (
        <div
          role="alert"
          className="flex items-start gap-2 border-t border-destructive/20 bg-destructive/5 px-4 py-2.5 text-xs"
        >
          <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-destructive" />
          <p className="flex-1 text-destructive">{rowError}</p>
          <button
            type="button"
            onClick={onDismissRowError}
            className="text-destructive hover:underline"
          >
            ×
          </button>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Erkannte Schnitt-Höhen (2026-11)
//
// Zeigt je Höhe, die die KI im Schnitt gefunden hat: Höhe, Geschoß,
// Raumname laut Plan und welchem Raum sie zugeordnet wurde — oder warum
// nicht. Lädt erst beim Aufklappen (``GET /plans/{id}/analysis``).
// ---------------------------------------------------------------------------

function fmtHoehe(m: number): string {
  return `${m.toFixed(2).replace(".", ",")} m`;
}

function SchnittHeightsPanel({ planId }: { planId: string }) {
  const [open, setOpen] = useState(false);
  const query = useQuery({
    queryKey: ["plan-analysis", planId],
    queryFn: () => fetchAnalysisStatus(planId),
    enabled: open,
  });
  const heights = query.data?.result?.heights;
  const floors = query.data?.result?.floor_heights;
  const total = heights?.length ?? 0;
  const matched = heights?.filter((h) => h.zugeordnet.length > 0).length ?? 0;
  const floorRooms = floors?.reduce((n, f) => n + f.raeume, 0) ?? 0;
  // Schnitt-Geschoße, deren Höhe als Geschoßhöhe übernommen wurde — Raum-
  // Zeilen dort sind dann nicht "fehlgeschlagen", sondern erledigt.
  const normGeschoss = (g: string | null | undefined) =>
    (g ?? "").toLowerCase().replace(/[\s.]/g, "");
  const viaGeschoss = new Set(
    (floors ?? [])
      .filter((f) => f.grund === null && f.geschoss_projekt !== null)
      .flatMap((f) => f.geschoss_schnitt.map(normGeschoss)),
  );

  return (
    <details
      className="border-t px-4 py-2 text-xs"
      onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}
    >
      <summary className="cursor-pointer select-none font-medium text-muted-foreground hover:text-foreground">
        Erkannte Höhen anzeigen
        {heights && ` (${total} erkannt, ${matched} je Raum zugeordnet` +
          (floors ? `, ${floorRooms} Räume über Geschoßhöhe` : "") + ")"}
      </summary>
      <div className="mt-2">
        {query.isLoading && (
          <p className="flex items-center gap-1.5 text-muted-foreground">
            <Loader2 className="h-3 w-3 animate-spin" /> Lade…
          </p>
        )}
        {query.isError && (
          <p className="text-destructive">{normalizeError(query.error).message}</p>
        )}
        {query.data && !heights && (
          <p className="text-muted-foreground">
            Für diesen Lauf liegen keine Einzelheiten vor (Analyse vor
            dieser Version). Zum Anzeigen den Schnitt bitte erneut hochladen
            und „Höhen extrahieren“.
          </p>
        )}
        {floors && floors.length > 0 && (
          <div className="mb-3 overflow-x-auto">
            <p className="mb-1 font-medium">Raumhöhe je Geschoß</p>
            <table className="w-full text-left">
              <thead className="text-muted-foreground">
                <tr>
                  <th className="py-1 pr-3 font-medium">Stockwerk im Projekt</th>
                  <th className="py-1 pr-3 font-medium">laut Schnitt</th>
                  <th className="py-1 pr-3 font-medium">Höhe</th>
                  <th className="py-1 font-medium">Ergebnis</th>
                </tr>
              </thead>
              <tbody>
                {floors.map((f, i) => (
                  <tr key={i} className="border-t align-top">
                    <td className="py-1 pr-3">{f.geschoss_projekt ?? "—"}</td>
                    <td className="py-1 pr-3">{f.geschoss_schnitt.join(", ") || "—"}</td>
                    <td className="py-1 pr-3 tabular-nums">
                      {f.hoehe_m !== null ? fmtHoehe(f.hoehe_m) : "—"}
                    </td>
                    <td className="py-1">
                      {f.grund === null ? (
                        <span className="text-green-700">
                          ✓ Geschoßhöhe gesetzt, {f.raeume}{" "}
                          {f.raeume === 1 ? "Raum" : "Räume"} mit Standard-Höhe übernommen
                        </span>
                      ) : (
                        <span className="text-amber-700">{f.grund}</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {heights && total === 0 && (
          <p className="text-muted-foreground">
            Im Schnitt wurde keine Raumhöhe je Raum erkannt.
          </p>
        )}
        {heights && total > 0 && (
          <div className="overflow-x-auto">
            {floors && <p className="mb-1 font-medium">Raumhöhe je Raum</p>}
            <table className="w-full text-left">
              <thead className="text-muted-foreground">
                <tr>
                  <th className="py-1 pr-3 font-medium">Höhe</th>
                  <th className="py-1 pr-3 font-medium">Geschoß</th>
                  <th className="py-1 pr-3 font-medium">Raum laut Plan</th>
                  <th className="py-1 font-medium">Zugeordnet / Grund</th>
                </tr>
              </thead>
              <tbody>
                {heights.map((h, i) => (
                  <tr key={i} className="border-t align-top">
                    <td className="py-1 pr-3 tabular-nums">{fmtHoehe(h.hoehe_m)}</td>
                    <td className="py-1 pr-3">{h.geschoss || "—"}</td>
                    <td className="py-1 pr-3">{h.raumname}</td>
                    <td className="py-1">
                      {h.zugeordnet.length > 0 ? (
                        <span className="text-green-700">
                          ✓ {h.zugeordnet.join(", ")}
                        </span>
                      ) : h.geschoss && viaGeschoss.has(normGeschoss(h.geschoss)) ? (
                        <span className="text-muted-foreground">
                          über Geschoßhöhe übernommen
                        </span>
                      ) : (
                        <span className="text-amber-700">
                          nicht übernommen — {h.grund}
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </details>
  );
}

// ---------------------------------------------------------------------------
// Plan deletion dialog
//
// Owns three things:
//   1. The pre-delete impact preview (``GET /plans/{id}/deletion-preview``).
//      Loaded as soon as the dialog opens so the user sees specific
//      numbers ("8 Räume verknüpft, davon 3 manuell überarbeitet").
//   2. The two action buttons. "Nur Plan löschen" → delete_rooms=false;
//      "Plan und alle Räume löschen" → delete_rooms=true. The second
//      is destructive-styled (red) so the user can't fat-finger it.
//   3. The actual ``DELETE``-mutation. On success we propagate the
//      result up via ``onDeleted`` so the parent can render the toast
//      and invalidate queries; on error we render the message inline.
//
// Modal pattern: fixed overlay, click-to-close on the backdrop, ESC
// keyboard close. We don't use a portal because the page only has one
// dialog active at a time and the z-index is high enough to clear
// every other absolutely-positioned widget.
// ---------------------------------------------------------------------------

function PlanDeleteDialog({
  plan,
  onClose,
  onDeleted,
}: {
  plan: Plan;
  onClose: () => void;
  onDeleted: (result: PlanDeletionResult) => void;
}) {
  const previewQuery = useQuery({
    queryKey: ["plan-deletion-preview", plan.id],
    queryFn: () => fetchPlanDeletionPreview(plan.id),
  });

  const deleteMut = useMutation({
    mutationFn: (deleteRooms: boolean) =>
      deletePlan(plan.id, { deleteRooms }),
    onSuccess: onDeleted,
  });

  const error = deleteMut.error ? normalizeError(deleteMut.error) : null;

  // ESC key closes the dialog.
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !deleteMut.isPending) {
        onClose();
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [onClose, deleteMut.isPending]);

  const preview = previewQuery.data;
  const hasLinkedRooms = (preview?.rooms_linked ?? 0) > 0;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="plan-delete-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
      onClick={(e) => {
        // Close on backdrop click only — not when the user clicks
        // inside the dialog content.
        if (e.target === e.currentTarget && !deleteMut.isPending) {
          onClose();
        }
      }}
    >
      <div className="w-full max-w-md rounded-lg border bg-card p-5 shadow-xl">
        <div className="mb-4 flex items-start gap-3">
          <div className="rounded-full bg-destructive/10 p-2">
            <Trash2 className="h-5 w-5 text-destructive" />
          </div>
          <div className="flex-1">
            <h2 id="plan-delete-title" className="text-lg font-semibold">
              Plan löschen?
            </h2>
            <p className="mt-1 text-sm text-muted-foreground">
              <span className="font-medium text-foreground">
                {plan.filename}
              </span>{" "}
              wird endgültig entfernt. Diese Aktion kann nicht
              rückgängig gemacht werden.
            </p>
          </div>
        </div>

        {/* Impact preview — loading, then the actual numbers. */}
        {previewQuery.isLoading && (
          <p className="mb-4 flex items-center gap-2 text-xs text-muted-foreground">
            <Loader2 className="h-3 w-3 animate-spin" />
            Auswirkung wird geprüft…
          </p>
        )}

        {preview && hasLinkedRooms && (
          <div className="mb-4 rounded-md border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900">
            <p className="font-medium">
              {preview.rooms_linked === 1
                ? "1 Raum ist mit diesem Plan verknüpft"
                : `${preview.rooms_linked} Räume sind mit diesem Plan verknüpft`}
            </p>
            <ul className="mt-1 list-inside list-disc space-y-0.5">
              {preview.rooms_manual_among_linked > 0 && (
                <li>
                  davon{" "}
                  <span className="font-medium">
                    {preview.rooms_manual_among_linked} manuell
                    überarbeitet
                  </span>{" "}
                  — diese Bearbeitungen gehen verloren
                </li>
              )}
              {preview.openings_linked > 0 && (
                <li>
                  {preview.openings_linked} Öffnung(en) (Fenster /
                  Türen)
                </li>
              )}
              {preview.proofs_linked > 0 && (
                <li>
                  {preview.proofs_linked} Berechnungsnachweis(e) in
                  LV-Positionen — die Mengen bleiben gecacht, aber
                  die Nachvollziehbarkeit der Berechnung geht
                  verloren
                </li>
              )}
            </ul>
          </div>
        )}

        {preview && !hasLinkedRooms && (
          <p className="mb-4 rounded-md border border-muted bg-muted/30 p-3 text-xs text-muted-foreground">
            Keine Räume sind mit diesem Plan verknüpft. Es wird nur
            die PDF-Datei und der Plan-Eintrag entfernt.
          </p>
        )}

        {error && (
          <div
            role="alert"
            className="mb-4 rounded-md border border-destructive/30 bg-destructive/5 p-2.5 text-xs text-destructive"
          >
            Löschen fehlgeschlagen: {error.message}
          </div>
        )}

        {/* Actions. Layout depends on whether there are linked rooms:
            with rooms we offer two distinct destructive actions
            (keep-rooms vs delete-everything); without we just need
            one "Löschen" + a Cancel. */}
        <div className="flex flex-col gap-2">
          {hasLinkedRooms && (
            <>
              <button
                type="button"
                onClick={() => deleteMut.mutate(false)}
                disabled={deleteMut.isPending}
                className="rounded-md border border-input bg-background px-3 py-2 text-sm font-medium hover:bg-accent disabled:opacity-50"
              >
                Nur Plan löschen — Räume bleiben erhalten
              </button>
              <button
                type="button"
                onClick={() => deleteMut.mutate(true)}
                disabled={deleteMut.isPending}
                className="rounded-md bg-destructive px-3 py-2 text-sm font-medium text-destructive-foreground hover:bg-destructive/90 disabled:opacity-50"
              >
                Plan UND alle damit extrahierten Räume löschen
              </button>
            </>
          )}
          {preview && !hasLinkedRooms && (
            <button
              type="button"
              onClick={() => deleteMut.mutate(false)}
              disabled={deleteMut.isPending}
              className="rounded-md bg-destructive px-3 py-2 text-sm font-medium text-destructive-foreground hover:bg-destructive/90 disabled:opacity-50"
            >
              {deleteMut.isPending ? (
                <span className="inline-flex items-center gap-2">
                  <Loader2 className="h-3 w-3 animate-spin" />
                  Lösche…
                </span>
              ) : (
                "Plan löschen"
              )}
            </button>
          )}
          <button
            type="button"
            onClick={onClose}
            disabled={deleteMut.isPending}
            className="rounded-md px-3 py-2 text-sm font-medium text-muted-foreground hover:bg-accent disabled:opacity-50"
          >
            Abbrechen
          </button>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Room table
// ---------------------------------------------------------------------------

// Parse a user-entered numeric field. Empty string maps to null (= "unset"
// on the backend, distinct from 0), localized decimal commas are accepted
// so "10,5" works for Austrian/German users.
function parseDecimal(s: string): number | null {
  if (s.trim() === "") return null;
  const n = parseFloat(s.replace(",", "."));
  return Number.isFinite(n) ? n : null;
}

function RoomTable({
  rooms,
  projectId,
  plansById,
  showPlanColumn,
  showOnlyActive = false,
}: {
  rooms: Room[];
  projectId: string;
  /** v24.0 — lookup map for resolving ``room.plan_id`` to its
   * filename. Populated from the plans-query on the page level so
   * we don't re-fetch per row. */
  plansById?: Map<string, Plan>;
  /** v24.0 — render an extra "Plan" column when no plan-filter is
   * active (i.e. aggregate view across multiple plans). Hidden in
   * single-plan projects + when a filter is active to keep the
   * table compact. */
  showPlanColumn?: boolean;
  /** v24.4.4 — when true, render only ``is_active === true`` rooms.
   * Inaktive Räume verschwinden komplett aus dem Render-Output —
   * der Page-Level-Toggle steuert beide Tabellen (Räume +
   * Wandberechnung) synchron, sodass der User in einer
   * Filter-Aktion beide Listen aufräumt. */
  showOnlyActive?: boolean;
}) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [editingId, setEditingId] = useState<string | null>(null);
  const [showAddForm, setShowAddForm] = useState(false);
  // v23.7 (Bug 3) — track which row's name is in inline-edit so the
  // span-or-input branch can decide what to render. ``null`` means
  // every name renders as a clickable read-only span.
  const [namingRowId, setNamingRowId] = useState<string | null>(null);
  // ``inlineSavingId`` tracks per-row the in-flight save spinner for
  // the InlineNumericEdit cells. Without per-row tracking, every
  // numeric cell's save spinner would fire whenever ANY row was
  // saving (because mutation state is shared).
  const [inlineSavingId, setInlineSavingId] = useState<string | null>(null);
  // v24.4 — separater State für den Floor-Covering-Inline-Edit-Pfad.
  // ``null`` = kein Cell offen; sonst die ``room.id`` der gerade
  // editierten Zeile. Klick auf die Bodenbelag-Zelle öffnet das
  // ``FloorCoveringSelect``-Dropdown für genau diesen Raum.
  const [editingFloorTypeId, setEditingFloorTypeId] = useState<
    string | null
  >(null);

  const invalidate = () =>
    queryClient.invalidateQueries({ queryKey: ["rooms", projectId] });

  const updateMutation = useMutation({
    mutationFn: ({ id, updates }: { id: string; updates: Partial<Room> }) =>
      updateRoom(id, updates),
    onSuccess: (_data, variables) => {
      setEditingId(null);
      setNamingRowId(null);
      setInlineSavingId(null);
      setEditingFloorTypeId(null);
      invalidate();
      // v23.7 (Bug 3) — toast feedback consistent with v23.6 toast
      // system for position-edit. Surfaces the changed field so the
      // user gets a concrete confirmation instead of a generic
      // "saved". Falls back to a generic message for the bulk
      // RoomEditRow path where ``updates`` may carry several fields.
      const updates = variables.updates as Partial<Room>;
      const keys = Object.keys(updates);
      const labelMap: Record<string, string> = {
        name: "Raumname",
        area_m2: "Fläche",
        perimeter_m: "Umfang",
        height_m: "Raumhöhe",
        room_type: "Raumtyp",
        floor_type: "Bodenbelag",
        is_wet_room: "Nassraum-Flag",
        // v24.4.4 — Aktiv-Toggle. Eigenes Label, damit der Toast
        // konkret sagt was passiert ist; ohne diesen Eintrag würde
        // der Fallback "Raum gespeichert." fallen, was bei einem
        // Toggle weniger informativ ist.
        is_active: "Aktiv-Status",
      };
      const single =
        keys.length === 1 && labelMap[keys[0]] ? labelMap[keys[0]] : null;
      toast.success(
        single ? `${single} aktualisiert.` : "Raum gespeichert.",
      );
    },
    onError: (err) => {
      setInlineSavingId(null);
      toast.error(normalizeError(err).message);
    },
  });

  const deleteMutation = useMutation({
    mutationFn: deleteRoom,
    onSuccess: () => {
      invalidate();
      toast.success("Raum gelöscht.");
    },
    onError: (err) => toast.error(normalizeError(err).message),
  });

  const createMutation = useMutation({
    mutationFn: ({ unitId, data }: { unitId: string; data: Partial<Room> & { name: string } }) =>
      createRoom(unitId, data),
    onSuccess: () => {
      setShowAddForm(false);
      invalidate();
      toast.success("Raum hinzugefügt.");
    },
    onError: (err) => toast.error(normalizeError(err).message),
  });

  // Manual-add targets an existing Unit. We derive the candidate unit
  // from rooms the pipeline already created — we don't have a Unit API
  // on the frontend yet, and the AI pipeline auto-creates Building/
  // Floor/Unit from the first page of output. If there are zero rooms,
  // there is no unit to attach to and the Add button is disabled.
  const firstUnitId = rooms[0]?.unit_id ?? null;

  const createError = createMutation.error
    ? normalizeError(createMutation.error)
    : null;
  const updateError = updateMutation.error
    ? normalizeError(updateMutation.error)
    : null;

  return (
    <div>
      <div className="mb-3 flex items-center justify-end">
        <button
          type="button"
          onClick={() => setShowAddForm((v) => !v)}
          disabled={!firstUnitId}
          title={
            !firstUnitId
              ? "Zuerst eine KI-Analyse durchführen, damit eine Einheit existiert, zu der Räume hinzugefügt werden können."
              : undefined
          }
          className="flex items-center gap-1.5 rounded-md border border-primary/30 bg-primary/5 px-3 py-1.5 text-xs font-medium text-primary hover:bg-primary/10 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <Plus className="h-3 w-3" />
          Raum hinzufügen
        </button>
      </div>

      {showAddForm && firstUnitId && (
        <RoomAddForm
          onSubmit={(data) =>
            createMutation.mutate({ unitId: firstUnitId, data })
          }
          onCancel={() => setShowAddForm(false)}
          isPending={createMutation.isPending}
          error={createError}
        />
      )}

      {updateError && editingId === null && (
        <div
          role="alert"
          className="mb-3 flex items-start gap-2 rounded-md border border-destructive/30 bg-destructive/5 p-2.5 text-xs text-destructive"
        >
          <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <p className="flex-1">Speichern fehlgeschlagen: {updateError.message}</p>
        </div>
      )}

      <div className="overflow-x-auto rounded-lg border">
        <table className="w-full text-sm">
          <thead className="bg-muted/50">
            <tr>
              <th className="px-4 py-2 text-left font-medium">Raum</th>
              {/* v24.0 — Plan-Spalte nur in der Aggregations-Ansicht
                  (kein aktiver Filter und mehrere Pläne im Projekt).
                  Zeigt den Filename des Plans aus dem die Räume
                  extrahiert wurden, oder „—" für manuell angelegte. */}
              {showPlanColumn && (
                <th className="px-4 py-2 text-left font-medium">Plan</th>
              )}
              <th className="px-4 py-2 text-left font-medium">Typ</th>
              <th className="px-4 py-2 text-right font-medium">Fläche m²</th>
              <th className="px-4 py-2 text-right font-medium">Umfang m</th>
              <th className="px-4 py-2 text-right font-medium">RH m</th>
              <th className="px-4 py-2 text-left font-medium">Bodenbelag</th>
              <th className="px-4 py-2 text-center font-medium">Nassraum</th>
              <th className="px-4 py-2 text-center font-medium">Quelle</th>
              <th className="px-4 py-2 text-right font-medium">Konfidenz</th>
              {/* v24.4.4 — Aktiv-Toggle. Steuert ob der Raum in
                  Mengenermittlungs-PDF, Bodenflächen-Aggregation und
                  LV-Sync einbezogen wird. Inaktive Zeilen werden in
                  beiden Tabellen grau + durchgestrichen gerendert
                  (siehe Row-className weiter unten). */}
              <th className="px-4 py-2 text-center font-medium">Aktiv</th>
              <th className="px-4 py-2"></th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {(showOnlyActive
              ? rooms.filter((r) => r.is_active)
              : rooms
            ).map((room) =>
              editingId === room.id ? (
                <RoomEditRow
                  key={room.id}
                  room={room}
                  onSave={(updates) =>
                    updateMutation.mutate({ id: room.id, updates })
                  }
                  onCancel={() => {
                    updateMutation.reset();
                    setEditingId(null);
                  }}
                  isPending={updateMutation.isPending}
                  error={updateError}
                  showPlanColumn={showPlanColumn}
                />
              ) : (
                // v24.4.3 — inaktive Räume optisch zurücknehmen
                // (gleicher Effekt wie in der Wandberechnungs-Tabelle
                // weiter unten). Toggle des Aktiv-Status erfolgt nicht
                // hier, sondern im Wandberechnungs-Block — aber die
                // Visualisierung muss konsistent sein, damit der User
                // beide Tabellen für denselben Raum gleich gerendert
                // sieht.
                <tr
                  key={room.id}
                  className={
                    room.is_active
                      ? "hover:bg-muted/30"
                      : "bg-muted/10 opacity-50 [&_td]:line-through"
                  }
                >
                  {/* v23.7 (Bug 3) — clickable name. Switches to an
                      input on click, commits on Enter/blur, reverts
                      on Escape. Same UX semantics as the numeric
                      cells below so muscle memory carries across
                      columns. */}
                  <td className="px-4 py-2 font-medium">
                    {namingRowId === room.id ? (
                      <RoomNameInlineEdit
                        initialValue={room.name}
                        isSaving={
                          updateMutation.isPending &&
                          inlineSavingId === room.id
                        }
                        onCancel={() => setNamingRowId(null)}
                        onSave={(name) => {
                          if (name === room.name) {
                            setNamingRowId(null);
                            return;
                          }
                          setInlineSavingId(room.id);
                          updateMutation.mutate({
                            id: room.id,
                            updates: { name },
                          });
                        }}
                      />
                    ) : (
                      <button
                        type="button"
                        onClick={() => setNamingRowId(room.id)}
                        title="Klicken zum Umbenennen"
                        className="group inline-flex items-center gap-1 rounded px-1 transition-colors hover:bg-accent"
                      >
                        <UnitTag label={room.unit_label} />
                        <span>{room.name}</span>
                        <span className="text-muted-foreground opacity-0 transition-opacity group-hover:opacity-50">
                          ✎
                        </span>
                      </button>
                    )}
                  </td>
                  {/* v24.0 — Plan-Spalte (Aggregations-Ansicht). */}
                  {showPlanColumn && (
                    <td className="px-4 py-2 text-xs text-muted-foreground">
                      {room.plan_id
                        ? plansById?.get(room.plan_id)?.filename ?? "—"
                        : "—"}
                    </td>
                  )}
                  <td className="px-4 py-2 text-muted-foreground">
                    {room.room_type ?? "-"}
                  </td>
                  {/* v23.7 (Bug 3) — Fläche, Umfang, RH inline-editable
                      via the same ``InlineNumericEdit`` component used
                      by the wall-calc table below. Saves PUT
                      ``/rooms/{id}`` with just the changed field,
                      fires a toast on success/error via the shared
                      mutation. The 2 m² lower bound and "—" empty
                      state stay consistent with the read-only
                      rendering pre-v23.7. */}
                  <td className="px-4 py-2 text-right font-mono">
                    <InlineNumericEdit
                      value={room.area_m2 ?? null}
                      unit=""
                      state={room.area_m2 != null ? "ok" : "missing"}
                      missingLabel="Bitte eintragen"
                      warningLabel=""
                      tooltip="Raumfläche in m²"
                      isSaving={
                        updateMutation.isPending &&
                        inlineSavingId === room.id
                      }
                      digits={2}
                      ariaLabel={`Fläche von ${room.name}`}
                      onSave={(next) => {
                        setInlineSavingId(room.id);
                        updateMutation.mutate({
                          id: room.id,
                          updates: { area_m2: next ?? undefined },
                        });
                      }}
                    />
                  </td>
                  <td className="px-4 py-2 text-right font-mono">
                    <InlineNumericEdit
                      value={room.perimeter_m ?? null}
                      unit=""
                      state={room.perimeter_m != null ? "ok" : "missing"}
                      missingLabel="Bitte eintragen"
                      warningLabel=""
                      tooltip="Raumumfang in m"
                      isSaving={
                        updateMutation.isPending &&
                        inlineSavingId === room.id
                      }
                      digits={2}
                      ariaLabel={`Umfang von ${room.name}`}
                      onSave={(next) => {
                        setInlineSavingId(room.id);
                        updateMutation.mutate({
                          id: room.id,
                          updates: { perimeter_m: next ?? undefined },
                        });
                      }}
                    />
                  </td>
                  <td className="px-4 py-2 text-right font-mono">
                    <InlineNumericEdit
                      value={room.height_m ?? null}
                      unit=""
                      state={room.height_m != null ? "ok" : "missing"}
                      missingLabel="Bitte eintragen"
                      warningLabel=""
                      tooltip="Raumhöhe in m"
                      isSaving={
                        updateMutation.isPending &&
                        inlineSavingId === room.id
                      }
                      digits={2}
                      ariaLabel={`Raumhöhe von ${room.name}`}
                      onSave={(next) => {
                        setInlineSavingId(room.id);
                        updateMutation.mutate({
                          id: room.id,
                          // v24.6 — null muss auf die Leitung: mit
                          // "?? undefined" droppte axios den Key und
                          // der Backend-Fallback "Höhe leeren →
                          // Geschoss-Höhe" war von dieser Zelle aus
                          // unerreichbar.
                          updates: { height_m: next },
                        });
                      }}
                    />
                  </td>
                  <td className="px-4 py-2">
                    {/* v24.4 — Click-to-Edit für Bodenbelag.
                        Anzeigewert über ``floorCoveringLabel`` (mappt
                        Slug zu deutschem Label, lässt Free-Text durch,
                        rendert Em-Dash für NULL). Klick öffnet das
                        ``FloorCoveringSelect``-Dropdown inline. */}
                    {editingFloorTypeId === room.id ? (
                      <FloorCoveringSelect
                        value={room.floor_type}
                        isSaving={
                          updateMutation.isPending &&
                          inlineSavingId === room.id
                        }
                        onSave={(next) => {
                          setInlineSavingId(room.id);
                          updateMutation.mutate({
                            id: room.id,
                            updates: { floor_type: next },
                          });
                        }}
                        onCancel={() => setEditingFloorTypeId(null)}
                        ariaLabel={`Bodenbelag von ${room.name} bearbeiten`}
                      />
                    ) : (
                      <button
                        type="button"
                        onClick={() => setEditingFloorTypeId(room.id)}
                        title="Klicken zum Bearbeiten"
                        className={
                          "rounded px-1 text-left transition-colors hover:bg-accent " +
                          (room.floor_type
                            ? "text-foreground"
                            : "text-muted-foreground")
                        }
                      >
                        {floorCoveringLabel(room.floor_type)}
                      </button>
                    )}
                  </td>
                  <td className="px-4 py-2 text-center">
                    {room.is_wet_room ? (
                      <span className="text-blue-600">Ja</span>
                    ) : (
                      <span className="text-muted-foreground">-</span>
                    )}
                  </td>
                  <td className="px-4 py-2 text-center">
                    <span
                      className={`rounded-full px-2 py-0.5 text-xs ${
                        room.source === "ai"
                          ? "bg-purple-100 text-purple-700"
                          : "bg-gray-100 text-gray-700"
                      }`}
                    >
                      {room.source === "ai" ? "AI" : "Manuell"}
                    </span>
                  </td>
                  <td className="px-4 py-2 text-right font-mono text-xs">
                    {room.ai_confidence
                      ? `${(room.ai_confidence * 100).toFixed(0)}%`
                      : "-"}
                  </td>
                  {/* v24.4.4 — Aktiv-Toggle. Selbes Pattern wie in
                      der unteren Wandberechnungs-Tabelle, gleicher
                      ``updateMutation``-Hook (mit ``is_active``-
                      Label im Toast-LabelMap), gleiches A11y-
                      Schema. Beim Klick aktualisiert das Backend
                      ``rooms.is_active`` und die ``["rooms",
                      projectId]``-Query wird invalidiert — beide
                      Tabellen lesen aus derselben Query und
                      re-rendern synchron. */}
                  <td className="px-4 py-2 text-center">
                    <label
                      className="inline-flex cursor-pointer items-center gap-1.5 text-xs"
                      title={
                        room.is_active
                          ? "Raum aus Berechnung ausnehmen (nicht zerstörerisch — Daten bleiben erhalten)"
                          : "Raum wieder in Berechnung einbeziehen"
                      }
                    >
                      <input
                        type="checkbox"
                        checked={room.is_active}
                        disabled={updateMutation.isPending}
                        onChange={(e) =>
                          updateMutation.mutate({
                            id: room.id,
                            updates: { is_active: e.target.checked },
                          })
                        }
                        aria-label={`Aktiv-Status für ${room.name}`}
                      />
                    </label>
                  </td>
                  <td className="whitespace-nowrap px-4 py-2 text-right">
                    {/* "Bearbeiten" stays for the multi-field
                        edit (room_type, floor_type, is_wet_room —
                        not yet inline-editable). Renamed to
                        "Mehr…" so it doesn't compete with the
                        click-to-edit affordance on individual
                        cells. */}
                    <button
                      type="button"
                      onClick={() => {
                        updateMutation.reset();
                        setEditingId(room.id);
                      }}
                      title="Alle Felder bearbeiten (Raumtyp, Bodenbelag, Nassraum)"
                      className="mr-3 text-xs text-primary hover:underline"
                    >
                      Mehr…
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        if (
                          confirm(
                            `Raum "${room.name}" wirklich löschen?`
                          )
                        ) {
                          deleteMutation.mutate(room.id);
                        }
                      }}
                      className="text-xs text-destructive hover:underline"
                    >
                      Löschen
                    </button>
                  </td>
                </tr>
              )
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Room edit / add
// ---------------------------------------------------------------------------

/**
 * Inline text-edit for the room name (v23.7 Bug 3).
 *
 * ``InlineNumericEdit`` is numbers-only; renaming a room needs a
 * plain text input with the same Enter / Escape / blur semantics so
 * the row's interaction model stays consistent column-to-column.
 *
 * Escape cancellation uses the same ``cancelRequestedRef`` guard as
 * ``InlineNumericEdit`` — without it the unmount-triggered blur
 * commits the draft the user just tried to discard. See the
 * "Escape semantics" docstring in InlineNumericEdit.
 *
 * Empty name is silently ignored (parent decides what counts as a
 * no-op). The parent normalises by trimming whitespace.
 */
function RoomNameInlineEdit({
  initialValue,
  isSaving,
  onSave,
  onCancel,
}: {
  initialValue: string;
  isSaving: boolean;
  onSave: (next: string) => void;
  onCancel: () => void;
}) {
  const [draft, setDraft] = useState(initialValue);
  const cancelRequestedRef = useRef(false);

  const cancel = () => {
    cancelRequestedRef.current = true;
    onCancel();
  };

  const commit = () => {
    if (cancelRequestedRef.current) {
      cancelRequestedRef.current = false;
      return;
    }
    const trimmed = draft.trim();
    if (!trimmed) {
      // Empty input — treat as cancel rather than committing an
      // empty name (the backend would 400 anyway).
      onCancel();
      return;
    }
    onSave(trimmed);
  };

  return (
    <input
      type="text"
      autoFocus
      value={draft}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          commit();
        } else if (e.key === "Escape") {
          e.preventDefault();
          cancel();
        }
      }}
      disabled={isSaving}
      aria-label="Raumname"
      className="w-full rounded border border-primary bg-background px-2 py-0.5 text-sm font-medium"
    />
  );
}

/**
 * Inline edit row. Holds a local draft so typing doesn't churn the
 * query cache, and only the fields we want to expose for correction
 * (name, type, area, perimeter, height, floor_type, wet-room) are
 * editable. Openings are out of scope for this form — a dedicated
 * openings editor is future work.
 */
function RoomEditRow({
  room,
  onSave,
  onCancel,
  isPending,
  error,
  showPlanColumn,
}: {
  room: Room;
  onSave: (updates: Partial<Room>) => void;
  onCancel: () => void;
  isPending: boolean;
  error: NormalizedError | null;
  /** v24.0 — match the column count of the parent table so the
   * inline-edit row doesn't shift columns sideways when the
   * Plan-Spalte is rendered above it. */
  showPlanColumn?: boolean;
}) {
  const [draft, setDraft] = useState({
    name: room.name,
    room_type: room.room_type ?? "",
    area_m2: room.area_m2?.toString() ?? "",
    perimeter_m: room.perimeter_m?.toString() ?? "",
    height_m: room.height_m?.toString() ?? "",
    floor_type: room.floor_type ?? "",
    is_wet_room: room.is_wet_room,
  });

  const trimmedName = draft.name.trim();

  const handleSave = () => {
    if (!trimmedName) return;
    onSave({
      name: trimmedName,
      room_type: draft.room_type.trim() || null,
      area_m2: parseDecimal(draft.area_m2),
      perimeter_m: parseDecimal(draft.perimeter_m),
      height_m: parseDecimal(draft.height_m),
      floor_type: draft.floor_type.trim() || null,
      is_wet_room: draft.is_wet_room,
    });
  };

  return (
    <>
      <tr className="bg-primary/5">
        <td className="px-2 py-2">
          <input
            type="text"
            value={draft.name}
            onChange={(e) => setDraft({ ...draft, name: e.target.value })}
            className="w-full rounded border bg-background px-2 py-1 text-sm"
            aria-label="Raum-Name"
          />
        </td>
        {/* v24.0 — empty spacer matching the parent's Plan-Spalte so
            the colspan stays balanced (the edit row doesn't expose
            plan reassignment; the user changes the plan-room link
            via the plan-deletion flow instead). */}
        {showPlanColumn && <td className="px-4 py-2" />}
        <td className="px-2 py-2">
          <input
            type="text"
            value={draft.room_type}
            onChange={(e) => setDraft({ ...draft, room_type: e.target.value })}
            className="w-full rounded border bg-background px-2 py-1 text-sm"
            aria-label="Raum-Typ"
          />
        </td>
        <td className="px-2 py-2">
          <input
            type="text"
            inputMode="decimal"
            value={draft.area_m2}
            onChange={(e) => setDraft({ ...draft, area_m2: e.target.value })}
            className="w-24 rounded border bg-background px-2 py-1 text-right font-mono text-sm"
            aria-label="Fläche in m²"
          />
        </td>
        <td className="px-2 py-2">
          <input
            type="text"
            inputMode="decimal"
            value={draft.perimeter_m}
            onChange={(e) =>
              setDraft({ ...draft, perimeter_m: e.target.value })
            }
            className="w-24 rounded border bg-background px-2 py-1 text-right font-mono text-sm"
            aria-label="Umfang in m"
          />
        </td>
        <td className="px-2 py-2">
          <input
            type="text"
            inputMode="decimal"
            value={draft.height_m}
            onChange={(e) => setDraft({ ...draft, height_m: e.target.value })}
            className="w-20 rounded border bg-background px-2 py-1 text-right font-mono text-sm"
            aria-label="Raumhöhe in m"
          />
        </td>
        <td className="px-2 py-2">
          {/* v24.4 — Dropdown + Freitext-Fallback. Slug-Wert wird
              gespeichert; Free-Text-Bestandsdaten (z.B. "Designboden
              Marke X" oder Vision-Großschrift) bleiben im Draft als
              Sonstiges-Freitext erhalten. Kanonische Slug-Liste ist
              ``COVERING_OPTIONS`` aus FloorCoveringSelect. */}
          {(() => {
            const isKnown = COVERING_OPTIONS.some(
              (o) => o.slug === draft.floor_type,
            );
            const isFreetext =
              draft.floor_type !== "" && !isKnown;
            return (
              <div className="flex flex-col gap-1">
                <select
                  value={isFreetext ? "__sonstiges__" : draft.floor_type}
                  onChange={(e) => {
                    const v = e.target.value;
                    if (v === "__sonstiges__") {
                      // Behalte etwaigen vorhandenen Free-Text; falls
                      // leer, klappt jetzt das Textfeld auf damit der
                      // User tippen kann.
                      setDraft({
                        ...draft,
                        floor_type: draft.floor_type || " ",
                      });
                    } else {
                      setDraft({ ...draft, floor_type: v });
                    }
                  }}
                  className="w-full rounded border bg-background px-2 py-1 text-sm"
                  aria-label="Bodentyp"
                >
                  <option value="">— Kein Belag —</option>
                  {COVERING_OPTIONS.map((o) => (
                    <option key={o.slug} value={o.slug}>
                      {o.label}
                    </option>
                  ))}
                  <option value="__sonstiges__">
                    Sonstiges (Freitext)…
                  </option>
                </select>
                {(isFreetext || draft.floor_type === " ") && (
                  <input
                    type="text"
                    value={draft.floor_type.trim()}
                    onChange={(e) =>
                      setDraft({ ...draft, floor_type: e.target.value })
                    }
                    placeholder="z.B. Designboden Marke X"
                    maxLength={100}
                    className="w-full rounded border bg-background px-2 py-1 text-xs"
                    aria-label="Freitext-Bodenbelag"
                  />
                )}
              </div>
            );
          })()}
        </td>
        <td className="px-2 py-2 text-center">
          <input
            type="checkbox"
            checked={draft.is_wet_room}
            onChange={(e) =>
              setDraft({ ...draft, is_wet_room: e.target.checked })
            }
            aria-label="Nassraum"
          />
        </td>
        <td className="px-2 py-2 text-center text-xs text-muted-foreground">
          —
        </td>
        <td className="px-2 py-2 text-right text-xs text-muted-foreground">
          —
        </td>
        {/* v24.4.4 — Spalten-Platzhalter für die neue Aktiv-Spalte
            (matching ``RoomTable``-Header). Der Aktiv-Toggle ist
            nur im Read-Only-Modus interaktiv; im Edit-Modus
            zeigen wir einen Em-Dash damit der Spalten-Layout
            zwischen Edit- und View-Row identisch bleibt. */}
        <td className="px-2 py-2 text-center text-xs text-muted-foreground">
          —
        </td>
        <td className="whitespace-nowrap px-2 py-2 text-right">
          <button
            type="button"
            onClick={handleSave}
            disabled={isPending || !trimmedName}
            className="mr-3 text-xs text-primary hover:underline disabled:opacity-50"
          >
            {isPending ? "Speichert…" : "Speichern"}
          </button>
          <button
            type="button"
            onClick={onCancel}
            disabled={isPending}
            className="text-xs text-muted-foreground hover:underline"
          >
            Abbrechen
          </button>
        </td>
      </tr>
      {error && (
        <tr className="bg-destructive/5">
          {/* v24.4.4 — colSpan +1 für die neue Aktiv-Spalte. */}
          <td
            colSpan={showPlanColumn ? 12 : 11}
            className="px-4 py-2 text-xs text-destructive"
          >
            Speichern fehlgeschlagen: {error.message}
          </td>
        </tr>
      )}
    </>
  );
}

/**
 * Inline "add room" form shown above the table. Only `name` is required
 * by the backend; optional numeric fields (area, height) are offered
 * up-front because they're the two values a user adding a missing
 * room is most likely to have from the plan.
 */
function RoomAddForm({
  onSubmit,
  onCancel,
  isPending,
  error,
}: {
  onSubmit: (data: Partial<Room> & { name: string }) => void;
  onCancel: () => void;
  isPending: boolean;
  error: NormalizedError | null;
}) {
  const [name, setName] = useState("");
  const [area, setArea] = useState("");
  const [height, setHeight] = useState("");

  const trimmedName = name.trim();

  const handleSubmit = () => {
    if (!trimmedName) return;
    onSubmit({
      name: trimmedName,
      area_m2: parseDecimal(area),
      height_m: parseDecimal(height),
    });
  };

  return (
    <div className="mb-3 rounded-lg border border-primary/30 bg-primary/5 p-3">
      <p className="mb-2 text-xs font-medium text-primary">
        Neuen Raum hinzufügen
      </p>
      <div className="flex flex-wrap items-end gap-2">
        <label className="min-w-[140px] flex-1">
          <span className="block text-xs text-muted-foreground">Name *</span>
          <input
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="z.B. Wohnzimmer"
            className="w-full rounded border bg-background px-2 py-1 text-sm"
          />
        </label>
        <label className="w-28">
          <span className="block text-xs text-muted-foreground">
            Fläche m²
          </span>
          <input
            type="text"
            inputMode="decimal"
            value={area}
            onChange={(e) => setArea(e.target.value)}
            placeholder="z.B. 25,5"
            title="Wenn nur die Fläche bekannt ist, schätzt das System den Wandumfang automatisch (4·√A·1,10)."
            className="w-full rounded border bg-background px-2 py-1 text-right font-mono text-sm"
          />
        </label>
        <label className="w-32">
          <span className="block text-xs text-muted-foreground">RH m</span>
          <input
            type="text"
            inputMode="decimal"
            value={height}
            onChange={(e) => setHeight(e.target.value)}
            placeholder="2,50 (Standard)"
            title="Leer lassen verwendet 2,50 m (österreichischer Wohnbau-Standard)."
            className="w-full rounded border bg-background px-2 py-1 text-right font-mono text-sm"
          />
        </label>
        <button
          type="button"
          onClick={handleSubmit}
          disabled={isPending || !trimmedName}
          className="rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50"
        >
          {isPending ? "Speichert…" : "Speichern"}
        </button>
        <button
          type="button"
          onClick={onCancel}
          disabled={isPending}
          className="rounded-md border px-3 py-1.5 text-xs font-medium hover:bg-muted"
        >
          Abbrechen
        </button>
      </div>
      {error && (
        <p className="mt-2 text-xs text-destructive">
          Anlegen fehlgeschlagen: {error.message}
        </p>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Wall calculation table
// ---------------------------------------------------------------------------

/**
 * Format a number with a German decimal comma, 2 decimals. ``null``
 * becomes an em-dash so the column stays visually aligned.
 */
function fmt2(n: number | null | undefined): string {
  if (n === null || n === undefined) return "—";
  return n.toFixed(2).replace(".", ",");
}

function fmtFactor(f: number | null | undefined): string {
  if (f === null || f === undefined) return "—";
  // 1.000 → "1,00"; 1.120 → "1,12"; 1.160 → "1,16"; 1.500 → "1,50"
  return f.toFixed(2).replace(".", ",") + " ×";
}

/**
 * Short label for the ceiling-height provenance. Rendered as a badge.
 */
function ceilingSourceLabel(source: string): string {
  switch (source) {
    case "schnitt":
      return "Schnitt";
    case "grundriss":
      return "Grundriss";
    case "manual":
      return "Manuell";
    case "floor":
      // v24.6 — Höhe kommt aus der Geschoss-Vorgabe des Stockwerks.
      return "Geschoss";
    default:
      return "Standard";
  }
}

/**
 * Wohnung vor dem Raumnamen ("TOP 5 · Bad"). Nur wenn die Analyse eine
 * echte TOP-Bezeichnung geliefert hat — sonst nichts (nichts erfinden).
 */
function UnitTag({ label }: { label?: string | null }) {
  if (!label) return null;
  return (
    <span className="mr-1 whitespace-nowrap text-muted-foreground">
      {label} ·{" "}
    </span>
  );
}

// v24.4.x (Punkt 0) — Räume ohne Wandbezug (Außenflächen). Sie haben
// zwar eine Bodenfläche, aber keine umschließenden Wände im Sinne einer
// Wandflächen-Mengenermittlung — daher dürfen sie nicht in die
// Wandflächen-Summe einfließen. Erkennung über zwei Wege, weil nicht
// alle Begriffe als ``room_type``-Slug existieren: ``balkon``/``terrasse``
// sind kanonische Typen; ``loggia``/``garten`` kommen nur im
// Anzeige-Namen vor (z.B. "Garten TOP 1", "Loggia").
const _AUSSENFLAECHE_KEYWORDS = ["balkon", "terrasse", "loggia", "garten"];

function isAussenflaeche(room: Room): boolean {
  const type = (room.room_type ?? "").toLowerCase();
  if (type === "balkon" || type === "terrasse") return true;
  const name = (room.name ?? "").toLowerCase();
  return _AUSSENFLAECHE_KEYWORDS.some((kw) => name.includes(kw));
}

/**
 * v24.4.x (Punkt 0) — zählt dieser Raum in die Wandflächen-Summe?
 * Nur aktive Räume MIT echtem Umfang (> 0) UND mit Wandbezug. Balkone,
 * Terrassen, Loggien, Gärten und umfanglose Räume fallen raus — die
 * Zeile bleibt in der Tabelle sichtbar, zählt aber nicht in die Summe.
 */
function countsForWallSum(room: Room): boolean {
  if (!room.is_active) return false;
  if (isAussenflaeche(room)) return false;
  if (room.perimeter_m === null || room.perimeter_m <= 0) return false;
  return true;
}

/**
 * "Wandberechnung" table. One row per room, with inline toggle for the
 * per-room deductions flag, a per-row "Neu berechnen" action (the
 * backend recomputes on every room/opening PUT anyway, this is for
 * when the user just wants to force a fresh run), and a bulk
 * "Wandflächen berechnen" button above the table.
 *
 * Amber highlight is the main UX signal — a row with
 * ``ceiling_height_source === "default"`` means the calculator fell
 * back to 2.50 m because nothing in the plan told us the height.
 * The user should confirm that height before any of these numbers
 * flow into an LV.
 */
/** Erklärtext über der Wandberechnung — Zahlen kommen aus
 * ``GET /abrechnungsregeln`` (dieselben Werte, mit denen gerechnet wird). */
function WandRegelText() {
  const { data: r } = useAbrechnungsregeln();
  return (
    <p className="mb-3 text-sm text-muted-foreground">
      Automatische Berechnung nach österreichischen Baustandards
      {r ? (
        <>
          : Treppenhaus-Aufschlag {fmtFaktor(r.treppenhaus_faktor)},
          Höhenzuschläge für Räume ab {fmtMeter(r.hoehenzuschlag_stufe1_ab_m)}{" "}
          ({fmtFaktor(r.hoehenzuschlag_stufe1_faktor)}) bzw. über{" "}
          {fmtMeter(r.hoehenzuschlag_stufe2_ueber_m)} (
          {fmtFaktor(r.hoehenzuschlag_stufe2_faktor)}). Öffnungen ab{" "}
          {fmtFlaeche(r.oeffnungsabzug_wand_ab_m2)} werden abgezogen. Ohne
          bekannte Raumhöhe wird mit {fmtMeter(r.standard_raumhoehe_m)}{" "}
          gerechnet.
        </>
      ) : (
        "."
      )}{" "}
      Amber-markierte Zeilen brauchen eine bestätigte Raumhöhe.
    </p>
  );
}

function WallCalculationTable({
  rooms,
  projectId,
  plansById,
  showPlanColumn,
  showOnlyActive = false,
  hasLvs = false,
  isLoadingLvs = false,
}: {
  rooms: Room[];
  projectId: string;
  /** v24.0 — same as RoomTable: lookup map + flag for the
   * aggregation-view Plan-Spalte. */
  plansById?: Map<string, Plan>;
  showPlanColumn?: boolean;
  /** v24.4.4 — shared Filter "Nur aktive zeigen". Wird vom
   * PlanAnalysisPage-Parent kontrolliert, damit Toggle gleichzeitig
   * obere und untere Tabelle filtert. */
  showOnlyActive?: boolean;
  /** v24.4.4 — gibt es mindestens 1 LV im Projekt? Steuert die
   * LV-Sync-Veraltet-Pille: ``true`` → klickbarer "Zum LV gehen"-
   * Link, ``false`` → "Jetzt LV erstellen"-Link auf die leere
   * LV-Liste. */
  hasLvs?: boolean;
  /** v24.4.4 — true solange ``GET /lv/projects/{id}/lv`` läuft.
   * In dem Fenster zeigen wir einen neutralen Pille-Text statt
   * zwischen den beiden Link-Varianten zu flackern. */
  isLoadingLvs?: boolean;
}) {
  const queryClient = useQueryClient();
  const { data: regeln } = useAbrechnungsregeln();
  const stdHoehe = regeln ? fmtMeter(regeln.standard_raumhoehe_m) : "Standard";
  const invalidate = () =>
    queryClient.invalidateQueries({ queryKey: ["rooms", projectId] });

  const bulkMutation = useMutation({
    mutationFn: () => bulkCalculateWalls(projectId),
    onSuccess: invalidate,
  });

  const toggleMutation = useMutation({
    mutationFn: ({ id, updates }: { id: string; updates: Partial<Room> }) =>
      updateRoom(id, updates),
    onSuccess: invalidate,
  });

  // Same wire shape as ``toggleMutation``, separate instance so that
  // an in-flight inline edit (perimeter / height) doesn't disable the
  // deduction toggles via ``isPending``, and vice versa. Cheap.
  const quickEditMut = useMutation({
    mutationFn: ({ id, updates }: { id: string; updates: Partial<Room> }) =>
      updateRoom(id, updates),
    onSuccess: invalidate,
  });

  const bulkError = bulkMutation.error ? normalizeError(bulkMutation.error) : null;

  // v24.3.2 — Vater-Bug Aufräum-UI. Räume bei denen Fläche oder
  // Umfang fehlen erscheinen im Mengenermittlungs-PDF mit Em-
  // Dashes statt Werten. Wir filtern sie aus der DB-Liste und
  // bieten dem User einen One-Click-Toggle "nur Mängelliste"
  // damit er gezielt nachpflegen kann, ohne durch 71 Räume zu
  // scrollen. Filter ist objektiv (area OR perimeter NULL) —
  // ai_confidence ist parallel als Spalte sichtbar, dient aber
  // nicht als Filter (kann false-positive sein: high-confidence-
  // Räume können trotzdem area-NULL haben).
  const incompleteRooms = useMemo(
    () => rooms.filter(
      (r) => r.area_m2 === null || r.perimeter_m === null,
    ),
    [rooms],
  );
  const [showOnlyIncomplete, setShowOnlyIncomplete] = useState(false);
  // v24.4.4 — ``showOnlyActive`` ist jetzt ein Prop vom Page-Parent
  // (statt lokalem State wie pre-v24.4.4). Damit filtert ein einziger
  // Toggle beide Tabellen (Räume + Wandberechnung) synchron, statt
  // dass der User in der Wandberechnung filtert und oben noch alle
  // Räume sieht. Computed-Werte (``activeRooms``, ``inactiveCount``)
  // bleiben lokal — sie werden in den Summen und der LV-Sync-Pille
  // gebraucht und müssen pro Render frisch sein.
  const activeRooms = useMemo(
    () => rooms.filter((r) => r.is_active),
    [rooms],
  );
  const inactiveCount = rooms.length - activeRooms.length;

  // Filter-Kombination: erst der Mängel-Filter (Fläche/Umfang fehlt),
  // dann der Aktiv-Filter darauf. Die beiden sind orthogonal — ein
  // User kann sich auf "unvollständige UND aktive" Räume fokussieren
  // wenn er nur das nachpflegen will, was wirklich ins PDF kommt.
  const filteredByIncomplete = showOnlyIncomplete ? incompleteRooms : rooms;
  const visibleRooms = showOnlyActive
    ? filteredByIncomplete.filter((r) => r.is_active)
    : filteredByIncomplete;

  // Totals row — handy for the estimator to sanity-check the whole
  // project at a glance. Sum over net because that's what flows into
  // the LV; nulls collapse to 0.
  //
  // v24.4.3 — Summen rechnen nur über AKTIVE Räume. Inaktive Räume
  // fließen auch nicht ins Mengenermittlungs-PDF und nicht in den
  // LV-Sync, daher wäre eine Summe inklusive Inaktiver hier
  // irreführend. (Pre-v24.4.3 war's bewusst ``rooms`` weil der
  // Mängelfilter nur die Anzeige, nicht die Berechnung änderte —
  // aber das Aktiv-Flag ändert tatsächlich die Berechnung.)
  // v24.4.x (Punkt 0) — die Wandflächen-Summe rechnet nur über Räume
  // MIT Wandbezug und echtem Umfang (siehe ``countsForWallSum``).
  // Außenflächen (Balkon/Terrasse/Loggia/Garten) und umfanglose Räume
  // fallen raus — sonst stünde eine Wandfläche da, die es baulich nicht
  // gibt.
  const wallRooms = useMemo(
    () => activeRooms.filter(countsForWallSum),
    [activeRooms],
  );
  const totalNet = wallRooms.reduce(
    (acc, r) => acc + (r.wall_area_net_m2 ?? 0),
    0
  );
  const totalGross = wallRooms.reduce(
    (acc, r) => acc + (r.wall_area_gross_m2 ?? 0),
    0
  );
  // v24.4.x (Punkt 0) — wie viele der gewerteten Räume rechnen noch mit
  // der Standard-Höhe 2,50 (= Schätzung, keine echte Höhe aus Schnitt)?
  // Sobald MINDESTENS einer dabei ist, ist die Summe (teils) geschätzt
  // und darf nicht als belastbare Liefermenge gelten.
  const estimatedWallRooms = wallRooms.filter(
    (r) => r.ceiling_height_source === "default",
  ).length;
  // Aktive Räume, die NICHT in die Wandsumme zählen (Außenfläche oder
  // ohne Umfang) — für den Transparenz-Hinweis "X nicht gewertet".
  const excludedFromWall = activeRooms.length - wallRooms.length;

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center justify-end gap-3">
        {/* The "X Räume ohne erkannte Raumhöhe" banner that used to
            live here was removed in v22: 2,50 m is the Austrian
            residential default and a soft fallback shouldn't read
            as a failure. The cell-level subtle hint on each row
            carries the same message without alarming the user.

            v24.4.4 — der "Nur aktive zeigen"-Filter ist von hier
            in die obere "Extrahierte Räume"-Header-Zeile gewandert.
            Ein einziger Toggle filtert jetzt beide Tabellen synchron.
            */}

        <button
          type="button"
          onClick={() => bulkMutation.mutate()}
          disabled={bulkMutation.isPending}
          className="flex items-center gap-1.5 rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50"
          title="Wandflächen für alle Räume neu berechnen"
        >
          {bulkMutation.isPending ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <Calculator className="h-3.5 w-3.5" />
          )}
          Wandflächen berechnen
        </button>
      </div>

      {/* v24.4.3 — LV-Sync-Veraltet Info-Pille. Erscheint sobald min.
          1 Raum deaktiviert ist; ohne diesen Hinweis würde der User
          nicht sehen, dass die LV-Wandflächen-Summen jetzt veraltet
          sind. Bewusst KEIN automatischer LV-Sync (würde gelockte /
          manuell editierte Positionen unerwartet überschreiben);
          stattdessen muss der User selbst entscheiden, wann er
          synchronisiert.

          v24.4.4 — die Pille schließt jetzt mit einem klickbaren Link
          ab. Drei Varianten je nach LV-Status:
            * isLoadingLvs       → neutraler Hinweis ohne Link, bis
                                   die ``/lv/projects/{id}/lv``-Query
                                   resolved.
            * hasLvs === true    → "Zum LV gehen →" auf die LV-Liste
                                   (`/app/projects/{id}/lv`).
            * hasLvs === false   → "Jetzt LV erstellen →" auf
                                   dieselbe Liste, die im Leer-Zustand
                                   einen "Erstellen"-Button rendert.
          Beides leitet auf die LV-Liste, weil der Sync-Button auf
          der jeweiligen LV-Detail-Seite sitzt — der User soll selber
          das passende LV wählen, falls mehrere existieren. */}
      {inactiveCount > 0 && (
        <div
          role="status"
          className="mb-3 flex flex-wrap items-start gap-2 rounded-md border border-blue-300 bg-blue-50 px-3 py-2 text-xs text-blue-900"
        >
          <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-blue-700" />
          <p className="flex-1">
            <strong>
              {inactiveCount}{" "}
              {inactiveCount === 1 ? "Raum" : "Räume"}
            </strong>{" "}
            aus der Berechnung ausgenommen. Die Bodenflächen-Aggregation
            und das Mengenermittlungs-PDF überspringen diese Räume
            automatisch.{" "}
            {isLoadingLvs ? (
              <span className="text-blue-700">
                LV-Status wird geladen…
              </span>
            ) : hasLvs ? (
              <>
                Falls ein LV im Projekt existiert, ist die Wandflächen-
                Synchronisation jetzt veraltet — bitte den Button „LV
                mit Wandflächen synchronisieren" im LV drücken.{" "}
                <Link
                  to={`/app/projects/${projectId}/lv`}
                  className="font-medium text-blue-800 underline hover:text-blue-900"
                  title="LV-Liste dieses Projekts öffnen"
                >
                  Zum LV gehen →
                </Link>
              </>
            ) : (
              <>
                Für dieses Projekt existiert noch kein LV — daher ist
                aktuell auch nichts zu synchronisieren.{" "}
                <Link
                  to={`/app/projects/${projectId}/lv`}
                  className="font-medium text-blue-800 underline hover:text-blue-900"
                  title="LV-Übersicht öffnen — dort gibt es einen ‚Neu erstellen'-Button"
                >
                  Jetzt LV erstellen →
                </Link>
              </>
            )}
          </p>
        </div>
      )}

      {bulkError && (
        <div
          role="alert"
          className="mb-3 flex items-start gap-2 rounded-md border border-destructive/30 bg-destructive/5 p-2.5 text-xs text-destructive"
        >
          <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <p className="flex-1">
            Berechnung fehlgeschlagen: {bulkError.message}
          </p>
        </div>
      )}

      {/* v24.3.2 — Mängelbanner. Erscheint nur wenn mind. 1 Raum
          unvollständig ist (Fläche oder Umfang NULL). Spiegelt das
          PDF-Callout-Verhalten in die Live-UI und gibt dem User
          einen One-Click-Filter um direkt zur Mängelliste zu
          springen — ohne durch 70+ Räume scrollen zu müssen. */}
      {incompleteRooms.length > 0 && (
        <div className="mb-3 rounded-md border border-amber-400 bg-amber-50 px-4 py-3">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="flex-1">
              <p className="text-sm font-medium text-amber-900">
                {incompleteRooms.length}{" "}
                {incompleteRooms.length === 1 ? "Raum" : "Räume"}{" "}
                unvollständig — Fläche oder Umfang fehlt.
              </p>
              <p className="mt-1 text-xs text-amber-800">
                Diese Räume erscheinen in der Mengenermittlung ohne
                Wandflächen-Werte. Bitte Fläche eintragen — der Umfang
                wird automatisch geschätzt.
              </p>
            </div>
            <button
              type="button"
              onClick={() => setShowOnlyIncomplete((s) => !s)}
              className="shrink-0 rounded-md border border-amber-500 bg-amber-100 px-3 py-1.5 text-xs font-medium text-amber-900 hover:bg-amber-200"
            >
              {showOnlyIncomplete
                ? "Alle Räume zeigen"
                : "Nur unvollständige zeigen"}
            </button>
          </div>
        </div>
      )}

      {/* v24.4.x (Punkt 0) — Schätzungs-Hinweis. Erscheint, sobald
          MINDESTENS ein in die Wandsumme gewerteter Raum noch mit der
          Standard-Höhe 2,50 m rechnet (= keine echte Höhe aus einem
          Schnitt). Die Wandfläche ist dann (teils) geschätzt und darf
          nicht als belastbare Liefer-/Endmenge gelten. */}
      {estimatedWallRooms > 0 && (
        <div
          role="status"
          className="mb-3 flex items-start gap-2 rounded-md border border-amber-400 bg-amber-50 px-4 py-3 text-sm text-amber-900"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
          <div>
            <p className="font-medium">
              Schätzung — Höhe = Standard {stdHoehe} bei {estimatedWallRooms} von{" "}
              {wallRooms.length} gewerteten Räumen.
            </p>
            <p className="mt-0.5 text-xs text-amber-800">
              Solange keine echte Raumhöhe aus einem Schnittplan vorliegt,
              ist die Wandfläche nur eine Schätzung und{" "}
              <strong>keine belastbare Liefer-/Endmenge</strong>.
            </p>
          </div>
        </div>
      )}

      <div className="overflow-x-auto rounded-lg border">
        <table className="w-full text-sm">
          <thead className="bg-muted/50">
            <tr>
              <th className="px-3 py-2 text-left font-medium">Raumname</th>
              {/* v24.0 — Plan-Spalte (Aggregations-Ansicht). */}
              {showPlanColumn && (
                <th className="px-3 py-2 text-left font-medium">Plan</th>
              )}
              <th className="px-3 py-2 text-right font-medium">
                Wandlänge m
              </th>
              <th className="px-3 py-2 text-right font-medium">
                Deckenhöhe m
              </th>
              <th className="px-3 py-2 text-left font-medium">Höhenquelle</th>
              <th className="px-3 py-2 text-right font-medium">Brutto m²</th>
              <th className="px-3 py-2 text-center font-medium">Abzüge</th>
              <th className="px-3 py-2 text-right font-medium">Netto m²</th>
              <th className="px-3 py-2 text-left font-medium">Raumtyp</th>
              <th className="px-3 py-2 text-right font-medium">Faktor</th>
              {/* v24.3.2 — KI-Konfidenz-Spalte. Zeigt für KI-
                  extrahierte Räume (source="ai") wie sicher sich
                  Vision bei diesem Raum war. Konfidenz < 0.7 wird
                  amber dargestellt — typisch für Balkone /
                  Stiegenhäuser / Bäder wo Vision die Maße nicht
                  zuverlässig findet. Manuell angelegte Räume
                  haben kein KI-Konfidenz-Datum und zeigen "—". */}
              <th className="px-3 py-2 text-right font-medium">
                KI-Konfidenz
              </th>
              {/* v24.4.3 — Aktiv-Toggle (is_active). Steuert ob der
                  Raum in Mengenermittlungs-PDF, Bodenflächen-
                  Aggregation und LV-Sync einbezogen wird. Inaktive
                  Zeilen werden komplett grau + durchgestrichen
                  dargestellt (siehe Row-className unten), damit der
                  User auf einen Blick sieht was nicht zählt — aber
                  die Daten sind weiterhin im Browser-State vorhanden
                  und können per Toggle re-aktiviert werden. */}
              <th className="px-3 py-2 text-center font-medium">Aktiv</th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {visibleRooms.map((room) => {
              const isDefault = room.ceiling_height_source === "default";
              const perimeterHint = perimeterAnnotation(room);
              // v24.4.3 — inaktive Räume optisch zurücknehmen. Bewusst
              // NICHT ``display:none`` (das wäre der Filter-Job) — die
              // Zeile bleibt sichtbar, aber halbtransparent und mit
              // Durchstreichung, damit der User auf einen Blick sieht
              // dass dieser Raum gerade nicht in die Berechnung
              // einfließt. Der Aktiv-Toggle in der letzten Spalte
              // bleibt voll opaque (per ``[&_td:last-child]:opacity-100``-
              // Override wäre möglich, aber 50%-Toggle ist auch
              // ablesbar und Sehrechte gehen nicht verloren).
              // Außenflächen (Balkon/Terrasse/Loggia/Garten): sichtbar,
              // aber ausgegraut und ohne Netto — sie zählen weder hier
              // noch im LV (gleiche Regel: backend/app/services/wall_scope.py).
              const aussen = isAussenflaeche(room);
              const rowClass = !room.is_active
                ? "bg-muted/10 opacity-50 [&_td:not(:last-child)]:line-through"
                : aussen
                  ? "bg-muted/20 text-muted-foreground"
                  : "hover:bg-muted/30";
              return (
                <tr key={room.id} className={rowClass}>
                  <td className="px-3 py-2 font-medium">
                    <UnitTag label={room.unit_label} />
                    {room.name}
                    {aussen && room.is_active && (
                      <span className="ml-2 inline-flex rounded-full bg-muted px-2 py-0.5 text-xs font-normal text-muted-foreground">
                        nicht gewertet – kein Innenwandbezug
                      </span>
                    )}
                    {room.is_staircase && (
                      <span
                        className="ml-2 inline-flex items-center gap-1 rounded-full bg-purple-100 px-2 py-0.5 text-xs text-purple-700"
                        title={`Treppenhaus — ${regeln ? fmtFaktor(regeln.treppenhaus_faktor) + " " : ""}Aufschlag`}
                      >
                        <Ruler className="h-3 w-3" />
                        Treppenhaus
                      </span>
                    )}
                  </td>
                  {/* v24.0 — Plan-Spalte (Aggregations-Ansicht). */}
                  {showPlanColumn && (
                    <td className="px-3 py-2 text-xs text-muted-foreground">
                      {room.plan_id
                        ? plansById?.get(room.plan_id)?.filename ?? "—"
                        : "—"}
                    </td>
                  )}
                  <td className="px-3 py-2 text-right">
                    {/* Wandlänge — annotation comes from
                        ``perimeterAnnotation`` (see lib/roomHints.ts).
                        Maps each ``perimeter_source`` to a hint badge
                        and tooltip that mirrors the v22.3 confidence
                        ladder. Red empty-state badge fires only when
                        perimeter_m is genuinely null. */}
                    <InlineNumericEdit
                      value={room.perimeter_m}
                      unit=""
                      state={room.perimeter_m === null ? "missing" : "ok"}
                      missingLabel="Bitte eintragen"
                      warningLabel=""
                      hint={perimeterHint.hint}
                      tooltip={perimeterHint.tooltip}
                      isSaving={quickEditMut.isPending}
                      onSave={(next) =>
                        quickEditMut.mutate({
                          id: room.id,
                          updates: { perimeter_m: next },
                        })
                      }
                      ariaLabel={`Wandlänge von ${room.name} bearbeiten`}
                    />
                  </td>
                  <td className="px-3 py-2 text-right">
                    {/* Deckenhöhe — zwei Zustände (v24.3.1).
                        - height_m IS NULL → red "Bitte eintragen".
                          Vor v24.3.1 hatte die KI-Pipeline einen
                          Bug der NULL stehen liess obwohl die
                          Wand-Calc-Cache mit 2,50 m gerechnet hatte.
                          Migration 024 backfillt Bestandsdaten;
                          v24.3.1 fixt die Pipeline; jetzt ist NULL
                          immer "der User hat es bewusst geleert"
                          oder ein manueller Raum ohne Hoehe.
                        - height_m present → vanilla value cell.
                          Subtler Hint mit Info-Icon wenn die Quelle
                          "default" ist (Standard-2,50, bitte
                          pruefen).

                        WICHTIG: Pre-v24.3.1 zeigte diese Zelle einen
                        Display-Override (NULL+default → 2,5), was
                        in Kombination mit dem ``InlineNumericEdit``-
                        "Same value → skip"-Guard dazu fuehrte, dass
                        die manuelle Bestaetigung des 2,50-Werts den
                        Save verschluckte (parsed=2.5 === value=2.5
                        vom Override → silent no-op). Resultat: PDF
                        zeigte "—". Override entfernt, UI ist
                        ehrlich. */}
                    <InlineNumericEdit
                      value={room.height_m}
                      unit=""
                      state={room.height_m === null ? "missing" : "ok"}
                      missingLabel="Bitte eintragen"
                      warningLabel=""
                      hint={
                        isDefault
                          ? "Standardwert — prüfen falls anders"
                          : undefined
                      }
                      tooltip={
                        room.height_m === null
                          ? "Raumhöhe fehlt — bitte aus Plan oder Schnitt messen"
                          : isDefault
                            ? `Standardwert ${stdHoehe} — bitte aus Schnittplan prüfen falls anders`
                            : "Deckenhöhe"
                      }
                      isSaving={quickEditMut.isPending}
                      onSave={(next) =>
                        quickEditMut.mutate({
                          id: room.id,
                          updates: { height_m: next },
                        })
                      }
                      ariaLabel={`Deckenhöhe von ${room.name} bearbeiten`}
                    />
                  </td>
                  <td className="px-3 py-2">
                    {isDefault ? (
                      // Höhenquelle: passive grey "Standard" pill.
                      // The actual edit affordance lives on the
                      // Deckenhöhe value cell — having it twice in a
                      // row was redundant once 2,50 m stopped being
                      // an alarm condition.
                      <span
                        className="rounded-full bg-gray-100 px-2 py-0.5 text-xs text-gray-700"
                        title={`Standardwert ${stdHoehe} — die Deckenhöhe-Zelle ist editierbar`}
                      >
                        Standard
                      </span>
                    ) : (
                      <span className="rounded-full bg-gray-100 px-2 py-0.5 text-xs text-gray-700">
                        {ceilingSourceLabel(room.ceiling_height_source)}
                      </span>
                    )}
                  </td>
                  <td className="px-3 py-2 text-right font-mono">
                    {fmt2(room.wall_area_gross_m2)}
                  </td>
                  <td className="px-3 py-2 text-center">
                    <label
                      className="inline-flex cursor-pointer items-center gap-1.5 text-xs"
                      title={
                        regeln
                          ? `Öffnungen ab ${fmtFlaeche(regeln.oeffnungsabzug_wand_ab_m2)} vom Netto abziehen`
                          : "Öffnungen vom Netto abziehen"
                      }
                    >
                      <input
                        type="checkbox"
                        checked={room.deductions_enabled}
                        disabled={toggleMutation.isPending}
                        onChange={(e) =>
                          toggleMutation.mutate({
                            id: room.id,
                            updates: {
                              deductions_enabled: e.target.checked,
                            },
                          })
                        }
                        aria-label={`Öffnungsabzüge für ${room.name}`}
                      />
                      <span className="text-muted-foreground">
                        {room.deductions_enabled ? "aktiv" : "aus"}
                      </span>
                    </label>
                  </td>
                  <td className="px-3 py-2 text-right font-mono font-medium">
                    {aussen ? "—" : fmt2(room.wall_area_net_m2)}
                  </td>
                  <td className="px-3 py-2 text-muted-foreground">
                    {room.room_type ?? "—"}
                  </td>
                  <td className="px-3 py-2 text-right font-mono text-xs">
                    {fmtFactor(room.applied_factor)}
                    <div
                      className={`font-sans text-[11px] leading-tight ${
                        looksLikeUnmarkedStaircase(room)
                          ? "text-amber-700"
                          : "text-muted-foreground"
                      }`}
                      title={
                        looksLikeUnmarkedStaircase(room)
                          ? `Typ oder Name deutet auf ein Treppenhaus. Der Aufschlag${regeln ? " " + fmtFaktor(regeln.treppenhaus_faktor) : ""} greift nur, wenn der Raum in der Gebäudestruktur als Treppenhaus markiert ist. Bitte prüfen.`
                          : undefined
                      }
                    >
                      {factorReason(room, regeln)}
                      {looksLikeUnmarkedStaircase(room) && " · bitte prüfen"}
                    </div>
                  </td>
                  <td className="px-3 py-2 text-right">
                    {/* v24.3.2 — KI-Konfidenz-Pille. Schwellwert 0.7
                        nach Anthropic-Empfehlung für Tool-Use-Trust;
                        unter 0.7 wird die Pille amber gefärbt, damit
                        Bauträger gezielt drüber schauen. Nur sichtbar
                        für KI-Räume — manuell angelegte Räume haben
                        kein Konfidenz-Datum (zeigt "—"). */}
                    {room.source === "ai" && room.ai_confidence !== null ? (
                      <span
                        className={
                          "inline-flex items-center rounded px-1.5 py-0.5 font-mono text-xs " +
                          (room.ai_confidence < 0.7
                            ? "bg-amber-100 text-amber-800"
                            : "bg-green-50 text-green-700")
                        }
                        title={
                          room.ai_confidence < 0.7
                            ? "Vision war unsicher bei diesem Raum — Maße bitte prüfen."
                            : "Vision-Extraktion mit hoher Konfidenz."
                        }
                      >
                        {(room.ai_confidence * 100).toFixed(0)}%
                      </span>
                    ) : (
                      <span className="text-xs text-muted-foreground">—</span>
                    )}
                  </td>
                  {/* v24.4.3 — Aktiv-Toggle. Selbes Pattern wie der
                      Abzüge-Toggle weiter oben in der Tabelle, daher
                      gleicher ``toggleMutation``-Hook und gleiche
                      Loading-/A11y-Behandlung. Beim Klick wird
                      ``is_active`` per PUT /rooms/{id} aktualisiert;
                      die LV-Wandflächen-Sync wird NICHT automatisch
                      gefeuert (siehe Info-Pille oben in der Sektion).
                      */}
                  <td className="px-3 py-2 text-center">
                    <label
                      className="inline-flex cursor-pointer items-center gap-1.5 text-xs"
                      title={
                        room.is_active
                          ? "Raum aus Berechnung ausnehmen (nicht zerstörerisch — Daten bleiben erhalten)"
                          : "Raum wieder in Berechnung einbeziehen"
                      }
                    >
                      <input
                        type="checkbox"
                        checked={room.is_active}
                        disabled={toggleMutation.isPending}
                        onChange={(e) =>
                          toggleMutation.mutate({
                            id: room.id,
                            updates: {
                              is_active: e.target.checked,
                            },
                          })
                        }
                        aria-label={`Aktiv-Status für ${room.name}`}
                      />
                      <span className="text-muted-foreground">
                        {room.is_active ? "aktiv" : "inaktiv"}
                      </span>
                    </label>
                  </td>
                </tr>
              );
            })}
          </tbody>
          <tfoot className="bg-muted/30">
            <tr className="font-medium">
              {/* v24.0 — Spans über die ersten 4 (oder 5 mit Plan-
                  Spalte) Spalten bis zur Brutto-m²-Zelle.
                  v24.3.2 — letzter Trailing-colSpan ist 3 (statt 2),
                  weil eine KI-Konfidenz-Spalte rechts dazugekommen
                  ist (Raumtyp + Faktor + KI-Konfidenz).
                  v24.4.3 — Trailing-colSpan ist jetzt 4 (Raumtyp +
                  Faktor + KI-Konfidenz + Aktiv).
                  v24.4.x (Punkt 0) — die Summe rechnet jetzt über
                  ``wallRooms`` (Räume mit Wandbezug + Umfang), nicht
                  mehr über alle aktiven. Label + Ausschluss-Zähler
                  entsprechend, plus Schätzungs-Marker an der Summe. */}
              <td className="px-3 py-2" colSpan={showPlanColumn ? 5 : 4}>
                Wandfläche über {wallRooms.length}{" "}
                {wallRooms.length === 1 ? "Raum" : "Räume"} mit Umfang
                {excludedFromWall > 0 && (
                  <span className="ml-2 text-xs font-normal text-muted-foreground">
                    ({excludedFromWall} ohne Wandbezug/Umfang nicht gewertet)
                  </span>
                )}
                {estimatedWallRooms > 0 && (
                  <span className="ml-2 inline-block rounded bg-amber-200 px-1.5 py-0.5 text-xs font-normal text-amber-900">
                    Schätzung · Höhe Standard {stdHoehe}
                  </span>
                )}
              </td>
              <td className="px-3 py-2 text-right font-mono">
                {fmt2(totalGross)}
              </td>
              <td className="px-3 py-2" />
              <td className="px-3 py-2 text-right font-mono">
                {fmt2(totalNet)}
              </td>
              <td className="px-3 py-2" colSpan={4} />
            </tr>
          </tfoot>
        </table>
      </div>
    </div>
  );
}


// ---------------------------------------------------------------------------
// v24.0 — Plan-Filter banner
// ---------------------------------------------------------------------------

/**
 * Filter banner that lets the user scope the rooms + Wandberechnungs-
 * tables to a single plan. Renders only when the project has more
 * than one plan (single-plan projects don't need the dropdown).
 *
 * The state lives one level up in ``PlanAnalysisPage``; this is a
 * pure controlled-component. Two interaction surfaces:
 *
 *   1. Native ``<select>`` dropdown — full plan list, plus the "Alle
 *      Pläne"-default. Listed in upload-order so the user can match
 *      against the plan-cards above.
 *   2. "Filter entfernen" button — only when a filter is active.
 *      Sets ``selectedPlanId`` back to ``null``.
 */
function PlanFilterBanner({
  plans,
  selectedPlanId,
  selectedPlan,
  onChange,
}: {
  plans: Plan[];
  selectedPlanId: string | null;
  selectedPlan: Plan | null;
  onChange: (next: string | null) => void;
}) {
  return (
    <div className="mb-4 flex flex-wrap items-center gap-3 rounded-md border border-border bg-muted/30 px-4 py-3">
      <Filter className="h-4 w-4 text-primary" />
      <label className="text-sm font-medium text-foreground" htmlFor="plan-filter">
        Plan-Filter:
      </label>
      <select
        id="plan-filter"
        value={selectedPlanId ?? ""}
        onChange={(e) => onChange(e.target.value || null)}
        className="rounded-md border bg-background px-2 py-1 text-sm focus:border-primary focus:outline-none focus:ring-1 focus:ring-primary"
      >
        <option value="">Alle Pläne ({plans.length})</option>
        {plans.map((p) => (
          <option key={p.id} value={p.id}>
            {p.filename}
          </option>
        ))}
      </select>
      {selectedPlan && (
        <>
          <span className="text-xs text-muted-foreground">
            Aktiv: <strong>{selectedPlan.filename}</strong>
          </span>
          <button
            type="button"
            onClick={() => onChange(null)}
            className="ml-auto flex items-center gap-1 rounded-md border px-2.5 py-1 text-xs font-medium hover:bg-accent"
          >
            <XIcon className="h-3 w-3" />
            Filter entfernen
          </button>
        </>
      )}
      {!selectedPlan && (
        <span className="ml-auto text-xs text-muted-foreground">
          Räume aller Pläne aggregiert. Plan-Spalte zeigt Herkunft.
        </span>
      )}
    </div>
  );
}


// ---------------------------------------------------------------------------
// v24.1 — Plan-Typ Toggle (Grundriss / Schnitt / Lageplan)
// ---------------------------------------------------------------------------

/**
 * Three-button segmented control above the upload dropzone. Pure
 * controlled component — state lives one level up in
 * ``PlanAnalysisPage`` and rides through the upload mutation as a
 * query-param. Visually echoes the same blue/amber/grey color
 * scheme used by the per-row badges so the user can correlate
 * "I'm uploading a schnitt" with the amber pill that shows up in
 * the list afterwards.
 *
 * Disabled while an upload is in flight (mutation pending) so the
 * toggle can't change mid-flight and produce a Plan with the wrong
 * persisted type.
 */
function PlanTypeToggle({
  value,
  onChange,
  disabled,
}: {
  value: PlanType;
  onChange: (next: PlanType) => void;
  disabled: boolean;
}) {
  // Build options inline so the order is stable and matches the
  // user's most-common-first reading. (PLAN_TYPE_LABELS as a
  // Record-iter has no guaranteed order across V8 versions for
  // historical keys, even if it works in practice.)
  const options: { value: PlanType; label: string; tone: string }[] = [
    {
      value: "grundriss",
      label: "Grundriss",
      tone:
        "data-[active=true]:bg-blue-100 data-[active=true]:text-blue-900 data-[active=true]:border-blue-300",
    },
    {
      value: "schnitt",
      label: "Schnitt",
      tone:
        "data-[active=true]:bg-amber-100 data-[active=true]:text-amber-900 data-[active=true]:border-amber-300",
    },
    {
      value: "lageplan",
      label: "Lageplan",
      tone:
        "data-[active=true]:bg-gray-100 data-[active=true]:text-gray-800 data-[active=true]:border-gray-300",
    },
  ];

  return (
    <div className="mb-3 rounded-md border bg-card p-3">
      <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-foreground">
        <span>Plan-Typ:</span>
      </div>
      <div className="flex flex-wrap gap-2">
        {options.map((opt) => {
          const active = value === opt.value;
          return (
            <button
              key={opt.value}
              type="button"
              data-active={active}
              onClick={() => onChange(opt.value)}
              disabled={disabled}
              className={`rounded-md border bg-background px-3 py-1.5 text-sm font-medium transition-colors hover:bg-accent disabled:cursor-not-allowed disabled:opacity-50 ${opt.tone}`}
              title={PLAN_TYPE_DESCRIPTIONS[opt.value]}
            >
              {opt.label}
            </button>
          );
        })}
      </div>
      <p className="mt-2 text-xs text-muted-foreground">
        {PLAN_TYPE_DESCRIPTIONS[value]}
      </p>
    </div>
  );
}
