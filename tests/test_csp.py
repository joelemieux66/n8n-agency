"""Content-Security-Policy (issue #45): the policy function and the header on responses."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from backend import csp
from backend.config import Settings, settings

APP_POLICY = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; worker-src 'self'; frame-src 'self'; "
    "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
)
LOGIN_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self'; font-src 'self'; connect-src 'self'; worker-src 'none'; frame-src 'none'; "
    "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
)


def _directives(policy: str) -> dict[str, list[str]]:
    out = {}
    for part in policy.split(";"):
        name, *sources = part.split()
        out[name] = sources
    return out


# ── the policy function ───────────────────────────────────────────────────────


def test_default_policy():
    assert csp.policy() == APP_POLICY


def test_default_policy_names_no_remote_host_and_no_eval():
    d = _directives(csp.policy())
    for name, sources in d.items():
        for source in sources:
            assert source in ("'self'", "'none'", "'unsafe-inline'", "data:"), f"{name} {source}"
    # data: is for images only; scripts and workers never load from data: or blob:.
    assert [n for n, s in d.items() if "data:" in s] == ["img-src"]
    assert "'unsafe-inline'" not in d["default-src"]
    assert d["object-src"] == ["'none'"] and d["base-uri"] == ["'self'"] and d["frame-ancestors"] == ["'none'"]


def test_policy_with_posthog_key_allows_the_posthog_hosts_for_scripts_and_requests_only():
    origins = csp.analytics_origins("phc_test")
    assert origins == ("https://us.i.posthog.com", "https://us-assets.i.posthog.com")
    d = _directives(csp.policy(csp.APP, origins))
    assert d["script-src"] == ["'self'", "'unsafe-inline'", *origins]
    assert d["connect-src"] == ["'self'", *origins]
    rest = {n: s for n, s in d.items() if n not in ("script-src", "connect-src")}
    assert rest == {n: s for n, s in _directives(APP_POLICY).items() if n not in ("script-src", "connect-src")}


def test_login_page_policy_has_no_inline_script_and_no_analytics():
    assert csp.policy(csp.LOGIN) == LOGIN_POLICY
    assert csp.policy(csp.LOGIN, csp.analytics_origins("phc_test")) == LOGIN_POLICY


def test_api_docs_pages_keep_the_framing_rule_only():
    assert csp.policy(csp.API_DOCS) == "frame-ancestors 'none'"
    assert csp.policy(csp.API_DOCS, csp.analytics_origins("phc_test")) == "frame-ancestors 'none'"


@pytest.mark.parametrize(("key", "host", "expected"), [
    ("", "", ()),
    ("  ", "https://eu.i.posthog.com", ()),
    ("phc_x", "", ("https://us.i.posthog.com", "https://us-assets.i.posthog.com")),
    ("phc_x", "https://eu.i.posthog.com/", ("https://eu.i.posthog.com", "https://eu-assets.i.posthog.com")),
    ("phc_x", "https://posthog.example.com", ("https://posthog.example.com",)),
    ("phc_x", "https://posthog.example.com:8443", ("https://posthog.example.com:8443",)),
    ("phc_x", "http://posthog.example.com", ()),
    ("phc_x", "posthog.example.com", ()),
    ("phc_x", "https://*.example.com", ()),
    ("phc_x", "https://a.example; script-src *", ()),
    ("phc_x", "https://a.example 'unsafe-eval'", ()),
    ("phc_x", "https://a.example\r\nX-Injected: 1", ()),
    ("phc_x", "https://a.example/path", ()),
])
def test_analytics_origins(key, host, expected):
    assert csp.analytics_origins(key, host) == expected


@pytest.mark.parametrize(("path", "page"), [
    ("/", csp.APP), ("/fleet", csp.APP), ("/api/status", csp.APP), ("/vendor/monaco/vs/loader.js", csp.APP),
    ("/login", csp.LOGIN), ("/login/sso/acme", csp.APP), ("/loginx", csp.APP),
    ("/docs", csp.API_DOCS), ("/redoc", csp.API_DOCS), ("/api/v1/docs", csp.API_DOCS), ("/api/v1/redoc", csp.API_DOCS),
    ("/docs/oauth2-redirect", csp.APP),
])
def test_page_for(path, page):
    assert csp.page_for(path) == page


def test_headers_enforce_by_default():
    assert csp.headers("/fleet") == {"Content-Security-Policy": APP_POLICY}
    assert csp.headers("/login") == {"Content-Security-Policy": LOGIN_POLICY}


def test_headers_report_only_keeps_framing_enforced():
    assert csp.headers("/fleet", report_only=True) == {
        "Content-Security-Policy": "frame-ancestors 'none'",
        "Content-Security-Policy-Report-Only": APP_POLICY,
    }
    assert csp.headers("/docs", report_only=True) == {"Content-Security-Policy": "frame-ancestors 'none'"}


def test_report_only_is_the_default():
    assert Settings.model_fields["agd_csp_report_only"].default is True
    assert Settings.model_fields["agd_posthog_key"].default == ""


# ── the header on responses ───────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def enforced(monkeypatch):
    """The enforced policy (AGD_CSP_REPORT_ONLY=false) unless a test sets report-only itself."""
    monkeypatch.setattr(settings, "agd_csp_report_only", False)


async def test_responses_carry_the_policy(client):
    for path in ("/", "/fleet", "/api/status", "/css/base.css", "/js/app.js", "/vendor/marked/marked.esm.js",
                 "/vendor/monaco/vs/base/worker/workerMain.js", "/api/does-not-exist"):
        r = await client.get(path)
        assert r.headers.get("content-security-policy") == APP_POLICY, path
        assert "content-security-policy-report-only" not in r.headers, path
        assert r.headers.get("x-frame-options") == "DENY", path


async def test_login_page_carries_the_login_policy(client):
    r = await client.get("/login")
    assert r.status_code == 200
    assert r.headers.get("content-security-policy") == LOGIN_POLICY
    # The page must work under it: no inline script and no inline handler.
    assert "<script>" not in r.text and " onclick=" not in r.text and " onsubmit=" not in r.text
    assert r.text.count("<script") == 1 and '<script type="module" src="/js/login.js?v=' in r.text


async def test_api_docs_pages_still_load_their_cdn_assets(client):
    for path in ("/docs", "/redoc", "/api/v1/docs", "/api/v1/redoc"):
        r = await client.get(path)
        assert r.status_code == 200, path
        assert r.headers.get("content-security-policy") == "frame-ancestors 'none'", path
        assert r.headers.get("x-frame-options") == "DENY", path


async def test_report_only_setting(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_csp_report_only", Settings.model_fields["agd_csp_report_only"].default)
    r = await client.get("/")
    assert r.headers.get("content-security-policy") == "frame-ancestors 'none'"
    assert r.headers.get("content-security-policy-report-only") == APP_POLICY
    assert r.headers.get("x-frame-options") == "DENY"
    r = await client.get("/login")
    assert r.headers.get("content-security-policy-report-only") == LOGIN_POLICY


async def test_posthog_key_setting_adds_the_host_on_app_pages_only(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_posthog_key", "phc_test")
    monkeypatch.setattr(settings, "agd_posthog_host", "https://eu.i.posthog.com")
    d = _directives((await client.get("/")).headers["content-security-policy"])
    assert d["script-src"] == ["'self'", "'unsafe-inline'", "https://eu.i.posthog.com", "https://eu-assets.i.posthog.com"]
    assert d["connect-src"] == ["'self'", "https://eu.i.posthog.com", "https://eu-assets.i.posthog.com"]
    assert (await client.get("/login")).headers["content-security-policy"] == LOGIN_POLICY


async def test_a_module_static_file_keeps_its_own_policy(client, tmp_path, monkeypatch):
    from backend.modules.modules import static_router

    mod = tmp_path / "modules" / "demo" / "static"
    mod.mkdir(parents=True)
    (mod / "module.js").write_text("export default 1;\n")
    monkeypatch.setattr(static_router, "COMMUNITY_MODULES_DIR", tmp_path / "modules")
    r = await client.get("/modules/demo/static/module.js")
    assert r.status_code == 200
    assert r.headers.get("content-security-policy") == "sandbox"
    assert "content-security-policy-report-only" not in r.headers


def test_app_shell_inline_scripts_are_the_two_known_ones():
    """index.html keeps exactly two inline scripts: the sidebar rail restore and the import map."""
    html = (Path(__file__).parent.parent / "frontend" / "index.html").read_text(encoding="utf-8")
    inline = [m.group(1) for m in re.finditer(r"<script([^>]*)>", html) if "src=" not in m.group(1)]
    assert sorted(inline) == ["", ' type="importmap"']
