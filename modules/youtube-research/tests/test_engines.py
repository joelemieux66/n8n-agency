"""Engine selection, sidecar response parsing, and fallback order.

Runs against a fake `_host` (no bridge, no network): the host facade is
monkeypatched so grants and sidecar responses are scripted per test.
"""

from __future__ import annotations

import importlib
import json

import pytest

engines = importlib.import_module("youtube-research.engines")
captions = importlib.import_module("youtube-research.captions")
_host = importlib.import_module("youtube-research._host")

VID = "dQw4w9WgXcQ"
URL = f"https://www.youtube.com/watch?v={VID}"


def _sidecar_ok(backend: str = "faster-whisper") -> dict:
    return {
        "status": 200, "headers": {}, "truncated": False,
        "body": json.dumps({
            "video_id": VID, "url": URL, "title": "Video", "channel_title": "Chan",
            "duration_seconds": 212,
            "transcript": {"text": "hello world", "segments": [], "backend": backend, "model": "large-v3"},
            "transcript_error": None,
        }),
    }


class FakeHost:
    def __init__(self, grants: dict[str, bool], responses: dict[str, object]):
        self.grants = grants
        self.responses = responses
        self.calls: list[tuple[str, dict]] = []

    async def http_grant(self, endpoint: str) -> dict:
        ok = self.grants.get(endpoint, False)
        return {"status": "active" if ok else "pending", "methods": ["POST"] if ok else [], "host": ""}

    async def http_request(self, endpoint, method="GET", path="", query=None, headers=None, body=None, timeout=0):
        self.calls.append((endpoint, {"method": method, "path": path, "body": body, "timeout": timeout}))
        resp = self.responses.get(endpoint)
        if isinstance(resp, Exception):
            raise resp
        return resp


@pytest.fixture()
def fake(monkeypatch):
    def install(grants, responses):
        h = FakeHost(grants, responses)
        monkeypatch.setattr(engines._host, "http_grant", h.http_grant)
        monkeypatch.setattr(engines._host, "http_request", h.http_request)
        return h
    return install


@pytest.fixture()
def no_inline(monkeypatch):
    async def boom(video_id, languages=None):
        raise captions.CaptionsError("inline captions unavailable in tests")
    monkeypatch.setattr(captions, "fetch_transcript", boom)


def test_normalize_sidecar_and_inline_shapes():
    rec = engines.normalize(json.loads(_sidecar_ok()["body"]), backend="whisper")
    assert rec["channel"] == "Chan" and rec["text"] == "hello world" and rec["backend"] == "faster-whisper"
    assert rec["model"] == "large-v3"
    inline = engines.normalize({"video_id": VID, "title": "T", "channel": "C", "text": "t", "language": "en"},
                               backend="yt-dlp")
    assert inline["backend"] == "yt-dlp" and inline["language"] == "en" and inline["model"] == ""


async def test_available_reports_whisper_only_when_granted(fake):
    fake({"whisper": True, "captions": False}, {})
    cfg = await engines.available()
    assert cfg == {"engines": ["whisper", "captions"], "default_engine": "whisper", "captions_via": "inline"}
    fake({"whisper": False, "captions": True}, {})
    cfg = await engines.available()
    assert cfg["engines"] == ["captions"] and cfg["default_engine"] == "captions" and cfg["captions_via"] == "sidecar"


async def test_whisper_posts_transcribe_through_the_bridge(fake, no_inline):
    h = fake({"whisper": True}, {"whisper": _sidecar_ok()})
    rec, used, err = await engines.transcribe(VID, URL, "whisper")
    assert err is None and used == "whisper" and rec["text"] == "hello world"
    ep, call = h.calls[0]
    assert ep == "whisper" and call["method"] == "POST" and call["path"] == "/transcribe"
    assert call["body"]["url"] == URL and call["body"]["model"] == engines.WHISPER_MODEL
    assert call["timeout"] == engines.WHISPER_TIMEOUT


async def test_whisper_falls_back_to_captions_sidecar(fake, no_inline):
    h = fake({"whisper": True, "captions": True},
             {"whisper": _host.HostError("http.request failed (HTTP 502): upstream unreachable"),
              "captions": _sidecar_ok("yt-dlp")})
    rec, used, err = await engines.transcribe(VID, URL, "whisper")
    assert err is None and used == "captions" and rec["backend"] == "yt-dlp"
    assert [c[0] for c in h.calls] == ["whisper", "captions"]


async def test_captions_uses_inline_when_sidecar_not_granted(fake, monkeypatch):
    h = fake({"whisper": False, "captions": False}, {})

    async def inline(video_id, languages=None):
        return {"video_id": video_id, "url": URL, "title": "T", "channel": "C", "text": "inline text", "language": "en"}
    monkeypatch.setattr(captions, "fetch_transcript", inline)
    rec, used, err = await engines.transcribe(VID, URL, "captions")
    assert err is None and used == "captions" and rec["backend"] == "yt-dlp" and rec["text"] == "inline text"
    assert h.calls == []


async def test_sidecar_error_payloads_are_reported(fake, no_inline):
    fake({"whisper": True}, {"whisper": {"status": 200, "headers": {}, "truncated": False,
                                         "body": json.dumps({"transcript": None, "transcript_error": "no audio"})}})
    rec, used, err = await engines.transcribe(VID, URL, "whisper")
    assert rec is None and used == "whisper"
    assert "no audio" in err and "captions fallback also failed" in err


async def test_sidecar_http_error_and_bad_json(fake, no_inline):
    fake({"whisper": True}, {"whisper": {"status": 503, "headers": {}, "truncated": False, "body": ""}})
    rec, err = await engines._run_whisper(VID, URL)
    assert rec is None and "HTTP 503" in err
    fake({"whisper": True}, {"whisper": {"status": 200, "headers": {}, "truncated": False, "body": "<html>"}})
    rec, err = await engines._run_whisper(VID, URL)
    assert rec is None and "non-JSON" in err


async def test_unknown_engine_uses_default(fake, no_inline):
    h = fake({"whisper": True}, {"whisper": _sidecar_ok()})
    _, used, err = await engines.transcribe(VID, URL, "bogus")
    assert used == "whisper" and err is None and h.calls[0][0] == "whisper"
