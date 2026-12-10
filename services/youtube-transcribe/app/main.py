"""AgeniusDesk YouTube transcribe sidecar.

Single endpoint::

    POST /transcribe
    { "url": "https://...", "languages": ["en"], "backend": "yt-dlp",
      "proxy_url": null, "include_segments": true }

Returns the dataset-record shape used by the Apify youtube-scraper actor, so
n8n workflows can switch between local and cloud transcription by swapping
one HTTP node URL.

A serialized lock + min-interval throttle prevents YouTube IP-blocks under
rapid-fire usage from a single home IP.
"""

from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .resolver import parse_video_input
from .transcripts import fetch_transcript

DEFAULT_BACKEND = os.environ.get("DEFAULT_BACKEND", "yt-dlp")
MIN_INTERVAL_SECONDS = float(os.environ.get("MIN_INTERVAL_SECONDS", "3"))
PROXY_URL = os.environ.get("PROXY_URL") or None

app = FastAPI(
    title="AgeniusDesk YouTube Transcribe",
    version="0.1.0",
    description="Local transcript fetcher. yt-dlp default; youtube-transcript-api fallback.",
)

_lock = asyncio.Lock()
_last_call_at: float = 0.0


class TranscribeRequest(BaseModel):
    url: str = Field(..., description="YouTube video URL or 11-character video ID.")
    languages: list[str] | None = Field(default=None, description="Preferred language codes.")
    backend: str | None = Field(default=None, description="'yt-dlp' or 'youtube-transcript-api'.")
    proxy_url: str | None = Field(default=None, description="Optional HTTP/HTTPS proxy URL.")
    include_segments: bool = Field(
        default=True, description="Return per-segment timestamps. Set false for smaller payloads."
    )


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "backend_default": DEFAULT_BACKEND, "min_interval_seconds": MIN_INTERVAL_SECONDS}


@app.post("/transcribe")
async def transcribe(req: TranscribeRequest) -> dict:
    global _last_call_at

    video_id = parse_video_input(req.url)
    if not video_id:
        raise HTTPException(status_code=400, detail=f"Could not parse a YouTube video ID from input: {req.url!r}")

    backend = req.backend or DEFAULT_BACKEND
    if backend not in ("yt-dlp", "youtube-transcript-api"):
        raise HTTPException(status_code=400, detail=f"Unsupported backend: {backend!r}")

    languages = req.languages or ["en"]
    proxy = req.proxy_url or PROXY_URL

    async with _lock:
        delta = time.monotonic() - _last_call_at
        if delta < MIN_INTERVAL_SECONDS:
            await asyncio.sleep(MIN_INTERVAL_SECONDS - delta)

        record, error = await fetch_transcript(
            video_id=video_id,
            backend=backend,
            languages=languages,
            proxy_url=proxy,
        )
        _last_call_at = time.monotonic()

    scraped_at = datetime.now(timezone.utc).isoformat()
    base = {
        "video_id": video_id,
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "source": "video",
        "scraped_at": scraped_at,
    }

    if record is None:
        return {
            **base,
            "transcript": None,
            "transcript_error": error,
            "title": None,
            "channel_title": None,
            "channel_id": None,
            "duration_seconds": None,
            "view_count": None,
            "like_count": None,
            "tags": [],
        }

    meta = record.pop("_meta", {}) if isinstance(record, dict) else {}

    if not req.include_segments:
        record = {**record}
        record["segments"] = []

    return {
        **base,
        "title": meta.get("title"),
        "channel_title": meta.get("channel_title"),
        "channel_id": meta.get("channel_id"),
        "duration_seconds": meta.get("duration_seconds"),
        "view_count": meta.get("view_count"),
        "like_count": meta.get("like_count"),
        "tags": meta.get("tags") or [],
        "transcript": record,
        "transcript_error": None,
    }
