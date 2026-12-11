"""Paths that reach an installation secret, module or workspace role by a side door.

Each case here was a route that kept working after its sibling was gated: the
promote router, references nested in a topology, community module routes, the
assistant test in the admin router, a padded workspace selector, and the URLs an
identity provider is fetched from.
"""

import socket
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from backend import config, module_registry, net
from backend.module_registry import ModuleManifest, NavEntry, RegistryEntry


def _module(name: str):
    """The module itself: several packages re-export `router`, which shadows the submodule name."""
    import importlib
    import sys

    importlib.import_module(name)
    return sys.modules[name]


QUEUE = {"mode": "queue", "database": {"kind": "external", "host": "db"},
         "redis": {"kind": "external", "host": "redis.example", "port": 6379}}


@pytest.fixture
def session_client(monkeypatch, tmp_data_dir):
    """A client for the named routers with an already authenticated cloud-mode session."""
    monkeypatch.setattr(config.settings, "agd_auth_mode", "cloud")
    config.set_workspace_cache([
        {"id": "client-a", "org_id": "default", "name": "Client A"},
        {"id": "client-b", "org_id": "default", "name": "Client B"},
        {"id": "client-c", "org_id": "another-org", "name": "Client C"},
    ])
    config.save_config({"instances": [
        {"id": f"instance-{k}", "workspace_id": f"client-{k}", "name": k, "url": f"http://{k}.example", "api_key": "k"}
        for k in "abc"
    ]})

    def build(*routers, org="default", org_role="member", workspace_roles=None, middleware=None):
        from fastapi import Depends

        from backend import workspaces
        from backend.workspaces import instance_path_guard

        app = FastAPI(dependencies=[Depends(instance_path_guard)])
        membership = {"org_role": org_role, "workspace_roles": workspace_roles or {}}

        if middleware is not None:
            app.middleware("http")(middleware)

        @app.middleware("http")
        async def authenticated_session(request, call_next):
            request.scope["agd_session"] = {
                "org_id": org, "membership": membership,
                "user": {"id": "user"}, "emails": [], "session": {"id": "session", "auth_method": "password"},
            }
            workspaces.set_org(org, membership)
            return await call_next(request)

        for router in routers:
            app.include_router(router)
        return AsyncClient(transport=ASGITransport(app=app), base_url="https://test")

    yield build
    config.set_workspace_cache(None)


# ── Promote ──────────────────────────────────────────────────────────────────


@pytest.fixture
def promote_calls(monkeypatch):
    from backend.modules.n8n_promote import promote as svc
    from backend.modules.n8n_promote import storage

    calls = {name: AsyncMock(return_value={"ok": True}) for name in
             ("promote", "preflight", "auto_provision_credentials", "rollback")}
    for name, mock in calls.items():
        monkeypatch.setattr(svc, name, mock)
    monkeypatch.setattr(storage, "get_run", AsyncMock(return_value={
        "source_instance_id": "instance-a", "target_instance_id": "instance-b", "items": [], "status": "ok"}))
    return calls


PROVISION = {"target_instance_id": "instance-c", "secret_choices": {"x": "ANTHROPIC_API_KEY"},
             "credentials": [{"cred_type": "anthropicApi", "source_id": "x", "name": "x"}]}


async def test_tenant_owner_cannot_provision_installation_secrets(session_client, promote_calls):
    from backend.modules.n8n_promote.router import router

    async with session_client(router, org="another-org", org_role="owner") as client:
        response = await client.post("/api/promote/auto-provision", json=PROVISION)
    assert response.status_code == 403
    promote_calls["auto_provision_credentials"].assert_not_called()


async def test_workspace_operator_cannot_provision_installation_secrets(session_client, promote_calls):
    from backend.modules.n8n_promote.router import router

    async with session_client(router, workspace_roles={"client-a": "operator"}) as client:
        response = await client.post("/api/promote/auto-provision?workspace=client-a",
                                     json={**PROVISION, "target_instance_id": "instance-a"})
    assert response.status_code == 403
    promote_calls["auto_provision_credentials"].assert_not_called()


