import { Routes, Route, Navigate } from "react-router-dom";
import { useAuth } from "./hooks/useAuth";
import { AppShell } from "./components/layout/AppShell";
import { ProtectedRoute } from "./components/ProtectedRoute";
import { PublicWithGate } from "./components/PublicWithGate";
import { PWAInstallPrompt } from "./components/PWAInstallPrompt";
import { ErrorOverlay, RootErrorBoundary } from "./components/ErrorOverlay";
import { LandingPage } from "./pages/LandingPage";
import { LoginPage } from "./pages/LoginPage";
import { RegisterPage } from "./pages/RegisterPage";
import { PasswordResetPage } from "./pages/PasswordResetPage";
import { PasswortVergessenPage } from "./pages/PasswortVergessenPage";
import { PasswortZuruecksetzenPage } from "./pages/PasswortZuruecksetzenPage";
import { DashboardPage } from "./pages/DashboardPage";
import { ProjectDetailPage } from "./pages/ProjectDetailPage";
import { StructurePage } from "./pages/StructurePage";
import { PlanAnalysisPage } from "./pages/PlanAnalysisPage";
import { LVEditorPage } from "./pages/LVEditorPage";
import { TemplatesPage } from "./pages/TemplatesPage";
import { ProfilePage } from "./pages/ProfilePage";
import { ApiKeysPage } from "./pages/ApiKeysPage";
import { SubscriptionPage } from "./pages/SubscriptionPage";
import { ChatPage } from "./pages/ChatPage";
import { ImpressumPage } from "./pages/ImpressumPage";
import { DatenschutzPage } from "./pages/DatenschutzPage";
import { AGBPage } from "./pages/AGBPage";
import { WartelisteBestaetigenPage } from "./pages/WartelisteBestaetigenPage";
import { WartelisteAbmeldenPage } from "./pages/WartelisteAbmeldenPage";
import { EmailBestaetigenPage } from "./pages/EmailBestaetigenPage";
import { ApiPricingPage } from "./pages/ApiPricingPage";
import { DevelopersPage } from "./pages/DevelopersPage";
import { PrivacySettingsPage } from "./pages/PrivacySettingsPage";
import { AdminAnalyticsPage } from "./pages/AdminAnalyticsPage";
import { WartelisteAdminPage } from "./pages/WartelisteAdminPage";
import { AdminKundenPage } from "./pages/AdminKundenPage";

