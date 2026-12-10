"""Every write route refuses a viewer unless it is on the opt-out list (issue #16).

The app-level dependency `backend.write_gate.require_write_role` asks for the
operator role on every POST, PUT, PATCH and DELETE under /api/. The walk signs
in as a member whose only role is viewer and sends each write: a route that is
not on `WRITE_OPT_OUT` must answer with the default's own 403, and a listed
route must behave as `VIEWER_SEES` says.
"""

from __future__ import annotations

import re

import pytest
from starlette.requests import HTTPConnection
from starlette.routing import Mount

from backend import write_gate
from backend.config import settings
from backend.write_gate import DEFAULT_WRITE_ROLE, MOUNTED_APPS, WRITE_OPT_OUT, opted_out
from tests import test_auth_gaps as gaps

local_mode, owner = gaps.local_mode, gaps.owner  # fixtures re-registered for this module

WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")
DEFAULT_DETAIL = f"Requires the {DEFAULT_WRITE_ROLE} role"

# What a signed-in viewer gets from each opted-out route when the body is `{}`:
# the status, and a fragment of the response text where the status alone says too little.
VIEWER_SEES: dict[tuple[str, str], tuple[int, str]] = {
    # Ingest: refused for lack of a token, never let in on the session.
    ("POST", "/api/errors/webhook"): (401, "webhook token"),
    ("POST", "/api/messages/webhook"): (401, "webhook token"),
    ("POST", "/api/otel/v1/traces"): (404, ""),
    ("POST", "/api/llm-cost/ingest"): (401, ""),
    ("POST", "/api/n8n/events/ingest/{instance_id}"): (404, "Push events are not enabled"),
    # Sign-in and recovery: the handler answers, here about the empty body or the missing token.
    ("POST", "/api/auth/setup"): (422, ""),
    ("POST", "/api/auth/signup"): (422, ""),
    ("POST", "/api/auth/signup/complete"): (422, ""),
    ("POST", "/api/auth/signup/resend"): (422, ""),
    ("POST", "/api/auth/lookup"): (422, ""),
    ("POST", "/api/auth/login"): (422, ""),
    ("POST", "/api/auth/mfa/verify"): (422, ""),
    ("POST", "/api/auth/password/forgot"): (422, ""),
    ("POST", "/api/auth/password/reset"): (422, ""),
    ("POST", "/api/auth/invites/preview"): (422, ""),
    ("POST", "/api/auth/invites/accept"): (422, ""),
    ("POST", "/api/auth/saml/{org}/acs"): (303, ""),
    ("POST", "/api/auth/saml/{org}/slo"): (303, ""),
    # The caller's own account: the handler answers.
    ("POST", "/api/auth/reauth"): (422, ""),
    ("POST", "/api/auth/org"): (422, ""),
    ("PATCH", "/api/auth/me"): (422, ""),
    ("DELETE", "/api/auth/sessions/{session_prefix}"): (404, ""),
    ("DELETE", "/api/auth/identities/{provider}"): (404, ""),
    ("POST", "/api/auth/password/change"): (422, ""),
    ("POST", "/api/auth/verify/send"): (202, ""),
    ("POST", "/api/auth/email/change"): (422, ""),
    ("POST", "/api/auth/email/remove-alias"): (422, ""),
    ("POST", "/api/auth/mfa/enroll"): (200, ""),
    ("POST", "/api/auth/mfa/confirm"): (400, "invalid_code"),
    ("POST", "/api/auth/mfa/disable"): (409, "mfa_not_enabled"),
    ("POST", "/api/auth/mfa/recovery/regenerate"): (409, "mfa_not_enabled"),
    # Org membership.
    ("POST", "/api/orgs"): (422, ""),
    # Installation API key: refused without one.
    ("POST", "/api/agents/{slug}/bindings"): (401, ""),
    ("POST", "/api/agents/{slug}/bindings/{category}"): (401, ""),
    ("POST", "/api/agents/{slug}/bindings/resolve"): (401, ""),
    ("DELETE", "/api/agents/{slug}/bindings/{category}/{alias}"): (401, ""),
    # The caller's own view.
    ("POST", "/api/n8n/instances/{instance_id}/activate"): (200, ""),
    ("POST", "/api/insights/refresh"): (200, ""),
    ("POST", "/api/telemetry/terminal/session"): (200, ""),
}
# These two end what the walk needs (the session, the membership), so each has its own test below.
OWN_TEST = {("POST", "/api/auth/logout"), ("POST", "/api/orgs/{org}/leave")}