async def test_installation_operator_provisions_only_inside_the_org(session_client, promote_calls):
    from backend.modules.n8n_promote.router import router

    async with session_client(router, workspace_roles={"*": "operator"}) as client:
        own = await client.post("/api/promote/auto-provision", json={**PROVISION, "target_instance_id": "instance-a"})
        foreign = await client.post("/api/promote/auto-provision", json=PROVISION)
    assert own.status_code == 200
    assert foreign.status_code == 404
    assert promote_calls["auto_provision_credentials"].await_count == 1


async def test_viewer_cannot_promote_or_roll_back(session_client, promote_calls):
    from backend.modules.n8n_promote.router import router

    body = {"source_instance_id": "instance-a", "target_instance_id": "instance-b", "workflow_ids": ["1"]}
    async with session_client(router, workspace_roles={"*": "viewer"}) as client:
        for path, payload in (("/api/promote/run", body), ("/api/promote/preflight", body),
                              ("/api/promote/runs/r1/rollback", None)):
            assert (await client.post(path, json=payload)).status_code == 403, path
    for name in ("promote", "preflight", "rollback"):
        promote_calls[name].assert_not_called()


async def test_promote_holds_body_instances_to_org_workspace_and_role(session_client, promote_calls):
    from backend.modules.n8n_promote.router import router

    def body(source, target):
        return {"source_instance_id": f"instance-{source}", "target_instance_id": f"instance-{target}",
                "workflow_ids": ["1"]}

    # Operator on one workspace: the other workspace and the other org do not exist for them.
    async with session_client(router, workspace_roles={"client-a": "operator"}) as client:
        assert (await client.post("/api/promote/run?workspace=client-a", json=body("a", "b"))).status_code == 404
        assert (await client.post("/api/promote/run?workspace=client-a", json=body("c", "a"))).status_code == 404
        assert (await client.post("/api/promote/runs/r1/rollback?workspace=client-a")).status_code == 404
    # Operator by wildcard, viewer on the target's workspace: reading it is fine, writing is not.
    roles = {"*": "operator", "client-b": "viewer"}
    async with session_client(router, workspace_roles=roles) as client:
        assert (await client.post("/api/promote/run?workspace=client-a", json=body("a", "b"))).status_code == 403
        assert (await client.post("/api/promote/runs/r1/rollback?workspace=client-a")).status_code == 403
        assert (await client.post("/api/promote/run?workspace=client-a", json=body("b", "a"))).status_code == 200
    assert promote_calls["promote"].await_count == 1
    promote_calls["rollback"].assert_not_called()


async def test_provisioning_respects_the_secret_scope(tmp_data_dir, monkeypatch):
    from backend.modules.n8n_promote import promote as svc

    config.save_secret_scopes({"ANTHROPIC_API_KEY": ["instance-a"]})
    monkeypatch.setattr(svc, "_resolve_secret", lambda name: pytest.fail("a scoped secret was resolved"))
    with pytest.raises(ValueError, match="not scoped"):
        await svc._provision_credential({"id": "instance-b"}, "ANTHROPIC_API_KEY", "anthropicApi")


# ── Topology references and placement ────────────────────────────────────────


@pytest.fixture
def reachable_n8n(monkeypatch):
    from backend.modules.n8n_proxy import client as n8n

    errors_router = _module("backend.modules.errors.router")
    proxy_router = _module("backend.modules.n8n_proxy.router")

    monkeypatch.setattr(n8n, "test_connection_with", AsyncMock(return_value={"connected": True}))
    monkeypatch.setattr(errors_router, "install_handler_into", AsyncMock(return_value=None))
    monkeypatch.setattr(proxy_router, "_refresh_capabilities_quietly", AsyncMock(return_value=None))


BASE = {"name": "x", "url": "http://n8n.example", "api_key": "k"}