function AuthenticatedApp() {
  return (
    <ProtectedRoute>
      <AppShell>
        <Routes>
          <Route path="/" element={<DashboardPage />} />
          <Route path="/projects/:id" element={<ProjectDetailPage />} />
          <Route path="/projects/:id/structure" element={<StructurePage />} />
          <Route path="/projects/:id/plans" element={<PlanAnalysisPage />} />
          <Route path="/projects/:id/lv/:lvId?" element={<LVEditorPage />} />
          <Route path="/templates" element={<TemplatesPage />} />
          <Route path="/chat" element={<ChatPage />} />
          <Route path="/profile" element={<ProfilePage />} />
          <Route path="/api-keys" element={<ApiKeysPage />} />
          <Route path="/subscription" element={<SubscriptionPage />} />
          {/* v23.8 — privacy settings + admin analytics. Both routes
              are mounted unconditionally; the admin page renders a
              local 403 fallback for non-admins (matches the backend
              gate) so we don't need a conditional route. */}
          <Route
            path="/settings/datenschutz"
            element={<PrivacySettingsPage />}
          />
          <Route
            path="/admin/analytics"
            element={<AdminAnalyticsPage />}
          />
          {/* v25.1 — Warteliste-Übersicht + Update-Versand. Gleiches
              Muster: unconditional mount, lokaler 403-Fallback. */}
          <Route
            path="/admin/warteliste"
            element={<WartelisteAdminPage />}
          />
          {/* 2026-12 — Kunden + Freischaltung von Hand (nur Admins). */}
          <Route path="/admin/kunden" element={<AdminKundenPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </AppShell>
    </ProtectedRoute>
  );
}

/**
 * v25 Warteliste — Öffentlich-Schalter für die Landing-Route.
 *
 * ``VITE_PUBLIC_LANDING=true`` nimmt NUR ``/`` aus dem Beta-Gate;
 * ``/login``, ``/register``, ``/api-pricing``, ``/developers`` und
 * die App bleiben unverändert dahinter. Default AUS: solange das
 * Impressum Platzhalter trägt, darf die Seite nicht öffentlich
 * werben (§ 5 ECG). Erst Firmendaten eintragen, dann die Variable
 * auf dem Deploy setzen (Vite backt sie beim Build ein — auf
 * Railway also Env-Variable setzen + neu deployen).
 */
const PUBLIC_LANDING = import.meta.env.VITE_PUBLIC_LANDING === "true";

export default function App() {
  const { user, isLoading } = useAuth();

  return (
    <RootErrorBoundary>
    {/* v24.4.1+ — CookieBanner entfernt. BauLV setzt keine Tracking-
        oder Analytics-Cookies ohne expliziten User-Consent (Analytics
        ist opt-in über die Datenschutz-Einstellungs-Seite, nicht
        cookie-basiert). Damit entfällt die Cookie-Consent-Pflicht
        nach ePrivacy/DSGVO. Session-Cookies sind technisch
        notwendig und brauchen kein Banner. */}
    <ErrorOverlay />
    <PWAInstallPrompt />
    <Routes>
      {/* Public routes.
       *
       * v24.4.2 — Beta-Gate: alle "publicly-reachable"-Seiten außer
       * Impressum / Datenschutz / AGB werden mit ``<PublicWithGate>``
       * umhüllt. Während der geschlossenen Beta-Phase blendet das
       * Wrapper bei Besuchern ohne JWT-Login und ohne gültiges
       * Beta-Session-Token die Coming-Soon-Seite ein.
       *
       * Legal-Routes (Impressum, Datenschutz, AGB) bleiben
       * absichtlich AUSSERHALB des Gates — Pflichtseiten nach ECG
       * §5 müssen für jeden Besucher erreichbar sein, auch ohne
       * Code-Eingabe, sonst Abmahn-Risiko.
       */}
      <Route
        path="/"
        element={
          isLoading ? (
            <div className="flex h-screen items-center justify-center">
              <div className="h-8 w-8 animate-spin rounded-full border-4 border-primary border-t-transparent" />
            </div>
          ) : user ? (
            <Navigate to="/app" replace />
          ) : PUBLIC_LANDING ? (
            <LandingPage />
          ) : (
            <PublicWithGate>
              <LandingPage />
            </PublicWithGate>
          )
        }
      />
      <Route
        path="/login"
        element={
          user && !isLoading ? (
            <Navigate to="/app" replace />
          ) : (
            <PublicWithGate>
              <LoginPage />
            </PublicWithGate>
          )
        }
      />
      <Route
        path="/register"
        element={
          user && !isLoading ? (
            <Navigate to="/app" replace />
          ) : (
            <PublicWithGate>
              <RegisterPage />
            </PublicWithGate>
          )
        }
      />
      {/* Old English route — kept for backward compatibility with
          any external link or bookmark from before v23.4. New flow
          is at /passwort-vergessen + /passwort-zuruecksetzen. */}
      <Route
        path="/password-reset"
        element={
          <PublicWithGate>
            <PasswordResetPage />
          </PublicWithGate>
        }
      />
      {/* DS-3 (v23.4) — functional password-reset flow. */}
      <Route
        path="/passwort-vergessen"
        element={
          <PublicWithGate>
            <PasswortVergessenPage />
          </PublicWithGate>
        }
      />
      <Route
        path="/passwort-zuruecksetzen"
        element={
          <PublicWithGate>
            <PasswortZuruecksetzenPage />
          </PublicWithGate>
        }
      />

      {/* Legal pages — always publicly reachable, regardless of auth
          state OR beta-gate state. NICHT mit ``PublicWithGate``
          umhüllen — sonst wäre das Impressum hinter dem Gate
          versteckt und das wäre ein Verstoß gegen ECG §5
          (Impressumpflicht). */}
      <Route path="/impressum" element={<ImpressumPage />} />
      <Route path="/datenschutz" element={<DatenschutzPage />} />
      <Route path="/agb" element={<AGBPage />} />

      {/* Warteliste-Bestätigen/-Abmelden (v25) — wie die Legal-
          Routes bewusst OHNE Beta-Gate: die Links kommen aus
          E-Mails und müssen ohne Beta-Code funktionieren; Abmelden
          muss sogar immer möglich sein. */}
      <Route
        path="/warteliste/bestaetigen"
        element={<WartelisteBestaetigenPage />}
      />
      <Route
        path="/warteliste/abmelden"
        element={<WartelisteAbmeldenPage />}
      />
      {/* Audit 2026-11 — Konto-E-Mail bestätigen; Link aus der
          Registrierungs-Mail, daher ebenfalls ohne Beta-Gate. */}
      <Route path="/email-bestaetigen" element={<EmailBestaetigenPage />} />

      {/* v23.7 — public marketing + technical landing pages for the
          MCP API. Auch in der Beta-Phase hinter dem Gate, damit
          keine Werbe-Aussagen ohne vollständiges Impressum/AGB
          öffentlich sichtbar sind. Tier-CTAs verlinken auf
          /app/api-keys — eingeloggte User sehen die Seiten normal,
          ProtectedRoute bouncet Logged-Out auf /login (= ebenfalls
          hinter Gate). */}
      <Route
        path="/api-pricing"
        element={
          <PublicWithGate>
            <ApiPricingPage />
          </PublicWithGate>
        }
      />
      <Route
        path="/developers"
        element={
          <PublicWithGate>
            <DevelopersPage />
          </PublicWithGate>
        }
      />

      {/* Protected app routes */}
      <Route path="/app/*" element={<AuthenticatedApp />} />

      {/* Fallback */}
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
    </RootErrorBoundary>
  );
}
