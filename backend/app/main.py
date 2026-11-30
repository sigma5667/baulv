import asyncio
import os
import subprocess
import sys
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import text

from app.config import settings
from app.db.session import engine as _db_engine
from app.api.router import api_router
from app.mcp import build_mcp_app
from app.middleware.security_headers import SecurityHeadersMiddleware
from app.rate_limit import select_backend_at_boot as _select_rate_limit_backend
from app.services.audit_cleanup import run_all_cleanups

# Configure root logger once at import time so our ``app.*`` loggers
# actually emit to stdout under gunicorn/uvicorn on Railway. Without
# this the default threshold is WARNING and every `logger.info(...)`
# diagnostic line we add is silently dropped. Gunicorn's own logs are
# unaffected — they use their own logger hierarchy.
logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
# Belt-and-suspenders: even if someone else configures the root logger
# before we get here, force app.* to INFO so our diagnostics survive.
logging.getLogger("app").setLevel(logging.INFO)

logger = logging.getLogger(__name__)

STATIC_DIR = Path("/app/static")


def _safe_static_file(*parts: str) -> Path | None:
    """Resolve ``parts`` under ``STATIC_DIR`` and enforce containment.

    Security-Härtung (Audit 2026-06): die manuellen ``FileResponse``-
    Handler unten jointen User-kontrollierte Pfade ungeprüft an
    ``STATIC_DIR`` und lieferten sie aus. Über ``..``/encodierte
    Traversal-Sequenzen (die Starlettes Router NICHT kollabiert —
    deshalb bringt dessen ``StaticFiles`` einen eigenen Schutz mit)
    ließ sich aus ``/app/static`` herausnavigieren, z.B. ins
    danebenliegende ``/app/uploads``.

    Gibt den aufgelösten Pfad nur zurück, wenn er (a) nach
    ``resolve()`` weiterhin innerhalb von ``STATIC_DIR`` liegt und
    (b) eine existierende reguläre Datei ist — sonst ``None``.
    """
    base = STATIC_DIR.resolve()
    try:
        candidate = (STATIC_DIR / Path(*parts)).resolve()
    except (ValueError, OSError):
        return None
    if not candidate.is_relative_to(base):
        return None
    if not candidate.is_file():
        return None
    return candidate


def _prewarm_reportlab() -> None:
    """Import every reportlab module the PDF exporter touches.

    Reportlab lazy-imports a dozen submodules (pdfgen.canvas,
    platypus.SimpleDocTemplate, lib.pagesizes, lib.styles, …) on the
    first call to ``export_lv_pdf``. On a cold Railway container that
    first call can take 15-40s just to hydrate the imports, which
    blows past the edge proxy's request timeout and surfaces to the
    user as a 502 Bad Gateway — the PDF "fails" then works on retry.
    Importing the heavy bits at startup trades ~3s of boot time for
    a consistent first-PDF latency in the 1-2s range.

    Failures here are non-fatal: if reportlab can't import, the PDF
    export endpoint will surface a clean 500 later instead of crashing
    the whole process at boot.
    """
    try:
        # These three are the top of the dependency graph used in
        # app/export/pdf_exporter.py — importing them warms everything
        # transitively.
        import reportlab.pdfgen.canvas  # noqa: F401
        import reportlab.lib.pagesizes  # noqa: F401
        import reportlab.lib.styles  # noqa: F401
        import reportlab.platypus  # noqa: F401
        logger.info("startup.reportlab_prewarmed")
    except Exception as exc:  # pragma: no cover — best-effort
        logger.warning("startup.reportlab_prewarm_failed exc=%s", exc)


# Feste 64-Bit-Konstante für den Migrations-Advisory-Lock. Beliebig,
# muss nur über alle gunicorn-Worker identisch sein. (Hex für "baulv001".)
_MIGRATION_LOCK_KEY = 0x6261756C76303031


