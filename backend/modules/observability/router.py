"""Observability module: OTLP/HTTP receiver + trace query API.

`POST /api/otel/v1/traces` is machine ingest: no session or edge auth, only
AGD_OTEL_TOKEN or a per-org ingest token (see `_ingest_guard`). The query endpoints are viewer reads and
operator mutations, narrowed to the caller's workspace.
"""

import asyncio
import base64
import hashlib
import json
import logging
import zlib
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from backend import pricing
from backend.auth import ingest_tokens
from backend.auth_gate import require_role, require_trusted_request
from backend.config import get_active_instance, get_active_instance_id, get_instance_by_id, settings
from backend.modules.n8n_proxy.coverage import check_data_save_coverage
from backend.ratelimit import TokenBucket, client_ip
from backend.roles import is_install_admin
from backend.websocket import manager
from backend.workspaces import current_workspace, in_scope, scope_filter

from . import backfill, cost, export, health, ingest, n8n_numbers, storage

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/otel", tags=["observability"])

_READ = [Depends(require_trusted_request), Depends(require_role("viewer"))]
_WRITE = [Depends(require_trusted_request), Depends(require_role("operator"))]

# One backfill at a time, process-wide.
_backfill_lock = backfill.run_lock

_limiter: TokenBucket | None = None
_limiter_rate: int | None = None


def _get_limiter() -> TokenBucket | None:
    """Per-IP/token ingest limiter; None when AGD_OTEL_INGEST_RATE is 0."""
    global _limiter, _limiter_rate
    rate = int(settings.agd_otel_ingest_rate or 0)
    if rate <= 0:
        return None
    if _limiter is None or _limiter_rate != rate:
        _limiter, _limiter_rate = TokenBucket(rate), rate
    return _limiter


async def _ingest_guard(request: Request) -> None:
    """Ingest gate: 404 when disabled, 401 bad token, 429 over rate, 413 oversized. Sets `request.state.ingest_org`."""
    if not settings.agd_otel_enabled:
        raise HTTPException(status_code=404, detail="OTel receiver disabled (set AGD_OTEL_ENABLED=true)")
    org = await ingest_tokens.authenticate(request, "otel", settings.agd_otel_token)
    if org is None:
        raise HTTPException(status_code=401, detail="Invalid or missing OTel token")
    request.state.ingest_org = org
    # A per-org token confines attribution to its org; the install token and open ingest do not.
    request.state.ingest_org_scoped = ingest_tokens.supplied(request, "otel").startswith(ingest_tokens.PREFIX)
    limiter = _get_limiter()
    if limiter is not None:
        tok = ingest_tokens.supplied(request, "otel")
        digest = hashlib.sha256(tok.encode()).hexdigest()[:16] if tok else "-"
        if not limiter.allow(f"{client_ip(request)}|{digest}"):
            raise HTTPException(status_code=429, detail="Ingest rate limit exceeded", headers={"Retry-After": "60"})
    cap = int(settings.agd_otel_max_body_bytes or 0)
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if cap and declared > cap:
        raise HTTPException(status_code=413, detail="OTLP payload too large")


def _scope(instance_id: str, workspace: str):
    """Instance filter for list/metrics reads.

    ""/"active" = the active instance (the workspace's instances when the active
    one is outside it); "all" = every instance in the workspace; a concrete id
    must be in the workspace (404 otherwise).
    """
    ids = scope_filter(workspace)
    if instance_id == "all":
        return "" if ids is None else ids
    if instance_id in ("", "active"):
        active = get_active_instance_id() or ""
        if ids is None or active in ids:
            return active
        return ids
    if ids is not None and instance_id not in ids:
        raise HTTPException(status_code=404, detail=f"Instance '{instance_id}' is not in workspace '{workspace}'")
    return instance_id


def _one_instance(instance_id: str, workspace: str) -> str:
    """A single configured instance id (default active) inside the workspace."""
    iid = instance_id if instance_id and instance_id != "active" else get_active_instance_id()
    if not iid or not get_instance_by_id(iid) or not in_scope(iid, workspace):
        raise HTTPException(status_code=404, detail="Instance not found")
    return iid


_ID_LENGTHS = {"traceId": 32, "spanId": 16, "parentSpanId": 16}
_HEX = set("0123456789abcdefABCDEF")


