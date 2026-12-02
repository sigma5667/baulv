"""Public support chat endpoint for the landing page.

Unauthenticated, rate-limited by client IP. The assistant answers
product questions about BauLV in plain German using a static system
prompt — no database, no sessions, no project context. Callers send
the full message history with every request; we never persist.

Rate limiting is in-memory sliding-window per IP. Good enough for
single-instance deploys (Railway's single-process worker model fits).
If we ever horizontally scale, swap for Redis — the contract of
``check_rate_limit`` stays the same.

Debugging:
  Every request logs a ``support_chat.start`` line with the IP, whether
  the API key is configured, and how many messages are in the payload.
  On success we log ``support_chat.claude_ok`` with usage stats. On
  failure we log the EXACT exception from the Anthropic SDK so Railway
  logs show the root cause (wrong model ID, invalid key, rate limit,
  network error, etc.) — the user-facing German error is intentionally
  generic.
"""

from __future__ import annotations

import logging
import re
import time
from collections import defaultdict, deque
from pathlib import Path
from threading import Lock
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.client_ip import client_ip
from app.db.session import get_db
from app.services import usage_counter

logger = logging.getLogger(__name__)

router = APIRouter()

SYSTEM_PROMPT_TEMPLATE = (
    Path(__file__).parent.parent / "chat" / "prompts" / "support_assistant.txt"
).read_text(encoding="utf-8")

# 2026-12 — Schluss-Hinweis folgt dem Warteliste-Schalter: Ist die
# Warteliste aus (WAITLIST_ENABLED=false → Formular-Endpunkte 503),
# darf der Bot nicht auf sie verweisen.
HINT_WAITLIST = (
    "Wenn Sie BauLV testen möchten, tragen Sie sich unten auf dieser "
    "Seite in die Warteliste ein."
)
HINT_CONTACT = (
    "Wenn Sie BauLV testen möchten, nehmen Sie bitte Kontakt über das "
    "Impressum auf (baulv.at/impressum)."
)


def system_prompt(waitlist_enabled: bool | None = None) -> str:
    """System-Prompt mit dem passenden Schluss-Hinweis."""
    if waitlist_enabled is None:
        waitlist_enabled = bool(settings.waitlist_enabled)
    hint = HINT_WAITLIST if waitlist_enabled else HINT_CONTACT
    return SYSTEM_PROMPT_TEMPLATE.replace("{SCHLUSS_HINWEIS}", hint)


# Für Tests/Tools: Fassung mit dem aktuellen Standard (Warteliste AUS).
SYSTEM_PROMPT = system_prompt(False)

# Model used for the support chat. Kept as a module-level constant
# so a swap is a one-line diff and it's visible in every log line.
# If Anthropic rejects this ID with a 404, Railway logs will show
# ``anthropic_api_error status=404`` pointing at it directly.
#
# Why Haiku 4.5: product-FAQ answers are short, single-turn, and the
# system prompt does the heavy lifting. Haiku is ~5× cheaper and
# noticeably faster than Sonnet, which matters for a public widget
# sitting on the landing page where anyone can fire requests. We
# previously ran on ``claude-sonnet-4-5``; that model ID is no longer
# in the current rotation and was returning persistent 503s — moving
# to a model in the current generation is the safe default.
SUPPORT_CHAT_MODEL = "claude-haiku-4-5"

GENERIC_UNAVAILABLE = (
    "Der Chat ist momentan nicht verfügbar. Bitte versuchen Sie es später erneut."
)

# ---------------------------------------------------------------------------
# Rate limiter
# ---------------------------------------------------------------------------

RATE_LIMIT_MAX = 20          # messages
RATE_LIMIT_WINDOW = 60 * 60  # seconds — 1 hour

_ip_requests: dict[str, deque[float]] = defaultdict(deque)
_ip_lock = Lock()


def _client_ip(request: Request) -> str:
    """Client-IP für Rate-Limits — siehe ``app.client_ip``."""
    return client_ip(request)


def check_rate_limit(ip: str) -> tuple[bool, int]:
    """Return (allowed, retry_after_seconds). Sliding 1h window per IP."""
    now = time.time()
    cutoff = now - RATE_LIMIT_WINDOW
    with _ip_lock:
        q = _ip_requests[ip]
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= RATE_LIMIT_MAX:
            retry_after = int(q[0] + RATE_LIMIT_WINDOW - now) + 1
            return False, max(retry_after, 1)
        q.append(now)
        return True, 0


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class SupportMessage(BaseModel):
    role: Literal["user", "assistant"]
    # Schema bleibt großzügig, damit ältere Widget-Stände nicht mit 422
    # scheitern; gekürzt wird serverseitig (``_trim_history``).
    content: str = Field(min_length=1, max_length=4000)


