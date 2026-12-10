"""The n8n sandbox service as bundle members: the standalone `n8n-sandbox` tile, the
shared builder, the probe output parser, and the hook selection
(spec 2026-10-03-n8n-ai-assistant-sandbox, sections 4.3 to 4.5)."""

from __future__ import annotations

import pytest

from backend import n8n_topology as nt
from backend.modules.docker_mgr import bundle as bundle_mod
from backend.modules.docker_mgr import deployer, sandbox_probe, templates
from backend.modules.docker_mgr.post_deploy_hooks import HOOK_REGISTRY, validate_hook_names


@pytest.fixture(autouse=True)
def _no_disk(monkeypatch):
    monkeypatch.setattr(templates.template_state, "update_field", lambda *a, **k: None)
    monkeypatch.setattr(templates.template_state, "load", lambda *a, **k: {})


def _fields(**over):
    base = {
        "instance_name": "sandbox-1",
        "port": 8088,
        "api_key": "ADMINKEY",
        "runner_registration_token": "REGTOKEN",
        "runner_api_key": "RUNNERKEY",
    }
    base.update(over)
    return base


def _env(spec) -> dict[str, str]:
    return dict(item.split("=", 1) for item in spec.config["Env"])


def _by_name(specs):
    return {s.name: s for s in specs}


# ── Tile ─────────────────────────────────────────────────────────────────────


def test_tile_is_a_bundle_with_minted_secrets_and_the_probe_hook():
    t = templates.get("n8n-sandbox")
    assert t.bundle_id == "n8n-sandbox"
    assert t.auto_secrets == ["api_key", "runner_registration_token", "runner_api_key"]
    assert t.post_deploy_hooks == ["agd:sandbox_probe"]
    validate_hook_names(t.post_deploy_hooks)
    assert "agd:sandbox_probe" in HOOK_REGISTRY
    j = {x["id"]: x for x in templates.as_json()}["n8n-sandbox"]
    assert j["bundle"] is True and j["category"] == "ai"
    assert "privileged" in j["description"].lower()