async def _run_migrations_with_lock() -> None:
    """``alembic upgrade head`` unter einem Postgres-Advisory-Lock.

    Wurzelursache des 027-DuplicateColumnError: dieser Lifespan feuert
    pro gunicorn-Worker, es liefen also 2× ``upgrade head`` PARALLEL und
    rannten in dieselbe DDL. Ein session-level Advisory-Lock serialisiert
    das — Worker 2 wartet, bis Worker 1 fertig migriert hat, und sieht
    dann "schon auf head" → no-op. Der Lock ist session-gebunden und wird
    bei Prozess-Tod automatisch freigegeben (kein Dauer-Hang möglich).

    Fail-open nur beim Lock: scheitert schon der Lock-Connect, wird die
    Migration trotzdem versucht — die idempotente 027 macht auch einen
    ungesperrten Lauf sicher.

    Audit 2026-11 — eine fehlgeschlagene Migration bricht den Start ab
    (``RuntimeError``). Vorher wurde sie nur geloggt und die App lief
    gegen ein halb migriertes Schema weiter; Railway hält bei einem
    Boot-Fehler die alte Version am Netz.
    """
    def _run_alembic() -> None:
        # ``python -m alembic`` statt des ``alembic``-Launchers: gleicher
        # Interpreter wie die App, und unter Windows blockt die
        # Anwendungssteuerung den .exe-Launcher.
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            capture_output=True, text=True, timeout=120,
        )
        if result.returncode != 0:
            logger.error("Alembic migration failed: %s", result.stderr)
            raise RuntimeError("Alembic migration failed — Start abgebrochen")
        logger.info("Alembic migrations applied successfully")

    lock_conn = None
    try:
        lock_conn = await _db_engine.connect()
        await lock_conn.execute(
            text("SELECT pg_advisory_lock(:k)"), {"k": _MIGRATION_LOCK_KEY}
        )
    except Exception as e:  # noqa: BLE001
        # Lock-Connect/Acquire scheiterte — Migration trotzdem versuchen
        # (idempotente 027 macht das sicher), damit ein Lock-Problem den
        # Boot nicht migrationslos lässt.
        logger.warning(
            "Advisory-Lock nicht verfügbar (%s) — Migration ungesperrt.", e
        )
        if lock_conn is not None:
            try:
                await lock_conn.close()
            except Exception:  # noqa: BLE001
                pass
        _run_alembic()
        return

    try:
        _run_alembic()
    finally:
        try:
            await lock_conn.execute(
                text("SELECT pg_advisory_unlock(:k)"),
                {"k": _MIGRATION_LOCK_KEY},
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(
                "advisory unlock failed (wird beim Disconnect "
                "freigegeben): %s", e,
            )
        try:
            await lock_conn.close()
        except Exception:  # noqa: BLE001
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    # v25 — Boot-Guard VOR allem anderen (auch vor den Migrationen):
    # Warteliste einschalten mit Platzhalter-Firmendaten im Mail-
    # Footer (§ 14 UGB) bricht den Start hart ab. Absichtlich kein
    # try/except — der Crash IST das Feature.
    from app.services.email_footer import (
        assert_company_data_ready_for_waitlist,
    )
    assert_company_data_ready_for_waitlist(settings.waitlist_enabled)

    # Run Alembic migrations on startup — serialisiert via Advisory-Lock,
    # damit parallele gunicorn-Worker nicht dieselbe DDL rennen (siehe
    # _run_migrations_with_lock).
    await _run_migrations_with_lock()

    # Pre-warm reportlab — see _prewarm_reportlab docstring. This
    # runs before we yield so the first PDF export request doesn't
    # pay the cold-start cost (was: ~30s → 502).
    _prewarm_reportlab()

    # Print every diagnostic-worthy setting exactly once at boot so
    # Railway startup logs answer "is my env var actually set?" without
    # needing a live request. Keep the anthropic key OPAQUE — log its
    # presence and length only, never the value itself.
    anthropic_key = settings.anthropic_api_key or ""
    logger.info(
        "startup.settings beta_unlock_all_features=%s "
        "anthropic_api_key_present=%s anthropic_api_key_len=%d "
        "frontend_url=%s waitlist_enabled=%s",
        settings.beta_unlock_all_features,
        bool(anthropic_key.strip()),
        len(anthropic_key),
        settings.frontend_url,
        settings.waitlist_enabled,
    )
    if settings.beta_unlock_all_features:
        # A loud, unambiguous banner line that a grep for
        # "BETA_UNLOCK" in Railway logs will surface instantly.
        logger.warning(
            "startup.BETA_UNLOCK_ACTIVE — all Pro features are unlocked "
            "for every authenticated user. Flip BETA_UNLOCK_ALL_FEATURES "
            "back to false (or delete the env var) to restore normal "
            "plan gating."
        )

    # Pick the rate-limit backend once at boot. Either Redis (if
    # ``REDIS_URL`` is set) or the in-memory fallback that emits a
    # WARN log. The first call to a rate-limited handler will lazily
    # initialize too, but doing it here means the operator-visible
    # "which backend am I on" log line lands at startup time, not on
    # the first MCP request.
    _select_rate_limit_backend()

    # DSGVO Art. 5(1)(e) — daily background cleanup of stale audit
    # logs. Fires once per day at 03:00 UTC; failures log + retry
    # next day rather than crashing the loop. See
    # ``app/services/audit_cleanup.py``.
    cleanup_task = asyncio.create_task(_audit_cleanup_loop())

    # 2026-11 — Plananalyse-Jobs: beim Start Jobs beenden, deren Prozess
    # hart gestorben ist; beim Shutdown laufende Jobs abbrechen und als
    # "fehlgeschlagen" markieren (nie ewig "läuft").
    from app.plan_analysis import jobs as plan_jobs

    await plan_jobs.startup_sweep()
    try:
        yield
    finally:
        await plan_jobs.shutdown()
        cleanup_task.cancel()
        try:
            await cleanup_task
        except asyncio.CancelledError:
            # Expected on shutdown — clean exit.
            pass


async def _audit_cleanup_loop() -> None:
    """Run ``run_all_cleanups`` once a day at 03:00 UTC.

    Implementation choices:

    * Sleep until 03:00 UTC, run cleanup, sleep ~24 h to the next.
      Container restarts that fall across the scheduled hour mean
      we'll skip one day — acceptable for a 24-month retention
      window where one missed run shifts the deletion-cliff by 24h.
    * Catch every exception inside the loop body and keep going.
      The cleanup is *support* infrastructure; an internal failure
      must never crash the API process. We log via
      ``logger.exception`` so the stack trace lands in Railway.
    * On ``CancelledError`` (lifespan shutdown), propagate so the
      task exits cleanly. Any other exception bumps a retry sleep
      of one hour before the next attempt.
    """
    while True:
        try:
            now = datetime.now(timezone.utc)
            next_run = now.replace(
                hour=3, minute=0, second=0, microsecond=0
            )
            if next_run <= now:
                next_run += timedelta(days=1)
            seconds_until = (next_run - now).total_seconds()
            logger.info(
                "dsgvo.cleanup.scheduled next_run_utc=%s seconds_until=%d",
                next_run.isoformat(), int(seconds_until),
            )
            await asyncio.sleep(seconds_until)

            await run_all_cleanups()
        except asyncio.CancelledError:
            # Lifespan shutdown — exit immediately, surface to caller.
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "dsgvo.cleanup.iteration_failed: %s — retrying in 1 h",
                exc,
            )
            # Don't tight-loop on a persistent failure (e.g. DB down);
            # back off an hour, then re-evaluate against the schedule.
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                raise


