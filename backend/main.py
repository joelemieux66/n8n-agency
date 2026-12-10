"""AgeniusDesk — FastAPI application."""

import asyncio
import logging
import mimetypes
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from backend import csp as _csp
from backend import features
from backend import startup_state as _startup
from backend.auth import cors as _cors
from backend.auth import middleware as _auth_mw
from backend.auth import mode as _auth_mode
from backend.auth import oidc_router as _oidc_router
from backend.auth import orgs_router as _orgs_router
from backend.auth import router as _auth_router
from backend.auth import saml_router as _saml_router
from backend.auth import social_router as _social_router
from backend.config import (
    agents_enabled,
    get_active_instance,
    get_active_theme,
    get_instance_by_id,
    get_instances,
    is_setup_complete,
    load_config,
    migrate_inline_to_secrets,
    settings,
    use_instance,
    workspace_of,
)
from backend.database import close_db, get_db
from backend.modules import register_modules
from backend.websocket import manager
from backend.workspaces import current_workspace, in_scope, workspace_visible
from backend.workspaces import instance_path_guard as _instance_path_guard
from backend.write_gate import require_write_role as _require_write_role

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

FRONTEND_DIR = Path(__file__).parent.parent / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    _startup.reset()
    # Unsafe configuration stops the process before anything is read or written.
    from backend import startup_checks as _startup_checks
    try:
        _startup_checks.run()
    except _startup_checks.StartupRefused as e:
        logger.critical("Startup refused: %s", e)
        raise
    try:
        _db = await get_db()
    except Exception as e:
        _startup.failed("database", e)
        logger.exception("database start-up failed, refusing to start: %s", e)
        raise
    _startup.ok("database")
    # State stores: bind to Postgres, import each JSON file once, load the caches.
    from backend import state_store as _state_store
    from backend.config import settings as _state_settings
    _state_was_bound = _state_store.is_bound()
    try:
        _state_store.bind(sync_interval=_state_settings.agd_state_sync_sec)
        _imported = _state_store.run_imports()
        if _imported:
            logger.warning("state imported from JSON files: %s",
                           ", ".join(f"{name} ({rows} rows)" for name, rows in _imported.items()))
        _state_store.load_all()
        _startup.ok("state_store")
    except Exception as e:
        _startup.failed("state_store", e)
        logger.exception("state store start-up failed, refusing to start: %s", e)
        raise
    # Accounts: default org, JSON-store import, edge admins (login spec phase 0). Idempotent.
    try:
        from backend.auth import bootstrap as _auth_bootstrap
        from backend.auth import mode as _auth_mode
        logger.info("auth mode: %s", _auth_mode.effective())
        _missing = _startup.auth_bootstrap_failures(await _auth_bootstrap.bootstrap(_db))
        if _missing:
            raise RuntimeError(f"auth bootstrap steps did not finish: {', '.join(_missing)}")
        _startup.ok("auth_bootstrap")
    except Exception as e:
        _startup.failed("auth_bootstrap", e)
        logger.exception("auth bootstrap failed, refusing to start: %s", e)
        raise
    try:
        # Pull Infisical secrets into env BEFORE migrate_inline_to_secrets so
        # any $VAR refs promoted during migration can resolve against the vault.
        from backend.modules.admin import infisical_client
        await infisical_client.hydrate_env()
        _startup.ok("infisical")
    except Exception as e:
        logger.exception("Infisical hydrate failed: %s", e)
        _startup.failed("infisical", e)
    try:
        migrate_inline_to_secrets()
        _startup.ok("inline_secrets")
    except Exception as e:
        logger.exception("migrate_inline_to_secrets failed: %s", e)
        _startup.failed("inline_secrets", e)
    # Stored instance colours that are not plain CSS colours are blanked in config.json.
    try:
        from backend.config import clean_stored_colors
        _blanked = clean_stored_colors()
        if _blanked:
            logger.warning("Blanked %d stored instance colour(s) that were not plain CSS colours", _blanked)
        _startup.ok("stored_colors")
    except Exception as e:
        logger.exception("instance colour clean-up failed: %s", e)
        _startup.failed("stored_colors", e)
    # A feature switched off through the removed `feature_overrides` key stays off. Runs once.
    try:
        _carried = features.carry_legacy_overrides()
        if _carried:
            logger.warning("feature_overrides carried over, switched off: %s", ", ".join(_carried))
        _startup.ok("feature_overrides")
    except Exception as e:
        logger.exception("feature_overrides carry-over failed: %s", e)
        _startup.failed("feature_overrides", e)
    try:
        from backend.config import settings as _settings
        from backend.config_overlay import apply_overlay_to_settings, load_config_overlay
        apply_overlay_to_settings(_settings, load_config_overlay())
        _startup.ok("config_overlay")
    except Exception as e:
        logger.exception("config_overlay apply failed: %s", e)
        _startup.failed("config_overlay", e)

    # The MCP streamable-HTTP manager requires an async task group that
    # only starts when the MCP Starlette app's lifespan runs. Mounted
    # sub-apps' lifespans are NOT invoked by FastAPI, so we drive it here.
    try:
        from backend.modules.dashboard_mcp.server import mcp as _dashboard_mcp
        _mcp_sm = _dashboard_mcp.session_manager
        _startup.ok("dashboard_mcp")
    except Exception as e:
        _startup.failed("dashboard_mcp", e)
        _mcp_sm = None

    # C3: seed the constitution file if it doesn't exist yet.
    try:
        from backend.modules.assistant.baseline import loader as _baseline_loader
        await _baseline_loader.ensure_baseline()
        _startup.ok("assistant_baseline")
    except Exception as e:
        logger.exception("baseline ensure_baseline failed: %s", e)
        _startup.failed("assistant_baseline", e)

    # Harness skill library: seed the curated n8n skills into the vault on first
    # run (AGD_SEED_SKILLS=false opts out).
    try:
        from backend.modules.notes.skills_seed import ensure_skills
        await ensure_skills()
        _startup.ok("skills_seed")
    except Exception as e:
        logger.exception("skills ensure_skills failed: %s", e)
        _startup.failed("skills_seed", e)

    # Shared LLM price book: refresh from OpenRouter in the background when stale.
    try:
        import asyncio as _asyncio

        from backend import pricing as _pricing
        _asyncio.create_task(_pricing.refresh())
        _startup.ok("price_book")
    except Exception as e:
        logger.exception("price book refresh failed: %s", e)
        _startup.failed("price_book", e)

    # A recreated dashboard container rejoins the bundle networks it was attached to.
    try:
        import asyncio as _asyncio

        from backend.modules.docker_mgr import self_network as _self_network
        _asyncio.create_task(_self_network.rejoin_all())
        _startup.ok("bundle_networks")
    except Exception as e:
        logger.exception("bundle network rejoin failed: %s", e)
        _startup.failed("bundle_networks", e)

    # Initialize default notification routes.
    try:
        from backend.modules.notifications.router import init_routes
        await init_routes()
        _startup.ok("notification_routes")
    except Exception as e:
        logger.exception("notifications init_routes failed: %s", e)
        _startup.failed("notification_routes", e)

    # Slack invocation surface (Socket Mode). No-op unless SLACK_BOT_TOKEN +
    # SLACK_APP_TOKEN are set; dials out, so no public endpoint is required.
    try:
        from backend.modules.agent_chat import start_slack
        await start_slack()
        _startup.ok("slack")
    except Exception as e:
        logger.exception("agent_chat start_slack failed: %s", e)
        _startup.failed("slack", e)

    # Out-of-process module isolation: start the loopback capability bridge before
    # serving, THEN spawn the isolated-module workers (deferred from import-time
    # registration) so a worker that calls the bridge during startup finds it
    # already listening. Only when isolation is on (default in_process is dormant).
    try:
        from backend.modules import _isolation_mode as _iso
        from backend.modules import start_isolated_workers as _start_isolated_workers
        _mode = _iso()
        if _mode in ("subprocess", "container"):
            from backend.modules._runtime import bridge as _bridge
            # Container workers reach the bridge over the shared Docker network, so
            # it must bind 0.0.0.0 there (unpublished port, token + cookie gated).
            await _bridge.start_bridge(host="0.0.0.0" if _mode == "container" else "127.0.0.1")
            await _start_isolated_workers()
        _startup.ok("module_bridge")
    except Exception as e:
        logger.exception("host bridge / isolated worker start failed: %s", e)
        _startup.failed("module_bridge", e)

    # Pushed n8n events: prune on a schedule (AGD_N8N_EVENTS_RETENTION_DAYS).
    try:
        from backend.modules.n8n_events import retention as _events_retention
        _events_retention.start()
        _startup.ok("n8n_events_retention")
    except Exception as e:
        logger.exception("n8n_events retention start failed: %s", e)
        _startup.failed("n8n_events_retention", e)

    # LLM Cost pollers (one process holds the Postgres advisory lock).
    try:
        from backend.modules.llm_cost import hub as _llm_cost_hub
        await _llm_cost_hub.start()
        _startup.ok("llm_cost")
    except Exception as e:
        logger.exception("llm_cost scheduler start failed: %s", e)
        _startup.failed("llm_cost", e)

    # Leader-elected loops: reliability scan, consumption refresh, alert delivery.
    for _label, _starter in (
        ("reliability", "backend.modules.reliability.scan"),
        ("consumption", "backend.modules.insights.consumption"),
        ("alerts", "backend.modules.alerts.delivery"),
        ("queues", "backend.modules.queues.collector"),
        ("llm-pull", "backend.modules.observability.pull"),
        ("template-drift", "backend.modules.n8n_templates.drift"),
    ):
        try:
            import importlib as _importlib
            _importlib.import_module(_starter).start()
            _startup.ok(_label)
        except Exception as e:
            logger.exception("%s loop start failed: %s", _label, e)
            _startup.failed(_label, e)

    # Interval scheduler: scheduled workflow backups.
    try:
        from backend.modules.backups.router import register_job as _register_backup_job
        from backend.scheduler import scheduler as _scheduler
        _register_backup_job()
        _scheduler.start()
        _startup.ok("scheduler")
    except Exception as e:
        logger.exception("scheduler start failed: %s", e)
        _startup.failed("scheduler", e)

    logger.info("n8n Agency started, database ready")
    _startup.complete()
    if _startup.failures():
        logger.error("started degraded, failed subsystems: %s (see GET /readyz)", ", ".join(_startup.failures()))
    try:
        from backend.auth import ingest_tokens as _ingest_tokens
        from backend.config import settings as _settings
        _open = _ingest_tokens.open_without_token()
        if _settings.agd_otel_enabled and not _settings.agd_otel_token:
            if _open:
                logger.warning(
                    "AGD_OPEN_INGEST is on and AGD_OTEL_TOKEN is unset: the OTLP trace ingest at "
                    "/api/otel/v1/traces accepts spans from any caller that can reach this port."
                )
            else:
                logger.warning(
                    "AGD_OTEL_ENABLED is on but AGD_OTEL_TOKEN is unset: /api/otel/v1/traces refuses every "
                    "call without a per-org ingest token. Set AGD_OTEL_TOKEN here and in the exporter."
                )
        if not _settings.agd_webhook_token:
            if _open:
                logger.warning(
                    "AGD_OPEN_INGEST is on and AGD_WEBHOOK_TOKEN is unset: /api/errors/webhook and "
                    "/api/messages/webhook accept writes from any caller that can reach this port "
                    "(rate-limited to %d/min per IP).",
                    _settings.agd_ingest_rate,
                )
            else:
                logger.warning(
                    "AGD_WEBHOOK_TOKEN is unset: /api/errors/webhook and /api/messages/webhook refuse every "
                    "call without a per-org ingest token. Set AGD_WEBHOOK_TOKEN here and in n8n's "
                    "environment, or AGD_OPEN_INGEST=true to accept unauthenticated ingest on a trusted network."
                )
    except Exception:
        pass
    if _mcp_sm is not None:
        async with _mcp_sm.run():
            yield
    else:
        yield
    # Shutdown
    try:
        from backend.modules.n8n_events import retention as _events_retention
        await _events_retention.stop()
    except Exception as e:
        logger.warning("n8n_events retention stop failed: %s", e)
    try:
        from backend.modules.llm_cost import hub as _llm_cost_hub
        await _llm_cost_hub.stop()
    except Exception as e:
        logger.warning("llm_cost scheduler stop failed: %s", e)
    for _label, _mod in (
        ("reliability", "backend.modules.reliability.scan"),
        ("consumption", "backend.modules.insights.consumption"),
        ("alerts", "backend.modules.alerts.delivery"),
        ("queues", "backend.modules.queues.collector"),
        ("llm-pull", "backend.modules.observability.pull"),
        ("template-drift", "backend.modules.n8n_templates.drift"),
        ("otel-forward", "backend.modules.observability.export"),
    ):
        try:
            import importlib as _importlib
            await _importlib.import_module(_mod).stop()
        except Exception as e:
            logger.warning("%s loop stop failed: %s", _label, e)
    try:
        from backend.scheduler import scheduler as _scheduler
        await _scheduler.stop()
    except Exception as e:
        logger.warning("scheduler stop failed: %s", e)
    try:
        from backend.modules._runtime import supervisor as _supervisor
        _supervisor.stop_all()  # subprocess workers (skips container workers)
    except Exception as e:
        logger.warning("module worker stop_all failed: %s", e)
    try:
        from backend.modules._runtime import containers as _containers
        await _containers.stop_all_containers()
        await _containers.close_docker()
    except Exception as e:
        logger.warning("module container teardown failed: %s", e)
    try:
        from backend.modules.docker_mgr import client as _docker_client
        await _docker_client.close()  # remote clients, TLS material, ssh tunnels
    except Exception as e:
        logger.warning("docker client teardown failed: %s", e)
    try:
        from backend.modules._runtime import bridge as _bridge
        await _bridge.stop_bridge()
    except Exception as e:
        logger.warning("host bridge stop failed: %s", e)
    if not _state_was_bound:
        _state_store.close()
    await close_db()