def _hex_ids_to_b64(obj):
    """OTLP/JSON carries trace/span ids as hex; protobuf's JSON parser expects base64."""
    if isinstance(obj, list):
        return [_hex_ids_to_b64(x) for x in obj]
    if not isinstance(obj, dict):
        return obj
    out = {}
    for k, v in obj.items():
        want = _ID_LENGTHS.get(k)
        if want and isinstance(v, str) and len(v) == want and set(v) <= _HEX:
            out[k] = base64.b64encode(bytes.fromhex(v)).decode()
        else:
            out[k] = _hex_ids_to_b64(v)
    return out


class _TooLarge(Exception):
    pass


def _gunzip_capped(data: bytes, cap: int) -> bytes:
    """Decompress gzip, every member of a concatenated stream (RFC 1952), refusing once the
    combined output would pass `cap` bytes (0 = no cap)."""
    # Input goes in 64 KiB slices, so what zlib copies back (unused_data, unconsumed_tail) stays small and
    # many small members cost time linear in the input and output.
    step = 64 * 1024
    out = bytearray()
    view = memoryview(data)
    pos, n = 0, len(data)
    if not n:
        raise EOFError("empty gzip stream")
    while pos < n:
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        while True:
            fed = view[pos:pos + step]
            if not fed:
                raise EOFError("truncated gzip stream")
            out += d.decompress(fed, cap - len(out) + 1 if cap else 0)
            if cap and len(out) > cap:
                raise _TooLarge()
            if d.eof:
                pos += len(fed) - len(d.unused_data)
                break
            pos += len(fed) - len(d.unconsumed_tail)
    return bytes(out)


@router.post("/v1/traces", dependencies=[Depends(_ingest_guard)])
async def receive_traces(request: Request):
    """OTLP/HTTP traces receiver. Accepts protobuf (n8n default) or OTLP/JSON."""
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

    body = await request.body()
    cap = int(settings.agd_otel_max_body_bytes or 0)
    if cap and len(body) > cap:
        return JSONResponse({"detail": "OTLP payload too large"}, status_code=413)
    encoding = (request.headers.get("content-encoding") or "").strip().lower()
    if encoding == "gzip":
        # A stock OpenTelemetry Collector compresses by default. The cap applies to the
        # decompressed size too, so a small body cannot expand without limit.
        try:
            body = _gunzip_capped(body, cap)
        except _TooLarge:
            return JSONResponse({"detail": "OTLP payload too large"}, status_code=413)
        except (OSError, EOFError, zlib.error) as e:
            return JSONResponse({"detail": f"Could not decompress OTLP payload: {e}"}, status_code=400)
    elif encoding not in ("", "identity"):
        return JSONResponse({"detail": f"Unsupported Content-Encoding: {encoding}"}, status_code=415)
    ctype = (request.headers.get("content-type") or "").lower()
    req = ExportTraceServiceRequest()
    try:
        if "json" in ctype:
            from google.protobuf.json_format import ParseDict
            ParseDict(_hex_ids_to_b64(json.loads(body.decode("utf-8"))), req, ignore_unknown_fields=True)
        else:
            req.ParseFromString(body)
    except Exception as e:
        return JSONResponse({"detail": f"Could not parse OTLP payload: {e}"}, status_code=400)

    # Queued, never awaited: the external backend cannot slow or fail ingest.
    export.forward(body, ctype, already_forwarded=export.FORWARDED_HEADER in request.headers)

    try:
        await ingest.ingest_trace_request(
            req, org_id=getattr(request.state, "ingest_org", ""),
            org_scoped=getattr(request.state, "ingest_org_scoped", False))
    except Exception as e:
        logger.exception("otel ingest failed: %s", e)
        return JSONResponse({"detail": "ingest failed"}, status_code=500)

    # OTLP success response (empty partialSuccess == fully accepted).
    return JSONResponse({"partialSuccess": {}}, status_code=200)


