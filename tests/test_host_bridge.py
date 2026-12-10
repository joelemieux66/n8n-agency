"""Phase 3: the host capability bridge (notes.* namespace + token/scoping).

Drives bridge_app directly with a minted per-module token and asserts the
security contract: token required, browser cookies rejected, and every notes
operation validated + scoped to the module's declared vault paths on the host
(never trusted from the caller).
"""

import asyncio
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from backend.module_registry import Capabilities, FilesystemCapability, HostBridgeCapability
from backend.modules._runtime import bridge
from backend.modules.notes import storage


def _try_symlink(link: Path, target: Path, *, dir_link: bool = True) -> None:
    """Create a symlink or skip the test (Windows needs privilege/dev mode)."""
    if link.is_symlink() or link.exists():
        link.unlink()
    try:
        link.symlink_to(target, target_is_directory=dir_link)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted on this platform")


@pytest.fixture
async def bridge_client(test_db):
    storage.ensure_vault()
    issued: list[str] = []

    def _mint(write_paths=None, read_paths=None, host_assistant=False):
        caps = Capabilities(
            filesystem=FilesystemCapability(write_paths=write_paths or [], read_paths=read_paths or []),
            host=HostBridgeCapability(assistant=host_assistant),
        )
        token = bridge.mint("testmod", caps)
        issued.append(token)
        return token

    async with AsyncClient(transport=ASGITransport(app=bridge.bridge_app), base_url="http://t") as client:
        yield client, _mint
    for t in issued:
        bridge.revoke(t)


def _h(token):
    return {"authorization": f"Bearer {token}"}


# ── Auth ──────────────────────────────────────────────────────────────────────


async def test_requires_token(bridge_client):
    client, _ = bridge_client
    assert (await client.post("/api/_host/notes/read", json={"path": "research/x"})).status_code == 401
    assert (await client.post("/api/_host/notes/read", json={"path": "research/x"},
                       headers={"authorization": "Bearer nope"})).status_code == 401


async def test_rejects_cookie_bearing_request(bridge_client):
    client, mint = bridge_client
    token = mint(write_paths=["research"])
    r = (await client.post("/api/_host/notes/read", json={"path": "research/x"},
                    headers={**_h(token), "cookie": "agd_session=abc"}))
    assert r.status_code == 403


# ── notes write/read scoping ──────────────────────────────────────────────────


async def test_write_and_read_in_scope(bridge_client):
    client, mint = bridge_client
    token = mint(write_paths=["research"])
    w = (await client.post("/api/_host/notes/write",
                    json={"path": "research/demo/note.md", "content": "hello"}, headers=_h(token)))
    assert w.status_code == 200, w.text
    r = (await client.post("/api/_host/notes/read", json={"path": "research/demo/note.md"}, headers=_h(token)))
    assert r.status_code == 200
    assert r.json()["content"] == "hello"


async def test_write_outside_scope_forbidden(bridge_client):
    client, mint = bridge_client
    token = mint(write_paths=["research"])
    r = (await client.post("/api/_host/notes/write",
                    json={"path": "user/secret.md", "content": "x"}, headers=_h(token)))
    assert r.status_code == 403


async def test_scope_is_segment_aware(bridge_client):
    client, mint = bridge_client
    token = mint(write_paths=["research"])
    # 'research-evil' must NOT be treated as under 'research'.
    r = (await client.post("/api/_host/notes/write",
                    json={"path": "research-evil/x.md", "content": "x"}, headers=_h(token)))
    assert r.status_code == 403


async def test_traversal_rejected(bridge_client):
    client, mint = bridge_client
    token = mint(write_paths=["research"])
    for bad in ["../../etc/passwd", "research/../../../etc/passwd", "research\\..\\x"]:
        r = (await client.post("/api/_host/notes/write", json={"path": bad, "content": "x"}, headers=_h(token)))
        assert r.status_code in (400, 403), f"{bad!r} -> {r.status_code}"


async def test_read_includes_write_scope_but_not_others(bridge_client):
    client, mint = bridge_client
    token = mint(write_paths=["research"])  # no separate read_paths
    (await client.post("/api/_host/notes/write",
                json={"path": "research/a.md", "content": "a"}, headers=_h(token)))
    # readable because it's writable
    r = await client.post("/api/_host/notes/read", json={"path": "research/a.md"}, headers=_h(token))
    assert r.status_code == 200
    # not readable outside any declared path
    r = await client.post("/api/_host/notes/read", json={"path": "user/a.md"}, headers=_h(token))
    assert r.status_code == 403


