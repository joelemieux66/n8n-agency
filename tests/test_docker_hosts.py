"""Remote Docker hosts (docker_mgr/hosts.py, client host selection, tunnels.py, ?host= routes)."""

from __future__ import annotations

import asyncio
import importlib
import os
import stat
import sys
import textwrap
import types

import pytest

from backend import config as cfg
from backend.modules.docker_mgr import client as docker
from backend.modules.docker_mgr import deployer, topology_probe, tunnels
from backend.modules.docker_mgr import hosts as hosts_mod
from backend.modules.health import roles

POSIX = os.name != "nt"
docker_router = importlib.import_module("backend.modules.docker_mgr.router")  # the package attr is the APIRouter


@pytest.fixture
def hosts_env(tmp_data_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(hosts_mod, "HOSTS_FILE", tmp_path / "docker_hosts.json")
    monkeypatch.setattr(tunnels, "KNOWN_HOSTS", tmp_path / "known_hosts")
    docker._clients.clear()
    docker._tls_dirs.clear()
    yield tmp_path
    docker._clients.clear()
    docker._tls_dirs.clear()


# ── registry ─────────────────────────────────────────────────────────────────


def test_registry_validation_and_crud(hosts_env):
    with pytest.raises(ValueError, match="ssh_key_ref is required"):
        hosts_mod.add_host({"name": "vm1", "kind": "ssh", "url": "ssh://root@vm1.lan"})
    with pytest.raises(ValueError, match="ssh://user@host"):
        hosts_mod.add_host({"name": "vm1", "kind": "ssh", "url": "ssh://vm1.lan", "ssh_key_ref": "$K"})
    with pytest.raises(ValueError, match="SECRET reference"):
        hosts_mod.add_host({"name": "vm1", "kind": "ssh", "url": "ssh://root@vm1.lan", "ssh_key_ref": "raw-key"})
    with pytest.raises(ValueError, match="go together"):
        hosts_mod.add_host({"name": "t", "kind": "tcp", "url": "tcp://d.lan:2376", "tls_cert_ref": "$C"})
    with pytest.raises(ValueError, match="cannot be registered"):
        hosts_mod.add_host({"id": "local", "name": "x", "kind": "ssh", "url": "ssh://a@b", "ssh_key_ref": "$K"})

    h = hosts_mod.add_host({"name": "VM 1", "kind": "ssh", "url": "ssh://root@vm1.lan:2222", "ssh_key_ref": "$VM1_KEY",
                            "public_host": "vm1.example.com"})
    assert h.id == "vm-1" and h.user == "root" and h.hostname == "vm1.lan" and h.port == 2222
    assert h.browser_host() == "vm1.example.com"
    assert hosts_mod.mint_id("local") == "host-local"
    t = hosts_mod.add_host({"name": "tcp box", "kind": "tcp", "url": "tcp://d.lan", "tls_ca_ref": "$CA"})
    assert t.port == 2376 and t.browser_host() == "d.lan"
    assert [x.id for x in hosts_mod.list_hosts()] == ["vm-1", "tcp-box"]
    u = hosts_mod.update_host("vm-1", {"notes": "lab", "id": "ignored"})
    assert u.notes == "lab" and u.id == "vm-1"
    with pytest.raises(KeyError):
        hosts_mod.update_host("nope", {})
    assert hosts_mod.archive_host("tcp-box") and not hosts_mod.archive_host("tcp-box")
    assert hosts_mod.get_host("tcp-box") is None and [x.id for x in hosts_mod.list_hosts()] == ["vm-1"]
    assert hosts_mod.export_public()[0]["id"] == "vm-1"


# ── client selection ─────────────────────────────────────────────────────────


class FakeDocker:
    def __init__(self, url=None, ssl_context=None, **kw):
        self.url = url
        self.ssl_context = ssl_context
        self.closed = False

    async def close(self):
        self.closed = True


async def test_using_selects_the_client_and_tasks_inherit(hosts_env, monkeypatch):
    monkeypatch.setattr(docker, "aiodocker", types.SimpleNamespace(Docker=FakeDocker))
    hosts_mod.add_host({"id": "box", "name": "box", "kind": "tcp", "url": "tcp://box.lan:2375"})
    assert docker.current_host() == "local"
    with pytest.raises(RuntimeError, match="not connected"):
        with docker.using("box"):
            docker._get_client()
    with docker.using("box"):
        c = await docker.connect()
        assert isinstance(c, FakeDocker) and c.url == "http://box.lan:2375" and c.ssl_context is None
        assert docker._get_client() is c

        async def inner():
            return docker.current_host()

        assert await asyncio.create_task(inner()) == "box"
    assert docker.current_host() == "local"
    local = await docker.connect("local")
    assert local.url is None and docker._clients["local"] is local
    with pytest.raises(RuntimeError, match="not registered"):
        await docker.connect("ghost")
    await docker.disconnect("box")
    assert c.closed and "box" not in docker._clients


def _self_signed() -> tuple[str, str]:
    """A throwaway CA-ish cert and key in PEM, for the TLS materialisation test."""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "agd-test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM).decode(),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()).decode())


async def test_tcp_tls_material_comes_from_the_store(hosts_env, monkeypatch):
    monkeypatch.setattr(docker, "aiodocker", types.SimpleNamespace(Docker=FakeDocker))
    cert, key = _self_signed()
    cfg.set_secret("DK_CA", cert)
    cfg.set_secret("DK_CERT", cert)
    cfg.set_secret("DK_KEY", key)
    hosts_mod.add_host({"id": "sec", "name": "sec", "kind": "tcp", "url": "tcp://sec.lan:2376",
                        "tls_ca_ref": "$DK_CA", "tls_cert_ref": "$DK_CERT", "tls_key_ref": "$DK_KEY"})
    c = await docker.connect("sec")
    assert c.url == "https://sec.lan:2376" and c.ssl_context is not None
    d = docker._tls_dirs["sec"]
    assert sorted(os.listdir(d)) == ["ca.pem", "cert.pem", "key.pem"]
    if POSIX:
        assert stat.S_IMODE(os.stat(os.path.join(d, "key.pem")).st_mode) == 0o600
    await docker.disconnect("sec")
    assert not os.path.exists(d)


# ── ssh tunnels ──────────────────────────────────────────────────────────────

FAKE_SSH = textwrap.dedent("""
    import socket, sys, time
    args = sys.argv[1:]
    if any("--fail" in a for a in args):
        print("Permission denied (publickey).", file=sys.stderr); sys.exit(255)
    spec = args[args.index("-L") + 1]          # 127.0.0.1:PORT:/var/run/docker.sock
    port = int(spec.split(":")[1])
    s = socket.socket(); s.bind(("127.0.0.1", port)); s.listen(1)
    with open(args[args.index("-i") + 1]) as fh:
        assert fh.read().startswith("-----BEGIN"), "key file not written"
    time.sleep(60)
""")


@pytest.fixture
def fake_ssh(tmp_path, monkeypatch):
    script = tmp_path / "fake_ssh.py"
    script.write_text(FAKE_SSH, encoding="utf-8")
    real = tunnels.ssh_args

    def args(h, key_path, port):
        return [sys.executable, str(script), *real(h, key_path, port)[1:]]

    monkeypatch.setattr(tunnels, "ssh_args", args)
    monkeypatch.setattr(tunnels, "SSH_BIN", sys.executable)
    return script


async def test_ssh_tunnel_lifecycle(hosts_env, fake_ssh, monkeypatch):
    cfg.set_secret("VM1_KEY", "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----")
    h = hosts_mod.add_host({"id": "vm1", "name": "vm1", "kind": "ssh", "url": "ssh://root@vm1.lan",
                            "ssh_key_ref": "$VM1_KEY"})
    argv = tunnels.ssh_args(h, "/k", 5)
    assert "-L" in argv and "127.0.0.1:5:/var/run/docker.sock" in argv and "root@vm1.lan" in argv
    assert "BatchMode=yes" in argv and "IdentitiesOnly=yes" in argv

    t = await tunnels.ensure(h)
    try:
        assert t.alive and t.url.startswith("http://127.0.0.1:") and tunnels.get("vm1") is t
        assert (await tunnels.ensure(h)) is t
        key_path = os.path.join(t.keydir, "id")
        assert os.path.exists(key_path)
        if POSIX:
            assert stat.S_IMODE(os.stat(key_path).st_mode) == 0o600
            assert stat.S_IMODE(os.stat(t.keydir).st_mode) == 0o700

        monkeypatch.setattr(docker, "aiodocker", types.SimpleNamespace(Docker=FakeDocker))
        c = await docker.connect("vm1")
        assert c.url == t.url
    finally:
        await docker.disconnect("vm1")
    assert not t.alive and not os.path.exists(t.keydir) and tunnels.get("vm1") is None


async def test_ssh_tunnel_failure_surfaces_stderr(hosts_env, fake_ssh, monkeypatch):
    cfg.set_secret("BAD_KEY", "-----BEGIN X-----\n")
    h = hosts_mod.add_host({"id": "bad", "name": "bad", "kind": "ssh", "url": "ssh://root@bad.lan",
                            "ssh_key_ref": "$BAD_KEY", "ssh_socket": "--fail"})
    with pytest.raises(RuntimeError, match="Permission denied"):
        await tunnels.open_tunnel(h)
    assert tunnels.get("bad") is None
    h2 = hosts_mod.add_host({"id": "nokey", "name": "nokey", "kind": "ssh", "url": "ssh://root@x.lan",
                             "ssh_key_ref": "$MISSING_KEY"})
    with pytest.raises(RuntimeError, match="did not resolve"):
        await tunnels.open_tunnel(h2)


# ── routes ───────────────────────────────────────────────────────────────────


@pytest.mark.usefixtures("install_admin_client")
async def test_host_routes_and_selection(client, hosts_env, monkeypatch):
    r = await client.get("/api/containers/hosts")
    assert r.json()["hosts"][0]["id"] == "local"
    r = await client.post("/api/containers/hosts", json={"name": "VM 1", "kind": "ssh", "url": "ssh://root@vm1.lan",
                                                         "ssh_key_ref": "$VM1_KEY", "public_host": "vm1.example.com"})
    assert r.status_code == 200 and r.json()["host"]["id"] == "vm-1"
    bad = await client.post("/api/containers/hosts", json={"name": "x", "kind": "tcp", "url": "nope"})
    assert bad.status_code == 400
    assert (await client.get("/api/containers?host=ghost")).status_code == 404

    seen = {}

    async def connect(host_id=None):
        seen["connected"] = host_id
        return object()

    async def listed(all=True):
        seen["listed_on"] = docker.current_host()
        return []

    monkeypatch.setattr(docker, "connect", connect)
    monkeypatch.setattr(docker, "list_containers", listed)
    r = await client.get("/api/containers?host=vm-1&all=true")
    assert r.status_code == 200 and seen == {"connected": "vm-1", "listed_on": "vm-1"}
    assert docker.current_host() == "local"

    async def info():
        return {"docker_version": "27.1", "containers": 3}

    monkeypatch.setattr(docker, "system_info", info)
    r = await client.post("/api/containers/hosts/vm-1/test")
    assert r.json() == {"ok": True, "info": {"docker_version": "27.1", "containers": 3}}

    async def broken(host_id=None):
        raise RuntimeError("ssh exited 255: Permission denied")

    monkeypatch.setattr(docker, "connect", broken)
    r = await client.get("/api/containers?host=vm-1")
    assert r.status_code == 502 and "Permission denied" in r.json()["detail"]
    r = await client.post("/api/containers/hosts/vm-1/test")
    assert r.json()["ok"] is False

    r = await client.put("/api/containers/hosts/vm-1", json={"name": "VM 1", "kind": "ssh", "url": "ssh://root@vm1.lan",
                                                             "ssh_key_ref": "$VM1_KEY", "notes": "lab"})
    assert r.status_code == 200 and r.json()["host"]["notes"] == "lab"
    assert (await client.delete("/api/containers/hosts/vm-1")).status_code == 200
    assert (await client.delete("/api/containers/hosts/vm-1")).status_code == 404
    assert [h["id"] for h in (await client.get("/api/containers/hosts")).json()["hosts"]] == ["local"]


def test_public_host_prefers_the_remote_hosts_address(hosts_env):
    class Req:
        headers = {"host": "dash.example.com:3100"}

    hosts_mod.add_host({"id": "vm1", "name": "vm1", "kind": "ssh", "url": "ssh://root@vm1.lan", "ssh_key_ref": "$K",
                        "public_host": "vm1.example.com"})
    hosts_mod.add_host({"id": "vm2", "name": "vm2", "kind": "ssh", "url": "ssh://root@vm2.lan", "ssh_key_ref": "$K"})
    assert docker_router._public_host_from_request(Req()) == "dash.example.com"
    with docker.using("vm1"):
        assert docker_router._public_host_from_request(Req()) == "vm1.example.com"
    with docker.using("vm2"):
        assert docker_router._public_host_from_request(Req()) == "vm2.lan"


@pytest.mark.usefixtures("install_admin_client")
async def test_deploy_runs_against_the_selected_host(client, hosts_env, monkeypatch):
    hosts_mod.add_host({"id": "vm1", "name": "vm1", "kind": "ssh", "url": "ssh://root@vm1.lan", "ssh_key_ref": "$K"})
    seen = {}

    async def connect(host_id=None):
        return object()

    async def ping():
        return True

    async def fake_deploy(deploy_id, template_id, fields, public_host="localhost"):
        seen["host"] = docker.current_host()
        seen["public_host"] = public_host
        q = deployer.get_queue(deploy_id)
        await q.put(None)

    monkeypatch.setattr(docker, "connect", connect)
    monkeypatch.setattr(docker, "ping", ping)
    monkeypatch.setattr(deployer, "deploy", fake_deploy)
    r = await client.post("/api/containers/deploy?host=vm1", json={"template_id": "n8n", "fields": {}})
    assert r.status_code == 200
    await asyncio.sleep(0.05)
    assert seen == {"host": "vm1", "public_host": "vm1.lan"}


# ── probe and health across hosts ────────────────────────────────────────────


def _bundle_listing():
    return [{"id_full": "m", "name": "agd-n8n-x-n8n", "labels": {
        "ageniusdesk.template": "n8n", "ageniusdesk.bundle": "bx", "ageniusdesk.bundle.member": "n8n",
        "ageniusdesk.instance": "x"}}]


def _main_info(port):
    return {"Name": "/agd-n8n-x-n8n", "Config": {"Image": "n8nio/n8n:2.36.5", "Env": ["EXECUTIONS_MODE=regular"],
                                                 "Labels": {"ageniusdesk.bundle.member": "n8n"}},
            "HostConfig": {"PortBindings": {"5678/tcp": [{"HostPort": str(port)}]}},
            "State": {"Status": "running", "Health": {"Status": "healthy"}}}


async def test_probe_and_health_look_on_registered_hosts(hosts_env, monkeypatch):
    hosts_mod.add_host({"id": "vm1", "name": "vm1", "kind": "ssh", "url": "ssh://root@vm1.lan", "ssh_key_ref": "$K",
                        "public_host": "vm1.example.com"})
    connected = []

    async def connect(host_id=None):
        connected.append(host_id)
        return object()

    async def listed(all=True):
        return _bundle_listing() if docker.current_host() == "vm1" else []

    async def inspect(cid):
        return _main_info(5678)

    monkeypatch.setattr(docker, "connect", connect)
    monkeypatch.setattr(docker, "list_containers", listed)
    monkeypatch.setattr(docker, "inspect_container", inspect)

    found = await topology_probe.derive_for_instance({"url": "http://vm1.example.com:5678"})
    assert found is not None
    topo, ref = found
    assert topo.mode == "standalone" and ref["docker_host"] == "vm1" and ref["bundle_id"] == "bx"
    assert await topology_probe.derive_for_instance({"url": "http://elsewhere:5678"}) is None
    assert connected == ["vm1", "vm1"]

    out = await roles.collect({"id": "i", "runtime": "docker", "deploy_ref": ref})
    assert out["docker_host"] == "vm1" and out["healthy"] and roles.summary(out["roles"]) == "main 1/1"
    assert connected[-1] == "vm1"
