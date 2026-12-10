"""URL parsing for YouTube videos.

Copied from the youtube-transcribe sidecar so both services parse input
identically. Strict host allowlist: only canonical YouTube hostnames match.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}
_YOUTU_BE_HOSTS = {"youtu.be", "www.youtu.be"}


def parse_video_input(raw: str) -> str | None:
    """Return an 11-char video ID from a URL, watch link, shorts link, or bare ID."""
    if not raw:
        return None
    raw = raw.strip()
    if _VIDEO_ID_RE.match(raw):
        return raw

    try:
        parsed = urlparse(raw)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""

    if host in _YOUTUBE_HOSTS:
        qs = parse_qs(parsed.query)
        if "v" in qs and qs["v"]:
            cand = qs["v"][0]
            if _VIDEO_ID_RE.match(cand):
                return cand
        for prefix in ("/shorts/", "/embed/", "/v/", "/live/"):
            if path.startswith(prefix):
                cand = path[len(prefix):].split("/")[0]
                if _VIDEO_ID_RE.match(cand):
                    return cand
    if host in _YOUTU_BE_HOSTS:
        cand = path.lstrip("/").split("/")[0]
        if _VIDEO_ID_RE.match(cand):
            return cand
    return None