def _write_routes() -> list[tuple[str, str]]:
    """Every (method, path template) under /api/ that is not a read, hidden routes included."""
    from backend.main import app

    found: set[tuple[str, str]] = set()
    for path, item in app.openapi()["paths"].items():
        found.update((m.upper(), path) for m in item if m.upper() in WRITE_METHODS)
    try:  # FastAPI keeps included routers nested since 0.13x; older versions list them flat.
        from fastapi.routing import iter_route_contexts

        routes = list(iter_route_contexts(app.routes))
    except ImportError:
        routes = list(app.routes)
    for route in routes:
        methods = getattr(route, "methods", None) or set()
        path = getattr(route, "path", None) or ""
        found.update((m, path) for m in methods if m in WRITE_METHODS)
    return sorted(key for key in found if key[1].startswith("/api/"))


def _concrete(path: str) -> str:
    """Path parameters filled in: the real org id for `{org}`, else "1" (the fixture's instance, a valid integer)."""
    # `{session_prefix}` matches any session whose id starts with it: "1" was the viewer's own
    # session now and then, which signed the viewer out mid-test. No session id contains "~".
    path = path.replace("{session_prefix}", "no~such~session")
    return re.sub(r"\{[^}]+\}", "1", path.replace("{org}", "default"))


@pytest.fixture()
async def viewer(owner):
    """A signed-in member whose only role is viewer, on an install with one active instance, id "1".

    The instance exists so that the org and active-instance guards pass and the role check is what answers.
    """
    from backend.config import load_config, save_config

    config = load_config()
    config["instances"] = [{"id": "1", "name": "n8n", "url": "http://n8n.invalid", "api_key": "k"}]
    config["active_instance"] = "1"
    save_config(config)
    client = await gaps._member(owner, "viewer@example.com", "viewer")
    try:
        yield client
    finally:
        await client.aclose()


# ── the list ──────────────────────────────────────────────────────────────────


def test_the_walk_sees_the_app():
    routes = _write_routes()
    assert len(routes) > 150, len(routes)
    assert ("PUT", "/api/n8n/instances/{instance_id}") in routes
    assert ("DELETE", "/api/containers/{container_id}") in routes


def test_the_opt_out_names_real_routes():
    routes = set(_write_routes())
    stale = [key for key in WRITE_OPT_OUT if key not in routes]
    assert not stale, f"opted-out routes that no longer exist: {stale}"


def test_every_opt_out_has_a_reason_and_an_expectation():
    assert all(reason.strip() and "\n" not in reason for reason in WRITE_OPT_OUT.values())
    assert set(WRITE_OPT_OUT) == set(VIEWER_SEES) | OWN_TEST


def test_no_other_route_falls_under_an_opt_out_pattern():
    """A route off the list must not be let through because its path has the shape of a listed one."""
    shadowed = [(m, p) for m, p in _write_routes()
                if (m, p) not in WRITE_OPT_OUT and (opted_out(m, _concrete(p)) or opted_out(m, p))]
    assert not shadowed, shadowed


def test_matching_is_per_method_and_per_segment():
    assert opted_out("POST", "/api/auth/login")
    assert not opted_out("PUT", "/api/auth/login")
    assert opted_out("POST", "/api/n8n/instances/abc/activate")
    assert not opted_out("POST", "/api/n8n/instances/abc/def/activate")
    assert not opted_out("POST", "/api/n8n/instances/abc/activate/x")
    assert not opted_out("DELETE", "/api/n8n/instances/abc")
    assert not opted_out("POST", "/api/auth/login/")


