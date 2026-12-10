"""The engine socket is opt-in (#38): base compose files do not mount it, and the app runs without it."""

import shutil
import subprocess
import types
from pathlib import Path

import pytest
import yaml

from backend.modules.docker_mgr import client as docker
from backend.modules.docker_mgr import self_network, topology_probe
from backend.modules.health import roles
from backend.modules.queues import paths

ROOT = Path(__file__).resolve().parent.parent

# (base file, overlay beside it, app service)
PACKAGES = [
    ("docker-compose.yml", "docker-compose.docker-socket.yml", "dashboard"),
    ("docker-compose.test.yml", "docker-compose.docker-socket.yml", "dashboard"),
    ("deploy/enterprise-stack/compose.yaml", "deploy/enterprise-stack/compose.docker-socket.yaml", "agd"),
    ("deploy/local-podman/compose.yaml", "deploy/local-podman/compose.docker-socket.yaml", "agd"),
]


class _ComposeLoader(yaml.SafeLoader):
    """SafeLoader that reads Compose merge tags (`!override`, `!reset`) as plain values."""


def _plain(loader, suffix, node):
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return loader.construct_scalar(node)


_ComposeLoader.add_multi_constructor("!", _plain)


def _load(rel) -> dict:
    return yaml.load((ROOT / rel).read_text(encoding="utf-8"), Loader=_ComposeLoader)


def _socket_mounts(service: dict) -> list[str]:
    return [str(v) for v in service.get("volumes") or [] if str(v).endswith(":/var/run/docker.sock")]


def test_no_shipped_compose_file_mounts_the_socket_by_default():
    files = [p for pattern in ("docker-compose*.yml", "deploy/*/compose*.yaml") for p in ROOT.glob(pattern)]
    assert len(files) >= 8
    for path in files:
        if "docker-socket" in path.name:
            continue
        for name, service in (_load(path).get("services") or {}).items():
            assert not _socket_mounts(service), f"{path.relative_to(ROOT)}: {name}"
            assert "label=disable" not in (service.get("security_opt") or []), f"{path.relative_to(ROOT)}: {name}"


@pytest.mark.parametrize("base,overlay,service", PACKAGES)
def test_the_overlay_adds_the_socket_to_the_app_service(base, overlay, service):
    assert service in _load(base)["services"]
    services = _load(overlay)["services"]
    assert list(services) == [service]
    assert len(_socket_mounts(services[service])) == 1
    assert set(services[service]) <= {"volumes", "security_opt", "group_add"}


def test_each_overlay_keeps_its_package_socket_setting():
    def mount(rel, service):
        return _socket_mounts(_load(rel)["services"][service])[0]

    assert mount("docker-compose.docker-socket.yml", "dashboard").startswith("${DOCKER_SOCK:-/var/run/docker.sock}:")
    assert mount("deploy/local-podman/compose.docker-socket.yaml", "agd").startswith("${PODMAN_SOCK:-")
    assert mount("deploy/enterprise-stack/compose.docker-socket.yaml", "agd").startswith("/var/run/docker.sock:")


COMPOSE_FILE_LINE = "COMPOSE_FILE=compose.yaml:compose.docker-socket.yaml"


def _gen_env(tmp_path, package, env_example=None) -> Path:
    """Copy a package's gen-env.sh into tmp_path/scripts and return the .env it writes."""
    (tmp_path / "scripts").mkdir(exist_ok=True)
    script = tmp_path / "scripts" / "gen-env.sh"
    script.write_text((ROOT / "deploy" / package / "scripts" / "gen-env.sh").read_text(encoding="utf-8"),
                      encoding="utf-8")
    if env_example is not None:
        (tmp_path / ".env.example").write_text(env_example, encoding="utf-8")
    return tmp_path / ".env"


needs_sh = pytest.mark.skipif(not (shutil.which("sh") and shutil.which("openssl")), reason="needs sh and openssl")


@needs_sh
def test_local_podman_gen_env_includes_the_socket_overlay(tmp_path):
    env = _gen_env(tmp_path, "local-podman")
    subprocess.run(["sh", "scripts/gen-env.sh"], cwd=tmp_path, check=True, capture_output=True)
    assert COMPOSE_FILE_LINE in env.read_text(encoding="utf-8").splitlines()