class SupportChatRequest(BaseModel):
    # Last message is the new user question; prior messages provide
    # conversation context. Cap to avoid unbounded prompt growth —
    # 40 entries (~20 turns) is already more than a support chat needs.
    messages: list[SupportMessage] = Field(min_length=1, max_length=40)


# Audit 2026-11 — Kostenbremse. Vorher gingen bis zu 40 × 4000 Zeichen
# + 2000 Antwort-Tokens pro Anfrage an Anthropic.
MAX_USER_MESSAGE_CHARS = 1000
MAX_HISTORY_MESSAGES = 10
MAX_HISTORY_MESSAGE_CHARS = 1000
# ~80 Wörter Zielwert (Prompt); 350 Tokens lassen Luft ohne Abschneiden.
MAX_REPLY_TOKENS = 350

# AI Act Art. 50: Das Chatfenster weist den Bot dauerhaft als KI aus
# (Kopfzeile "KI-Assistent · automatische Antworten" + Begrüßung "Ich
# bin der KI-Assistent von BauLV — Sie schreiben mit einem KI-System").
# 2026-12: Die erste Antwort wiederholt das NICHT mehr (vorher doppelt).
# Schreibt das Modell den Satz trotzdem an den Anfang, wird er entfernt.
# Die Begrüßung im Widget ist per Test festgenagelt.
AI_DISCLOSURE = "Ich bin ein KI-Assistent."
_LEADING_DISCLOSURE_RE = re.compile(
    r"^\s*Ich bin (?:ein|der) KI-Assistent(?: von BauLV)?[.!]?\s*"
)
_MARKDOWN_RE = re.compile(r"\*\*|__|^#{1,6}\s*|`", re.MULTILINE)


def finalize_reply(reply: str, *, first_reply: bool) -> str:
    """Antwort für das Widget aufbereiten.

    * Das Widget zeigt reinen Text: Markdown-Zeichen würden wörtlich als
      Sternchen/Rauten erscheinen und werden entfernt.
    * Erste Antwort: ein vom Modell vorangestellter KI-Satz wird
      entfernt — das Widget hat den Hinweis schon gezeigt.
    """
    out = _MARKDOWN_RE.sub("", reply).strip()
    if first_reply:
        stripped = _LEADING_DISCLOSURE_RE.sub("", out, count=1).strip()
        if stripped:
            out = stripped
    return out


def _trim_history(messages: list[SupportMessage]) -> list[dict[str, str]]:
    """Nur die letzten ``MAX_HISTORY_MESSAGES`` Nachrichten, jede auf
    ``MAX_HISTORY_MESSAGE_CHARS`` gekürzt, beginnend mit einer
    User-Nachricht und streng abwechselnd (eingeschleuste Folgen
    gleicher Rollen werden verworfen)."""
    out: list[dict[str, str]] = []
    for m in messages[-MAX_HISTORY_MESSAGES:]:
        if not out and m.role != "user":
            continue
        if out and out[-1]["role"] == m.role:
            continue
        out.append({"role": m.role, "content": m.content[:MAX_HISTORY_MESSAGE_CHARS]})
    return out


class SupportChatResponse(BaseModel):
    reply: str


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------