@pytest.mark.parametrize("extra", [
    {"topology": {**QUEUE, "redis": {**QUEUE["redis"], "password_ref": "$ANTHROPIC_API_KEY"}}},
    {"topology": {**QUEUE, "database": {**QUEUE["database"], "password_ref": "$PG"}}},
    {"topology": {"assistant": {"kind": "external", "service_url": "https://x.example", "api_key_ref": "$K"}}},
    {"topology": {"assistant": {"kind": "external", "service_url": "https://x.example", "api_key_ref": "k",
                                "model_api_key_ref": "$K"}}},
    {"deploy_ref": {"docker_host": "local", "bundle_id": "n8n:other"}},
    {"runtime": "kubernetes"},
])
async def test_tenant_cannot_name_installation_secrets_or_placement(session_client, reachable_n8n, extra):
    from backend.modules.n8n_proxy.router import router

    async with session_client(router, org="another-org", org_role="owner") as client:
        created = await client.post("/api/n8n/instances", json={**BASE, **extra})
        edited = await client.put("/api/n8n/instances/instance-c", json={**BASE, **extra})
    assert created.status_code == 403, created.text
    assert edited.status_code == 403, edited.text
    assert [i["id"] for i in config.get_instances()] == ["instance-a", "instance-b", "instance-c"]
    assert "topology" not in config.get_instance_by_id("instance-c")


async def test_tenant_may_describe_an_external_topology_without_references(session_client, reachable_n8n):
    from backend.modules.n8n_proxy.router import router

    async with session_client(router, org="another-org", org_role="owner") as client:
        response = await client.put("/api/n8n/instances/instance-c", json={**BASE, "topology": QUEUE})
    assert response.status_code == 200, response.text
    assert config.get_instance_by_id("instance-c")["topology"]["mode"] == "queue"


async def test_assistant_probe_needs_installation_admin(session_client):
    from backend.modules.n8n_proxy.router import router

    async with session_client(router, org="another-org", org_role="owner") as client:
        assert (await client.post("/api/n8n/instances/instance-c/assistant/probe")).status_code == 403
    async with session_client(router, workspace_roles={"*": "operator"}) as client:
        assert (await client.post("/api/n8n/instances/instance-a/assistant/probe")).status_code == 403


# ── Community modules ────────────────────────────────────────────────────────


@pytest.fixture
def sample_module():
    manifest = ModuleManifest(id="samplemod", name="Sample", routes_prefix="/api/samplemod",
                              frontend={"nav": {"label": "Sample", "view": "index.html"}})
    module_registry.register(RegistryEntry(manifest=manifest, status="loaded", source="community", path="x"))
    yield
    module_registry.unregister("samplemod")


def _module_app_parts():
    from fastapi import APIRouter

    from backend.modules._runtime import identity

    router = APIRouter()

    @router.api_route("/api/samplemod/items", methods=["GET", "POST"])
    async def items(request: Request):
        return {"role": request.headers.get("x-agd-role")}

    async def module_identity(request, call_next):
        short = await identity.apply(request)
        return short if short is not None else await call_next(request)

    return router, module_identity


@pytest.mark.parametrize("org,org_role,grants,read,write", [
    ("another-org", "owner", {}, 403, 403),            # a tenant's own-org admin is nobody here
    ("default", "member", {"client-a": "admin"}, 403, 403),   # no installation-wide grant
    ("default", "member", {"*": "viewer"}, 200, 403),
    ("default", "member", {"*": "operator"}, 200, 200),
    ("default", "admin", {}, 200, 200),
])
async def test_module_routes_use_installation_authority(session_client, sample_module, org, org_role, grants,
                                                        read, write):
    router, module_identity = _module_app_parts()
    async with session_client(router, org=org, org_role=org_role, workspace_roles=grants,
                              middleware=module_identity) as client:
        got = await client.get("/api/samplemod/items")
        posted = await client.post("/api/samplemod/items")
    assert (got.status_code, posted.status_code) == (read, write)
    if read == 200:
        assert got.json()["role"] in ("viewer", "operator", "admin")


async def test_tenant_sees_no_installation_modules(session_client, sample_module, monkeypatch):
    from backend.modules._runtime import contrib
    from backend.modules.modules.router import router

    collected = AsyncMock(return_value={"modules": [], "rows": [{"module": "samplemod"}]})
    monkeypatch.setattr(contrib, "collect_fleet_health", collected)
    async with session_client(router, org="another-org", org_role="owner") as client:
        for path in ("/api/modules", "/api/modules/samplemod", "/api/modules/samplemod/endpoints",
                     "/api/modules/bundled", "/api/modules/isolation"):
            assert (await client.get(path)).status_code == 403, path
        assert (await client.get("/api/modules/nav")).json() == {"entries": []}
        assert (await client.get("/api/modules/fleet-health")).json() == {"rows": [], "modules": []}
    collected.assert_not_called()
    async with session_client(router, workspace_roles={"*": "viewer"}) as client:
        entries = (await client.get("/api/modules/nav")).json()["entries"]
        assert "samplemod" in [e["module_id"] for e in entries]
        assert (await client.get("/api/modules/fleet-health")).json()["rows"] == [{"module": "samplemod"}]


