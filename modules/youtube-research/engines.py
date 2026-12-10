"""Transcription engines: whisper sidecar, captions sidecar, inline captions.

  whisper   -> youtube-whisper sidecar (GPU faster-whisper), best quality
  captions  -> youtube-transcribe sidecar when granted, else yt-dlp in-process

Sidecars are reached only through the host `http.request` bridge on the
manifest's `whisper` / `captions` endpoints; the operator confirms the base
URLs at install. Each engine falls back to the other so a busy or absent GPU
never blocks a run. Every path returns the same normalized record.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from . import _host, captions

logger = logging.getLogger(__name__)

ENGINES = ("whisper", "captions")
DEFAULT_ENGINE = "whisper"
WHISPER_MODEL = "large-v3"
# Bridge-side read timeouts; the host clamps to the endpoint's declared timeout_s.
WHISPER_TIMEOUT = 1830.0
CAPTIONS_TIMEOUT = 150.0


def normalize(rec: dict[str, Any], *, backend: str) -> dict[str, Any]:
    """Sidecar `{transcript: {text, backend, model}, channel_title, ...}` or an
    inline captions record -> the shape the pipeline consumes."""
    tr = rec.get("transcript") if isinstance(rec.get("transcript"), dict) else None
    return {
        "video_id": rec.get("video_id") or "",
        "url": rec.get("url") or "",
        "title": rec.get("title") or "",
        "channel": rec.get("channel") or rec.get("channel_title") or "",
        "duration_seconds": rec.get("duration_seconds"),
        "language": rec.get("language"),
        "text": (tr.get("text") if tr else rec.get("text")) or "",
        "backend": (tr.get("backend") if tr else None) or backend,
        "model": (tr.get("model") if tr else None) or "",
    }


async def _granted(endpoint: str) -> bool:
    g = await _host.http_grant(endpoint)
    return g.get("status") == "active" and "POST" in g.get("methods", [])


async def available() -> dict[str, Any]:
    """Engines the UI may offer: whisper only when its endpoint is granted;
    captions always (sidecar if granted, inline yt-dlp otherwise)."""
    whisper = await _granted("whisper")
    engines = ["whisper", "captions"] if whisper else ["captions"]
    return {
        "engines": engines,
        "default_engine": DEFAULT_ENGINE if whisper else "captions",
        "captions_via": "sidecar" if await _granted("captions") else "inline",
    }


async def _sidecar(endpoint: str, payload: dict[str, Any], timeout: float) -> tuple[dict | None, str | None]:
    try:
        resp = await _host.http_request(endpoint, "POST", "/transcribe", body=payload, timeout=timeout)
    except _host.HostError as e:
        return None, str(e)
    status = int(resp.get("status") or 0)
    if status >= 400:
        return None, f"{endpoint} sidecar returned HTTP {status}"
    body = resp.get("body")
    try:
        rec = json.loads(body) if isinstance(body, str) else (body or {})
    except ValueError:
        return None, f"{endpoint} sidecar returned a non-JSON body"
    if not isinstance(rec, dict):
        return None, f"{endpoint} sidecar returned an unexpected payload"
    if rec.get("transcript"):
        return rec, None
    return None, rec.get("transcript_error") or f"{endpoint} returned no transcript"


async def _run_whisper(video_id: str, url: str) -> tuple[dict | None, str | None]:
    if not await _granted("whisper"):
        return None, "whisper endpoint is not granted (Settings > Modules > Upstream endpoints)"
    rec, err = await _sidecar(
        "whisper", {"url": url, "model": WHISPER_MODEL, "include_segments": False}, WHISPER_TIMEOUT
    )
    return (normalize(rec, backend="whisper"), None) if rec else (None, err)


async def _run_captions(video_id: str, url: str) -> tuple[dict | None, str | None]:
    if await _granted("captions"):
        rec, err = await _sidecar(
            "captions", {"url": url, "backend": "yt-dlp", "include_segments": False}, CAPTIONS_TIMEOUT
        )
        if rec:
            return normalize(rec, backend="captions"), None
        logger.warning("captions sidecar failed (%s); trying inline captions", err)
    try:
        rec = await captions.fetch_transcript(video_id)
    except captions.CaptionsError as e:
        return None, str(e)
    return normalize(rec, backend="yt-dlp"), None


_RUNNERS = {"whisper": _run_whisper, "captions": _run_captions}


async def transcribe(video_id: str, url: str, engine: str) -> tuple[dict | None, str, str | None]:
    """Run `engine` first, the other as fallback. Returns (record, engine_used, error)."""
    primary = engine if engine in _RUNNERS else DEFAULT_ENGINE
    secondary = "captions" if primary == "whisper" else "whisper"

    rec, primary_err = await _RUNNERS[primary](video_id, url)
    if rec:
        return rec, primary, None
    logger.warning("%s failed (%s); falling back to %s for %s", primary, primary_err, secondary, video_id)
    rec, secondary_err = await _RUNNERS[secondary](video_id, url)
    if rec:
        return rec, secondary, None
    return None, primary, f"{primary} failed ({primary_err}); {secondary} fallback also failed ({secondary_err})."