@needs_sh
def test_enterprise_stack_gen_env_adds_the_socket_overlay_once_and_keeps_an_opt_out(tmp_path):
    env = _gen_env(tmp_path, "enterprise-stack", env_example="POSTGRES_PASSWORD=__gen__\nSTACK_DOMAIN=example.test\n")
    for _ in range(2):
        subprocess.run(["sh", "scripts/gen-env.sh"], cwd=tmp_path, check=True, capture_output=True)
    lines = env.read_text(encoding="utf-8").splitlines()
    assert lines.count(COMPOSE_FILE_LINE) == 1
    assert "STACK_DOMAIN=example.test" in lines and "POSTGRES_PASSWORD=__gen__" not in lines

    env.write_text(env.read_text(encoding="utf-8").replace(COMPOSE_FILE_LINE, "COMPOSE_FILE=compose.yaml"),
                   encoding="utf-8")
    subprocess.run(["sh", "scripts/gen-env.sh"], cwd=tmp_path, check=True, capture_output=True)
    lines = env.read_text(encoding="utf-8").splitlines()
    assert "COMPOSE_FILE=compose.yaml" in lines and COMPOSE_FILE_LINE not in lines


@pytest.mark.parametrize("package", ["enterprise-stack", "local-podman"])
def test_the_compose_file_line_names_files_the_package_ships(package):
    for name in COMPOSE_FILE_LINE.split("=", 1)[1].split(":"):
        assert (ROOT / "deploy" / package / name).is_file(), name


def test_the_helm_chart_mounts_no_socket():
    chart = ROOT / "deploy" / "enterprise-stack-k8s" / "charts" / "entstack-platform"
    text = "\n".join(p.read_text(encoding="utf-8") for p in chart.rglob("*.yaml"))
    assert "docker.sock" not in text and "hostPath" not in text


# ── The app with no socket ────────────────────────────────────────────────────


@pytest.fixture()
def no_socket(monkeypatch):
    """aiodocker as it behaves in a container with no socket and no DOCKER_HOST."""

    def refuse(*args, **kwargs):
        if kwargs.get("url"):
            raise AssertionError("no remote host expected")
        raise ValueError("Missing valid docker_host.")

    # The client module's own reference: other test modules stub `aiodocker` in sys.modules.
    monkeypatch.setattr(docker, "aiodocker", types.SimpleNamespace(Docker=refuse))
    monkeypatch.setattr(docker, "_clients", {})


async def test_the_client_reports_no_socket_as_unreachable(no_socket):
    assert await docker.ping() is False
    with pytest.raises(RuntimeError, match="no container engine socket is mounted"):
        await docker.list_containers()
    with pytest.raises(RuntimeError, match="no container engine socket is mounted"):
        docker._get_client()


async def test_containers_view_gets_its_not_connected_answers(no_socket, install_admin_client):
    client = install_admin_client
    status = await client.get("/api/containers/status")
    assert status.status_code == 200 and status.json()["reachable"] is False
    for path in ("/api/containers?all=true", "/api/containers/projects"):
        assert (await client.get(path)).status_code == 503, path
    assert (await client.get("/api/containers/templates")).status_code == 200
    deploy = await client.post("/api/containers/deploy", json={"template_id": "n8n", "fields": {}})
    assert deploy.status_code == 503
    assert "docker.sock" in deploy.json()["detail"]


async def test_boot_hook_and_probes_degrade_quietly(no_socket):
    assert await self_network.rejoin_all() == []
    assert await topology_probe.derive_for_instance({"id": "i1", "url": "http://localhost:5678"}) is None

    inst = {"id": "i1", "url": "http://n8n.example", "runtime": "docker",
            "deploy_ref": {"compose_project": "stack"},
            "topology": {"mode": "queue", "redis": {"kind": "private"}}}
    health = await roles.collect(inst)
    assert health["ok"] is False and health["healthy"] is False and health["roles"] == []
    assert "no container engine socket is mounted" in health["error"]

    workers = await paths.sample_workers(inst)
    assert workers["ok"] is False and workers["error"].startswith("docker lookup failed")
    target, reason = await paths.redis_target(inst)
    assert target is None and reason.startswith("docker lookup failed")


async def test_an_external_instance_needs_no_socket(no_socket, monkeypatch):
    async def reachable(url):
        return True, "200"

    monkeypatch.setattr(roles, "probe_url", reachable)
    health = await roles.collect({"id": "i2", "url": "http://n8n.example", "runtime": "external"})
    assert health["ok"] is True and health["healthy"] is True and health["source"] == "url"


async def test_the_assistant_probe_answers_503_without_a_socket(no_socket, install_admin_client, monkeypatch):
    import sys

    import backend.modules.n8n_proxy.router  # noqa: F401
    n8n_router = sys.modules["backend.modules.n8n_proxy.router"]

    inst = {"id": "i3", "name": "lab", "url": "http://n8n.example", "runtime": "docker",
            "deploy_ref": {"bundle_id": "n8n:lab"}, "topology": {"assistant": {"kind": "n8n-sandbox"}}}
    monkeypatch.setattr(n8n_router, "get_instances", lambda: [inst])
    r = await install_admin_client.post("/api/n8n/instances/i3/assistant/probe")
    assert r.status_code == 503, r.text