@router.post("/support-chat", response_model=SupportChatResponse)
async def support_chat(
    payload: SupportChatRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> SupportChatResponse:
    """Public, rate-limited support chat.

    Never raises to the caller with internal detail — on every backend
    or Claude failure we return a plain-German generic fallback so the
    widget always has something to show. The ROOT CAUSE is always in
    Railway logs, keyed by the ``support_chat.*`` log names.
    """
    if not settings.support_chat_enabled:
        logger.warning("support_chat.disabled — SUPPORT_CHAT_ENABLED=false")
        raise HTTPException(status_code=503, detail=GENERIC_UNAVAILABLE)

    ip = _client_ip(request)
    allowed, retry_after = check_rate_limit(ip)
    if not allowed:
        minutes = max(retry_after // 60, 1)
        raise HTTPException(
            status_code=429,
            detail=f"Zu viele Anfragen. Bitte versuchen Sie es in {minutes} Minute(n) erneut.",
            headers={"Retry-After": str(retry_after)},
        )

    # --- Diagnostics block 1: what did the request look like? -------------
    api_key = settings.anthropic_api_key or ""
    key_present = bool(api_key.strip())
    # Log key presence + length only (never the key itself), so Railway
    # logs can distinguish "unset" from "set but wrong".
    logger.info(
        "support_chat.start ip=%s key_present=%s key_len=%d msgs=%d model=%s",
        ip,
        key_present,
        len(api_key),
        len(payload.messages),
        SUPPORT_CHAT_MODEL,
    )

    if not key_present:
        logger.error(
            "support_chat.no_api_key — ANTHROPIC_API_KEY is not set on this deploy"
        )
        raise HTTPException(status_code=503, detail=GENERIC_UNAVAILABLE)

    if payload.messages[-1].role != "user":
        raise HTTPException(
            status_code=400, detail="Letzte Nachricht muss vom Benutzer stammen."
        )
    if len(payload.messages[-1].content) > MAX_USER_MESSAGE_CHARS:
        raise HTTPException(
            status_code=400,
            detail=f"Nachricht zu lang (höchstens {MAX_USER_MESSAGE_CHARS} Zeichen).",
        )

    # Globaler Tagesdeckel — zählt vor dem Anthropic-Aufruf und wird
    # sofort committet, damit der Stand auch bei einem späteren Fehler bleibt.
    used_today = await usage_counter.increment(db, "support_chat")
    await db.commit()
    if used_today > settings.support_chat_daily_limit:
        logger.warning(
            "support_chat.daily_limit used=%d limit=%d",
            used_today,
            settings.support_chat_daily_limit,
        )
        raise HTTPException(
            status_code=503,
            detail=(
                "Der Support-Chat ist heute ausgelastet. Bitte schreiben "
                "Sie an kontakt@baulv.at."
            ),
        )

    # Defensive: basic format check so the "wrong shape" case is visible
    # in logs rather than surfacing as a generic 503.
    if not api_key.startswith("sk-ant-"):
        logger.warning(
            "support_chat.suspicious_key_prefix — expected 'sk-ant-' prefix, got %r (first 8 chars)",
            api_key[:8],
        )

    try:
        import anthropic

        client = anthropic.AsyncAnthropic(api_key=api_key)

        # Prompt-cache the system prompt — it never changes between
        # requests, so we pay full cost once per 5-minute TTL and read
        # from cache after that (~90 % cheaper). Required shape for
        # cache_control is a list of text blocks, not a bare string.
        prompt_text = system_prompt()
        system_blocks = [
            {
                "type": "text",
                "text": prompt_text,
                "cache_control": {"type": "ephemeral"},
            }
        ]
        claude_messages = _trim_history(payload.messages)

        logger.info(
            "support_chat.calling_claude model=%s system_prompt_chars=%d first_user_msg_chars=%d",
            SUPPORT_CHAT_MODEL,
            len(prompt_text),
            len(payload.messages[-1].content),
        )

        started = time.time()
        response = await client.messages.create(
            model=SUPPORT_CHAT_MODEL,
            max_tokens=MAX_REPLY_TOKENS,
            # KEIN ``temperature``: die in Produktion gesperrte
            # anthropic-Version (requirements.lock, 1.15.0) kennt den
            # Parameter in messages.create nicht mehr (TypeError → 503,
            # Live-Befund 2026-11-25). Stabilität kommt aus den festen
            # Antwortvorgaben im Prompt.
            system=system_blocks,
            messages=claude_messages,
        )
        elapsed_ms = int((time.time() - started) * 1000)

        usage = getattr(response, "usage", None)
        logger.info(
            "support_chat.claude_ok stop_reason=%s elapsed_ms=%d "
            "input_tokens=%s output_tokens=%s cache_read=%s cache_write=%s",
            getattr(response, "stop_reason", None),
            elapsed_ms,
            getattr(usage, "input_tokens", None),
            getattr(usage, "output_tokens", None),
            getattr(usage, "cache_read_input_tokens", None),
            getattr(usage, "cache_creation_input_tokens", None),
        )

        reply = response.content[0].text if response.content else ""
        if not reply.strip():
            logger.error(
                "support_chat.empty_reply stop_reason=%s content=%r",
                getattr(response, "stop_reason", None),
                response.content,
            )
            raise HTTPException(status_code=503, detail=GENERIC_UNAVAILABLE)
        first_reply = not any(m["role"] == "assistant" for m in claude_messages)
        return SupportChatResponse(reply=finalize_reply(reply, first_reply=first_reply))

    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 — deliberately broad
        # Log the EXACT exception from the SDK so Railway shows the
        # root cause. We differentiate known Anthropic error classes
        # with getattr so older SDK versions that don't expose these
        # still fall through to the generic branch.
        anthropic_err_names = {
            "APIStatusError",
            "APIConnectionError",
            "APITimeoutError",
            "AuthenticationError",
            "PermissionDeniedError",
            "NotFoundError",
            "BadRequestError",
            "RateLimitError",
            "InternalServerError",
        }
        err_class = type(e).__name__
        status_code = getattr(e, "status_code", None)
        body = getattr(e, "body", None)
        message = getattr(e, "message", None) or str(e)

        if err_class in anthropic_err_names:
            logger.error(
                "support_chat.anthropic_error class=%s status=%s message=%s body=%r",
                err_class,
                status_code,
                message,
                body,
            )
        else:
            # logger.exception includes a full traceback — we want it
            # for anything unexpected (e.g. JSON encoding bug, import
            # error, network stack issue).
            logger.exception(
                "support_chat.unhandled_error class=%s message=%s",
                err_class,
                message,
            )
        raise HTTPException(status_code=503, detail=GENERIC_UNAVAILABLE)
