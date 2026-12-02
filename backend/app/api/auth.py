import io
import logging
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    Depends,
    File,
    Header,
    HTTPException,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update as sql_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import (
    get_current_session,
    get_current_user,
    hash_password,
    issue_session,
    verify_password,
)
from app.db.models.api_key import ApiKey
from app.db.models.audit import AuditLogEntry
from app.db.models.password_reset_token import PasswordResetToken
from app.db.models.project import Project
from app.db.models.session import UserSession
from app.db.models.user import User
from app.db.session import get_db
from app.schemas.user import (
    AccountDeletionRequest,
    AdminAnalyticsDashboard,
    AdminTopTemplate,
    AnalyticsConsentResponse,
    AnalyticsConsentUpdate,
    AuditLogEntryResponse,
    ConsentRefreshRequest,
    LegalVersionsResponse,
    PasswordChangeRequest,
    PasswordResetConfirm,
    PasswordResetRequest,
    PrivacySettingsUpdate,
    SessionResponse,
    TokenResponse,
    UserAnalyticsEventResponse,
    UserLogin,
    UserRegister,
    UserResponse,
    UserUpdate,
)
from app.services.audit import (
    EVENT_ACCOUNT_DELETED,
    EVENT_DATA_EXPORTED,
    EVENT_LOGIN,
    EVENT_LOGIN_FAILED,
    EVENT_PASSWORD_CHANGED,
    EVENT_PASSWORD_RESET_COMPLETED,
    EVENT_PASSWORD_RESET_REQUESTED,
    EVENT_PRIVACY_UPDATED,
    EVENT_REGISTER,
    EVENT_SESSION_REVOKED,
    EVENT_SESSIONS_REVOKED_ALL,
    log_event,
)
from app.services.email import (
    send_email_verification_email,
    send_password_reset_email,
)
from app.services import email_verification
from app.api.beta_gate import _verify_token as _verify_beta_token
from app.services.password_reset import (
    mark_token_used,
    mint_reset_token,
    verify_reset_token,
)
from app.services.consent import (
    record_analytics_optin_change,
    record_consent_refresh,
    record_marketing_optin_change,
    record_registration_consent,
)
from app.services.dsgvo import build_export_zip, delete_user_account
from app.services import analytics as analytics_service
from app.db.models.analytics import (
    ALLOWED_INDUSTRY_SEGMENTS,
    EVENT_USER_SIGNUP,
    INDUSTRY_UNKNOWN,
    UsageAnalyticsEvent,
)
from app.legal_versions import (
    BUSINESS_TERMS_DATE,
    BUSINESS_TERMS_VERSION,
    PRIVACY_POLICY_DATE,
    PRIVACY_POLICY_VERSION,
    TERMS_DATE,
    TERMS_VERSION,
)
from app.config import settings
from app.subscriptions import (
    BETA_PROJECT_LIMIT_SENTINEL,
    PROJECT_LIMITS,
    get_feature_matrix,
    plan_status,
    trial_end_for_new_account,
)
from app import auth_rate_limit

logger = logging.getLogger(__name__)

router = APIRouter()


# v24.4.1+ — Passwort-Mindestlänge + Common-Password-Blacklist.
# Mindestlänge gegen Brute-Force; Blacklist gegen die offensichtlich-
# schwachen Defaults die Bots als Erstes durchprobieren. 10 Zeichen
# entspricht NIST-Empfehlung (SP 800-63B) für nicht-MFA-gesicherte
# Accounts. 8 war pre-v24.4.1 — zu kurz nach heutigen Standards.
MIN_PASSWORD_LENGTH = 10

# Bewusst kurze Exact-Match-Liste — die 20 absolut häufigsten
# Default-Passwörter laut HIBP-Pwned-Passwords-Statistik 2024.
# Wir machen KEINEN vollständigen Pwned-Lookup (das würde einen
# externen API-Call pro Registrierung kosten und Latenz hinzufügen).
# Diese Liste fängt die "first guess"-Versuche ab; Bot-Schutz ist
# Aufgabe des Rate-Limits.
_COMMON_PASSWORDS: frozenset[str] = frozenset(
    s.lower() for s in [
        "password", "password1", "password123",
        "12345678", "123456789", "1234567890",
        "qwertyuiop", "qwerty1234", "asdf1234",
        "letmein123", "admin1234", "welcome123",
        "passwort1", "passwort123", "geheim123",
        "iloveyou1", "monkey1234", "dragon1234",
        "sunshine1", "princess1",
    ]
)


# v24.4.1-followup — Prefix-Match gegen klassische Bot-Probe-Varianten.
#
# Hintergrund: Smoke-Test ergab dass "password12" durch die alte
# Exact-Match-Liste durchrutschte (zwischen "password1" und
# "password123" geschlüpft). Die Exact-Liste deckt das nicht ab und
# wir können nicht jede Variation ("password!", "password2024",
# "password.", …) enumerieren. Stattdessen blockieren wir jedes
# Passwort dessen lowercased Form mit einem dieser Präfixe beginnt.
# Damit fallen Bot-Variations-Pattern wie "password*", "qwerty*",
# "12345*" pauschal.
#
# Trade-off bewusst gewählt: ein User der "passworteichendiele2024"
# tippt wird auch blockiert — obwohl das Passwort objektiv stark ist
# (24 Zeichen mit Zahlen). Im Bauträger-Kontext akzeptabel: wer
# "passwort..." als Anfang schreibt, sollte nochmal nachdenken.
# Falls die Restriktion sich in der Praxis als zu eng erweist,
# lässt sich die Liste leicht kürzen.
#
# Sortierung: gruppiert nach Familie, intern nach Häufigkeit.
# Lowercase-Form ist Pflicht — der Match-Code lowered() das Input.
_COMMON_PASSWORD_PREFIXES: tuple[str, ...] = (
    # password-Familie (EN + DE)
    "password",
    "passwort",
    # Tastatur-Walks (QWERTY, QWERTZ-DE, AZERTY-FR)
    "qwerty",
    "qwertz",
    "azerty",
    # Numerische Sequenzen
    "12345",
    "11111",
    "00000",
    # Account-Defaults / Setup-Passwörter
    "admin",
    "letmein",
    "welcome",
    "willkommen",
    # Klassische personalisierte Defaults
    "monkey",
    "dragon",
    "sunshine",
    "princess",
    "iloveyou",
    # Tastatur-Diagonalen / Memorable-Patterns
    "abc123",
    "1q2w3e",
    "asdf",
    "asdfgh",
    # AT/DE-typische Schwach-Wörter
    "geheim",
    "passwort1",  # explizit als Präfix damit "passwort1abc" auch matched
)


def _validate_password_strength(password: str) -> None:
    """Raise ``HTTPException`` if the password is too weak.

    Centralized so register / change-password / reset-confirm all
    apply the same rules. Failure mode: 400 with a German message
    the frontend can display verbatim.

    Drei Stufen:
      1. Mindest-Länge (``MIN_PASSWORD_LENGTH``)
      2. Exact-Match gegen ``_COMMON_PASSWORDS`` (Bestandsliste)
      3. Prefix-Match gegen ``_COMMON_PASSWORD_PREFIXES`` (v24.4.1-
         followup — fängt Variations wie ``password12``,
         ``qwerty98765`` etc.)

    Alle drei Stufen fail-fast mit derselben 400-Antwort; die UI
    rendert die Detail-Message verbatim als Inline-Fehler.
    """
    if len(password) < MIN_PASSWORD_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Das Passwort muss mindestens {MIN_PASSWORD_LENGTH} "
                f"Zeichen lang sein."
            ),
        )
    lowered = password.lower()
    if lowered in _COMMON_PASSWORDS:
        raise HTTPException(
            status_code=400,
            detail=(
                "Dieses Passwort ist zu häufig in Bot-Listen vertreten. "
                "Bitte wählen Sie ein weniger geläufiges Passwort."
            ),
        )
    # v24.4.1-followup — Prefix-Check. Eines der bekannten Bot-Probe-
    # Präfixe → block, auch wenn das Passwort länger ist als die
    # Mindestlänge. "password12" / "Password12" / "PASSWORD12"
    # landen alle hier.
    for prefix in _COMMON_PASSWORD_PREFIXES:
        if lowered.startswith(prefix):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Dieses Passwort beginnt mit einem häufigen Schwach-"
                    "Wort (z.B. ``password``, ``qwerty``, ``12345``). "
                    "Bitte wählen Sie einen weniger vorhersehbaren "
                    "Anfang."
                ),
            )