def test_mounts_under_api_are_listed():
    """App-level dependencies do not reach a mounted sub-app, so each one is named with its own check."""
    from backend.main import app

    mounts = {r.path for r in app.routes if isinstance(r, Mount) and r.path.startswith("/api")}
    assert mounts == set(MOUNTED_APPS)


def test_module_routes_and_the_default_share_one_floor():
    """Community-module routes are held to the same floor by modules/_runtime/identity.py."""
    from backend.modules._runtime import identity

    for method in WRITE_METHODS:
        assert identity.default_min_role(method) == DEFAULT_WRITE_ROLE
    for method in write_gate.SAFE_METHODS:
        assert identity.default_min_role(method) == "viewer"


# ── the walk ──────────────────────────────────────────────────────────────────


async def test_every_write_route_refuses_a_viewer(viewer):
    assert (await viewer.get("/api/auth/me")).status_code == 200
    open_routes: list[str] = []
    for method, path in _write_routes():
        if (method, path) in WRITE_OPT_OUT:
            continue
        resp = await viewer.request(method, _concrete(path), json={})
        if resp.status_code != 403 or DEFAULT_DETAIL not in resp.text:
            open_routes.append(f"{method} {path} -> {resp.status_code} {resp.text[:80]!r}")
    assert not open_routes, "write routes the default did not answer for a viewer:\n" + "\n".join(open_routes)


async def test_opted_out_routes_behave_as_listed_for_a_viewer(viewer, monkeypatch):
    monkeypatch.setattr(settings, "agd_open_ingest", False)  # the suite default lets ingest in without a token
    wrong: list[str] = []
    for (method, path), (status, fragment) in VIEWER_SEES.items():
        resp = await viewer.request(method, _concrete(path), json={})
        if resp.status_code != status or fragment not in resp.text or DEFAULT_DETAIL in resp.text:
            wrong.append(f"{method} {path} -> {resp.status_code} {resp.text[:80]!r}, expected {status} {fragment!r}")
    assert not wrong, "\n".join(wrong)
    # The viewer is still signed in and still a member: nothing above ended either.
    me = await viewer.get("/api/auth/me")
    assert me.status_code == 200, me.text


async def test_a_viewer_can_sign_out(viewer):
    assert (await viewer.post("/api/auth/logout")).status_code == 200
    assert (await viewer.get("/api/auth/me")).status_code == 401


async def test_a_viewer_can_leave_the_org(viewer):
    assert (await viewer.post("/api/orgs/default/leave")).status_code == 200


async def test_org_admin_routes_refuse_a_viewer_by_the_default(viewer):
    resp = await viewer.post("/api/orgs/default/invites", json={"email": "x@example.com"})
    assert resp.status_code == 403 and DEFAULT_DETAIL in resp.text


async def test_the_public_api_mount_ignores_the_session(viewer):
    """/api/v1 authenticates by API key alone: a viewer session opens nothing there."""
    resp = await viewer.post("/api/v1/n8n/workflows/1/trigger", json={})
    assert resp.status_code in (401, 403), resp.text
    assert DEFAULT_DETAIL not in resp.text


async def test_the_viewer_can_still_read(viewer):
    for path in ("/api/status", "/api/n8n/instances", "/api/errors", "/api/workspaces"):
        assert (await viewer.get(path)).status_code == 200, path


async def test_the_login_route_returns_no_credentials(viewer):
    from backend.config import load_config, save_config

    config = load_config()
    config["instances"][0].update(owner_email="owner@n8n.example", owner_password="hunter2hunter2")
    save_config(config)
    resp = await viewer.get("/api/n8n/instances/1/login")
    assert resp.status_code == 200, resp.text
    assert set(resp.json()) == {"url"}
    assert "hunter2" not in resp.text and "owner@n8n.example" not in resp.text


@pytest.mark.parametrize("method,path", [
    ("DELETE", "/api/messages"),
    ("DELETE", "/api/messages/1"),
    ("PATCH", "/api/notifications/config/error"),
    ("POST", "/api/notifications/send"),
    ("POST", "/api/notifications/test/error"),
    ("POST", "/api/themes/active/n8n-light"),
])
async def test_routes_that_were_open_to_a_viewer_on_2026_11_24(viewer, method, path):
    assert (await viewer.request(method, path, json={})).status_code == 403