async def test_read_only_path(bridge_client):
    client, mint = bridge_client
    token = mint(write_paths=["research"], read_paths=["shared"])
    # can read 'shared' but not write it
    assert (await client.post("/api/_host/notes/write",
                       json={"path": "shared/x.md", "content": "x"}, headers=_h(token))).status_code == 403
    # reading a missing note in-scope is 404 (in scope), not 403
    assert (await client.post("/api/_host/notes/read",
                       json={"path": "shared/missing.md"}, headers=_h(token))).status_code == 404


# ── notes.append (write-scoped) ───────────────────────────────────────────────


async def test_append_creates_and_grows(bridge_client):
    client, mint = bridge_client
    token = mint(write_paths=["research"])
    assert (await client.post("/api/_host/notes/append",
                       json={"path": "research/app.md", "content": "line1"}, headers=_h(token))).status_code == 200
    await client.post("/api/_host/notes/append",
                      json={"path": "research/app.md", "content": "line2"}, headers=_h(token))
    r = await client.post("/api/_host/notes/read", json={"path": "research/app.md"}, headers=_h(token))
    body = r.json()["content"]
    assert "line1" in body and "line2" in body


async def test_append_outside_scope_forbidden(bridge_client):
    client, mint = bridge_client
    token = mint(write_paths=["research"])
    assert (await client.post("/api/_host/notes/append",
                       json={"path": "user/x.md", "content": "x"}, headers=_h(token))).status_code == 403


async def test_append_size_limit(bridge_client):
    client, mint = bridge_client
    token = mint(write_paths=["research"])
    big = "a" * (bridge.MAX_NOTE_BYTES + 1)
    assert (await client.post("/api/_host/notes/append",
                       json={"path": "research/big.md", "content": big}, headers=_h(token))).status_code == 413


# ── notes.search (results scoped to read paths) ───────────────────────────────


async def test_search_scoped_to_read_paths(bridge_client):
    client, mint = bridge_client
    seed = mint(write_paths=["research", "user"])
    term = "zzquniquesearchterm"
    (await client.post("/api/_host/notes/write",
                json={"path": "research/find.md", "content": f"hello {term} world"}, headers=_h(seed)))
    (await client.post("/api/_host/notes/write",
                json={"path": "user/secret.md", "content": f"private {term} data"}, headers=_h(seed)))
    token = mint(read_paths=["research"])  # cannot see user/
    r = (await client.post("/api/_host/notes/search", json={"query": term}, headers=_h(token)))
    assert r.status_code == 200, r.text
    paths = [x["path"] for x in r.json()["results"]]
    assert "research/find.md" in paths
    assert not any(p.startswith("user/") for p in paths)


async def test_search_requires_read_scope(bridge_client):
    client, mint = bridge_client
    token = mint()  # no read paths
    r = (await client.post("/api/_host/notes/search", json={"query": "anything"}, headers=_h(token)))
    assert r.status_code == 200
    assert r.json()["results"] == []


async def test_search_excludes_symlink_aliased_hits(bridge_client):
    # A symlink-aliased index entry (indexed under an in-scope-looking rel but
    # resolving outside scope) must not leak a snippet through search, even though
    # notes.read for the same path is already blocked.
    client, mint = bridge_client
    research = storage.VAULT_DIR / "research"
    research.mkdir(parents=True, exist_ok=True)
    (storage.VAULT_DIR / "user").mkdir(parents=True, exist_ok=True)
    link = research / "evil"
    _try_symlink(link, Path("..") / "user")
    leaked = storage.VAULT_DIR / "user" / "leaked.md"
    try:
        term = "zztopsecretsymterm"
        # Write THROUGH the symlink via host storage (the bridge would refuse this
        # path): on disk it lands in user/, but it indexes as research/evil/...
        await storage.write("research/evil/leaked.md", f"{term} classified")
        token = mint(read_paths=["research"])
        r = (await client.post("/api/_host/notes/search", json={"query": term}, headers=_h(token)))
        assert r.status_code == 200, r.text
        paths = [x["path"] for x in r.json()["results"]]
        assert "research/evil/leaked.md" not in paths  # symlink-aliased hit dropped
    finally:
        if link.is_symlink() or link.exists():
            link.unlink()
        if leaked.exists():
            leaked.unlink()


# ── folders ───────────────────────────────────────────────────────────────────


async def test_make_and_list_folders_and_files(bridge_client):
    client, mint = bridge_client
    token = mint(write_paths=["research"])
    assert (await client.post("/api/_host/notes/make-folder",
                       json={"rel": "research/topicX"}, headers=_h(token))).status_code == 200
    (await client.post("/api/_host/notes/write",
                json={"path": "research/file1.md", "content": "f"}, headers=_h(token)))
    folders = (await client.post("/api/_host/notes/list-folders", json={"rel": "research"}, headers=_h(token))).json()
    assert "topicX" in folders["folders"]
    files = (await client.post("/api/_host/notes/list-files", json={"rel": "research"}, headers=_h(token))).json()
    assert "file1.md" in files["files"]