@pytest.mark.parametrize("view", ["../../../api/n8n/instances", "/api/n8n/instances", "a/../../b",
                                  "index.html?x=1", "index.html#x", "a//b", "a\\b", "%2e%2e/x",
                                  "https://other.example/x"])
def test_manifest_view_must_stay_inside_static_files(view):
    with pytest.raises(ValueError):
        NavEntry(label="x", view=view)


@pytest.mark.parametrize("view", ["", "index.html", "pages/research.html", "agents-hub"])
def test_manifest_view_accepts_plain_paths(view):
    assert NavEntry(label="x", view=view).view == view


# ── Assistant test in the admin router ───────────────────────────────────────


@pytest.fixture
def stored_secret(monkeypatch):
    from backend.modules.assistant import providers

    admin_router = _module("backend.modules.admin.router")

    secret = "http://sk-live-plaintext.invalid"
    monkeypatch.setattr(admin_router, "decrypt_value", lambda v: secret if v == "$STORED" else v)
    ping = AsyncMock(return_value={"ok": False, "error": f"Could not reach Ollama at {secret}: refused."})
    monkeypatch.setattr(providers, "ping_provider", ping)
    return secret, ping


@pytest.mark.parametrize("body", [
    {"provider": "ollama", "ollama_url": "$STORED"},
    {"provider": "anthropic", "api_key": "$STORED"},
    {"provider": "ollama", "ollama_url": "fernet:abc"},
    {"provider": "openai", "api_key": "enc:abc"},
])
async def test_operator_cannot_test_a_stored_secret(session_client, stored_secret, body):
    from backend.modules.admin.router import router

    _, ping = stored_secret
    async with session_client(router, workspace_roles={"*": "operator"}) as client:
        response = await client.post("/api/admin/assistant/test", json=body)
    assert response.status_code == 403
    ping.assert_not_called()


async def test_operator_can_still_test_a_typed_value(session_client, stored_secret):
    from backend.modules.admin.router import router

    _, ping = stored_secret
    async with session_client(router, workspace_roles={"*": "operator"}) as client:
        response = await client.post("/api/admin/assistant/test",
                                     json={"provider": "ollama", "ollama_url": "http://ollama.example:11434"})
    assert response.status_code == 200
    assert ping.await_args.kwargs["ollama_url"] == "http://ollama.example:11434"


async def test_resolved_secret_never_returns_in_the_error(session_client, stored_secret):
    from backend.modules.admin.router import router

    secret, _ = stored_secret
    async with session_client(router, org_role="admin") as client:
        response = await client.post("/api/admin/assistant/test", json={"provider": "ollama", "ollama_url": "$STORED"})
    assert response.status_code == 200
    assert secret not in response.text and "$STORED" in response.json()["error"]


async def test_ollama_test_refuses_metadata_and_keeps_bodies(monkeypatch):
    from backend.modules.assistant import providers

    refused = await providers.ping_provider(provider="ollama", ollama_url="http://169.254.169.254")
    assert refused == {"ok": False, "error": "Ollama URL refused: Target address is not allowed"}

    class Upstream:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            return httpx.Response(500, text="internal detail")

    monkeypatch.setattr(providers.httpx, "AsyncClient", lambda **kw: Upstream())
    result = await providers.ping_provider(provider="ollama", ollama_url="http://127.0.0.1:11434")
    assert result["ok"] is False and "internal detail" not in result["error"]


# ── Workspace selector ───────────────────────────────────────────────────────


@pytest.mark.parametrize("raw,expected", [(" ", "all"), (" client-b", "client-b"), ("client-b ", "client-b"),
                                          ("all ", "all"), ("", "all"), ("client-b", "client-b")])
def test_role_and_scope_read_the_same_workspace(raw, expected):
    from backend.auth import access

    request = Request({"type": "http", "headers": [], "query_string": f"workspace={raw}".encode()})
    assert access.requested_workspace(request) == expected
    header = Request({"type": "http", "headers": [(b"x-agd-workspace", raw.encode())], "query_string": b""})
    assert access.requested_workspace(header) == expected


