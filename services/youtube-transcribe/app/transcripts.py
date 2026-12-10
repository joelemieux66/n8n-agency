"""YouTube transcript extraction. Two backends, identical output shape.

``fetch_transcript(video_id, backend, languages, proxy_url)`` returns
``(record, None)`` on success or ``(None, error_message)`` on failure.

Record shape::

    {
        "language": "English",
        "language_code": "en",
        "is_generated": True,
        "backend": "yt-dlp" | "youtube-transcript-api",
        "text": "concatenated text",
        "segments": [{"start": float, "duration": float, "text": str}, ...],
    }
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any


def _fetch_with_transcript_api(
    video_id: str, languages: list[str], proxy_url: str | None
) -> dict[str, Any]:
    from youtube_transcript_api import YouTubeTranscriptApi

    if proxy_url:
        from youtube_transcript_api.proxies import GenericProxyConfig

        api = YouTubeTranscriptApi(
            proxy_config=GenericProxyConfig(http_url=proxy_url, https_url=proxy_url)
        )
    else:
        api = YouTubeTranscriptApi()

    transcript_list = api.list(video_id)

    transcript = None
    try:
        transcript = transcript_list.find_manually_created_transcript(languages)
    except Exception:
        pass
    if transcript is None:
        try:
            transcript = transcript_list.find_generated_transcript(languages)
        except Exception:
            pass
    if transcript is None:
        for t in transcript_list:
            transcript = t
            break
    if transcript is None:
        raise RuntimeError("no transcripts available")

    fetched = transcript.fetch()
    segments = [
        {
            "start": float(getattr(snip, "start", 0.0) or 0.0),
            "duration": float(getattr(snip, "duration", 0.0) or 0.0),
            "text": (getattr(snip, "text", "") or "").strip(),
        }
        for snip in fetched
    ]
    text = " ".join(s["text"] for s in segments if s["text"])

    return {
        "language": transcript.language,
        "language_code": transcript.language_code,
        "is_generated": bool(transcript.is_generated),
        "backend": "youtube-transcript-api",
        "text": text,
        "segments": segments,
    }


def _fetch_with_ytdlp(
    video_id: str, languages: list[str], proxy_url: str | None
) -> dict[str, Any]:
    import httpx
    import yt_dlp

    opts: dict[str, Any] = {
        "skip_download": True,
        "writesubtitles": True,
        "writeautomaticsub": True,
        "subtitleslangs": languages or ["en"],
        "quiet": True,
        "no_warnings": True,
        "extract_flat": False,
    }
    if proxy_url:
        opts["proxy"] = proxy_url

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(
            f"https://www.youtube.com/watch?v={video_id}", download=False
        )

    subs = info.get("subtitles") or {}
    auto_subs = info.get("automatic_captions") or {}

    chosen_lang: str | None = None
    chosen_tracks: list[dict] | None = None
    is_generated = False

    for lang in languages or ["en"]:
        if lang in subs:
            chosen_lang, chosen_tracks, is_generated = lang, subs[lang], False
            break
    if chosen_tracks is None:
        for lang in languages or ["en"]:
            if lang in auto_subs:
                chosen_lang, chosen_tracks, is_generated = lang, auto_subs[lang], True
                break
    if chosen_tracks is None and subs:
        chosen_lang = next(iter(subs))
        chosen_tracks, is_generated = subs[chosen_lang], False
    if chosen_tracks is None and auto_subs:
        chosen_lang = next(iter(auto_subs))
        chosen_tracks, is_generated = auto_subs[chosen_lang], True
    if not chosen_tracks:
        raise RuntimeError("no transcripts available")

    track = None
    for t in chosen_tracks:
        if t.get("ext") == "json3":
            track = t
            break
    if track is None:
        track = chosen_tracks[0]

    url = track.get("url")
    if not url:
        raise RuntimeError("subtitle track has no URL")

    client_kwargs: dict[str, Any] = {"timeout": 30.0, "follow_redirects": True}
    if proxy_url:
        client_kwargs["proxy"] = proxy_url
    with httpx.Client(**client_kwargs) as client:
        resp = client.get(url)
        resp.raise_for_status()
        body = resp.text

    segments: list[dict] = []
    ext = (track.get("ext") or "").lower()
    if ext == "json3" or body.lstrip().startswith("{"):
        data = json.loads(body)
        for event in data.get("events", []) or []:
            start_ms = event.get("tStartMs")
            dur_ms = event.get("dDurationMs")
            seg_text = "".join(
                (s.get("utf8") or "") for s in (event.get("segs") or [])
            ).strip()
            if not seg_text:
                continue
            segments.append(
                {
                    "start": (start_ms or 0) / 1000.0,
                    "duration": (dur_ms or 0) / 1000.0,
                    "text": seg_text,
                }
            )
    else:
        cue_re = re.compile(
            r"(\d{2}):(\d{2}):(\d{2})[\.,](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[\.,](\d{3})"
        )
        lines = body.splitlines()
        i = 0
        current_start = current_end = 0.0
        buf: list[str] = []
        while i < len(lines):
            line = lines[i].strip()
            m = cue_re.search(line)
            if m:
                if buf:
                    text = " ".join(buf).strip()
                    if text:
                        segments.append(
                            {
                                "start": current_start,
                                "duration": max(0.0, current_end - current_start),
                                "text": text,
                            }
                        )
                    buf = []
                h1, m1, s1, ms1, h2, m2, s2, ms2 = (int(g) for g in m.groups())
                current_start = h1 * 3600 + m1 * 60 + s1 + ms1 / 1000.0
                current_end = h2 * 3600 + m2 * 60 + s2 + ms2 / 1000.0
            elif line and not line.isdigit() and line.upper() != "WEBVTT":
                buf.append(line)
            i += 1
        if buf:
            text = " ".join(buf).strip()
            if text:
                segments.append(
                    {
                        "start": current_start,
                        "duration": max(0.0, current_end - current_start),
                        "text": text,
                    }
                )

    if not segments:
        raise RuntimeError("transcript downloaded but contained no usable segments")

    text = " ".join(s["text"] for s in segments if s["text"])

    title = info.get("title") or ""
    channel = info.get("channel") or info.get("uploader") or ""
    channel_id = info.get("channel_id") or info.get("uploader_id") or ""
    duration = info.get("duration")
    upload_date = info.get("upload_date") or ""
    view_count = info.get("view_count")
    like_count = info.get("like_count")
    tags = info.get("tags") or []

    return {
        "language": chosen_lang or "",
        "language_code": chosen_lang or "",
        "is_generated": is_generated,
        "backend": "yt-dlp",
        "text": text,
        "segments": segments,
        "_meta": {
            "title": title,
            "channel_title": channel,
            "channel_id": channel_id,
            "duration_seconds": duration,
            "upload_date": upload_date,
            "view_count": view_count,
            "like_count": like_count,
            "tags": tags,
        },
    }


async def fetch_transcript(
    *,
    video_id: str,
    backend: str,
    languages: list[str],
    proxy_url: str | None,
) -> tuple[dict | None, str | None]:
    fn = (
        _fetch_with_ytdlp
        if backend == "yt-dlp"
        else _fetch_with_transcript_api
    )
    try:
        record = await asyncio.to_thread(fn, video_id, languages, proxy_url)
        return record, None
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"