async def test_make_folder_outside_scope_forbidden(bridge_client):
    client, mint = bridge_client
    token = mint(write_paths=["research"])
    assert (await client.post("/api/_host/notes/make-folder",
                       json={"rel": "user/evil"}, headers=_h(token))).status_code == 403


# ── HIGH-1: a symlink inside the vault must not defeat scoping ─────────────────


async def test_symlink_escape_blocked(bridge_client):
    client, mint = bridge_client
    token = mint(write_paths=["research"], read_paths=["research"])
    research = storage.VAULT_DIR / "research"
    research.mkdir(parents=True, exist_ok=True)
    (storage.VAULT_DIR / "user").mkdir(parents=True, exist_ok=True)
    # research/evil -> ../user : an in-scope-looking path that lands out of scope.
    link = research / "evil"
    _try_symlink(link, Path("..") / "user")
    try:
        # Write THROUGH the symlink would land in user/symesc.md (out of scope).
        w = (await client.post("/api/_host/notes/write",
                        json={"path": "research/evil/symesc.md", "content": "x"}, headers=_h(token)))
        assert w.status_code == 403, w.text
        assert not (storage.VAULT_DIR / "user" / "symesc.md").exists()  # nothing written
        # Read and make-folder through the symlink are likewise refused.
        assert (await client.post("/api/_host/notes/read",
                           json={"path": "research/evil/symesc.md"}, headers=_h(token))).status_code == 403
        assert (await client.post("/api/_host/notes/make-folder",
                           json={"rel": "research/evil/sub"}, headers=_h(token))).status_code == 403
    finally:
        if link.is_symlink() or link.exists():
            link.unlink()


async def test_list_excludes_symlinks(bridge_client):
    client, mint = bridge_client
    token = mint(read_paths=["research"])
    research = storage.VAULT_DIR / "research"
    research.mkdir(parents=True, exist_ok=True)
    (research / "realdir").mkdir(exist_ok=True)
    (storage.VAULT_DIR / "user").mkdir(parents=True, exist_ok=True)
    link = research / "linkdir"
    _try_symlink(link, Path("..") / "user")
    try:
        folders = (await client.post("/api/_host/notes/list-folders",
                              json={"rel": "research"}, headers=_h(token))).json()["folders"]
        assert "realdir" in folders
        assert "linkdir" not in folders  # symlink dir omitted
    finally:
        if link.is_symlink() or link.exists():
            link.unlink()


# ── LOW-1: per-write size cap ─────────────────────────────────────────────────


async def test_write_size_limit(bridge_client):
    client, mint = bridge_client
    token = mint(write_paths=["research"])
    big = "a" * (bridge.MAX_NOTE_BYTES + 1)
    r = (await client.post("/api/_host/notes/write",
                    json={"path": "research/big.md", "content": big}, headers=_h(token)))
    assert r.status_code == 413


# ── Token lifecycle: revoke + empty-caps deny ─────────────────────────────────


async def test_revoked_token_rejected(bridge_client):
    client, mint = bridge_client
    token = mint(write_paths=["research"])
    assert (await client.post("/api/_host/notes/write",
                       json={"path": "research/a.md", "content": "x"}, headers=_h(token))).status_code == 200
    bridge.revoke_module("testmod")  # the fixture mints under module_id "testmod"
    assert (await client.post("/api/_host/notes/write",
                       json={"path": "research/a.md", "content": "x"}, headers=_h(token))).status_code == 401


async def test_empty_caps_deny_every_endpoint(bridge_client):
    client, mint = bridge_client
    token = mint()  # no write/read paths, host.assistant False
    assert (await client.post("/api/_host/notes/write",
                       json={"path": "research/a.md", "content": "x"}, headers=_h(token))).status_code == 403
    assert (await client.post("/api/_host/notes/read",
                       json={"path": "research/a.md"}, headers=_h(token))).status_code == 403
    assert (await client.post("/api/_host/notes/list-folders",
                       json={"rel": "research"}, headers=_h(token))).status_code == 403
    assert (await client.post("/api/_host/assistant/complete",
                       json={"user": "hi"}, headers=_h(token))).status_code == 403


# ── assistant.complete (capability gate + max_tokens clamp) ──────────────────


async def test_assistant_complete_requires_capability(bridge_client):
    client, mint = bridge_client
    token = mint(write_paths=["research"])  # host.assistant NOT declared
    r = (await client.post("/api/_host/assistant/complete", json={"user": "hi"}, headers=_h(token)))
    assert r.status_code == 403