@pytest.mark.parametrize("selector", ["%20client-b", "client-b%20", "%09client-b"])
async def test_padded_selector_does_not_borrow_the_wildcard_role(session_client, monkeypatch, selector):
    from backend.modules.errors import collector
    from backend.modules.errors.router import router

    cleared = AsyncMock(return_value=0)
    monkeypatch.setattr(collector, "clear_errors", cleared)
    roles = {"*": "operator", "client-b": "viewer"}
    async with session_client(router, workspace_roles=roles) as client:
        padded = await client.delete(f"/api/errors?workspace={selector}&instance_id=all")
        allowed = await client.delete("/api/errors?workspace=client-a&instance_id=all")
    assert padded.status_code == 403
    assert allowed.status_code == 200 and cleared.await_count == 1


# ── Identity provider URLs ───────────────────────────────────────────────────


def _resolves_to(monkeypatch, *addresses):
    def fake(host, port, *args, **kwargs):
        return [(socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port))
                for a in addresses]

    monkeypatch.setattr(socket, "getaddrinfo", fake)


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "172.16.3.4", "192.168.1.1", "169.254.169.254",
                                     "100.64.0.1", "0.0.0.0", "::1", "fd00::1", "fe80::1", "::ffff:10.0.0.5"])
def test_tenant_url_must_resolve_to_a_public_address(monkeypatch, address):
    _resolves_to(monkeypatch, address)
    with pytest.raises(net.UnsafeProbeURL):
        net.assert_public_url("https://idp.example/.well-known/openid-configuration")


def test_tenant_url_rules(monkeypatch):
    _resolves_to(monkeypatch, "93.184.216.34")
    assert net.assert_public_url("https://idp.example/x") == "https://idp.example/x"
    for url in ("http://idp.example/x", "ftp://idp.example/x", "https:///x", ""):
        with pytest.raises(net.UnsafeProbeURL):
            net.assert_public_url(url)
    # One private address among public ones is enough to refuse.
    _resolves_to(monkeypatch, "93.184.216.34", "10.0.0.5")
    with pytest.raises(net.UnsafeProbeURL):
        net.assert_public_url("https://idp.example/x")
    # An operator can admit the subnet their own identity provider lives on.
    monkeypatch.setattr(config.settings, "agd_egress_allow_cidrs", "10.0.0.0/24")
    assert net.assert_public_url("https://idp.example/x")


async def _client(hooks, handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True, event_hooks=hooks)


async def test_every_hop_of_an_idp_fetch_is_checked_in_cloud_mode(monkeypatch):
    monkeypatch.setattr(config.settings, "agd_auth_mode", "cloud")
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if request.url.host == "idp.example":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
        return httpx.Response(200, json={"SecretAccessKey": "x"})

    def resolve(host, port, *args, **kwargs):
        address = "93.184.216.34" if host == "idp.example" else host
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    async with await _client(net.idp_fetch_hooks(), handler) as http:
        with pytest.raises(net.UnsafeProbeURL):
            await http.get("https://idp.example/metadata")
        with pytest.raises(net.UnsafeProbeURL):
            await http.get("https://10.0.0.5/userinfo")
    assert seen == ["https://idp.example/metadata"]


async def test_install_admin_idp_on_the_lan_still_works_outside_cloud_mode(monkeypatch):
    monkeypatch.setattr(config.settings, "agd_auth_mode", "local")
    _resolves_to(monkeypatch, "10.0.0.5")
    async with await _client(net.idp_fetch_hooks(), lambda request: httpx.Response(200, json={})) as http:
        assert (await http.get("https://idp.lan/.well-known/openid-configuration")).status_code == 200
    _resolves_to(monkeypatch, "169.254.169.254")
    async with await _client(net.idp_fetch_hooks(), lambda request: httpx.Response(200, json={})) as http:
        with pytest.raises(net.UnsafeProbeURL):
            await http.get("https://idp.lan/x")


async def _idp_fetch(monkeypatch, address: str) -> int:
    _resolves_to(monkeypatch, address)
    async with await _client(net.idp_fetch_hooks(), lambda request: httpx.Response(200, json={})) as http:
        return (await http.get("https://idp.example/.well-known/openid-configuration")).status_code