def test_default_tile_build_is_api_plus_one_runner_in_order():
    specs = templates.get("n8n-sandbox").build(_fields())
    norm = bundle_mod.normalise_build_result(specs, fallback_name="sandbox-1")
    bundle_mod.validate_bundle(norm)
    assert [s.name for s in bundle_mod.topological_sort(norm)] == ["sandbox-api", "sandbox-runner-1"]
    by = _by_name(norm)
    api, runner = by["sandbox-api"], by["sandbox-runner-1"]
    assert api.role == "primary" and api.expose_port == 8088
    assert api.config["HostConfig"]["PortBindings"] == {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8088"}]}
    assert runner.role == "service" and runner.depends_on == ["sandbox-api"]
    assert runner.config["HostConfig"]["Privileged"] is True


def test_api_member_seeds_certs_into_two_volumes_and_mounts_only_its_own():
    api = _by_name(templates.get("n8n-sandbox").build(_fields(sandbox_runners=2)))["sandbox-api"]
    assert api.volumes == ["agd-n8n-sandbox-sandbox-1-tls-api", "agd-n8n-sandbox-sandbox-1-tls-runner",
                           "agd-n8n-sandbox-sandbox-1-api-data"]
    init = api.init
    assert init["image"] == "n8nio/n8n-sandbox-service-api:1.6.0" and init["user"] == "0"
    assert init["binds"] == ["agd-n8n-sandbox-sandbox-1-tls-api:/tls/api",
                             "agd-n8n-sandbox-sandbox-1-tls-runner:/tls/runner"]
    cmd = init["cmd"][0]
    assert cmd.startswith("NUM_RUNNERS=2 bootstrap-mtls.sh --out-dir /tls --api-san sandbox-api "
                          "--control-san-prefix sandbox-runner")
    assert "chown -R sandbox-api:sandbox-api /tls/api" in cmd
    assert api.config["HostConfig"]["Binds"] == ["agd-n8n-sandbox-sandbox-1-tls-api:/tls:ro",
                                                 "agd-n8n-sandbox-sandbox-1-api-data:/var/lib/n8n-sandbox-api"]
    env = _env(api)
    assert env["SANDBOX_API_KEYS"] == "ADMINKEY"
    assert env["SANDBOX_API_RUNNER_REGISTRATION_TOKEN"] == "REGTOKEN"
    assert env["SANDBOX_API_RUNNER_API_KEY"] == "RUNNERKEY"
    assert env["SANDBOX_API_GRPC_TLS_CERT_FILE"] == "/tls/grpc-server.crt"
    assert env["SANDBOX_API_RUNNER_CONTROL_GRPC_TLS_CERT_FILE"] == "/tls/control-grpc-api-client.crt"
    assert env["SANDBOX_API_IDLE_STOP_AFTER"] == "1h" and env["SANDBOX_API_IDLE_DELETE_AFTER"] == "24h"
    assert api.healthcheck["test"][-1] == "http://localhost:8080/healthz"


def test_runners_are_numbered_and_wired_to_the_api_by_alias():
    by = _by_name(templates.get("n8n-sandbox").build(_fields(sandbox_runners=2)))
    assert sorted(n for n in by if n.startswith("sandbox-runner")) == ["sandbox-runner-1", "sandbox-runner-2"]
    r2 = by["sandbox-runner-2"]
    env = _env(r2)
    assert env["SANDBOX_RUNNER_API_GRPC_ADDR"] == "sandbox-api:9090"
    assert env["SANDBOX_RUNNER_REGISTRATION_GRPC_SERVER_NAME"] == "sandbox-api"
    assert env["SANDBOX_RUNNER_HTTP_BASE_URL"] == "https://sandbox-runner-2:8080"
    assert env["SANDBOX_RUNNER_CONTROL_GRPC_ADVERTISE_ADDR"] == "sandbox-runner-2:9091"
    assert env["SANDBOX_RUNNER_ID"] == "sandbox-runner-2"
    assert env["SANDBOX_RUNNER_API_KEYS"] == "RUNNERKEY" and env["SANDBOX_RUNNER_REGISTRATION_TOKEN"] == "REGTOKEN"
    assert env["SANDBOX_RUNNER_DOCKER_SANDBOX_IMAGE"] == "n8nio/n8n-sandbox-service-sandbox:1.6.0"
    assert env["DOCKER_IGNORE_BR_NETFILTER_ERROR"] == "1"
    assert "SANDBOX_RUNNER_DOCKER_STORAGE_DRIVER" not in env
    assert r2.config["Image"] == "n8nio/n8n-sandbox-service-runner-dind:1.6.0"
    assert r2.config["HostConfig"]["Binds"] == ["agd-n8n-sandbox-sandbox-1-tls-runner:/tls:ro",
                                                "agd-n8n-sandbox-sandbox-1-sandbox-runner-2:/var/sandboxes"]
    assert r2.config["HostConfig"]["ExtraHosts"] == ["host.docker.internal:host-gateway"]
    assert r2.healthcheck["wait_timeout_s"] == 180
    assert "--no-check-certificate" in r2.healthcheck["test"]


def test_advanced_knobs_version_bind_and_networks_flow_through():
    specs = templates.get("n8n-sandbox").build(_fields(
        sandbox_version="1.5.0", bind="0.0.0.0", join_networks="workflow-lab_default, other-net",
        sandbox_ignore_br_netfilter="false", sandbox_storage_driver="vfs", sandbox_memory_mb=1024,
        sandbox_cpu_percent=200, sandbox_idle_stop_after="30m", sandbox_idle_delete_after="2h"))
    by = _by_name(specs)
    api, runner = by["sandbox-api"], by["sandbox-runner-1"]
    assert api.config["Image"] == "n8nio/n8n-sandbox-service-api:1.5.0"
    assert api.networks == ["workflow-lab_default", "other-net"]
    assert api.config["HostConfig"]["PortBindings"]["8080/tcp"][0]["HostIp"] == "0.0.0.0"
    assert _env(api)["SANDBOX_API_IDLE_STOP_AFTER"] == "30m"
    assert _env(api)["SANDBOX_API_IDLE_DELETE_AFTER"] == "2h"
    env = _env(runner)
    assert "DOCKER_IGNORE_BR_NETFILTER_ERROR" not in env
    assert env["SANDBOX_RUNNER_DOCKER_STORAGE_DRIVER"] == "vfs"
    assert env["SANDBOX_RUNNER_DEFAULT_MEMORY_MB"] == "1024" and env["SANDBOX_RUNNER_DEFAULT_CPU_PERCENT"] == "200"
    assert runner.networks == []


def test_members_carry_the_managed_labels_for_the_tile():
    api = _by_name(templates.get("n8n-sandbox").build(_fields()))["sandbox-api"]
    assert api.config["Labels"] == {"ageniusdesk.managed": "true", "ageniusdesk.template": "n8n-sandbox",
                                    "ageniusdesk.instance": "sandbox-1"}


# ── Hook selection and probe plumbing ────────────────────────────────────────


def test_bundle_hook_names_adds_the_probe_only_when_a_sandbox_api_member_exists():
    n8n = templates.get("n8n")
    plain = n8n.build({"instance_name": "n8n-1", "port": 5678, "username": "a", "password": "supersecret",
                       "timezone": "UTC", "runners_auth_token": "T"})
    assert deployer.bundle_hook_names(n8n, plain) == []
    with_sandbox = plain + templates._build_sandbox("p", version="1.6.0", runners=1, api_key="k", reg_token="r",
                                                    runner_key="x", labels={})
    assert deployer.bundle_hook_names(n8n, with_sandbox) == ["agd:sandbox_probe"]
    tile = templates.get("n8n-sandbox")
    assert deployer.bundle_hook_names(tile, tile.build(_fields())) == ["agd:sandbox_probe"]


def test_probe_key_name_follows_the_store_convention():
    assert sandbox_probe.key_name_for("n8n-sandbox", "sandbox-1") == "N8N_SANDBOX_SANDBOX_1_API_KEY"
    assert sandbox_probe.key_name_for("n8n", "n8n-sbx") == "N8N_N8N_SBX_SANDBOX_API_KEY"


PROBE_OK = """AGD_CREATE http=201 s=0.348411
{"seq":0,"type":"started","exec_id":"8e37","exit_code":0,"execution_time_ms":0}
{"seq":1,"type":"stdout","data":"agd-probe-ok\\n","exit_code":0,"execution_time_ms":0}
{"seq":2,"type":"stdout","data":"Python 3.11.2\\n","exit_code":0,"execution_time_ms":0}
{"seq":3,"type":"stdout","data":"v24.21.0\\n","exit_code":0,"execution_time_ms":0}
{"seq":4,"type":"exit","exit_code":0,"success":true,"execution_time_ms":17,"timed_out":false,"killed":false}
AGD_EXEC http=200 s=0.041076
AGD_DELETE http=204
"""


def test_probe_parser_reads_a_passing_round_trip():
    out = sandbox_probe.parse_output(PROBE_OK)
    assert out["ok"] is True
    assert out["create_status"] == 201 and out["create_ms"] == 348
    assert out["exec_status"] == 200 and out["delete_status"] == 204
    assert out["exit_code"] == 0 and out["execution_time_ms"] == 17
    assert out["versions"] == ["Python 3.11.2", "v24.21.0"]
    assert "error" not in out


def test_probe_parser_explains_failures():
    rejected = sandbox_probe.parse_output('{"error":"invalid sandbox id","code":400}\nAGD_CREATE http=400 s=0.003\n'
                                          'AGD_EXEC http=400 s=0.001\nAGD_DELETE http=400\n')
    assert rejected["ok"] is False and "invalid sandbox id" in rejected["error"]
    unreachable = sandbox_probe.parse_output("curl: (7) Failed to connect to sandbox-api port 8080\n"
                                             "AGD_CREATE http=000 s=0.000\n")
    assert unreachable["ok"] is False and "Failed to connect" in unreachable["error"]
    no_exit = sandbox_probe.parse_output("AGD_CREATE http=201 s=0.3\nAGD_EXEC http=200 s=0.1\nAGD_DELETE http=204\n")
    assert no_exit["ok"] is False and "exit event" in no_exit["error"]
    failed_cmd = sandbox_probe.parse_output(
        'AGD_CREATE http=201 s=0.3\n{"type":"exit","exit_code":127,"success":false}\nAGD_DELETE http=204\n')
    assert failed_cmd["ok"] is False and "exited 127" in failed_cmd["error"]


# ── Health roles ─────────────────────────────────────────────────────────────


def test_health_roles_know_the_sandbox_members():
    from backend.modules.health import roles

    assert roles.role_of_member("sandbox-api") == "sandbox-api"
    assert roles.role_of_member("sandbox-runner-2") == "sandbox-runner"
    assert roles.role_of_member("runners-worker-1") == "runners"
    assert roles.ROLE_ORDER[-3:] == ("sandbox-api", "sandbox-runner", "searxng")
    assert set(roles.ROLE_ORDER) <= set(nt.ROLES) | {"proxy"}
