"""OTLP export: where AGD-provisioned n8n sends its traces (Docker bundles and Helm
releases), and forwarding of received traces to an external OTLP/HTTP backend."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

import httpx

from backend.config import resolve_ref, settings
from backend.net import UnsafeProbeURL, assert_safe_probe_url, tls_verify

logger = logging.getLogger(__name__)

_LOOPBACK = ("localhost", "127.0.0.1", "::1")


def export_endpoint(*, docker: bool = True) -> str:
    """`{AGD_PUBLIC_URL}/api/otel`, or "" when the receiver is off or the URL is unusable.

    Docker: a loopback URL becomes host.docker.internal. Kubernetes: a loopback
    URL cannot be reached from a pod, so export is skipped.
    """
    if not settings.agd_otel_enabled:
        return ""
    base = (settings.agd_public_url or "").strip().rstrip("/")
    if not base:
        logger.warning(
            "OTLP auto-export skipped: AGD_PUBLIC_URL is unset. Set it to the dashboard URL "
            "the n8n containers can reach to auto-instrument new instances."
        )
        return ""
    parts = urlsplit(base)
    if parts.hostname in _LOOPBACK:
        if not docker:
            logger.warning("OTLP auto-export skipped for a Kubernetes release: AGD_PUBLIC_URL is loopback.")
            return ""
        netloc = "host.docker.internal" + (f":{parts.port}" if parts.port else "")
        base = urlunsplit(parts._replace(netloc=netloc))
    return f"{base}/api/otel"


def export_token() -> str:
    return settings.agd_otel_token or ""


# ── Forwarding received traces to an external OTLP/HTTP backend ──────────────
#
# Off until AGD_OTEL_FORWARD_URL is set. The receiver hands each accepted payload
# to a bounded queue and returns; one worker sends them. A full queue drops the
# payload and counts it. The Postgres store is written either way.

FORWARDED_HEADER = "x-agd-otel-forwarded"  # set on every forward; a payload that carries it is not forwarded again
_ATTEMPTS = 2                              # one retry, on a transport error or 429/502/503/504
_RETRY_STATUS = frozenset({429, 502, 503, 504})
_RETRY_WAIT_SEC = 0.5
_MAX_QUEUED_BYTES = 64 * 1024 * 1024
_HEADER_NAME = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
_HEADER_VALUE = re.compile(r"^(?:([A-Za-z][A-Za-z0-9_-]*) +)?(\$[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)?)$")
_RESERVED_HEADERS = frozenset({"content-type", "content-length", "host", "transfer-encoding", FORWARDED_HEADER})


class _ForwardError(Exception):
    """A failed forward. The message names no host and no secret value."""


@dataclass
class ForwardConfig:
    url: str = ""    # full traces URL; "" when forwarding is off
    headers: dict[str, tuple[str, str]] = field(default_factory=dict)  # name -> (scheme word, $REF)
    error: str = ""  # why the settings cannot be used

    @property
    def enabled(self) -> bool:
        return bool(self.url) and not self.error


def _traces_url(raw: str) -> str:
    """The OTLP base endpoint with `/v1/traces` appended, unless it already ends with it."""
    parts = urlsplit(raw)
    path = parts.path.rstrip("/")
    if not path.endswith("/v1/traces"):
        path += "/v1/traces"
    return urlunsplit(parts._replace(path=path))


def forward_config() -> ForwardConfig:
    """Read AGD_OTEL_FORWARD_URL and AGD_OTEL_FORWARD_HEADERS. Never raises."""
    raw = (settings.agd_otel_forward_url or "").strip()
    if not raw:
        return ForwardConfig()
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ForwardConfig(error="AGD_OTEL_FORWARD_URL must be an http or https URL")
    if parts.username or parts.password:
        return ForwardConfig(error="AGD_OTEL_FORWARD_URL must not carry credentials; use AGD_OTEL_FORWARD_HEADERS")
    cfg = ForwardConfig(url=_traces_url(raw))
    for pair in (settings.agd_otel_forward_headers or "").split(","):
        if not pair.strip():
            continue
        name, sep, value = pair.partition("=")
        name = name.strip()
        if not sep or not _HEADER_NAME.match(name) or name.lower() in _RESERVED_HEADERS:
            cfg.error = "AGD_OTEL_FORWARD_HEADERS: an entry is not a usable name=$SECRET pair"
            return cfg
        m = _HEADER_VALUE.match(value.strip())
        if not m:
            cfg.error = f"AGD_OTEL_FORWARD_HEADERS: the value of {name} must be a $SECRET reference"
            return cfg
        cfg.headers[name] = (m.group(1) or "", m.group(2))
    return cfg


def _resolve_headers(cfg: ForwardConfig) -> dict[str, str]:
    """Header values from the secret store, read on every send so a rotation takes effect."""
    out: dict[str, str] = {}
    for name, (scheme, ref) in cfg.headers.items():
        value = resolve_ref(ref)
        if not value or value == ref:
            raise _ForwardError(f"secret {ref} for header {name} is not set")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise _ForwardError(f"secret {ref} for header {name} holds a control character")
        out[name] = f"{scheme} {value}" if scheme else value
    return out


def _new_stats() -> dict:
    return {"forwarded": 0, "failed": 0, "dropped": 0, "last_error": "", "last_error_at": "", "last_success_at": ""}


# Per process, reset on restart.
_stats = _new_stats()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fail(counter: str, message: str) -> None:
    if message != _stats["last_error"]:
        logger.warning("otel forward: %s", message)
    _stats[counter] += 1
    _stats["last_error"] = message[:300]
    _stats["last_error_at"] = _now()


async def _send(client: httpx.AsyncClient, body: bytes, content_type: str) -> None:
    """One payload to the backend: egress guard, headers from the store, at most _ATTEMPTS tries."""
    cfg = forward_config()
    if not cfg.enabled:
        raise _ForwardError(cfg.error or "forwarding was switched off")
    try:
        await asyncio.to_thread(assert_safe_probe_url, cfg.url)
    except UnsafeProbeURL as e:
        raise _ForwardError(f"egress refused: {e}") from e
    headers = {**_resolve_headers(cfg), "Content-Type": content_type, FORWARDED_HEADER: "1"}
    reason = ""
    for attempt in range(_ATTEMPTS):
        if attempt:
            await asyncio.sleep(_RETRY_WAIT_SEC)
        try:
            resp = await client.post(cfg.url, content=body, headers=headers)
        except httpx.HTTPError as e:
            reason = type(e).__name__
            continue
        if resp.status_code < 300:
            return
        reason = f"HTTP {resp.status_code}"
        if resp.status_code not in _RETRY_STATUS:
            break
    raise _ForwardError(f"{reason} from the forward endpoint")


class _Forwarder:
    """The queue and its worker, bound to the event loop they were created on."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.queue: asyncio.Queue[tuple[bytes, str]] = asyncio.Queue()
        self.queued_bytes = 0
        self.task = self.loop.create_task(self._run(), name="otel-forward")

    def alive(self) -> bool:
        return self.loop is asyncio.get_running_loop() and not self.task.done()

    def offer(self, body: bytes, content_type: str) -> bool:
        limit = max(1, int(settings.agd_otel_forward_queue or 0))
        if self.queue.qsize() >= limit or self.queued_bytes + len(body) > _MAX_QUEUED_BYTES:
            return False
        self.queued_bytes += len(body)
        self.queue.put_nowait((body, content_type))
        return True

    async def _run(self) -> None:
        timeout = max(0.5, float(settings.agd_otel_forward_timeout_sec or 5.0))
        async with httpx.AsyncClient(timeout=timeout, verify=tls_verify(), follow_redirects=False) as client:
            while True:
                body, content_type = await self.queue.get()
                try:
                    await _send(client, body, content_type)
                    _stats["forwarded"] += 1
                    _stats["last_success_at"] = _now()
                except _ForwardError as e:
                    _fail("failed", str(e))
                except Exception as e:  # noqa: BLE001 - the worker outlives any one payload
                    _fail("failed", type(e).__name__)
                finally:
                    self.queued_bytes -= len(body)
                    self.queue.task_done()