# v24.3 — Profil-Branding: zulaessige Logo-MIME-Types + Max-Size.
# Bewusst eng gehalten — PNG/JPG decken jeden Bauunternehmer-Fall ab,
# WebP/SVG sind Footguns (SVG = XSS-Vektor in einem PDF-Renderer,
# WebP-Decoder hatte 2023 mehrere CVEs). Limit 2 MB folgt der Spec.
_LOGO_ALLOWED_MIMES: frozenset[str] = frozenset(
    {"image/png", "image/jpeg"}
)
_LOGO_ALLOWED_MAGIC: tuple[bytes, ...] = (
    b"\x89PNG\r\n\x1a\n",  # PNG signature
    b"\xff\xd8\xff",        # JPEG SOI marker
)
_LOGO_MAX_BYTES = 2 * 1024 * 1024


# Literal confirmation string the client must echo back when deleting an
# account. Kept as a module constant so frontend and backend can stay in
# sync via a single grep.
DELETE_CONFIRMATION_PHRASE = "LÖSCHEN"


def _user_response(user: User) -> UserResponse:
    """Build a ``UserResponse`` including the canonical legal-version
    pins from ``app.legal_versions``.

    ``UserResponse`` carries four version fields (``accepted_*`` from
    the user row, ``required_*`` from the server constants) so the
    SPA can compute ``needs_consent_refresh`` without an extra
    ``GET /api/legal/versions`` round-trip on every page load.
    Centralising the construction here keeps every endpoint in
    lock-step — adding a new field later is one diff, not five.
    """
    # 2026-12 — ``subscription_plan`` ist jetzt der WIRKSAME Plan
    # (von Hand / Stripe / Bestand / Test / free), nicht mehr nur die
    # Spalte. Quelle + Daten dazu, damit die SPA "Test endet am …"
    # anzeigen kann.
    status = plan_status(user)
    return UserResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        company_name=user.company_name,
        # v24.3 — Profil-Branding. ``has_logo`` aus dem nullable
        # ``logo_path`` abgeleitet, damit die Settings-Seite nicht
        # den Server-Pfad sehen muss (Pfad bleibt serverseitig).
        role=user.role,
        has_logo=user.logo_path is not None,
        subscription_plan=status.plan,
        plan_source=status.source,
        trial_ends_at=status.trial_ends_at,
        paid_until=status.paid_until if status.manual_active else None,
        stripe_customer_id=user.stripe_customer_id,
        marketing_email_opt_in=user.marketing_email_opt_in,
        accepted_privacy_version=user.current_privacy_version,
        accepted_terms_version=user.current_terms_version,
        required_privacy_version=PRIVACY_POLICY_VERSION,
        required_terms_version=TERMS_VERSION,
        # v24.4.8 — Unternehmer-Bestätigung. ``accepted_business_terms_version``
        # ist NULL für Bestandsuser vor v24.4.8 (grandfathered) — diese
        # triggern den ConsentRefreshModal beim nächsten Login.
        accepted_business_terms_version=user.current_business_terms_version,
        required_business_terms_version=BUSINESS_TERMS_VERSION,
        # v23.8 — analytics state. The frontend reads these to
        # render the privacy-settings page + the admin nav entry.
        analytics_consent=user.analytics_consent,
        industry_segment=user.industry_segment,
        is_admin=user.is_admin,
        email_verified=user.email_verified_at is not None,
        created_at=user.created_at,
    )


def _normalise_industry(raw: str | None) -> str | None:
    """Reject anything outside the canonical industry-segment set.

    Accepts ``None`` (user hasn't picked) and the four canonical
    values; everything else returns ``None`` rather than raising
    so a stale frontend can't 500 the registration flow with a
    typo.
    """
    if raw is None:
        return None
    if raw in ALLOWED_INDUSTRY_SEGMENTS:
        return raw
    return None


def _email_audit_hash(email: str) -> str:
    """SHA-256-Pseudonymisierung einer Email für Audit-Log-Meta-Felder.

    v24.4.9 — überall dort verwendet, wo eine Email als Beweis-Spur in
    ``audit_log.meta`` landet aber nicht als Klartext überleben soll.
    Konkret zwei Konflikte mit DSGVO Art. 17:

      * Account-Löschung: die Audit-Zeile überlebt den User-Delete
        (FK-SET-NULL), darf aber keine personenbezogenen Daten
        weiter führen. Klartext-Email war's bisher.
      * Password-Reset-Probes: Bot-Versuche auf nicht-existierende
        Konten landeten als Klartext-Email im Audit-Log; ein Lese-
        Zugriff auf die Tabelle hätte eine Liste aller jemals
        geprobten Emails enthalten (Account-Enumeration-Risiko).

    Format: ``sha256(settings.analytics_salt + ':' + email)`` als
    64-char hex. Gleiches GRUNDPRINZIP (SHA-256 + analytics_salt)
    wie ``app.services.analytics.hash_user_id`` — aber bewusst NICHT
    byte-identisches Format: dort ist es ``sha256(user_id_hex + '::'
    + salt)`` (Salt hinten, ``::``-Separator), hier Salt vorne mit
    ``:``-Separator. Die beiden Hash-Räume sind also getrennt;
    innerhalb DIESES Helpers gilt: derselbe Hash für dieselbe Email
    + Salt erlaubt forensische Korrelation ("wurde die Email zweimal
    angefragt?") ohne Klartext zu speichern.

    Der Salt rotiert prinzipiell nicht; falls doch, bleibt die
    Korrelation innerhalb einer Salt-Generation erhalten und bricht
    nur über den Bump hinweg (dokumentiert in
    ``app/config.py:analytics_salt``).
    """
    from app.privacy import email_hash

    return email_hash(email)