# App-level dependencies reach every route added or included below, not the mounted sub-apps.
app = FastAPI(title="n8n Agency", version="0.1.0", lifespan=lifespan,
              dependencies=[Depends(_instance_path_guard), Depends(_require_write_role)])

# Browser origins: AGD_PUBLIC_URL plus AGD_CORS_EXTRA_ORIGINS, read at process start.
# Same-origin requests need no CORS entry; server-to-server callers send no Origin.
_cors_origins = _cors.allowed_origins()
logger.info("CORS origins: %s", ", ".join(_cors_origins) or "(none; same-origin only)")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def community_module_identity(request, call_next):
    """Strip client-supplied X-AGD-* headers on community-module routes, enforce
    the manifest's route policy, and inject the trusted identity (any isolation
    mode). See modules/_runtime/identity.py."""
    if request.url.path.startswith("/api/"):
        from backend.modules._runtime import identity as _identity
        short = await _identity.apply(request)
        if short is not None:
            return short
    return await call_next(request)


@app.middleware("http")
async def feature_gate(request, call_next):
    """A switched-off feature answers 404 on its API prefix. Ingest paths stay open."""
    path = request.url.path
    if path.startswith("/api/"):
        from backend import features as _features
        off = _features.gate(path)
        if off is not None:
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail": "feature_disabled", "feature": off}, status_code=404)
    return await call_next(request)


