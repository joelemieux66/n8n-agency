"""Audio download (yt-dlp) + local transcription (faster-whisper, CUDA).

This is the heavy-compute half of the YouTube research pipeline. It mirrors the
one-shot rig in private-monorepo/ops/infra/whisper/transcribe.py but wraps it in
a reusable, long-running service so the dashboard can call it over HTTP.

The faster-whisper model is loaded once at first use and kept in process. The
Hugging Face cache lives in the `agenius-whisper-models` named volume (mounted
at /cache/huggingface) so the large-v3 weights downloaded by the rig are reused
with no re-download.
"""

from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path
from typing import Any

import yt_dlp
from faster_whisper import WhisperModel

logger = logging.getLogger(__name__)

DEFAULT_MODEL = os.environ.get("WHISPER_MODEL", "large-v3")
DEVICE = os.environ.get("WHISPER_DEVICE", "cuda")
COMPUTE_TYPE = os.environ.get("WHISPER_COMPUTE", "float16")
MIN_SILENCE_MS = int(os.environ.get("WHISPER_MIN_SILENCE_MS", "1500"))
NO_SPEECH_THRESHOLD = float(os.environ.get("WHISPER_NO_SPEECH_THRESHOLD", "0.7"))
BEAM_SIZE = int(os.environ.get("WHISPER_BEAM_SIZE", "5"))

# Process-level model cache, keyed by (model_size, device, compute). Loading
# large-v3 onto the GPU takes several seconds, so we never want to redo it
# per request.
_MODELS: dict[tuple[str, str, str], WhisperModel] = {}


def _get_model(model_size: str) -> WhisperModel:
    key = (model_size, DEVICE, COMPUTE_TYPE)
    model = _MODELS.get(key)
    if model is None:
        logger.info("Loading whisper model %s on %s (%s)...", model_size, DEVICE, COMPUTE_TYPE)
        model = WhisperModel(model_size, device=DEVICE, compute_type=COMPUTE_TYPE)
        _MODELS[key] = model
    return model


def _download_audio(video_id: str, work_dir: Path, proxy_url: str | None) -> tuple[Path, dict[str, Any]]:
    """Download bestaudio for a video into work_dir. Returns (audio_path, info)."""
    url = f"https://www.youtube.com/watch?v={video_id}"
    out_tmpl = str(work_dir / "%(id)s.%(ext)s")
    ydl_opts: dict[str, Any] = {
        "format": "bestaudio/best",
        "outtmpl": out_tmpl,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        # Keep the container's home IP under YouTube's radar; the dashboard
        # serializes calls but a proxy can still be supplied for safety.
        "retries": 3,
    }
    if proxy_url:
        ydl_opts["proxy"] = proxy_url

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        # extract_info returns the resolved file path in requested_downloads.
        downloaded = None
        for rd in info.get("requested_downloads", []) or []:
            if rd.get("filepath"):
                downloaded = Path(rd["filepath"])
                break
        if downloaded is None:
            # Fall back to globbing the work dir for the video id.
            matches = list(work_dir.glob(f"{video_id}.*"))
            if not matches:
                raise FileNotFoundError(f"yt-dlp reported success but no audio file found for {video_id}")
            downloaded = matches[0]

    return downloaded, info


def transcribe_video(
    video_id: str,
    model_size: str | None = None,
    languages: list[str] | None = None,
    proxy_url: str | None = None,
    include_segments: bool = True,
) -> tuple[dict[str, Any] | None, str | None]:
    """Download + transcribe a video. Returns (record, error).

    On success `record` matches the youtube-transcribe sidecar shape closely
    enough that the dashboard treats both engines uniformly:
        {video_id, url, title, channel_title, channel_id, duration_seconds,
         view_count, like_count, tags, transcript:{...}}
    On failure returns (None, "error message").
    """
    model_size = model_size or DEFAULT_MODEL

    try:
        with tempfile.TemporaryDirectory(prefix="ytw-") as tmp:
            work_dir = Path(tmp)
            audio_path, info = _download_audio(video_id, work_dir, proxy_url)

            model = _get_model(model_size)
            logger.info("Transcribing %s (%s)...", video_id, audio_path.name)
            segments_iter, tr_info = model.transcribe(
                str(audio_path),
                beam_size=BEAM_SIZE,
                language=(languages or [None])[0],
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": MIN_SILENCE_MS},
                no_speech_threshold=NO_SPEECH_THRESHOLD,
            )

            segments: list[dict[str, Any]] = []
            text_parts: list[str] = []
            for i, seg in enumerate(segments_iter, start=1):
                text = seg.text.strip()
                text_parts.append(text)
                if include_segments:
                    segments.append({
                        "id": i,
                        "start": round(seg.start, 3),
                        "duration": round(seg.end - seg.start, 3),
                        "text": text,
                    })

            full_text = " ".join(text_parts).strip()

            record = {
                "video_id": video_id,
                "url": f"https://www.youtube.com/watch?v={video_id}",
                "title": info.get("title"),
                "channel_title": info.get("channel") or info.get("uploader"),
                "channel_id": info.get("channel_id"),
                "duration_seconds": info.get("duration"),
                "view_count": info.get("view_count"),
                "like_count": info.get("like_count"),
                "tags": info.get("tags") or [],
                "transcript": {
                    "language": tr_info.language,
                    "language_code": tr_info.language,
                    "is_generated": True,
                    "backend": "faster-whisper",
                    "model": model_size,
                    "text": full_text,
                    "segments": segments,
                },
            }
            return record, None

    except Exception as e:  # noqa: BLE001 — surface any failure to the caller
        logger.exception("whisper transcription failed for %s", video_id)
        return None, f"{type(e).__name__}: {e}"