async def _revoke_all_api_keys(
    db: AsyncSession, user_id: UUID, now: datetime
) -> None:
    """Widerruft alle aktiven API-Keys (PATs) eines Users.

    Security-Fix (Review 2026-10): Passwort-Reset und -Wechsel haben
    bisher nur die Browser-Sessions beendet. Ein Angreifer, der das
    Passwort einmal kannte und sich einen PAT angelegt hat, behielt
    damit über ``/mcp`` dauerhaft Zugriff. Wer sein Passwort ändert,
    reagiert typischerweise genau auf so einen Verdacht — also gehen
    die Keys mit. Neue Keys lassen sich danach sofort wieder anlegen.
    """
    await db.execute(
        sql_update(ApiKey)
        .where(
            ApiKey.user_id == user_id,
            ApiKey.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )


def _is_admin(user: User) -> bool:
    """Admin gate — only the persistent ``users.is_admin`` flag counts.

    Security-Fix (Review 2026-10): der frühere Fallback auf die
    ``ADMIN_EMAILS``-Liste ist entfernt. Registrierung prüft nicht,
    ob jemand die E-Mail-Adresse besitzt — wer eine gelistete, noch
    unregistrierte Adresse zuerst registriert hätte, wäre Admin
    gewesen. Bestehende Admins wurden per Migration 029 auf das Flag
    übernommen.
    """
    return bool(getattr(user, "is_admin", False))


# ---------------------------------------------------------------------------
# Register / login / profile
# ---------------------------------------------------------------------------


@router.post("/register", response_model=TokenResponse, status_code=201)
async def register(
    data: UserRegister,
    request: Request,
    db: AsyncSession = Depends(get_db),
    x_beta_token: str | None = Header(default=None),
):
    """Create a new user account with DSGVO Art. 7 consent capture.

    The request body must carry the version strings of the privacy
    policy and terms-of-service the user just saw. We refuse with
    409 if those don't match what the server currently serves —
    a stale tab can't sneak a user in under an outdated policy.

    Two atomic side-effects fire on success: the User row gets
    ``current_privacy_version`` / ``current_terms_version`` /
    ``marketing_email_opt_in`` set, AND a row in
    ``consent_snapshots`` records the moment + IP + UA forensically.
    Both writes share the surrounding transaction, so an audit
    failure rolls back the registration too — consent evidence is
    not best-effort.
    """
    # Security-Härtung (Audit 2026-06) — Brute-Force-/Abuse-Bremse pro
    # IP, bevor irgendeine DB-Arbeit passiert.
    auth_rate_limit.enforce("register", request)

    # Audit 2026-11 — Beta-Gate serverseitig. Vorher prüfte nur die SPA
    # den Beta-Code; ein direkter API-Aufruf legte ohne Code ein Konto
    # an (und bekam mit BETA_UNLOCK_ALL_FEATURES alle KI-Funktionen).
    if settings.registration_requires_beta and not _verify_beta_token(
        x_beta_token or ""
    ):
        raise HTTPException(
            status_code=403,
            detail=(
                "Registrierung nur mit gültigem Beta-Zugang möglich. "
                "Bitte geben Sie den Beta-Code erneut ein."
            ),
        )

    # Version-mismatch guard. The frontend reads the canonical
    # versions from ``GET /api/legal/versions`` (or
    # ``/api/auth/me``'s ``required_*`` fields) and ships them back
    # here on submit. If the user kept a tab open across a privacy
    # bump, those strings won't match — better a clean 409 ("please
    # reload and re-accept") than registering them under stale
    # text.
    if data.accepted_privacy_version != PRIVACY_POLICY_VERSION:
        raise HTTPException(
            status_code=409,
            detail=(
                "Die Datenschutzerklärung wurde aktualisiert. "
                "Bitte laden Sie die Seite neu und akzeptieren Sie "
                "die aktuelle Version."
            ),
        )
    if data.accepted_terms_version != TERMS_VERSION:
        raise HTTPException(
            status_code=409,
            detail=(
                "Die AGB wurden aktualisiert. Bitte laden Sie die "
                "Seite neu und akzeptieren Sie die aktuelle Version."
            ),
        )
    # v24.4.8 — Unternehmer-Bestätigung (B2B-Abgrenzung). Stale-Tab-
    # Schutz analog Privacy/Terms.
    if data.accepted_business_terms_version != BUSINESS_TERMS_VERSION:
        raise HTTPException(
            status_code=409,
            detail=(
                "Die Unternehmer-Bestätigung wurde aktualisiert. "
                "Bitte laden Sie die Seite neu und akzeptieren Sie "
                "die aktuelle Version."
            ),
        )

    # v24.4.1+ — Passwort-Stärke vor dem Email-Existence-Check.
    # Diese Reihenfolge ist bewusst — wir verraten keine Konto-
    # Existenz an einen Angreifer der ein zu schwaches Passwort
    # probiert (er sieht "Passwort zu schwach" statt
    # "Email schon registriert").
    _validate_password_strength(data.password)

    existing = await db.execute(
        select(User).where(User.email == data.email.lower().strip())
    )
    if existing.scalars().first():
        raise HTTPException(
            status_code=409,
            detail="Diese E-Mail-Adresse ist bereits registriert.",
        )

    # v23.8 — normalise the industry choice. ``None`` means "user
    # didn't pick" — distinct from explicit "unknown". We coerce
    # unrecognised strings to ``None`` rather than raising so a
    # stale frontend can't 500 the registration flow with a typo.
    industry = _normalise_industry(data.industry_segment)

    user = User(
        email=data.email.lower().strip(),
        password_hash=hash_password(data.password),
        full_name=data.full_name,
        company_name=data.company_name,
        # 2026-12 — kein Gratis-"basis" mehr: neue Konten starten
        # "free" mit 14-Tage-Test (``TRIAL_DAYS``, Plan TRIAL_PLAN).
        subscription_plan="free",
        trial_ends_at=trial_end_for_new_account(),
        marketing_email_opt_in=data.marketing_optin,
        current_privacy_version=PRIVACY_POLICY_VERSION,
        current_terms_version=TERMS_VERSION,
        # v24.4.8 — Unternehmer-Bestätigung bei Registrierung
        # gesetzt; vor jedem Stripe-Checkout serverseitig erneut
        # gegen die kanonische Version geprüft (siehe stripe_api.py).
        current_business_terms_version=BUSINESS_TERMS_VERSION,
        analytics_consent=data.analytics_consent,
        industry_segment=industry,
    )
    db.add(user)
    await db.flush()
    await db.refresh(user)

    # DSGVO Art. 7 evidence row. Bound to the same transaction as
    # the user write — if either fails, both roll back. v23.8
    # captures the analytics-consent flag too so the registration
    # snapshot is a complete picture of the consent baseline.
    await record_registration_consent(
        db,
        user_id=user.id,
        privacy_version=PRIVACY_POLICY_VERSION,
        terms_version=TERMS_VERSION,
        # v24.4.8 — Unternehmer-Bestätigung als Teil des Registrierungs-
        # Snapshots. Damit ist die Beweiskette vollständig: ein
        # einzelner EVENT_REGISTRATION-Snapshot dokumentiert die
        # akzeptierte UGB-Klausel mit IP+UA.
        business_terms_version=BUSINESS_TERMS_VERSION,
        marketing_optin=data.marketing_optin,
        analytics_consent=data.analytics_consent,
        request=request,
    )

    token = await issue_session(db, user, request)
    await log_event(
        db, event_type=EVENT_REGISTER, user_id=user.id, request=request,
        meta={
            "marketing_optin": data.marketing_optin,
            "analytics_consent": data.analytics_consent,
        },
    )
    # v23.8 — fire the user_signup analytics event. Gated on
    # ``analytics_consent``; the service short-circuits when the
    # user opted out, so this is a no-op in that case. We pass
    # the industry as the only payload field — the service
    # whitelist accepts only that key for ``user_signup``.
    await analytics_service.record_event(
        db,
        event_type=EVENT_USER_SIGNUP,
        user=user,
        event_data={"industry": industry or INDUSTRY_UNKNOWN},
    )
    # Audit 2026-11 — Double-Opt-In. Fire-and-forget wie beim
    # Passwort-Reset; ohne Bestätigung bleiben nur die KI-Funktionen zu.
    send_email_verification_email(
        to_email=user.email,
        verify_token=email_verification.mint_verify_token(
            user_id=user.id, email=user.email
        ),
        user_name=user.full_name or None,
    )
    return TokenResponse(access_token=token, user=_user_response(user))


# ---------------------------------------------------------------------------
# E-Mail-Bestätigung (Audit 2026-11)
# ---------------------------------------------------------------------------


class VerifyEmailRequest(BaseModel):
    token: str = Field(min_length=1, max_length=300)


@router.post("/verify-email")
async def verify_email(
    data: VerifyEmailRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Bestätigungs-Link einlösen. Ohne Login, damit der Link auch in
    einem anderen Browser funktioniert. Idempotent."""
    auth_rate_limit.enforce("verify-email", request)
    parsed = email_verification.parse_verify_token(data.token)
    user = await db.get(User, parsed[0]) if parsed else None
    if (
        parsed is None
        or user is None
        or not email_verification.signature_matches(
            user_id=user.id, email=user.email, expires_at=parsed[1], sig=parsed[2]
        )
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                "Der Bestätigungs-Link ist ungültig oder abgelaufen. "
                "Nach dem Login können Sie einen neuen anfordern."
            ),
        )
    if user.email_verified_at is None:
        user.email_verified_at = datetime.now(timezone.utc)
        # Explizit committen: der Commit in ``get_db`` läuft erst nach
        # der Antwort — die SPA lädt direkt danach ``/me`` neu und sähe
        # sonst noch ``email_verified=false``.
        await db.commit()
    return {"status": "verified"}


@router.post("/verify-email/resend", status_code=202)
async def resend_verification_email(
    request: Request,
    user: User = Depends(get_current_user),
):
    """Bestätigungs-Mail erneut schicken (3 / h pro Konto)."""
    if user.email_verified_at is not None:
        return {"status": "already_verified"}
    auth_rate_limit.enforce("verify-email-resend", request, account=str(user.id))
    send_email_verification_email(
        to_email=user.email,
        verify_token=email_verification.mint_verify_token(
            user_id=user.id, email=user.email
        ),
        user_name=user.full_name or None,
    )
    return {"status": "sent"}


@router.post("/login", response_model=TokenResponse)
async def login(
    data: UserLogin,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    attempted_email = data.email.lower().strip()
    # Security-Härtung (Audit 2026-06) — Brute-Force-Bremse pro IP UND
    # pro Konto. Der Konto-Bucket greift auch, wenn ein Angreifer die
    # IP (bzw. X-Forwarded-For) rotiert, um EIN Konto durchzuprobieren.
    auth_rate_limit.enforce("login", request, account=attempted_email)
    result = await db.execute(select(User).where(User.email == attempted_email))
    user = result.scalars().first()
    if not user or not verify_password(data.password, user.password_hash):
        # Log failed attempts so users can see attempted intrusions in
        # their audit view. user_id is None when the attempt was for a
        # non-existent account.
        #
        # v24.4.1+ — Email-Privacy. Pre-Fix landete jede getippte Email
        # plain in der ``audit_log.meta``-Spalte — auch bei Bot-Versuchen
        # auf nicht-existierende Konten. Das hieß ein Angreifer der
        # später Lese-Zugriff auf die Audit-Tabelle erlangt sieht eine
        # Liste aller Email-Adressen die jemals einen Login-Versuch
        # gemacht haben (= potenzielle Account-Enumeration).
        #
        # v24.4.9 — BEIDE Branches hashen. Die frühere Ausnahme
        # ("User existiert → Klartext, der Owner sieht ja nur seine
        # eigene Email") ist im Review gefallen: dieser Branch feuert
        # nur nach exaktem DB-Match auf ``User.email``, der Wert ist
        # also IMMER identisch mit der Konto-Email — der Klartext
        # trägt null Information, die der Owner nicht eh hat. Hashen
        # schließt dafür die Art-17-Lücke: nach Account-Löschung
        # überlebt die Audit-Zeile (FK-SET-NULL) bis zu 730 Tage,
        # und eine Klartext-Email eines gelöschten Kontos darf darin
        # nicht mehr stehen.
        audit_meta = {"email_hash": _email_audit_hash(attempted_email)}
        await log_event(
            db,
            event_type=EVENT_LOGIN_FAILED,
            user_id=user.id if user else None,
            request=request,
            meta=audit_meta,
        )
        raise HTTPException(status_code=401, detail="Ungültige E-Mail oder Passwort.")

    token = await issue_session(db, user, request)
    await log_event(db, event_type=EVENT_LOGIN, user_id=user.id, request=request)
    return TokenResponse(access_token=token, user=_user_response(user))


@router.get("/me", response_model=UserResponse)
async def get_me(user: User = Depends(get_current_user)):
    return _user_response(user)


@router.put("/me", response_model=UserResponse)
async def update_me(
    data: UserUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if data.full_name is not None:
        user.full_name = data.full_name
    if data.company_name is not None:
        # Treat empty string as explicit clear — the field is
        # nullable on the model so the user can wipe a previously
        # set company without having to send NULL through Pydantic.
        user.company_name = data.company_name or None
    if data.role is not None:
        user.role = data.role or None
    await db.flush()
    await db.refresh(user)
    return _user_response(user)


# ---------------------------------------------------------------------------
# v24.3 — Logo upload / preview / delete
# ---------------------------------------------------------------------------
#
# Logos werden unter ``{upload_path}/logos/{user_id}/`` abgelegt, mit
# einem UUID-Suffix vorne damit Re-Uploads dieselben Dateinamens nicht
# kollidieren. ``users.logo_path`` haelt den absoluten Pfad — beim
# Loeschen oder Re-Upload wird die alte Datei best-effort entfernt
# (filesystem-leak haengt nie die DB-Transaktion auf).


def _logo_dir_for(user_id: UUID) -> Path:
    """Return (and create) the per-user logo dir on disk."""
    path = settings.upload_path / "logos" / str(user_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


@router.post("/me/logo", response_model=UserResponse)
async def upload_my_logo(
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Upload a company logo for the user's PDF branding.

    Accepts PNG or JPEG up to 2 MB. The previous logo (if any) is
    deleted on success. Validation order:

      1. Content-Type whitelist (``image/png`` or ``image/jpeg``).
      2. Magic-byte check — the authoritative verdict. A renamed
         ``virus.exe.png`` would pass step 1 and die here.
      3. Size cap. Checked twice — pre-read via ``UploadFile.size``
         when the browser provides it, post-write via ``stat()``.

    Returns the updated ``UserResponse`` so the SPA can re-render
    the profile card without an extra ``/me`` round-trip.
    """
    if not file.filename:
        raise HTTPException(400, "Keine Datei angegeben.")

    NOT_AN_IMAGE = (
        "Nur PNG- oder JPG-Dateien sind erlaubt. Bitte konvertieren "
        "Sie Ihr Logo in eines der beiden Formate."
    )

    ct = (file.content_type or "").lower()
    if ct not in _LOGO_ALLOWED_MIMES:
        raise HTTPException(400, NOT_AN_IMAGE)

    if file.size is not None and file.size > _LOGO_MAX_BYTES:
        raise HTTPException(
            413,
            f"Die Logo-Datei ist zu groß ({file.size // (1024 * 1024)} MB). "
            f"Maximal 2 MB erlaubt.",
        )

    # Magic-byte check — authoritative. PNG starts with the 8-byte
    # signature; JPEG starts with FF D8 FF (SOI + first APP marker).
    header = file.file.read(16)
    try:
        file.file.seek(0)
    except (AttributeError, OSError):
        logger.warning("Logo upload stream not seekable; rejecting upload.")
        raise HTTPException(400, NOT_AN_IMAGE)
    if not any(header.startswith(sig) for sig in _LOGO_ALLOWED_MAGIC):
        logger.info(
            "Logo upload rejected as non-image: filename=%s ct=%s magic=%r",
            file.filename, ct, header[:8],
        )
        raise HTTPException(400, NOT_AN_IMAGE)

    # Persist. Filename suffix derived from content-type so the
    # PDF renderer can pick the right reportlab Image kind.
    suffix = ".png" if ct == "image/png" else ".jpg"
    logo_dir = _logo_dir_for(user.id)
    stored_name = f"{uuid4().hex[:8]}_logo{suffix}"
    file_path = logo_dir / stored_name

    try:
        with open(file_path, "wb") as f:
            shutil.copyfileobj(file.file, f)
    except OSError as e:
        logger.exception("Failed to write logo upload to %s: %s", file_path, e)
        raise HTTPException(
            500, "Logo konnte nicht gespeichert werden. Bitte erneut versuchen."
        )

    # Post-write size check (covers the case where file.size was None).
    actual_size = file_path.stat().st_size
    if actual_size > _LOGO_MAX_BYTES:
        try:
            file_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise HTTPException(
            413,
            f"Die Logo-Datei ist zu groß ({actual_size // (1024 * 1024)} MB). "
            f"Maximal 2 MB erlaubt.",
        )

    # Swap in: delete the previous logo (best-effort) and pin the
    # new path. The order matters — only after the new file is
    # safely on disk do we drop the reference to the old one, so
    # a partial failure never leaves the user without any logo
    # but with ``logo_path`` claiming there is one.
    old_path = user.logo_path
    user.logo_path = str(file_path)
    await db.flush()
    await db.refresh(user)

    if old_path:
        try:
            Path(old_path).unlink(missing_ok=True)
        except OSError as e:
            logger.warning("Old logo unlink failed: %s err=%s", old_path, e)

    return _user_response(user)


@router.get("/me/logo")
async def get_my_logo(
    user: User = Depends(get_current_user),
):
    """Stream the user's current logo bytes for an in-browser preview.

    404 when no logo is set. Cache-Control: private, max-age=60 so a
    short logo-preview reload from the settings page doesn't re-hit
    disk every time the React Query cache refreshes.
    """
    if not user.logo_path:
        raise HTTPException(404, "Kein Logo hinterlegt.")
    path = Path(user.logo_path)
    if not path.is_file():
        # DB row out of sync with disk — clear the pointer so the
        # SPA stops asking. Don't raise; just hide the gap.
        logger.warning(
            "User logo file missing on disk path=%s user=%s",
            path, user.id,
        )
        raise HTTPException(404, "Kein Logo hinterlegt.")

    suffix = path.suffix.lower()
    media_type = "image/png" if suffix == ".png" else "image/jpeg"
    try:
        data = path.read_bytes()
    except OSError as e:
        logger.exception("Logo read failed path=%s err=%s", path, e)
        raise HTTPException(
            500, "Logo konnte nicht geladen werden. Bitte erneut versuchen."
        )
    return StreamingResponse(
        io.BytesIO(data),
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=60"},
    )


@router.delete("/me/logo", response_model=UserResponse)
async def delete_my_logo(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Remove the user's logo. Idempotent — succeeds even if no
    logo was set (no-op in that case)."""
    if user.logo_path:
        try:
            Path(user.logo_path).unlink(missing_ok=True)
        except OSError as e:
            logger.warning(
                "Logo unlink failed path=%s err=%s", user.logo_path, e
            )
        user.logo_path = None
        await db.flush()
        await db.refresh(user)
    return _user_response(user)


@router.get("/legal/versions", response_model=LegalVersionsResponse)
async def get_legal_versions():
    """Public endpoint surfacing the canonical legal-document
    versions the server currently serves.

    Used by the SPA's registration page so the consent checkboxes
    can label themselves with the right version + date
    ("Datenschutzerklärung Version 1.0 vom 27.04.2026") and the
    payload can ship the matching version strings back on submit.

    Open to anonymous callers — pre-registration the user has no
    auth token, but they need this data to render the form.
    """
    return LegalVersionsResponse(
        privacy_version=PRIVACY_POLICY_VERSION,
        privacy_date=PRIVACY_POLICY_DATE,
        terms_version=TERMS_VERSION,
        terms_date=TERMS_DATE,
        # v24.4.8 — Unternehmer-Bestätigung wird neben Privacy/Terms
        # in RegisterPage, SubscriptionPage und ConsentRefreshModal
        # angezeigt; alle drei Endpoints holen sich die Version
        # über diesen Public-Endpoint.
        business_terms_version=BUSINESS_TERMS_VERSION,
        business_terms_date=BUSINESS_TERMS_DATE,
    )


@router.post("/me/consent/refresh", response_model=UserResponse)
async def refresh_consent(
    data: ConsentRefreshRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Re-record consent after a privacy or terms update.

    Fired by the SPA's ``ConsentRefreshModal`` when an authenticated
    user re-accepts the updated documents. Like ``register``, both
    version strings must match the canonical server pins; mismatch
    is a 409 ("reload, the policy changed again").

    Three side-effects under one transaction:

      1. ``users.current_privacy_version`` /
         ``current_terms_version`` get updated to the new pins.
      2. ``users.marketing_email_opt_in`` is set to whatever the
         modal's checkbox is on submit. We track this even on a
         consent-refresh because the user might use the moment to
         change their mind about marketing — the modal exposes the
         same checkbox the registration form did.
      3. A ``consent_snapshots`` row records the moment, with
         ``event_type`` chosen from whichever document actually
         changed (``privacy_update`` or ``terms_update``).

    If the user accepted exactly the version they already had on
    file (no document changed since their last accept), we still
    write a snapshot — useful as forensic evidence ("Maria
    confirmed her consent on date X") even when the content
    didn't move.
    """
    if data.accepted_privacy_version != PRIVACY_POLICY_VERSION:
        raise HTTPException(
            status_code=409,
            detail=(
                "Die Datenschutzerklärung wurde inzwischen erneut "
                "aktualisiert. Bitte laden Sie die Seite neu."
            ),
        )
    if data.accepted_terms_version != TERMS_VERSION:
        raise HTTPException(
            status_code=409,
            detail=(
                "Die AGB wurden inzwischen erneut aktualisiert. "
                "Bitte laden Sie die Seite neu."
            ),
        )
    # v24.4.8 — Unternehmer-Bestätigung (Stale-Tab-Schutz).
    if data.accepted_business_terms_version != BUSINESS_TERMS_VERSION:
        raise HTTPException(
            status_code=409,
            detail=(
                "Die Unternehmer-Bestätigung wurde inzwischen erneut "
                "aktualisiert. Bitte laden Sie die Seite neu."
            ),
        )

    privacy_changed = user.current_privacy_version != PRIVACY_POLICY_VERSION
    terms_changed = user.current_terms_version != TERMS_VERSION
    # v24.4.8 — auch ein "grandfathered → bestätigt" Übergang
    # (NULL → "1.0") gilt als business_terms_changed: der Snapshot
    # bekommt dann ``event_type='business_status_confirmed'`` als
    # Tag, weil das semantisch ein erstmaliges Bestätigen ist.
    business_terms_changed = (
        user.current_business_terms_version != BUSINESS_TERMS_VERSION
    )

    user.current_privacy_version = PRIVACY_POLICY_VERSION
    user.current_terms_version = TERMS_VERSION
    user.current_business_terms_version = BUSINESS_TERMS_VERSION
    user.marketing_email_opt_in = data.marketing_optin
    # v23.8 — analytics state can change as part of the refresh.
    # The modal exposes the analytics checkbox alongside the
    # legal-doc acceptance, so a user might flip it during the
    # same gesture. Industry segment is similarly opt-in.
    user.analytics_consent = data.analytics_consent
    user.industry_segment = _normalise_industry(data.industry_segment)
    await db.flush()

    await record_consent_refresh(
        db,
        user_id=user.id,
        privacy_version=PRIVACY_POLICY_VERSION,
        terms_version=TERMS_VERSION,
        business_terms_version=BUSINESS_TERMS_VERSION,
        marketing_optin=data.marketing_optin,
        analytics_consent=data.analytics_consent,
        privacy_changed=privacy_changed,
        terms_changed=terms_changed,
        business_terms_changed=business_terms_changed,
        request=request,
    )
    # Existing audit-log channel still records the privacy update
    # event, with a richer meta payload than v23.1.
    await log_event(
        db,
        event_type=EVENT_PRIVACY_UPDATED,
        user_id=user.id,
        request=request,
        meta={
            "privacy_changed": privacy_changed,
            "terms_changed": terms_changed,
            "marketing_optin": data.marketing_optin,
        },
    )

    await db.refresh(user)
    return _user_response(user)


@router.get("/me/features")
async def get_my_features(user: User = Depends(get_current_user)):
    return get_feature_matrix(plan_status(user).plan)


@router.get("/me/usage")
async def get_my_usage(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(func.count(Project.id)).where(Project.user_id == user.id)
    )
    project_count = result.scalar() or 0
    # Beta override: lift the project limit for every user. We surface
    # 999 (same sentinel the feature matrix uses) instead of None so
    # the frontend's "x / y Projekte" counter still renders a finite
    # quota for testers.
    if settings.beta_unlock_all_features:
        project_limit: int | None = BETA_PROJECT_LIMIT_SENTINEL
    else:
        project_limit = PROJECT_LIMITS.get(plan_status(user).plan)
    return {
        "project_count": project_count,
        "project_limit": project_limit,
    }


# ---------------------------------------------------------------------------
# Password reset (DS-3 / v23.4)
# ---------------------------------------------------------------------------

# Per-email request budget. The token rows we already write per
# request are the rate-limit state — we count rows for the user_id
# in the last hour and refuse to mint a new one beyond this cap.
# Three is a kindness ceiling (a user can re-request twice if the
# first email got eaten by a spam filter) without giving an attacker
# a useful spam vector against a known email.
PASSWORD_RESET_REQUESTS_PER_HOUR = 3
PASSWORD_RESET_RATE_WINDOW = timedelta(hours=1)


# Constant DSGVO-compliant 200-OK message. Identical wording for
# success / unknown email / rate-limited cases — the response must
# not betray account existence to a probing attacker. (The audit
# log differentiates them; the user-facing surface does not.)
_PASSWORD_RESET_GENERIC_MSG = (
    "Falls ein Konto mit dieser E-Mail existiert, wurde eine E-Mail "
    "mit Anweisungen zum Zurücksetzen des Passworts gesendet."
)


@router.post("/password-reset")
async def request_password_reset(
    data: PasswordResetRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Initiate the password-reset flow.

    Always returns 200 OK with the same German "if an account
    exists…" message — regardless of whether the email matches a
    real user, whether the user is rate-limited, or whether the
    Resend send actually succeeded. This is deliberate: a probing
    attacker must not be able to enumerate accounts via timing or
    response-shape differences.

    Behind the constant response, four branches:

    1. Email matches no user → audit row with ``user_id=None`` and
       ``meta.email_hash`` (v24.4.9 — SHA-256 statt Klartext) for
       forensic context. No token, no email.
    2. Email matches a user but they've already requested 3 resets
       in the last hour → audit row with ``meta.rate_limited=True``,
       no new token, no email.
    3. Match + within budget → mint a single-use token (1h TTL),
       write the audit row, fire the Resend email. We swallow
       Resend failures: the audit row records the *attempt*, the
       operator notices via the WARN log line in
       ``app.services.email`` if the API actually 4xx'd.
    4. Unexpected exception → log + propagate 500 so we don't
       silently lose a user-facing error. Rare; the endpoint is
       deliberately defensive.
    """
    # Case-insensitive email lookup. ``user.email`` is stored
    # lowercased at registration, but a paranoid client typing
    # ``Tobi@Baulv.At`` should still hit the row.
    normalised_email = data.email.lower().strip()
    if not normalised_email:
        # Empty input. Still 200-OK to avoid leaking via shape, but
        # short-circuit before any DB work.
        return {"message": _PASSWORD_RESET_GENERIC_MSG}

    result = await db.execute(
        select(User).where(User.email == normalised_email)
    )
    user = result.scalars().first()

    if user is None:
        # No account. Audit the *attempt* anyway — repeated probes
        # show up in the operator's audit-grep as a flat sequence
        # of ``user_id=None`` reset_requested events.
        #
        # v24.4.9 — die Email landet als SHA-256-Hash statt Klartext.
        # Sonst hätte ein Lese-Zugriff auf ``audit_log`` eine Liste
        # aller jemals geprobten Emails enthalten (Account-Enumeration-
        # Risiko), und nach einer eventuellen Re-Registrierung +
        # Account-Löschung würde die Email weiter überleben.
        # Forensische Korrelation ("dieselbe Email zweimal geprobed?")
        # über den Hash bleibt möglich.
        await log_event(
            db,
            event_type=EVENT_PASSWORD_RESET_REQUESTED,
            user_id=None,
            request=request,
            meta={
                "email_hash": _email_audit_hash(normalised_email),
                "result": "no_account",
            },
        )
        return {"message": _PASSWORD_RESET_GENERIC_MSG}

    # Rate-limit: count tokens minted for this user in the last hour.
    # Cheap — the index on ``user_id`` makes it a small range scan.
    window_start = datetime.now(timezone.utc) - PASSWORD_RESET_RATE_WINDOW
    count_result = await db.execute(
        select(func.count(PasswordResetToken.id)).where(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.created_at >= window_start,
        )
    )
    recent_count = count_result.scalar() or 0
    if recent_count >= PASSWORD_RESET_REQUESTS_PER_HOUR:
        # v24.4.9 — Email als Hash. Selbst beim "existing user"-
        # Branch hashen wir hier, weil dieser Audit-Eintrag den User-
        # Delete überlebt (FK-SET-NULL) — wir wollen keine Klartext-
        # Emails von gelöschten Konten in 730-Tage-Retention behalten.
        await log_event(
            db,
            event_type=EVENT_PASSWORD_RESET_REQUESTED,
            user_id=user.id,
            request=request,
            meta={
                "email_hash": _email_audit_hash(normalised_email),
                "result": "rate_limited",
                "recent_count": recent_count,
            },
        )
        return {"message": _PASSWORD_RESET_GENERIC_MSG}

    # Mint + email. ``mint_reset_token`` invalidates any previous
    # outstanding tokens for this user, so the most-recent email
    # always wins.
    plaintext = await mint_reset_token(db, user=user)
    # v24.4.9 — Email als Hash, gleiches Argument wie im rate-limited-
    # Branch darüber.
    await log_event(
        db,
        event_type=EVENT_PASSWORD_RESET_REQUESTED,
        user_id=user.id,
        request=request,
        meta={
            "email_hash": _email_audit_hash(normalised_email),
            "result": "sent",
        },
    )
    # Email send is fire-and-forget from the user's perspective —
    # the response is the same whether or not Resend's API call
    # succeeded. The service logs success/failure on its own.
    send_password_reset_email(
        to_email=normalised_email,
        reset_token=plaintext,
        user_name=user.full_name or None,
    )
    return {"message": _PASSWORD_RESET_GENERIC_MSG}


@router.post("/password-reset/confirm", status_code=200)
async def confirm_password_reset(
    data: PasswordResetConfirm,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Redeem a reset token and set a new password.

    Three failure modes collapse into the same generic 400:
    unknown / used / expired token. We do *not* differentiate —
    a precise error ("token expired") would let an attacker
    distinguish "valid but stale" from "never existed", which is
    a probing oracle.

    On success:

    1. The token row's ``used_at`` flips to ``now()`` (single-use
       guarantee — a second redeem on the same token 400s).
    2. The user's password hash gets rewritten via bcrypt.
    3. Every other session for this user is revoked. Mirrors the
       behaviour of ``POST /me/password`` — a successful reset is
       Treat as "I lost control of my account" and we kick all
       devices off. The user has to log in fresh after redeeming.
    4. An audit row records the completed reset with the user's id.
    """
    # Security-Härtung (Audit 2026-06) — Brute-Force-Bremse pro IP gegen
    # Token-Raten. (Die Token selbst haben 256 Bit Entropie und sind
    # single-use; das Limit ist die zusätzliche Speed-Bump-Schicht.)
    auth_rate_limit.enforce("password-reset-confirm", request)

    # v24.4.1+ — Passwort-Stärke via zentralem Helper.
    # Mindestlänge 10 + Common-Password-Blacklist. Konsistent mit
    # Register und Change-Password.
    _validate_password_strength(data.new_password)

    verified = await verify_reset_token(db, presented_token=data.token)
    if verified is None:
        # Generic message — see docstring for why we don't
        # differentiate the failure modes.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Der Link ist ungültig oder abgelaufen. Bitte fordern "
                "Sie eine neue E-Mail an."
            ),
        )

    token_row, user = verified

    # Mark the token used inside the same transaction as the
    # password write. If the bcrypt step throws (extremely rare —
    # OOM territory), the token stays valid because the rollback
    # un-marks it.
    await mark_token_used(db, token_id=token_row.id)
    user.password_hash = hash_password(data.new_password)

    # Revoke every live session for this user. No "current session"
    # to preserve here — the reset flow is unauthenticated; the user
    # has to log in fresh after success.
    now = datetime.now(timezone.utc)
    await db.execute(
        sql_update(UserSession)
        .where(
            UserSession.user_id == user.id,
            UserSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    await _revoke_all_api_keys(db, user.id, now)
    await db.flush()

    await log_event(
        db,
        event_type=EVENT_PASSWORD_RESET_COMPLETED,
        user_id=user.id,
        request=request,
    )
    return {
        "message": (
            "Passwort wurde erfolgreich zurückgesetzt. Sie können sich "
            "jetzt mit Ihrem neuen Passwort anmelden."
        )
    }


# ---------------------------------------------------------------------------
# DSGVO: password change, data export, account deletion
# ---------------------------------------------------------------------------


@router.post("/me/password", status_code=204)
async def change_password(
    data: PasswordChangeRequest,
    request: Request,
    user: User = Depends(get_current_user),
    current_session: UserSession = Depends(get_current_session),
    db: AsyncSession = Depends(get_db),
):
    """Change the caller's password and revoke all other sessions.

    Re-authentication via ``current_password`` is required — a valid
    bearer token alone is not sufficient. On success we revoke every
    session for this user *except* the one making the request: the
    user stays logged in here, but a thief with a stolen token from
    another device is kicked off.
    """
    if not verify_password(data.current_password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Aktuelles Passwort ist falsch.",
        )
    # v24.4.1+ — Passwort-Stärke konsistent via Helper.
    _validate_password_strength(data.new_password)
    user.password_hash = hash_password(data.new_password)

    # Revoke every other live session for this user. Current session
    # stays active so the user doesn't have to log in again on the
    # device where they just changed their password. API keys go too
    # (see ``_revoke_all_api_keys``).
    now = datetime.now(timezone.utc)
    await db.execute(
        sql_update(UserSession)
        .where(
            UserSession.user_id == user.id,
            UserSession.id != current_session.id,
            UserSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    await _revoke_all_api_keys(db, user.id, now)
    await db.flush()

    await log_event(
        db,
        event_type=EVENT_PASSWORD_CHANGED,
        user_id=user.id,
        request=request,
    )
    return Response(status_code=204)


@router.get("/me/export")
async def export_my_data(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Art. 15/20 DSGVO — Auskunft und Datenübertragbarkeit.

    Liefert ein ZIP-Archiv: ``daten.json`` (alle personenbezogenen
    Datensätze, versioniert über ``schema_version``) plus die
    hochgeladenen Plan-Dateien und das Firmenlogo unter ``dateien/``.
    """
    body, file_count = await build_export_zip(user, db)
    timestamp = datetime.utcnow().strftime("%Y-%m-%d")
    filename = f"baulv-export-{timestamp}.zip"

    await log_event(
        db,
        event_type=EVENT_DATA_EXPORTED,
        user_id=user.id,
        request=request,
        meta={"size_bytes": len(body), "files": file_count},
    )

    return Response(
        content=body,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            # Explicitly disable caching — this is personal data.
            "Cache-Control": "no-store",
        },
    )


@router.post("/me/delete", status_code=204)
async def delete_my_account(
    data: AccountDeletionRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Art. 17 DSGVO — Right to erasure.

    Irreversibly deletes the caller's account and every associated
    record. Requires both the current password and the literal string
    ``LÖSCHEN`` as a confirmation payload to guard against accidental
    and malicious deletions (stolen tokens, UI bugs).
    """
    if data.confirmation != DELETE_CONFIRMATION_PHRASE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Bitte geben Sie '{DELETE_CONFIRMATION_PHRASE}' zur Bestätigung ein.",
        )
    if not verify_password(data.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Passwort ist falsch.",
        )

    # Write the audit entry BEFORE deleting the user. The audit table
    # FK uses ON DELETE SET NULL so the row will survive the cascade,
    # but we want the event captured while we still know the user ID.
    #
    # v24.4.9 — Email landet als SHA-256-Hash statt Klartext. Sonst
    # würde nach dem User-Delete weiterhin die Klartext-Email in
    # ``audit_log.meta`` sitzen während die user_id schon NULL ist
    # (SET NULL) — eine halbe DSGVO-Art-17-Löschung. Der Hash erlaubt
    # forensische Korrelation ohne Klartext-Personendatum zu führen.
    user_id = user.id
    await log_event(
        db,
        event_type=EVENT_ACCOUNT_DELETED,
        user_id=user_id,
        request=request,
        meta={"email_hash": _email_audit_hash(user.email)},
    )

    await delete_user_account(user, db)
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Privacy settings
# ---------------------------------------------------------------------------


@router.put("/me/privacy", response_model=UserResponse)
async def update_privacy_settings(
    data: PrivacySettingsUpdate,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Update the caller's privacy-related flags.

    Currently the only flag is the marketing email opt-in. The AI
    processing notice is display-only on the frontend — there is no
    opt-out, since core functionality (plan analysis, chat, LV text
    generation) *requires* sending data to the Claude API, and we
    document that at signup in the Datenschutz page.
    """
    changes: dict[str, object] = {}
    marketing_changed = False
    if data.marketing_email_opt_in is not None:
        if user.marketing_email_opt_in != data.marketing_email_opt_in:
            changes["marketing_email_opt_in"] = data.marketing_email_opt_in
            marketing_changed = True
        user.marketing_email_opt_in = data.marketing_email_opt_in

    await db.flush()
    await db.refresh(user)

    if changes:
        await log_event(
            db,
            event_type=EVENT_PRIVACY_UPDATED,
            user_id=user.id,
            request=request,
            meta=changes,
        )

    # DSGVO Art. 7 evidence — write a consent snapshot whenever the
    # marketing flag actually flips. We don't write one for no-op
    # PUTs (idempotent calls from the frontend) so the table doesn't
    # accumulate noise.
    if marketing_changed:
        await record_marketing_optin_change(
            db,
            user_id=user.id,
            new_value=user.marketing_email_opt_in,
            # v23.8 — capture current analytics state on the
            # snapshot so the row is self-contained.
            analytics_consent=user.analytics_consent,
            request=request,
        )

    return _user_response(user)


# ---------------------------------------------------------------------------
# Session management
# ---------------------------------------------------------------------------


@router.get("/me/sessions", response_model=list[SessionResponse])
async def list_my_sessions(
    user: User = Depends(get_current_user),
    current_session: UserSession = Depends(get_current_session),
    db: AsyncSession = Depends(get_db),
):
    """List all sessions (active and recently revoked) for the user.

    Revoked sessions are kept in the response so the user can see
    "this device was signed out on X" — they're greyed out in the
    UI but not silently dropped.
    """
    result = await db.execute(
        select(UserSession)
        .where(UserSession.user_id == user.id)
        .order_by(UserSession.last_used_at.desc())
    )
    sessions = result.scalars().all()

    return [
        SessionResponse(
            id=s.id,
            user_agent=s.user_agent,
            ip_address=str(s.ip_address) if s.ip_address else None,
            created_at=s.created_at,
            last_used_at=s.last_used_at,
            expires_at=s.expires_at,
            revoked_at=s.revoked_at,
            is_current=(s.id == current_session.id),
        )
        for s in sessions
    ]


@router.delete("/me/sessions/{session_id}", status_code=204)
async def revoke_my_session(
    session_id: UUID,
    request: Request,
    user: User = Depends(get_current_user),
    current_session: UserSession = Depends(get_current_session),
    db: AsyncSession = Depends(get_db),
):
    """Revoke one specific session.

    Revoking the current session is allowed and acts as a logout: the
    next request with the same token will 401 and the client will
    bounce to the login page.
    """
    target = await db.get(UserSession, session_id)
    if target is None or target.user_id != user.id:
        raise HTTPException(status_code=404, detail="Sitzung nicht gefunden.")

    if target.revoked_at is None:
        target.revoked_at = datetime.now(timezone.utc)
        await db.flush()

    await log_event(
        db,
        event_type=EVENT_SESSION_REVOKED,
        user_id=user.id,
        request=request,
        meta={
            "session_id": str(session_id),
            "was_current": target.id == current_session.id,
        },
    )
    return Response(status_code=204)


@router.post("/me/sessions/revoke-others", status_code=204)
async def revoke_other_sessions(
    request: Request,
    user: User = Depends(get_current_user),
    current_session: UserSession = Depends(get_current_session),
    db: AsyncSession = Depends(get_db),
):
    """Revoke every session for the caller except the current one."""
    now = datetime.now(timezone.utc)
    await db.execute(
        sql_update(UserSession)
        .where(
            UserSession.user_id == user.id,
            UserSession.id != current_session.id,
            UserSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    await db.flush()

    await log_event(
        db,
        event_type=EVENT_SESSIONS_REVOKED_ALL,
        user_id=user.id,
        request=request,
    )
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------


@router.get("/me/audit-log", response_model=list[AuditLogEntryResponse])
async def list_my_audit_log(
    limit: int = 100,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Return the user's own audit log, newest first.

    Capped at ``limit`` entries (default 100, max 500). A full export
    of the audit log is included in the Art. 20 data export.
    """
    limit = max(1, min(limit, 500))
    result = await db.execute(
        select(AuditLogEntry)
        .where(AuditLogEntry.user_id == user.id)
        .order_by(AuditLogEntry.created_at.desc())
        .limit(limit)
    )
    # Build responses manually — the INET column comes back as an
    # ipaddress object from asyncpg and pydantic's ``str | None`` won't
    # coerce it automatically.
    return [
        AuditLogEntryResponse(
            id=e.id,
            event_type=e.event_type,
            meta=e.meta,
            ip_address=str(e.ip_address) if e.ip_address is not None else None,
            user_agent=e.user_agent,
            created_at=e.created_at,
        )
        for e in result.scalars().all()
    ]


# ---------------------------------------------------------------------------
# v23.8 — Analytics consent + per-user data export
# ---------------------------------------------------------------------------


@router.get("/me/analytics-consent", response_model=AnalyticsConsentResponse)
async def get_analytics_consent(user: User = Depends(get_current_user)):
    """Return the user's current analytics state.

    Cheap read; the data also rides on every ``GET /me`` response,
    but the dedicated endpoint lets the privacy-settings page poll
    a leaner payload than the full user record.
    """
    return AnalyticsConsentResponse(
        analytics_consent=user.analytics_consent,
        industry_segment=user.industry_segment,
    )


@router.put("/me/analytics-consent", response_model=AnalyticsConsentResponse)
async def update_analytics_consent(
    data: AnalyticsConsentUpdate,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Toggle the analytics opt-in or update the industry segment.

    Both fields optional → caller patches just what changed. A
    flip on either triggers a fresh ``consent_snapshots`` row so
    the DSGVO Art. 7 evidence trail stays complete (consent and
    consent-withdrawal both auditable). Past events stay in
    ``usage_analytics`` even when the user opts out — they were
    already pseudonymised at write-time, so they're statistical
    data not personal data, and the privacy policy v1.1 spells
    that out for the user.
    """
    consent_changed = False
    industry_changed = False

    if data.analytics_consent is not None:
        if user.analytics_consent != data.analytics_consent:
            user.analytics_consent = data.analytics_consent
            consent_changed = True

    if data.industry_segment is not None:
        normalised = _normalise_industry(data.industry_segment)
        if user.industry_segment != normalised:
            user.industry_segment = normalised
            industry_changed = True
    elif data.industry_segment is None and "industry_segment" in data.model_fields_set:
        # Explicit ``null`` clears the value (user "didn't pick"
        # again). ``model_fields_set`` differentiates "field
        # omitted" from "field explicitly set to null" in pydantic.
        if user.industry_segment is not None:
            user.industry_segment = None
            industry_changed = True

    await db.flush()

    # Write the consent snapshot only when the consent flag itself
    # actually flipped. An industry-only update is captured on the
    # next privacy snapshot (the field rides along on every
    # snapshot type) so we don't double-count the same gesture.
    if consent_changed:
        await record_analytics_optin_change(
            db,
            user_id=user.id,
            new_value=user.analytics_consent,
            marketing_optin=user.marketing_email_opt_in,
            request=request,
        )
        await log_event(
            db,
            event_type=EVENT_PRIVACY_UPDATED,
            user_id=user.id,
            request=request,
            meta={
                "analytics_consent": user.analytics_consent,
                "industry_segment": user.industry_segment,
            },
        )
    elif industry_changed:
        # Industry-only edit still goes in the audit log; no consent
        # snapshot because the legal-text consent state didn't move.
        await log_event(
            db,
            event_type=EVENT_PRIVACY_UPDATED,
            user_id=user.id,
            request=request,
            meta={"industry_segment": user.industry_segment},
        )

    return AnalyticsConsentResponse(
        analytics_consent=user.analytics_consent,
        industry_segment=user.industry_segment,
    )


@router.get(
    "/me/analytics-events",
    response_model=list[UserAnalyticsEventResponse],
)
async def list_my_analytics_events(
    limit: int = 200,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """DSGVO Art. 20 — return the user's pseudonymised analytics rows.

    The caller's ``user_id`` is hashed locally via
    ``analytics_service.hash_user_id`` to find the corresponding
    rows; we never join back to ``users``. The response includes
    the ``anonymous_user_id`` so the user can verify the hash
    matches what's stored — independent confirmation that the
    rows attributed to them are theirs.

    No body when the user opted out and never had events; an
    empty list is returned. Capped at ``limit`` (default 200,
    max 1000) so a malicious caller can't make us page-fault a
    huge result set.
    """
    limit = max(1, min(limit, 1000))
    anon = analytics_service.hash_user_id(user.id)
    result = await db.execute(
        select(UsageAnalyticsEvent)
        .where(UsageAnalyticsEvent.anonymous_user_id == anon)
        .order_by(UsageAnalyticsEvent.created_at.desc())
        .limit(limit)
    )
    rows = result.scalars().all()
    return [
        UserAnalyticsEventResponse(
            id=r.id,
            event_type=r.event_type,
            event_data=r.event_data,
            anonymous_user_id=r.anonymous_user_id,
            region_code=r.region_code,
            industry_segment=r.industry_segment,
            created_at=r.created_at,
        )
        for r in rows
    ]


# ---------------------------------------------------------------------------
# v23.8 — Admin analytics dashboard
# ---------------------------------------------------------------------------


@router.get("/admin/analytics", response_model=AdminAnalyticsDashboard)
async def admin_analytics_dashboard(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Aggregated metrics for the operator-side analytics view.

    Gated on ``_is_admin(user)`` (the persistent ``is_admin``
    flag). Returns aggregated
    values only — no per-row data leaks to the response, so the
    DSGVO promise that the analytics pipeline never surfaces
    individual records holds end-to-end.

    Time windows are computed against ``datetime.now(timezone.utc)``
    so the response is stable even if the underlying rows are
    timezone-naïve (some are; see the v23.3 audit-cleanup fix).

    No pagination — the response is always a single dashboard
    payload, fixed schema.
    """
    if not _is_admin(user):
        raise HTTPException(status_code=403, detail="Zugriff verweigert.")

    from datetime import timedelta

    now = datetime.now(timezone.utc)
    cutoff_30d = now - timedelta(days=30)

    # Active users last 30 days = distinct hashes seen in usage_analytics
    # within the window. Approximation (some users opt-out and won't
    # show up) but close enough for the dashboard.
    active_users_stmt = (
        select(func.count(func.distinct(UsageAnalyticsEvent.anonymous_user_id)))
        .where(UsageAnalyticsEvent.created_at >= cutoff_30d)
    )
    active_users_30d = (await db.execute(active_users_stmt)).scalar_one() or 0

    # Total projects + last-30d count from the canonical Project
    # table (not the analytics rows — gives the truthful count
    # even for users who never opted in).
    projects_total = (
        await db.execute(select(func.count(Project.id)))
    ).scalar_one() or 0
    projects_last_30d = (
        await db.execute(
            select(func.count(Project.id)).where(
                Project.created_at >= cutoff_30d
            )
        )
    ).scalar_one() or 0

    # Average positions per LV — also from the canonical tables.
    # Returns 0.0 when there are zero LVs (avoids a div-by-zero in
    # ``func.avg`` which would surface as NULL).
    avg_positions_stmt = (
        select(func.coalesce(func.avg(_positions_per_lv_subq()), 0.0))
    )
    avg_positions_per_lv = float(
        (await db.execute(avg_positions_stmt)).scalar_one() or 0.0
    )

    # Industry-segment distribution from the user table — this is
    # an aggregate count per segment, not a per-user list.
    industry_rows = await db.execute(
        select(User.industry_segment, func.count(User.id))
        .where(User.industry_segment.is_not(None))
        .group_by(User.industry_segment)
    )
    industry_distribution: dict[str, int] = {
        seg: int(count) for seg, count in industry_rows.all()
    }

    # Top 5 templates from the analytics table — only ``template_used``
    # events that recorded a ``template_id`` in their event_data. We
    # scan + bucket in Python since template_id lives inside JSONB
    # and the cross-dialect aggregation on JSONB keys is fiddly.
    template_rows = await db.execute(
        select(UsageAnalyticsEvent.event_data)
        .where(UsageAnalyticsEvent.event_type == "template_used")
    )
    template_counts: dict[str, int] = {}
    for (data_blob,) in template_rows.all():
        if not data_blob:
            continue
        # SQLite (test harness) round-trips JSONB as a JSON-encoded
        # string; Postgres returns a parsed dict. Handle both.
        if isinstance(data_blob, str):
            import json as _json
            try:
                data_blob = _json.loads(data_blob)
            except Exception:  # noqa: BLE001
                continue
        tid = data_blob.get("template_id") if isinstance(data_blob, dict) else None
        if not tid:
            continue
        template_counts[tid] = template_counts.get(tid, 0) + 1
    top_templates = [
        AdminTopTemplate(template_id=tid, use_count=count)
        for tid, count in sorted(
            template_counts.items(), key=lambda kv: kv[1], reverse=True
        )[:5]
    ]

    return AdminAnalyticsDashboard(
        active_users_30d=int(active_users_30d),
        projects_total=int(projects_total),
        projects_last_30d=int(projects_last_30d),
        avg_positions_per_lv=avg_positions_per_lv,
        industry_distribution=industry_distribution,
        top_templates=top_templates,
        generated_at=now,
    )


def _positions_per_lv_subq():
    """Subquery that returns the position count for each LV.

    Lifted out of ``admin_analytics_dashboard`` for readability —
    the aggregation is two-step (count per LV, then average across
    LVs) and inlining the subquery would obscure the intent.
    """
    from app.db.models.lv import (
        Leistungsgruppe as _Lg,
        Position as _Pos,
    )

    return (
        select(func.count(_Pos.id))
        .join(_Lg, _Pos.gruppe_id == _Lg.id)
        .group_by(_Lg.lv_id)
        .scalar_subquery()
    )