@app.middleware("http")
async def n8n_read_cache(request, call_next):
    """Request hooks for the n8n read cache (modules/n8n_proxy/cache.py): honour
    `Cache-Control: no-cache`, report the age of cached data served as
    X-AGD-Cache-Age, and drop the cache after any successful API write."""
    from backend.modules.n8n_proxy import cache as _n8n_cache

    tokens = _n8n_cache.begin_request(request.headers.get("cache-control", ""))
    try:
        response = await call_next(request)
    finally:
        age = _n8n_cache.end_request(tokens)
    if age is not None:
        response.headers["X-AGD-Cache-Age"] = str(int(age))
    if _n8n_cache.invalidates(request.method, request.url.path, response.status_code):
        _n8n_cache.invalidate(f"{request.method} {request.url.path}")
    return response


@app.middleware("http")
async def no_cache_static(request, call_next):
    """Force revalidation on frontend assets so browsers pick up new deploys immediately."""
    response = await call_next(request)
    path = request.url.path
    if path.endswith((".js", ".css", ".html")) or path == "/" or path.startswith("/js/") or path.startswith("/css/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


@app.middleware("http")
async def content_security_policy(request, call_next):
    """Send the Content-Security-Policy (backend/csp.py). A response that sets its own CSP keeps it."""
    response = await call_next(request)
    if "content-security-policy" not in response.headers:
        analytics = _csp.analytics_origins(settings.agd_posthog_key, settings.agd_posthog_host)
        response.headers.update(
            _csp.headers(request.url.path, report_only=settings.agd_csp_report_only, analytics=analytics))
        response.headers.setdefault("X-Frame-Options", "DENY")
    return response


@app.middleware("http")
async def session_auth(request, call_next):
    """Outermost: resolve the session cookie, enforce login in local mode, check CSRF. backend/auth/middleware.py."""
    short = await _auth_mw.apply(request)
    if short is not None:
        return short
    if request.scope.get("agd_session") and request.url.path.startswith("/api/"):
        from backend.auth import sessions as _sessions
        from backend.auth.access import requested_workspace

        selected = request.cookies.get(_sessions.INSTANCE_COOKIE)
        instance = get_instance_by_id(selected) if selected else get_active_instance()
        requested = requested_workspace(request)

        def fits(inst: dict) -> bool:
            return requested in ("all", workspace_of(inst))

        seen = bool(instance) and workspace_visible(workspace_of(instance))
        # A cookie naming a removed instance, or one this caller cannot see, is dropped on the way out.
        stale = bool(selected) and not seen
        if not seen or not fits(instance):
            # The first instance the caller can see in the request's scope, or none.
            instance = next(
                (i for i in get_instances() if workspace_visible(workspace_of(i)) and fits(i)), {})
        # All legacy active-instance consumers see one snapshot for this request.
        # An empty snapshot suppresses the process-global fallback for a foreign target.
        with use_instance(instance):
            response = await call_next(request)
        cookies = response.headers.getlist("set-cookie")
        if stale and not any(c.startswith(f"{_sessions.INSTANCE_COOKIE}=") for c in cookies):
            _sessions.clear_instance_cookie(response)
        return response
    return await call_next(request)


app.include_router(_auth_router.router)
app.include_router(_oidc_router.router)
app.include_router(_saml_router.router)
app.include_router(_social_router.router)
app.include_router(_orgs_router.router)


async def _auth_status(request: Request) -> dict:
    """The `auth` block of /api/status: mode, the signed-in user (session) and their orgs, if any."""
    ctx = _auth_mw.session_ctx(request)
    user = None
    orgs: list[dict] = []
    if ctx is not None:
        from backend.auth import access as _access
        from backend.auth import store as _store

        m = ctx.get("membership") or {}
        org = ctx.get("org") or {}
        user = {
            "user_id": ctx["user"]["id"],
            "display_name": ctx["user"]["display_name"],
            "email": next((e["email"] for e in ctx["emails"] if e["kind"] == "primary"), None),
            "org_id": ctx["org_id"],
            "org_name": org.get("name"),
            "org_slug": org.get("slug"),
            "org_role": m.get("org_role"),
            "role": _access.workspace_role(ctx, _access.requested_workspace(request)),
            "auth_method": ctx["session"]["auth_method"],
        }
        if _auth_mw.tenant_bound(ctx):
            orgs = [{"id": org["id"], "name": org["name"], "slug": org["slug"], "org_role": m["org_role"]}]
        else:
            orgs = [{"id": r["org_id"], "name": r["org_name"], "slug": r["org_slug"], "org_role": r["org_role"]}
                    for r in await _store.memberships_of(await get_db(), ctx["user"]["id"])]
    from backend.roles import admin_access

    return {"mode": _auth_mode.effective(), "cloud": _auth_mode.is_cloud(), "user": user, "orgs": orgs,
            **admin_access(request)}


# ── API routes ───────────────────────────────────────────────────────────────


@app.get("/api/status")
async def status(request: Request, workspace: str = Depends(current_workspace)):
    """Dashboard status — used by frontend to check if setup is complete."""
    configured = is_setup_complete()
    auth_block = await _auth_status(request)
    config = load_config()
    active = get_active_instance()
    # Status endpoint is consumed by the browser. When an instance has a
    # browser-reachable `login_url` (beta LXC pattern where `url` is the
    # compose-internal hostname), surface that instead — window.__n8nUrl and
    # "Open in n8n" links depend on this being a real browser URL.
    public_url = ""
    if active:
        public_url = active.get("login_url") or active["url"]
    return {
        "configured": configured,
        "n8n_url": public_url,
        "active_instance": {
            "id": active["id"],
            "name": active["name"],
            "url": public_url,
            "color": active.get("color", ""),
        } if active else None,
        "theme": get_active_theme(),
        "version": "0.1.0",
        "websocket_clients": manager.count,
        "agents_enabled": agents_enabled(),
        "features": features.client_map(),
        "health_endpoints": config.get("health_endpoints", []),
        "workspace": workspace,
        "auth": auth_block,
        # The active instance is global, so under a workspace scope it can
        # belong to another one. The UI decides what to do about that.
        "active_instance_in_scope": bool(active) and in_scope(active["id"], workspace),
    }


@app.get("/readyz")
async def readyz():
    """Readiness: start-up state per subsystem plus a live database ping.

    200 when ready or degraded (an optional subsystem failed), 503 while starting or when the database is down.
    Open in every auth mode, so the body carries subsystem names and states only.
    """
    from fastapi.responses import JSONResponse

    snap = _startup.snapshot()
    if snap["status"] != _startup.STARTING:
        try:
            await asyncio.wait_for((await get_db()).fetch("SELECT 1"), timeout=3)
        except Exception:
            snap["subsystems"]["database"] = _startup.FAILED
            snap["failed"] = sorted({*snap["failed"], "database"})
            snap["status"] = _startup.NOT_READY
    return JSONResponse(snap, status_code=200 if snap["status"] in (_startup.READY, _startup.DEGRADED) else 503)


@app.get("/api/health/docker-env")
async def docker_env():
    """Return whether the dashboard is running inside a container.

    Docker creates /.dockerenv in every container's root filesystem; Podman
    writes /run/.containerenv. Used by the frontend to show a localhost hint
    on the Add Instance dialog.
    """
    import os
    in_docker = os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv")
    return {"in_docker": in_docker}


# ── WebSocket ────────────────────────────────────────────────────────────────


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    # Accounts mode: the browser sends the session cookie on the upgrade; no session, no stream.
    # The session's org is held on the connection so org-stamped events stay inside it.
    # Edge mode with AGD_REQUIRE_AUTH: the upgrade needs the edge identity header or the admin bearer.
    org_id = None
    # A page on another site cannot open the stream with the user's cookie or edge identity.
    if not _auth_mw.ws_origin_ok(ws):
        await ws.close(code=4403)
        return
    if _auth_mode.effective() != "edge":
        ctx = await manager.session_context(ws)
        if ctx is None:
            await ws.close(code=4401)
            return
        org_id = ctx["org_id"]
    else:
        from backend.auth_gate import _admin_token_ok, edge_identity
        from backend.config import settings as _settings

        if _settings.agd_require_auth and not (edge_identity(ws) or _admin_token_ok(ws)):
            await ws.close(code=4401)
            return
    await manager.connect(ws, org_id=org_id)
    try:
        while True:
            try:
                await asyncio.wait_for(ws.receive_text(), timeout=30)
            except TimeoutError:
                pass
            if org_id is not None and not await manager.still_authorized(ws):
                await ws.close(code=4401)
                break
    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect(ws)


# ── Register modules BEFORE static mount ─────────────────────────────────────

modules = register_modules(app)
logger.info("Registered %d modules: %s", len(modules), ", ".join(modules))

# ── Public API v1 sub-app — clean docs at /api/v1/docs ───────────────────────
# Mounted as a separate ASGI sub-app so /api/v1/docs is isolated from internal
# routes. Starlette strips the mount prefix before routing to the sub-app, so
# handlers in the v1 router use bare paths (/workflows, not /api/v1/workflows).
try:
    from backend.modules.public_api.router import router as _v1_router
    _v1_app = FastAPI(
        title="n8n Agency Public API",
        version="1.0.0",
        description=(
            "Versioned, X-API-Key authenticated REST surface for external integrations. "
            "Pass your key via the **X-API-Key** header. "
            "Create keys at POST /api/admin/api-keys."
        ),
        docs_url="/docs",
        openapi_url="/openapi.json",
    )
    _v1_app.include_router(_v1_router)
    app.mount("/api/v1", _v1_app)
    logger.info("Public API v1 sub-app mounted at /api/v1 (docs: /api/v1/docs)")
except Exception as _e:
    logger.warning("Public API v1 sub-app mount failed: %s", _e)

# Mount the dashboard's own MCP server. It's a streamable-HTTP Starlette app
# that can't be registered as a regular APIRouter. The module's
# router (the /_meta health probe) is already mounted by register_modules.
try:
    from backend.modules.dashboard_mcp.server import mount_on as _mount_mcp
    _mount_mcp(app)
except Exception as e:
    logger.warning("Dashboard MCP mount failed: %s", e)



# ── Static files (frontend) — must be LAST ───────────────────────────────────

BUILD_ID = str(int(time.time()))
_IMPORT_RE = re.compile(r"""(from|import)\s+(['"])(\.\.?/[^'"?]+\.js)(['"])""")


def _bust_imports(js: str) -> str:
    """Append ?v=BUILD_ID to every relative .js import so module graph reloads."""
    return _IMPORT_RE.sub(rf"\1 \2\3?v={BUILD_ID}\4", js)


def _login_redirect(request: Request) -> RedirectResponse:
    """303 to /login, carrying the requested app path as `next` so sign-in lands back on it."""
    from urllib.parse import quote

    path = request.url.path
    if path in ("/", "/index.html") and not request.url.query:
        return RedirectResponse("/login", status_code=303)
    target = path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/login?next={quote(target, safe='')}", status_code=303)


@app.get("/", response_class=HTMLResponse)
@app.get("/index.html", response_class=HTMLResponse)
async def index(request: Request):
    """Serve index.html with cache-busting query on entry module. Accounts mode without a session: /login."""
    if _auth_mode.effective() != "edge" and _auth_mw.session_ctx(request) is None:
        return _login_redirect(request)
    path = FRONTEND_DIR / "index.html"
    if not path.exists():
        return HTMLResponse("<h1>frontend missing</h1>", status_code=500)
    html = path.read_text(encoding="utf-8")
    html = html.replace('src="/js/app.js"', f'src="/js/app.js?v={BUILD_ID}"')
    return HTMLResponse(html, headers={"Cache-Control": "no-cache, must-revalidate"})


@app.get("/login", response_class=HTMLResponse)
async def login_page():
    """Sign-in, first-run setup, password reset and invite acceptance (frontend/login.html)."""
    path = FRONTEND_DIR / "login.html"
    if not path.exists():
        return HTMLResponse("<h1>frontend missing</h1>", status_code=500)
    html = path.read_text(encoding="utf-8").replace('src="/js/login.js"', f'src="/js/login.js?v={BUILD_ID}"')
    return HTMLResponse(html, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@app.get("/invite/{token}")
async def invite_link(token: str):
    return RedirectResponse(f"/login#invite={token}", status_code=303)


@app.get("/login/sso/{org}")
async def sso_link(org: str, next: str = "/"):
    """Bookmark and IdP-portal entry: straight to the org's IdP (login spec 5.2)."""
    from urllib.parse import quote

    from backend.auth import idps as _idps
    from backend.auth.sso_web import org_by_slug, safe_next

    next = safe_next(next)
    kind = "oidc"
    db = await get_db()
    org_row = await org_by_slug(db, org)
    idp = await _idps.get(db, org_row["id"]) if org_row else None
    if idp:
        kind = idp["kind"]
    return RedirectResponse(f"/api/auth/{kind}/{quote(org, safe='')}/start?next={quote(next, safe='/')}",
                            status_code=303)


@app.get("/js/{full_path:path}")
async def serve_js(full_path: str):
    """Serve JS modules with versioned imports so Safari can't reuse stale modules."""
    from fastapi.responses import Response
    js_root = (FRONTEND_DIR / "js").resolve()
    try:
        js_path = (js_root / full_path).resolve()
    except ValueError:
        # An embedded NUL (`%00`) cannot be a path.
        return Response(status_code=404)
    # `full_path` arrives URL-decoded, so `..%2f` is a real `../`: stay inside frontend/js.
    if not js_path.is_relative_to(js_root) or not js_path.is_file():
        return Response(status_code=404)
    content = _bust_imports(js_path.read_text(encoding="utf-8"))
    return Response(
        content=content,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


# Path routing: the app's views live at /fleet, /settings/account, ... (frontend/js/router.js).
# A GET for one of those paths finds no file, so it gets index.html and the client
# renders the view. Real 404s stay 404: the API, the server's own prefixes, the
# static asset folders, and anything whose last segment looks like a file name.
_SPA_RESERVED = {"api", "ws", "js", "css", "fonts", "brand", "themes", "vendor", "modules", "login", "invite",
                 "docs", "redoc", "openapi.json"}


def _is_spa_path(path: str) -> bool:
    """`path` is relative to the mount (no leading slash), as StaticFiles sees it."""
    segs = [s for s in path.split("/") if s]
    if not segs or segs[0] in _SPA_RESERVED:
        return False
    return "." not in segs[-1]


class _SpaStaticFiles(StaticFiles):
    """StaticFiles that answers an unknown app path with index.html instead of 404."""

    async def get_response(self, path: str, scope):
        from starlette.exceptions import HTTPException as _StarletteHTTPException

        try:
            return await super().get_response(path, scope)
        except _StarletteHTTPException as exc:
            if exc.status_code != 404 or scope.get("method") not in ("GET", "HEAD") or not _is_spa_path(path):
                raise
        return await index(Request(scope))


if FRONTEND_DIR.exists():
    # Brand typeface; slim images lack the woff2 type.
    mimetypes.add_type("font/woff2", ".woff2")
    # Monaco's icon font under /vendor.
    mimetypes.add_type("font/ttf", ".ttf")
    app.mount("/", _SpaStaticFiles(directory=str(FRONTEND_DIR), html=False), name="frontend")
