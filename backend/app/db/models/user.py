import uuid
from datetime import date, datetime

from sqlalchemy import String, Boolean, Date, DateTime
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    full_name: Mapped[str] = mapped_column(String(255))
    company_name: Mapped[str | None] = mapped_column(String(255))
    # v24.3 — User-Profil-Branding fuer das Mengenermittlungs-PDF.
    # ``role`` (z.B. "Bautraeger", "Architekt") wird im Header neben
    # ``company_name`` ausgegeben; ``logo_path`` zeigt auf die Datei
    # im Upload-Verzeichnis, die der Renderer oben links einbettet.
    # Beide nullable — User ohne gepflegtes Profil bekommt im PDF
    # weiterhin nur Name+Email (Fallback-Logik im PDF-Header).
    role: Mapped[str | None] = mapped_column(String(100))
    logo_path: Mapped[str | None] = mapped_column(String(500))
    # 2026-12 — Plan, den Stripe (oder der Altbestand) gesetzt hat.
    # Neue Konten starten mit "free" (vorher "basis" gratis). Welcher
    # Plan WIRKLICH gilt, entscheidet ``subscriptions.plan_status``
    # (Freischaltung von Hand / Stripe / Bestand / Test / free).
    subscription_plan: Mapped[str] = mapped_column(
        String(50), default="free", server_default="free"
    )
    # 2026-12 — Zugang ohne Stripe (Rechnung durch die GmbH).
    # ``trial_ends_at``: Ende des 14-Tage-Tests (neue Konten).
    # ``manual_plan`` + ``manual_paid_until`` (einschließlich): von
    # Hand freigeschaltet; ``manual_plan_note`` z. B. Rechnungsnummer.
    # Nach Ablauf setzt der Nachtlauf ``manual_plan`` auf NULL und
    # schreibt einen Audit-Eintrag; das Datum bleibt zur Ansicht.
    trial_ends_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    manual_plan: Mapped[str | None] = mapped_column(String(50), nullable=True)
    manual_paid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    manual_plan_note: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    stripe_customer_id: Mapped[str | None] = mapped_column(String(255))
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(255))
    # 2026-12 — Stripe-Abo-Status ("active", "past_due", "unpaid",
    # "canceled", …) und Zeitpunkt des Events, das ihn gesetzt hat
    # (ältere, verspätet zugestellte Events werden ignoriert).
    stripe_subscription_status: Mapped[str | None] = mapped_column(String(30))
    stripe_status_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 2026-12 — UID-Nummer (B2B, Rechnung/Reverse Charge), im Checkout
    # abgefragt und an Stripe übergeben.
    vat_id: Mapped[str | None] = mapped_column(String(20))
    # DSGVO-compliant opt-in for marketing email. Defaults to False so
    # accounts start with no consent — required under Art. 7 DSGVO.
    marketing_email_opt_in: Mapped[bool] = mapped_column(Boolean, default=False)
    # Versions of the legal documents this user has CURRENTLY
    # accepted. Distinct from the canonical "what version is live
    # right now" pinned in ``app/legal_versions.py`` — when those
    # diverge, the SPA prompts the user via ``ConsentRefreshModal``
    # to re-accept on next login. NULL means "grandfathered in" —
    # users who registered before consent_snapshots existed (v23.2)
    # keep these columns null until a separate retroactive-consent
    # campaign runs (DS-1 follow-up). The full history of every
    # acceptance lives in the ``consent_snapshots`` table.
    current_privacy_version: Mapped[str | None] = mapped_column(String(20))
    current_terms_version: Mapped[str | None] = mapped_column(String(20))
    # v24.4.8 — Version der Unternehmer-Bestätigung iSd § 1 UGB, die
    # dieser User aktuell akzeptiert hat. NULL = "grandfathered"
    # (Konto existierte vor v24.4.8 und hat noch nie bestätigt). Wird
    # bei Registrierung gesetzt (Pflichtfeld in RegisterPage v24.4.8+),
    # beim ConsentRefreshModal-Flow erneut bestätigt nach Klausel-
    # Bumps, und vor jedem Stripe-Checkout serverseitig geprüft —
    # NULL → 400 mit Hinweis, der ConsentRefreshModal zu durchlaufen.
    current_business_terms_version: Mapped[str | None] = mapped_column(
        String(20)
    )
    # v23.8 — DSGVO Art. 6(1)(a) consent for anonymised usage
    # analytics. Default False; the analytics service short-circuits
    # without writing if this flag is False, so opt-in must be a
    # clear affirmative action by the user. The corresponding
    # consent_snapshots row is written by the consent service so the
    # opt-in moment is auditable independently of this column.
    analytics_consent: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    # User-self-selected branch (architect / builder / subcontractor /
    # unknown). Captured in every analytics event so the admin
    # dashboard can segment usage by branch without ever joining
    # back to identifying user data. NULL = "user hasn't picked
    # yet" (distinct from explicit "unknown").
    industry_segment: Mapped[str | None] = mapped_column(String(30))
    # v23.8 — admin gate. Replaces the v23.3 email allowlist for the
    # per-user analytics dashboard endpoint. The allowlist still
    # serves as a fallback (settings.admin_email_list); a user
    # with EITHER ``is_admin=True`` OR an email on the allowlist
    # passes the gate.
    is_admin: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    # Audit 2026-11 — Zeitpunkt, an dem der User den Bestätigungs-Link
    # aus der Registrierungs-Mail geöffnet hat. NULL = unbestätigt →
    # KI-Funktionen gesperrt (siehe ``subscriptions.require_feature``).
    # Bestandskonten hat Migration 030 auf ``now()`` gesetzt.
    email_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow)