_forwarder: Optional[_Forwarder] = None


def forward(body: bytes, content_type: str, already_forwarded: bool = False) -> bool:
    """Queue one accepted OTLP payload for the external backend. Never blocks, never raises.

    False when forwarding is off, when the payload was forwarded here by another
    install, or when it was dropped.
    """
    global _forwarder
    try:
        cfg = forward_config()
        if already_forwarded or (not cfg.url and not cfg.error):
            return False
        if cfg.error:
            _fail("dropped", cfg.error)
            return False
        if _forwarder is None or not _forwarder.alive():
            _forwarder = _Forwarder()
        kind = "application/json" if "json" in (content_type or "").lower() else "application/x-protobuf"
        if not _forwarder.offer(body, kind):
            _fail("dropped", "forward queue full")
            return False
        return True
    except Exception as e:  # noqa: BLE001 - forwarding must never fail ingest
        logger.warning("otel forward enqueue failed: %s", type(e).__name__)
        return False


def forward_status(detail: bool = False) -> dict:
    """Forwarding state for `GET /api/otel/status`.

    Counters and times for every reader. `detail` adds the endpoint, the header
    names and the error text.
    """
    cfg = forward_config()
    running = _forwarder is not None and not _forwarder.task.done()
    out = {
        "enabled": cfg.enabled,
        "configured": bool(cfg.url or cfg.error),
        "queued": _forwarder.queue.qsize() if running else 0,
        **{k: v for k, v in _stats.items() if k != "last_error"},
    }
    if detail:
        out.update(endpoint=cfg.url, headers=sorted(cfg.headers), config_error=cfg.error,
                   last_error=_stats["last_error"])
    return out


async def drain(timeout: float = 10.0) -> None:
    """Wait until the queue is empty."""
    if _forwarder is not None and _forwarder.alive():
        await asyncio.wait_for(_forwarder.queue.join(), timeout)


async def stop() -> None:
    """Cancel the worker. Payloads still queued are lost."""
    global _forwarder
    fwd, _forwarder = _forwarder, None
    if fwd is None or fwd.task.done() or fwd.loop is not asyncio.get_running_loop():
        return
    fwd.task.cancel()
    try:
        await fwd.task
    except asyncio.CancelledError:
        pass