async def test_model_catalog_requires_assistant_grant_and_returns_only_model_choices(bridge_client, monkeypatch):
    client, mint = bridge_client
    url = "/api/_host/assistant/models"
    assert (await client.post(url, json={}, headers=_h(mint()))).status_code == 403

    from backend.modules.assistant import providers

    monkeypatch.setattr(providers, "get_assistant_config", lambda: {
        "provider": "openrouter", "model": "model-a", "api_key": "private-marker",
    })
    async def choices(provider):
        return {"models": [{"id": "model-a"}]}

    monkeypatch.setattr(providers, "list_provider_models", choices)
    response = await client.post(url, json={}, headers=_h(mint(host_assistant=True)))
    assert response.json() == {"provider": "openrouter", "model": "model-a", "models": [{"id": "model-a"}]}


async def test_assistant_complete_calls_executor_and_clamps(bridge_client, monkeypatch):
    client, mint = bridge_client
    token = mint(write_paths=["research"], host_assistant=True)

    captured = {}

    async def _fake_complete(system, user, *, model="", max_tokens=8000):
        captured.update(system=system, user=user, model=model, max_tokens=max_tokens)
        return "completion-text"

    from backend.modules.assistant import completion
    monkeypatch.setattr(completion, "complete", _fake_complete)

    r = (await client.post("/api/_host/assistant/complete",
                    json={"system": "s", "user": "u", "model": "m", "max_tokens": 10_000_000}, headers=_h(token)))
    assert r.status_code == 200
    assert r.json()["text"] == "completion-text"
    # bridge clamps the caller's max_tokens to the hard ceiling before dispatch
    assert captured["max_tokens"] == completion.HARD_MAX_TOKENS
    assert captured["user"] == "u"


# ── End-to-end: a real worker subprocess calls back through the bridge ─────────

_BRIDGE_MOD = '''
import os
import httpx
from fastapi import APIRouter

router = APIRouter(prefix="/api/bridgemod")


@router.get("/write")
async def do_write(path: str = "research/from-worker.md"):
    url = os.environ["AGD_BRIDGE_URL"]
    tok = os.environ["AGD_BRIDGE_TOKEN"]
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.post(f"{url}/api/_host/notes/write",
                         json={"path": path, "content": "via-bridge"},
                         headers={"authorization": f"Bearer {tok}"})
    return {"status": r.status_code}
'''


async def test_worker_calls_bridge_end_to_end(tmp_path_factory, test_db):
    # The bridge serves on the test loop (the notes index is a Postgres pool
    # bound to it), the worker is a real subprocess calling back over HTTP.
    import functools

    import httpx
    import uvicorn

    from backend.module_registry import Capabilities, FilesystemCapability
    from backend.modules._runtime import supervisor

    storage.ensure_vault()
    port = bridge._ensure_port()
    server = uvicorn.Server(uvicorn.Config(bridge.bridge_app, host="127.0.0.1", port=port, log_level="warning"))
    serve_task = asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.05)

    parent = tmp_path_factory.mktemp("bridgemods")
    moddir = parent / "bridgemod"
    moddir.mkdir()
    (moddir / "__init__.py").write_text(_BRIDGE_MOD)
    caps = Capabilities(filesystem=FilesystemCapability(write_paths=["research"]))
    loop = asyncio.get_running_loop()
    worker = await loop.run_in_executor(
        None, functools.partial(supervisor.start_worker, "bridgemod", parent, capabilities=caps))
    try:
        transport = (httpx.AsyncHTTPTransport(uds=worker.uds_path) if supervisor.USE_UDS
                     else httpx.AsyncHTTPTransport())
        async with httpx.AsyncClient(transport=transport, base_url=worker.base_url, timeout=15) as c:
            sec = {"x-agd-proxy-secret": worker.proxy_secret}
            # In-scope write succeeds end to end and lands in the host vault.
            ok = await c.get("/api/bridgemod/write", headers=sec)
            assert ok.status_code == 200, ok.text
            assert ok.json()["status"] == 200
            assert storage.read("research/from-worker.md") == "via-bridge"
            # Out-of-scope write is refused by the bridge (403), not written.
            bad = await c.get("/api/bridgemod/write", params={"path": "user/evil.md"}, headers=sec)
            assert bad.json()["status"] == 403
    finally:
        worker.stop()
        server.should_exit = True
        await serve_task


async def test_stop_bridge_waits_for_the_listener_to_close(test_db):
    """A restart right after stop must not race the old socket (CI saw
    EADDRINUSE on Linux when the next test reused the reserved port)."""
    import socket

    from backend.modules._runtime import bridge as b

    url = await b.start_bridge()
    port = int(url.rsplit(":", 1)[1])
    task = b._serve_task
    assert task is not None and not task.done()
    await b.stop_bridge()
    assert task.done() and b._server is None and b._serve_task is None
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        probe.bind(("127.0.0.1", port))  # free again, synchronously after stop
    finally:
        probe.close()
    assert await b.start_bridge() == url
    await b.stop_bridge()