@router.get("/status", dependencies=_READ)
async def otel_status(workspace: str = Depends(current_workspace), installation: bool = Depends(is_install_admin)):
    """Receiver state + span volume for the Observe header.

    `span_count` is the workspace total (fleet-wide under `all`);
    `instance_span_count` is the active instance's. `forward` is the state of
    forwarding to an external OTLP backend. In cloud mode only an installation
    administrator gets its endpoint, header names and error text.
    """
    from backend.auth import mode

    iid = get_active_instance_id()
    active = get_active_instance() or {}
    ids = scope_filter(workspace)
    return {
        "enabled": settings.agd_otel_enabled,
        "token_set": bool(settings.agd_otel_token),
        "retention_hours": settings.agd_otel_retention_hours,
        "max_spans": settings.agd_otel_max_spans,
        "public_url_set": bool(settings.agd_public_url),
        "span_count": await storage.count_spans("" if ids is None else ids),
        "instance_span_count": await storage.count_spans(iid) if iid else 0,
        "instance_id": iid,
        "instance_name": active.get("name") or "",
        "active_instance_in_scope": bool(iid) and in_scope(iid, workspace),
        "workspace": workspace,
        "forward": export.forward_status(detail=installation or not mode.is_cloud()),
    }


@router.get("/traces", dependencies=_READ)
async def list_traces(
    limit: int = 50,
    instance_id: str = "",
    workflow_id: str = "",
    workspace: str = Depends(current_workspace),
):
    """Recent traces (one per execution). Default the active instance; "all" = the workspace."""
    scope = _scope(instance_id, workspace)
    limit = max(1, min(int(limit), 500))
    return {
        "traces": await storage.list_traces(scope, limit, workflow_id),
        "instance_id": scope if isinstance(scope, str) else "",
        "workflow_id": workflow_id,
        "workspace": workspace,
    }


@router.get("/metrics", dependencies=_READ)
async def metrics(
    window_hours: int = 24,
    instance_id: str = "",
    workflow_id: str = "",
    workspace: str = Depends(current_workspace),
):
    """Metrics strip, same scope rules as /traces (optionally one workflow).

    For one instance with no workflow filter, totals come from n8n Insights and
    p50/p95 from the instance's `/metrics` duration histogram where n8n gives
    them. Everything else is span-derived. `sources` names the origin of each
    number, `traces` keeps the span-derived set, `n8n` says why a read was not used.
    """
    scope = _scope(instance_id, workspace)
    window_hours = max(1, min(int(window_hours), 720))
    inst = get_instance_by_id(scope) if isinstance(scope, str) and scope and not workflow_id else None
    if not inst:
        if workflow_id:
            why = "a workflow filter is set"
        elif isinstance(scope, str) and scope:
            why = "this instance is not configured"
        else:
            why = "more than one instance is in scope"
        summary = await storage.metrics_summary(scope, window_hours, workflow_id)
        return n8n_numbers.apply(summary, n8n_numbers.not_read(f"n8n is read for one instance at a time; {why}"))
    summary, numbers = await asyncio.gather(
        storage.metrics_summary(scope, window_hours, workflow_id), n8n_numbers.read(inst, window_hours)
    )
    return n8n_numbers.apply(summary, numbers)


async def _enrich(trace_id: str) -> None:
    """Best-effort lazy cost + health enrichment before returning a trace's spans."""
    try:
        await cost.enrich_trace(trace_id)
    except Exception as e:
        logger.debug("cost enrich skipped for %s: %s", trace_id, e)
    try:
        await health.enrich_trace_health(trace_id)
    except Exception as e:
        logger.debug("health enrich skipped for %s: %s", trace_id, e)


@router.get("/traces/{trace_id}", dependencies=_READ)
async def trace_detail(trace_id: str, workspace: str = Depends(current_workspace)):
    """All spans for one trace, ordered for the waterfall. Lazily priced."""
    ids = scope_filter(workspace)
    if ids is not None:
        spans = await storage.get_trace(trace_id)
        if spans and not any(s["instance_id"] in ids for s in spans):
            raise HTTPException(status_code=404, detail="Trace not found")
    await _enrich(trace_id)
    return {"trace_id": trace_id, "spans": await storage.get_trace(trace_id)}


@router.get("/by-execution/{execution_id}", dependencies=_READ)
async def trace_by_execution(execution_id: str, instance_id: str = "", workspace: str = Depends(current_workspace)):
    """Resolve an n8n execution id to its trace + spans (for the per-execution popup).

    Execution ids collide across instances; scope to the given one (default active).
    """
    iid = instance_id if instance_id and instance_id != "active" else get_active_instance_id()
    ids = scope_filter(workspace)
    if ids is not None and iid not in ids:
        raise HTTPException(status_code=404, detail="Instance not found")
    trace_id = await storage.trace_id_for_execution(execution_id, iid)
    if not trace_id:
        return {"execution_id": execution_id, "trace_id": "", "spans": []}
    await _enrich(trace_id)
    return {"execution_id": execution_id, "trace_id": trace_id, "spans": await storage.get_trace(trace_id)}


