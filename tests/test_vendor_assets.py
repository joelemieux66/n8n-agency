"""Vendored browser libraries (issue #45): served from /vendor, and nothing loads from a remote host.

`frontend/vendor/` holds pinned copies of marked, CodeMirror and Monaco. The
import map and the module graph are checked by tests/js/vendor_check.mjs, the
Monaco worker start by tests/js/monaco_worker_check.mjs.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from backend.auth import bootstrap as auth_bootstrap
from backend.auth import limits, mode
from backend.config import settings

REPO = Path(__file__).parent.parent
_NODE = shutil.which("node")


# ── /vendor is served, and a missing file is a 404 ────────────────────────────


async def test_vendor_files_are_served(client):
    r = await client.get("/vendor/marked/marked.esm.js")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]
    assert "export" in r.text
    r = await client.get("/vendor/monaco/vs/loader.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]
    r = await client.get("/vendor/monaco/vs/editor/editor.main.css")
    assert r.status_code == 200 and "text/css" in r.headers["content-type"]
    r = await client.get("/vendor/monaco/vs/base/browser/ui/codicons/codicon/codicon.ttf")
    assert r.status_code == 200 and r.headers["content-type"].startswith("font/")
    r = await client.get("/vendor/importmap.json")
    assert r.status_code == 200 and "/vendor/cm/codemirror.js" in r.text


async def test_missing_vendor_file_is_404_not_the_app_shell(client):
    for path in ("/vendor/nope.js", "/vendor/nope", "/vendor/cm/nope", "/vendor/", "/vendor", "/vendor/monaco"):
        r = await client.get(path)
        assert r.status_code == 404, path
        assert "<html" not in r.text.lower(), path


async def test_vendor_stays_inside_its_folder(client):
    r = await client.get("/vendor/%2e%2e/%2e%2e/pyproject.toml")
    assert r.status_code == 404
    r = await client.get("/vendor/..%2f..%2fpyproject.toml")
    assert r.status_code == 404


async def test_vendor_loads_before_sign_in(monkeypatch, tmp_data_dir, test_db):
    """Local mode, no session: the login gate covers /api only, static assets stay open."""
    from backend.main import app

    mode.reset_warnings()
    limits.reset_ip_limits()
    monkeypatch.setattr(settings, "agd_auth_mode", "local")
    monkeypatch.setattr(settings, "agd_admin_token", "")
    monkeypatch.setattr(settings, "agd_public_url", "")
    await auth_bootstrap.bootstrap(test_db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.get("/api/status")).status_code == 401
        assert (await c.get("/vendor/marked/marked.esm.js")).status_code == 200


# ── nothing in the frontend or a bundled module loads from a remote host ──────

# Hosts that serve npm packages, fonts or scripts to browsers.
_CDN_HOST = re.compile(
    r"esm\.sh|jsdelivr|unpkg\.com|cdnjs|skypack|jspm\.(?:io|dev)|googleapis\.com|gstatic\.com"
    r"|bootstrapcdn|polyfill\.io|cdn\.tailwindcss|cloudflareinsights",
    re.I,
)
# An absolute or protocol-relative URL of a script or stylesheet.
_REMOTE_ASSET = re.compile(r"""(?:https?:)?//[\w.-]+\.[a-z]{2,}[^\s"'`<>()]*\.(?:m?js|css)\b""", re.I)
# A script, module, worker, stylesheet or CSS url() that names another origin.
_REMOTE_LOAD = re.compile(
    r"""(?:\bimport\s*\(\s*|\bfrom\s+|\bimport\s+|\bimportScripts\s*\(\s*|\bnew\s+(?:Shared)?Worker\s*\(\s*"""
    r"""|\bsrc\s*=\s*|<link\b[^>]*\bhref\s*=\s*|@import\s+(?:url\(\s*)?|\burl\(\s*)["'`]?(?:https?:)?//[\w.-]+\.[a-z]""",
    re.I,
)
_SUFFIXES = {".js", ".mjs", ".html", ".css"}


def _vendored(path: Path) -> bool:
    rel = path.relative_to(REPO).as_posix()
    return rel.startswith("frontend/vendor/") or "/static/vendor/" in rel


def _served_files() -> list[Path]:
    roots = [REPO / "frontend", *sorted((REPO / "modules").glob("*/static"))]
    return [p for root in roots for p in sorted(root.rglob("*")) if p.is_file() and p.suffix in _SUFFIXES]


def _remote_references(text: str, vendored: bool) -> list[str]:
    """Lines of `text` that load a script or stylesheet from another host.

    A vendored library keeps its own comments and code samples, so only the CDN
    host names are checked there.
    """
    patterns = (_CDN_HOST,) if vendored else (_CDN_HOST, _REMOTE_ASSET, _REMOTE_LOAD)
    return [line.strip()[:160] for line in text.splitlines() if any(p.search(line) for p in patterns)]


@pytest.mark.parametrize("line", [
    "const CDN = 'https://esm.sh';",
    "script.src = 'https://cdn.jsdelivr.net/npm/monaco-editor@0.52.2/min/vs/loader.js';",
    "paths: { vs: 'https://cdn.jsdelivr.net/npm/monaco-editor@0.52.2/min/vs' }",
    "const mod = await import('https://example.org/marked');",
    "import { marked } from 'https://example.org/marked';",
    '<script src="https://example.org/a"></script>',
    '<script src="//example.org/a.js"></script>',
    '<link rel="stylesheet" href="https://example.org/a">',
    "@import url('https://example.org/fonts');",
    "src: url(https://example.org/font.woff2) format('woff2');",
    "importScripts('https://example.org/w');",
    "new Worker('https://example.org/w')",
    '<link href="https://fonts.googleapis.com/css2?family=Inter" rel="stylesheet">',
])
def test_the_scan_catches_a_remote_load(line):
    assert _remote_references(line, vendored=False)


@pytest.mark.parametrize("line", [
    "const mod = await import('marked');",
    "import { esc } from './html.js';",
    "script.src = `${MONACO_BASE}/loader.js`;",
    '<script type="module" src="/js/app.js"></script>',
    '<link rel="stylesheet" href="/css/base.css">',
    "src: url('/fonts/n8nBaumerMono-Regular.woff2') format('woff2');",
    '<a href="https://docs.n8n.io/hosting/">n8n hosting docs</a>',
    'const response = await fetch("https://api.example.com/data", {',
    "// see the note above",
])
def test_the_scan_leaves_local_loads_and_links_alone(line):
    assert not _remote_references(line, vendored=False)


def test_no_served_file_loads_a_script_or_stylesheet_from_a_remote_host():
    files = _served_files()
    assert any(p.name == "codelab.js" for p in files) and any("youtube-research" in p.parts for p in files)
    hits = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        hits += [f"{path.relative_to(REPO).as_posix()}: {line}" for line in _remote_references(text, _vendored(path))]
    assert not hits, "remote script or stylesheet reference:\n" + "\n".join(hits)


# ── node harnesses ────────────────────────────────────────────────────────────


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
@pytest.mark.parametrize("harness", ["vendor_check.mjs", "monaco_worker_check.mjs"])
def test_vendor_node_harness(harness):
    res = subprocess.run([_NODE, str(REPO / "tests" / "js" / harness)], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()