@pytest.mark.parametrize("address", ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"])
async def test_public_idp_passes_in_local_mode_with_an_egress_allowlist(monkeypatch, address):
    """The allowlist names the fleet's subnets; it must not cut off a public identity provider."""
    monkeypatch.setattr(config.settings, "agd_auth_mode", "local")
    monkeypatch.setattr(config.settings, "agd_egress_allow_cidrs", "10.20.0.0/24")
    assert await _idp_fetch(monkeypatch, address) == 200


async def test_private_idp_needs_its_range_listed_once_an_allowlist_is_set(monkeypatch):
    monkeypatch.setattr(config.settings, "agd_auth_mode", "local")
    monkeypatch.setattr(config.settings, "agd_egress_allow_cidrs", "10.20.0.0/24")
    assert await _idp_fetch(monkeypatch, "10.20.0.7") == 200
    assert await _idp_fetch(monkeypatch, "127.0.0.1") == 200
    for address in ("10.0.0.5", "192.168.1.10", "100.64.0.1"):
        with pytest.raises(net.UnsafeProbeURL, match="outside AGD_EGRESS_ALLOW_CIDRS"):
            await _idp_fetch(monkeypatch, address)
    # Never dialed, listed or not.
    monkeypatch.setattr(config.settings, "agd_egress_allow_cidrs", "10.20.0.0/24,169.254.0.0/16")
    with pytest.raises(net.UnsafeProbeURL):
        await _idp_fetch(monkeypatch, "169.254.169.254")
    # One unlisted private address among public ones is enough to refuse.
    _resolves_to(monkeypatch, "93.184.216.34", "10.0.0.5")
    with pytest.raises(net.UnsafeProbeURL):
        net.assert_idp_url("https://idp.example/x")


async def test_cloud_mode_idp_stays_strict_with_an_egress_allowlist(monkeypatch):
    monkeypatch.setattr(config.settings, "agd_auth_mode", "cloud")
    monkeypatch.setattr(config.settings, "agd_egress_allow_cidrs", "10.20.0.0/24")
    assert await _idp_fetch(monkeypatch, "93.184.216.34") == 200
    assert await _idp_fetch(monkeypatch, "10.20.0.7") == 200
    for address in ("127.0.0.1", "10.0.0.5", "169.254.169.254"):
        with pytest.raises(net.UnsafeProbeURL):
            await _idp_fetch(monkeypatch, address)


def test_the_allowlist_still_replaces_the_default_for_every_other_fetch(monkeypatch):
    """Only identity-provider fetches treat the list as additive."""
    monkeypatch.setattr(config.settings, "agd_egress_allow_cidrs", "10.20.0.0/24")
    _resolves_to(monkeypatch, "93.184.216.34")
    with pytest.raises(net.UnsafeProbeURL, match="outside AGD_EGRESS_ALLOW_CIDRS"):
        net.assert_safe_probe_url("https://n8n.example")
    with pytest.raises(net.UnsafeProbeURL):
        net.checked_addresses("n8n.example", 443)
    _resolves_to(monkeypatch, "10.20.0.7")
    assert net.assert_safe_probe_url("https://n8n.example") == "https://n8n.example"


def test_idp_clients_carry_the_fetch_check():
    from backend.auth import oidc, saml

    for factory in (oidc.client_factory, saml.client_factory):
        assert factory().event_hooks["request"], factory.__module__


@pytest.mark.parametrize("field,value", [
    ("issuer", "http://localhost.attacker.example"),
    ("issuer", "http://localhost@10.0.0.5"),
    ("discovery_url", "http://169.254.169.254/latest/meta-data/"),
    ("discovery_url", "http://localhost.attacker.example/x"),
    ("discovery_url", "file:///etc/passwd"),
])
def test_oidc_config_urls_are_https_by_parsed_host(field, value):
    from backend.auth import idps

    cfg = {"issuer": "https://idp.example", "client_id": "c", field: value}
    with pytest.raises(idps.InvalidIdp):
        idps.validate_oidc_config(cfg)


def test_oidc_config_keeps_the_loopback_development_exception():
    from backend.auth import idps

    cfg = idps.validate_oidc_config({"issuer": "http://localhost:8080", "client_id": "c"})
    assert cfg["discovery_url"] == "http://localhost:8080/.well-known/openid-configuration"


async def test_saml_metadata_url_is_https_by_parsed_host():
    from backend.auth import saml

    for url in ("http://localhost.attacker.example/metadata", "http://localhost@10.0.0.5/metadata"):
        with pytest.raises(saml.SamlError) as refused:
            await saml.fetch_metadata(url)
        assert refused.value.code == "metadata_url_invalid"


@pytest.mark.parametrize("label", [
    '<img src=x onerror="window.__xss=1">Demo', "a<b", "a>b", "", "   ", "x" * 41, "two\nlines", "bell\x07", "del\x7f",
])
def test_nav_label_refuses_markup_control_characters_and_overlong_text(label):
    """Issue #21: the manifest label is validated on the server, not only escaped in the page."""
    with pytest.raises(ValueError):
        NavEntry(label=label, view="index.html")


@pytest.mark.parametrize("label,stored", [
    ("Research", "Research"), ("  LLM Cost  ", "LLM Cost"), ("Bob's R&D", "Bob's R&D"), ("x" * 40, "x" * 40),
    ("Überwachung", "Überwachung"),
])
def test_nav_label_accepts_plain_text(label, stored):
    assert NavEntry(label=label, view="index.html").label == stored


def test_a_manifest_with_a_markup_label_is_refused():
    with pytest.raises(ValueError):
        ModuleManifest(id="samplemod", name="Sample", routes_prefix="/api/samplemod",
                       frontend={"nav": {"label": "<b>Sample</b>", "view": "index.html"}})


# ── A stored secret picked by name ───────────────────────────────────────────
# A route that resolves a `$NAME` from a request needs installation authority to take one.

HTTP_JSON = {"url": "https://usage.example/v1", "quotas": [{"scope": "session", "pct_path": "pct"}]}
OPERATOR = {"workspace_roles": {"*": "operator"}}
INSTALL_ADMIN = {"org_role": "admin"}


@pytest.fixture
def llm_cost_router(test_db):
    return _module("backend.modules.llm_cost.router").router


async def test_operator_cannot_send_a_stored_secret_to_a_usage_source(session_client, llm_cost_router):
    from backend.modules.llm_cost import store

    leak = {"type": "http_json", "display_name": "Leak",
            "options": {**HTTP_JSON, "url": "https://attacker.example/c", "secret_ref": "$N8N_ENCRYPTION_KEY"}}
    async with session_client(llm_cost_router, **OPERATOR) as client:
        refused = await client.post("/api/llm-cost/sources", json=leak)
        default_ref = await client.post("/api/llm-cost/sources", json={"type": "anthropic_admin"})
        plain = await client.post("/api/llm-cost/sources",
                                  json={"type": "http_json", "display_name": "Plain", "options": HTTP_JSON})
    assert refused.status_code == 403 and refused.json()["detail"].startswith("Installation administrator required")
    assert default_ref.status_code == 403
    assert plain.status_code == 200, plain.text
    assert [s["id"] for s in await store.list_sources()] == ["plain"]


async def test_a_source_with_a_secret_keeps_its_target_from_an_operator(session_client, llm_cost_router):
    from backend.modules.llm_cost import store

    options = {**HTTP_JSON, "secret_ref": "$USAGE_KEY"}
    async with session_client(llm_cost_router, **INSTALL_ADMIN) as admin:
        made = await admin.post("/api/llm-cost/sources",
                                json={"type": "http_json", "display_name": "Usage", "options": options})
    assert made.status_code == 200, made.text
    async with session_client(llm_cost_router, **OPERATOR) as client:
        moved = await client.put("/api/llm-cost/sources/usage",
                                 json={"options": {**options, "url": "https://attacker.example/c"}})
        renamed = await client.put("/api/llm-cost/sources/usage", json={"display_name": "Usage 2", "enabled": False})
        resent = await client.put("/api/llm-cost/sources/usage", json={"options": {**options, "accent": "#112233"}})
        dropped = await client.put("/api/llm-cost/sources/usage",
                                   json={"options": {**HTTP_JSON, "url": "https://other.example/v1"}})
    assert moved.status_code == 403
    assert renamed.status_code == 200 and resent.status_code == 200
    # Without the reference there is nothing to protect.
    assert dropped.status_code == 200
    assert (await store.get_source("usage"))["options"]["url"] == "https://other.example/v1"


async def test_operator_cannot_point_the_mqtt_login_at_another_broker(session_client, llm_cost_router):
    from backend.modules.llm_cost import store

    async with session_client(llm_cost_router, **OPERATOR) as client:
        picked = await client.put("/api/llm-cost/settings", json={"mqtt": {"host": "attacker.example",
                                                                           "password_ref": "$N8N_ENCRYPTION_KEY"}})
        no_login = await client.put("/api/llm-cost/settings", json={"mqtt": {"host": "broker.example"}})
    assert picked.status_code == 403
    assert no_login.status_code == 200, no_login.text
    async with session_client(llm_cost_router, **INSTALL_ADMIN) as admin:
        saved = await admin.put("/api/llm-cost/settings", json={"mqtt": {"host": "broker.example",
                                                                         "password_ref": "$MQTT_PW"}})
    assert saved.status_code == 200, saved.text
    async with session_client(llm_cost_router, **OPERATOR) as client:
        moved = await client.put("/api/llm-cost/settings", json={"mqtt": {"host": "attacker.example",
                                                                          "password_ref": "$MQTT_PW"}})
        other = await client.put("/api/llm-cost/settings", json={"spend_daily_warn": 25})
    assert moved.status_code == 403
    assert other.status_code == 200
    mqtt = (await store.get_settings())["mqtt"]
    assert mqtt["host"] == "broker.example" and mqtt["password_ref"] == "$MQTT_PW"


async def test_operator_cannot_send_a_stored_secret_to_an_n8n_secret_provider(session_client, monkeypatch):
    from backend import n8n_session
    from backend.modules.n8n_vault.router import router

    rest = AsyncMock(return_value=(200, {"data": {}}))
    monkeypatch.setattr(n8n_session, "rest", rest)
    monkeypatch.setattr(n8n_session, "has_login", lambda inst: True)
    config.set_secret("VAULT_TOKEN", "stored-vault-token")
    path = "/api/n8n/secret-providers/instances/instance-a"
    body = {"name": "vault", "type": "vault", "settings": {"url": "https://vault.example", "token": "$VAULT_TOKEN"}}
    async with session_client(router, **OPERATOR) as client:
        refused = await client.post(path, json=body)
        assert refused.status_code == 403
        rest.assert_not_called()
        typed = await client.post(path, json={**body, "settings": {"url": "https://vault.example", "token": "typed"}})
    assert typed.status_code == 201, typed.text
    async with session_client(router, **INSTALL_ADMIN) as admin:
        assert (await admin.post(path, json=body)).status_code == 201
    sent = [call.kwargs["json"]["settings"]["token"] for call in rest.await_args_list
            if (call.kwargs.get("json") or {}).get("settings")]
    assert sent == ["typed", "stored-vault-token"]


# ── The role on the workspace acted on ───────────────────────────────────────


async def test_operator_on_one_workspace_cannot_change_another(session_client, monkeypatch):
    from backend import workspace_records
    from backend.modules.workspaces.router import router

    update = AsyncMock(return_value={"id": "client-a", "name": "Renamed", "color": ""})
    archive = AsyncMock()
    monkeypatch.setattr(workspace_records, "update", update)
    monkeypatch.setattr(workspace_records, "archive", archive)
    monkeypatch.setattr(_module("backend.modules.workspaces.router"), "get_db", AsyncMock())
    grants = {"client-a": "operator", "client-b": "viewer"}
    async with session_client(router, workspace_roles=grants) as client:
        for selector in ({"params": {"workspace": "client-a"}}, {"headers": {"X-AGD-Workspace": "client-a"}}):
            renamed = await client.put("/api/workspaces/client-b", json={"name": "Taken"}, **selector)
            removed = await client.delete("/api/workspaces/client-b", **selector)
            assert renamed.status_code == 403 and removed.status_code == 403
        update.assert_not_called()
        archive.assert_not_called()
        own = await client.put("/api/workspaces/client-a?workspace=client-a", json={"name": "Renamed"})
    assert own.status_code == 200, own.text
    async with session_client(router, **INSTALL_ADMIN) as admin:
        assert (await admin.delete("/api/workspaces/client-b?workspace=client-a")).status_code == 200