@router.get("/pricing", dependencies=_READ)
async def pricing_status():
    """Price-book status: how many models from each layer and when last refreshed."""
    return pricing.status()


@router.post("/pricing/refresh", dependencies=_WRITE)
async def pricing_refresh():
    """Force a price-book refresh from OpenRouter's models API."""
    return await pricing.refresh(force=True)


@router.get("/pull/status", dependencies=_READ)
async def pull_status():
    """The scheduled model-usage pull: which instances it reads and each one's last pass."""
    from . import pull

    return pull.status()


@router.get("/backfill/preview", dependencies=_READ)
async def backfill_preview(
    instance_id: str = "", since: str = "", until: str = "", workspace: str = Depends(current_workspace)
):
    """Dry-run counts for a trace backfill over [since, until].

    One execution-list page walk, no run-data fetches. Repeats the data-save
    coverage warning for the selected instance.
    """
    iid = _one_instance(instance_id, workspace)
    inst = get_instance_by_id(iid)

    cap = max(int(settings.agd_backfill_max_executions), 0) or 500
    since_dt = backfill._parse_iso(since)
    until_dt = backfill._parse_iso(until)
    retention_floor: Optional[datetime] = None
    if settings.agd_otel_retention_hours and settings.agd_otel_retention_hours > 0:
        retention_floor = datetime.now(timezone.utc) - timedelta(hours=settings.agd_otel_retention_hours)

    completed = already_traced = backfill_traced = outside_retention = 0
    cursor = ""
    max_pages = (cap // backfill._PAGE_SIZE) + 2
    for _ in range(max_pages):
        items, cursor = await backfill._list_executions_page(inst, cursor, backfill._PAGE_SIZE)
        if not items:
            break
        stop = False
        for e in items:
            started = backfill._parse_iso(str(e.get("startedAt") or ""))
            if since_dt and started and started < since_dt:
                stop = True  # newest-first: everything after this is older
                break
            if str(e.get("status") or "").lower() not in backfill._COMPLETED:
                continue
            if until_dt and started and started > until_dt:
                continue
            if since_dt and not started:
                continue
            if completed >= cap:
                stop = True
                break
            completed += 1
            if retention_floor and started and started < retention_floor:
                outside_retention += 1
                continue
            existing = await storage.trace_id_for_execution(str(e.get("id") or ""), iid)
            if existing:
                if await storage.trace_has_real_spans(existing):
                    already_traced += 1
                else:
                    backfill_traced += 1
        if stop or not cursor:
            break

    return {
        "instance_id": iid,
        "instance_name": inst.get("name") or "",
        "since": since,
        "until": until,
        "cap": cap,
        "retention_hours": settings.agd_otel_retention_hours,
        "completed": completed,
        "already_traced": already_traced,
        "backfill_traced": backfill_traced,
        "outside_retention": outside_retention,
        "rebuildable": max(0, completed - already_traced - outside_retention),
        "coverage": await check_data_save_coverage(inst),
    }


class _BackfillRunRequest(BaseModel):
    instance_id: str = ""
    since: str = ""
    until: str = ""
    limit: int = 0
    detect_health: bool = True


@router.post("/backfill/run", dependencies=_WRITE)
async def backfill_run(req: _BackfillRunRequest, workspace: str = Depends(current_workspace)):
    """Rebuild traces from n8n execution history for one instance.

    Single-flight: a run already in progress answers 409. Progress is broadcast
    over the app WebSocket as backfill_progress and a final backfill_done.
    """
    iid = _one_instance(req.instance_id, workspace)
    if _backfill_lock.locked():
        raise HTTPException(status_code=409, detail="A backfill is already running")

    async def _progress(running: dict) -> None:
        await manager.broadcast("backfill_progress", {"instance_id": iid, **running})

    async with _backfill_lock:
        summary = await backfill.backfill_instance(
            iid,
            since=req.since,
            until=req.until,
            limit=req.limit,
            detect_health=req.detect_health,
            progress_cb=_progress,
        )
    await manager.broadcast("backfill_done", {"instance_id": iid, "summary": summary})
    return {"instance_id": iid, "summary": summary}