# SPA-Seiten, die per Link erreichbar, aber nicht indexiert sein sollen.
_NOINDEX_SPA_PATHS = frozenset({"developers", "api-pricing"})


def create_app() -> FastAPI:
    # Audit 2026-11 — API-Doku (/docs, /redoc, /openapi.json) nur
    # außerhalb von Production. Live legte sie das komplette API-Schema
    # inkl. Admin-Routen offen; abgeschaltet fallen die Pfade auf den
    # SPA-Catch-all durch.
    is_production = settings.environment.lower() == "production"
    app = FastAPI(
        title="BauLV",
        description="AI-gestuetzte Bau-Ausschreibungssoftware",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if is_production else "/docs",
        redoc_url=None if is_production else "/redoc",
        openapi_url=None if is_production else "/openapi.json",
    )

    # CORS — Environment-abhängig.
    #
    # ``development``: Frontend-URL + localhost-Origins. Bequem für
    # ``npm run dev`` + Vite-Proxies.
    #
    # ``production``: NUR ``frontend_url`` + die explizit in
    # ``ALLOWED_ORIGINS``-ENV gesetzten Origins. Localhost ist hier
    # gesperrt damit Attack-Vektoren wie "Browser-Plugin macht
    # POST von localhost auf Prod-Backend" nicht funktionieren.
    # Wenn beide Quellen leer wären, ist die Origin-Liste leer und
    # CORS lässt nichts durch — das ist absichtlich (broken-Frontend
    # ist besser als wide-open Backend).
    origins: list[str] = []
    if settings.frontend_url:
        origins.append(settings.frontend_url)
    # Extra Production-Origins (comma-separated) anfügen.
    if settings.allowed_origins:
        origins.extend(
            o.strip()
            for o in settings.allowed_origins.split(",")
            if o.strip()
        )
    # Nur in development localhost-Origins dazumixen.
    if settings.environment.lower() == "development":
        origins.append("http://localhost:5173")
        origins.append("http://localhost:3000")
    # Deduplizieren während die Reihenfolge erhalten bleibt.
    seen: set[str] = set()
    origins = [o for o in origins if not (o in seen or seen.add(o))]
    logger.info(
        "startup.cors environment=%s origins_count=%d",
        settings.environment,
        len(origins),
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # v24.4.1+ — Security-Header auf jede Response.
    # HSTS, X-Content-Type-Options, X-Frame-Options, Referrer-Policy,
    # Content-Security-Policy. Siehe ``security_headers.py`` für die
    # Werte und Begründung.
    app.add_middleware(SecurityHeadersMiddleware)

    # Health check endpoint (used by Railway)
    @app.get("/api/health")
    async def health():
        return JSONResponse({"status": "ok", "version": "0.1.0"})

    # API routes
    app.include_router(api_router, prefix="/api")

    # MCP (Model Context Protocol) endpoint for headless agents —
    # Claude Desktop, n8n, ChatGPT custom connectors. Mounted as a
    # Starlette sub-app because the SSE transport ships its own ASGI
    # POST handler that doesn't compose with FastAPI's body parsing
    # (would double-consume the JSON-RPC payload). See ``app/mcp/``
    # for the auth model and tool catalogue. Must be mounted BEFORE
    # the SPA catch-all below so ``/mcp/*`` requests reach this app
    # instead of being served the index.html.
    app.mount("/mcp", build_mcp_app())

    # Serve frontend static files in production
    if STATIC_DIR.exists() and (STATIC_DIR / "index.html").exists():
        # Serve static assets (JS, CSS, images)
        app.mount("/assets", StaticFiles(directory=str(STATIC_DIR / "assets")), name="assets")

        # Serve files from public/ that ended up in dist/ (manifest.json, sw.js, icons/)
        @app.get("/manifest.json")
        async def manifest():
            f = STATIC_DIR / "manifest.json"
            if f.exists():
                return FileResponse(str(f), media_type="application/manifest+json")
            return JSONResponse({"error": "not found"}, status_code=404)

        @app.get("/sw.js")
        async def service_worker():
            f = STATIC_DIR / "sw.js"
            if f.exists():
                return FileResponse(str(f), media_type="application/javascript")
            return JSONResponse({"error": "not found"}, status_code=404)

        @app.get("/icons/{path:path}")
        async def icons(path: str):
            # Security-Härtung (Audit 2026-06) — Containment-geprüfter
            # Zugriff statt ungeprüftem Join (siehe _safe_static_file).
            f = _safe_static_file("icons", path)
            if f is not None:
                return FileResponse(str(f))
            return JSONResponse({"error": "not found"}, status_code=404)

        # Agent-discovery files. These two URLs are what AI agents and
        # headless connectors (Claude Desktop, ChatGPT Custom
        # Connectors, n8n, etc.) crawl to find our MCP server. The
        # source files live in ``frontend/public/`` so the dev server
        # (Vite) and the production build (Docker stage 1) both pick
        # them up. We add explicit handlers — instead of relying on
        # the SPA catch-all below — for three reasons:
        #
        # 1. Bulletproof routing: ``.well-known/`` is a hidden
        #    directory and we don't want to bet on every static-file
        #    pipeline copying it without surprises.
        # 2. Correct ``Content-Type``: ``FileResponse``'s mime
        #    auto-detect maps ``.txt`` → ``text/plain``, but agent
        #    crawlers expect ``text/markdown`` for ``llms.txt`` and a
        #    JSON-typed response for ``mcp.json``. Wrong type can
        #    cause some crawlers to skip the file.
        # 3. CORS: agents come from arbitrary origins. The discovery
        #    files are public-by-design, so a wildcard ACAO is the
        #    right answer here.
        @app.get("/llms.txt")
        async def llms_txt():
            f = STATIC_DIR / "llms.txt"
            if f.exists():
                return FileResponse(
                    str(f),
                    media_type="text/markdown; charset=utf-8",
                    headers={"Access-Control-Allow-Origin": "*"},
                )
            return JSONResponse({"error": "not found"}, status_code=404)

        @app.get("/.well-known/mcp.json")
        async def well_known_mcp():
            f = STATIC_DIR / ".well-known" / "mcp.json"
            if f.exists():
                return FileResponse(
                    str(f),
                    media_type="application/json; charset=utf-8",
                    headers={"Access-Control-Allow-Origin": "*"},
                )
            return JSONResponse({"error": "not found"}, status_code=404)

        # Headers we want on every index.html response so no browser,
        # CDN, or proxy ever serves a stale HTML referencing a dead
        # hashed bundle. We tolerate caching of JS/CSS (content hash
        # in filename protects against staleness) but index.html MUST
        # always revalidate. Past bug: a Chrome that cached index.html
        # under a long-lived expiry kept loading the old /assets/*.js
        # across deploys, making it look like the deploy didn't land.
        _INDEX_NOCACHE_HEADERS = {
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        }

        # SPA catch-all: serve index.html for any non-API, non-asset route
        @app.get("/{full_path:path}")
        async def serve_spa(request: Request, full_path: str):
            # Don't catch API routes
            if full_path.startswith("api/"):
                return JSONResponse({"error": "not found"}, status_code=404)
            # MCP requests are handled by the Starlette sub-app mounted
            # at /mcp; the mount registration above already takes
            # precedence over this catch-all. We add the explicit guard
            # anyway so a future refactor that shuffles registration
            # order can't accidentally start serving index.html for
            # missing MCP routes — better to 404 cleanly.
            if full_path.startswith("mcp/") or full_path == "mcp":
                return JSONResponse({"error": "not found"}, status_code=404)
            # Try to serve actual file first (e.g., favicon.ico). Static
            # files get normal (browser-default) caching — they're
            # either content-hashed or OS icons, both safe.
            # Security-Härtung (Audit 2026-06) — Containment-geprüfter
            # Zugriff statt ungeprüftem Join (siehe _safe_static_file).
            file_path = _safe_static_file(full_path)
            if file_path is not None:
                return FileResponse(str(file_path))
            # SPA fallback: always index.html, always no-cache. The
            # catch-all path matches empty string too, so ``/`` lands
            # here as well.
            headers = dict(_INDEX_NOCACHE_HEADERS)
            # Entwickler-API vorerst nicht öffentlich (2026-11-30): per
            # Link erreichbar, aber nicht in Suchmaschinen.
            if full_path.strip("/") in _NOINDEX_SPA_PATHS:
                headers["X-Robots-Tag"] = "noindex, nofollow"
            return FileResponse(
                str(STATIC_DIR / "index.html"),
                headers=headers,
            )

    return app


app = create_app()
