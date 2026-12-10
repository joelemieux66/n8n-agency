"""AgeniusDesk YouTube whisper sidecar (GPU).

Single endpoint::

    POST /transcribe
    { "url": "https://...", "model": "large-v3", "languages": ["en"],
      "include_segments": true }

Downloads the audio with yt-dlp and transcribes it locally with faster-whisper
on the GPU. Returns the same record family as the youtube-transcribe (captions)
sidecar, so the dashboard's research module can swap engines transparently.

A serialized lock keeps GPU memory pressure and the home IP sane: only one
transcription runs at a time. Whisper is the compute bottleneck anyway, so
serial execution is the honest model.
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .resolver import parse_video_input
from .whisper_run import DEFAULT_MODEL, transcribe_video

PROXY_URL = os.environ.get("PROXY_URL") or None

app = FastAPI(
    title="AgeniusDesk YouTube Whisper",
    version="0.1.0",
    description="Local GPU transcription. yt-dlp audio download + faster-whisper.",
)

# Whisper is GPU-bound; one job at a time. The lock also serializes yt-dlp so
# the home IP never bursts.
_lock = asyncio.Lock()


class TranscribeRequest(BaseModel):
    url: str = Field(..., description="YouTube video URL or 11-character video ID.")
    model: str | None = Field(default=None, description="Whisper model size, e.g. large-v3.")
    languages: list[str] | None = Field(default=None, description="Preferred language codes.")
    proxy_url: str | None = Field(default=None, description="Optional HTTP/HTTPS proxy URL.")
    include_segments: bool = Field(default=True, description="Return per-segment timestamps.")


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "engine": "faster-whisper", "default_model": DEFAULT_MODEL, "busy": _lock.locked()}


@app.post("/transcribe")
async def transcribe(req: TranscribeRequest) -> dict:
    video_id = parse_video_input(req.url)
    if not video_id:
        raise HTTPException(status_code=400, detail=f"Could not parse a YouTube video ID from input: {req.url!r}")

    proxy = req.proxy_url or PROXY_URL

    async with _lock:
        # transcribe_video is blocking (GPU + disk); run it off the event loop.
        record, error = await asyncio.to_thread(
            transcribe_video,
            video_id=video_id,
            model_size=req.model,
            languages=req.languages,
            proxy_url=proxy,
            include_segments=req.include_segments,
        )

    scraped_at = datetime.now(timezone.utc).isoformat()
    if record is None:
        return {
            "video_id": video_id,
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "source": "video",
            "scraped_at": scraped_at,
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

    record["source"] = "video"
    record["scraped_at"] = scraped_at
    record["transcript_error"] = None
    return record