async def test_an_operator_keeps_the_org_scoped_writes(owner):
    operator = await gaps._member(owner, "operator@example.com", "operator")
    try:
        assert (await operator.delete("/api/messages")).status_code == 200
        assert (await operator.post("/api/themes/active/n8n-light")).status_code == 200
        assert (await operator.post("/api/themes/active/n8n-dark")).status_code == 200
    finally:
        await operator.aclose()


async def test_stricter_routes_stay_stricter(owner):
    """An operator passes the default and is still refused where the route asks for more."""
    operator = await gaps._member(owner, "operator@example.com", "operator")
    try:
        for method, path in (("POST", "/api/admin/reset"), ("POST", "/api/containers/deploy"),
                             ("PUT", "/api/assistant/baseline"), ("POST", "/api/orgs/default/invites")):
            resp = await operator.request(method, path, json={"email": "new@example.com"})
            assert resp.status_code == 403 and DEFAULT_DETAIL not in resp.text, (method, path, resp.text)
    finally:
        await operator.aclose()


# ── a route nobody remembered to guard ────────────────────────────────────────


@pytest.fixture()
def bare_route():
    """A write route and a read route added to the live app with no dependency of their own."""
    from backend.main import app

    async def handler():
        return {"ok": True}

    before = list(app.router.routes)
    app.add_api_route("/api/zz-bare/thing", handler, methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    # Ahead of the static mount, which would otherwise answer first.
    app.router.routes.insert(0, app.router.routes.pop())
    try:
        yield "/api/zz-bare/thing"
    finally:
        app.router.routes[:] = before
        app.openapi_schema = None


async def test_a_new_route_is_closed_to_a_viewer_by_default(viewer, owner, bare_route):
    assert (await viewer.get(bare_route)).status_code == 200
    for method in WRITE_METHODS:
        resp = await viewer.request(method, bare_route)
        assert resp.status_code == 403 and DEFAULT_DETAIL in resp.text, (method, resp.text)
        assert (await owner.request(method, bare_route)).status_code == 200


async def test_a_new_route_follows_the_requested_workspace(owner, bare_route):
    """The role is the one the session holds on the workspace the request names, as on every other route."""
    r = await owner.post("/api/orgs/default/invites", json={
        "email": "mixed@example.com", "org_role": "member", "workspace_roles": {"default": "operator", "*": "viewer"}})
    assert r.status_code == 200, r.text
    mixed = gaps._client()
    try:
        token = r.json()["link"].split("invite=", 1)[1]
        r = await mixed.post("/api/auth/invites/accept", json={"token": token, "password": "member passphrase ok"})
        assert r.status_code == 200, r.text
        assert (await mixed.post(bare_route)).status_code == 403
        assert (await mixed.post(bare_route, headers={"X-AGD-Workspace": "default"})).status_code == 200
    finally:
        await mixed.aclose()


async def test_the_admin_bearer_passes_in_local_mode(owner, bare_route, monkeypatch):
    monkeypatch.setattr(settings, "agd_admin_token", "admin-tok")
    async with gaps._client() as anon:
        assert (await anon.post(bare_route)).status_code == 401
        assert (await anon.post(bare_route, headers={"Authorization": "Bearer admin-tok"})).status_code == 200


async def test_edge_mode_keeps_its_roles(client, bare_route, monkeypatch):
    """Edge mode: gate off is operator, an edge identity is operator, no identity under the gate is refused."""
    monkeypatch.setattr(settings, "agd_auth_mode", "")
    monkeypatch.setattr(settings, "agd_admin_token", "")
    monkeypatch.setattr(settings, "agd_require_auth", False)
    assert (await client.post(bare_route)).status_code == 200
    monkeypatch.setattr(settings, "agd_require_auth", True)
    assert (await client.post(bare_route)).status_code == 401
    assert (await client.post(bare_route, headers={"X-Forwarded-User": "someone@example.com"})).status_code == 200


# ── the dependency on its own ─────────────────────────────────────────────────


def _conn(method: str = "POST", path: str = "/api/zz/thing", *, kind: str = "http", **scope) -> HTTPConnection:
    return HTTPConnection({"type": kind, "method": method, "path": path, "headers": [], "query_string": b"",
                           "server": ("test", 80), "scheme": "http", **scope})


async def test_reads_websockets_and_non_api_paths_pass(local_mode):
    for conn in (_conn("GET"), _conn("HEAD"), _conn("OPTIONS"), _conn(path="/login"), _conn(kind="websocket")):
        await write_gate.require_write_role(conn)


async def test_no_role_is_401_and_viewer_is_403(local_mode):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as anonymous:
        await write_gate.require_write_role(_conn(agd_session=None))
    assert anonymous.value.status_code == 401
    with pytest.raises(HTTPException) as viewer_only:
        await write_gate.require_write_role(_conn(agd_session=gaps._ctx("default", "member", {"*": "viewer"})))
    assert viewer_only.value.status_code == 403
    await write_gate.require_write_role(_conn(agd_session=gaps._ctx("default", "member", {"*": "operator"})))
    await write_gate.require_write_role(_conn(agd_session=gaps._ctx("default", "admin")))


async def test_a_module_route_uses_the_identity_the_module_middleware_set(local_mode):
    """modules/_runtime/identity.py resolved the installation role already; the default reads it, not the session."""
    from fastapi import HTTPException

    tenant_owner = gaps._ctx("org_tenant", "owner")  # admin in their own org, nobody on the installation
    with pytest.raises(HTTPException) as refused:
        await write_gate.require_write_role(_conn(agd_session=tenant_owner, agd_identity={"role": "viewer"}))
    assert refused.value.status_code == 403
    await write_gate.require_write_role(_conn(agd_session=None, agd_identity={"role": "operator"}))


# ── community-module routes over HTTP ─────────────────────────────────────────


@pytest.fixture()
def module_route():
    """A community module whose route is added the way the proxy adds one (app.add_api_route)."""
    from backend import module_registry
    from backend.main import app
    from backend.module_registry import ModuleManifest, RegistryEntry

    async def handler():
        return {"ok": True}

    manifest = ModuleManifest(id="zzmod", name="Fake", routes_prefix="/api/zzmod")
    module_registry.register(RegistryEntry(manifest=manifest, status="loaded", source="community", path="x"))
    before = list(app.router.routes)
    app.add_api_route("/api/zzmod/{rest:path}", handler, methods=["GET", "POST"], include_in_schema=False)
    app.router.routes.insert(0, app.router.routes.pop())
    try:
        yield "/api/zzmod/thing"
    finally:
        app.router.routes[:] = before
        module_registry.unregister("zzmod")


async def test_a_module_write_needs_an_installation_operator(viewer, owner, module_route):
    """The module middleware and the default agree: the installation role decides, and the floor is operator."""
    assert (await viewer.get(module_route)).status_code == 200
    assert (await viewer.post(module_route)).status_code == 403
    assert (await owner.post(module_route)).status_code == 200
    fleet_operator = await gaps._member(owner, "operator@example.com", "operator")
    try:
        assert (await fleet_operator.post(module_route)).status_code == 200
    finally:
        await fleet_operator.aclose()
    # Operator on one workspace only: enough for the default on a built-in route, not for a module.
    r = await owner.post("/api/orgs/default/invites", json={
        "email": "one@example.com", "org_role": "member", "workspace_roles": {"default": "operator"}})
    assert r.status_code == 200, r.text
    one = gaps._client()
    try:
        token = r.json()["link"].split("invite=", 1)[1]
        r = await one.post("/api/auth/invites/accept", json={"token": token, "password": "member passphrase ok"})
        assert r.status_code == 200, r.text
        resp = await one.post(module_route)
        assert resp.status_code == 403 and "install's organization" in resp.text
    finally:
        await one.aclose()
