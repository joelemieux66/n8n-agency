"""n8n bundle parity with n8n's own withPostgresAndWorker compose (spec 2026-09-07, phase 1):
env from the topology model, one runners sidecar per worker, healthchecks, postgres 18
for new instances, a redis volume, and the Advanced execution-policy fields."""

from __future__ import annotations

import pytest

from backend import n8n_topology as nt
from backend.modules.docker_mgr import bundle as bundle_mod
from backend.modules.docker_mgr import templates


@pytest.fixture(autouse=True)
def _no_disk(monkeypatch):
    monkeypatch.setattr(templates.template_state, "update_field", lambda *a, **k: None)
    monkeypatch.setattr(templates.template_state, "load", lambda *a, **k: {})


@pytest.fixture(autouse=True)
def _no_otel_export(monkeypatch):
    monkeypatch.setattr(templates.otel_export, "export_endpoint", lambda **k: "")


def build(**over):
    f = {"instance_name": "p-1", "port": 5678, "username": "admin", "password": "hunter2hunter2",
         "timezone": "UTC", "n8n_version": "2.36.5", "runners_auth_token": "tok",
         "db_password": "pgpass", "encryption_key": "enc"}
    f.update(over)
    return {s.name: s for s in templates._build_n8n(f)}


def env_of(spec):
    return dict(e.split("=", 1) for e in spec.config["Env"])


def test_main_env_is_the_topology_mapping():
    by = build()
    topo = nt.Topology(database=nt.DatabaseRef(kind="private"), version="2.36.5")
    ctx = nt.EnvContext(encryption_key="enc", basic_auth_user="admin", basic_auth_password="hunter2hunter2",
                        timezone="UTC", db_password="pgpass", runners_token="tok",
                        runners_config_path="/config/n8n-task-runners.json")
    assert by["n8n"].config["Env"] == nt.env_for(topo, "main", ctx)
    assert by["runners"].config["Env"] == nt.env_for(topo, "runners", nt.EnvContext(
        runners_token="tok", broker_uri="http://n8n:5679", runners_config_path="/config/n8n-task-runners.json"))


def test_each_worker_gets_its_own_runners_sidecar():
    by = build(workers=2)
    assert [n for n in by if n.startswith("runners")] == ["runners", "runners-worker-1", "runners-worker-2"]
    for i in (1, 2):
        side = by[f"runners-worker-{i}"]
        assert side.depends_on == [f"worker-{i}", "runners"]
        assert f"N8N_RUNNERS_TASK_BROKER_URI=http://worker-{i}:5679" in side.config["Env"]
        assert "N8N_RUNNERS_AUTH_TOKEN=tok" in side.config["Env"]
        # Shares the seeded config volume; only the first sidecar seeds it.
        assert side.init is None and side.volumes == []
        assert side.config["HostConfig"]["Binds"] == ["agd-n8n-p-1-runnercfg:/config"]
        w = env_of(by[f"worker-{i}"])
        assert w["N8N_RUNNERS_ENABLED"] == "true" and w["N8N_RUNNERS_BROKER_LISTEN_ADDRESS"] == "0.0.0.0"
    specs = bundle_mod.normalise_build_result(list(by.values()), fallback_name="p-1")
    bundle_mod.validate_bundle(specs)
    order = [s.name for s in bundle_mod.topological_sort(specs)]
    assert order.index("runners-worker-1") > order.index("worker-1")
    assert order.index("runners-worker-1") > order.index("runners")


def test_queue_mode_health_and_worker_concurrency():
    by = build(workers=1, worker_concurrency=4)
    assert by["worker-1"].config["Cmd"] == ["worker", "--concurrency=4"]
    for name in ("n8n", "worker-1"):
        env = env_of(by[name])
        assert env["QUEUE_HEALTH_CHECK_ACTIVE"] == "true" and env["EXECUTIONS_MODE"] == "queue"
    # Workers never carry the basic-auth trio.
    assert not any(k.startswith("N8N_BASIC_AUTH") for k in env_of(by["worker-1"]))
    assert env_of(by["n8n"])["N8N_BASIC_AUTH_ACTIVE"] == "true"
    assert build(workers=1)["worker-1"].config["Cmd"] == ["worker"]


def test_healthchecks_on_every_service():
    by = build(workers=1)
    assert by["postgres"].healthcheck["test"] == ["CMD-SHELL", "pg_isready -U n8n -d n8n -h localhost"]
    assert by["redis"].healthcheck["test"] == ["CMD", "redis-cli", "ping"]
    assert "healthz" in by["n8n"].healthcheck["test"][1] and by["n8n"].healthcheck["wait_timeout_s"] == 300
    assert "healthz" in by["worker-1"].healthcheck["test"][1]
    assert by["runners"].healthcheck is None
    assert by["n8n"].depends_on == ["postgres", "redis"]


def test_new_instances_get_postgres_18_existing_keep_16(monkeypatch):
    by = build()
    assert by["postgres"].config["Image"] == "postgres:18"
    assert "PGDATA=/var/lib/postgresql/data" in by["postgres"].config["Env"]
    # A pre-phase-1 instance: persisted db password, no recorded image.
    saved = {}
    monkeypatch.setattr(templates.template_state, "load", lambda *a, **k: {"db_password": "pgpass"})
    monkeypatch.setattr(templates.template_state, "update_field", lambda t, i, k, v: saved.__setitem__(k, v))
    assert build()["postgres"].config["Image"] == "postgres:16"
    assert saved["pg_image"] == "postgres:16"
    pinned = {"db_password": "x", "pg_image": "postgres:17"}
    monkeypatch.setattr(templates.template_state, "load", lambda *a, **k: pinned)
    assert build()["postgres"].config["Image"] == "postgres:17"


def test_redis_has_a_volume():
    redis = build(workers=1)["redis"]
    assert redis.volumes == ["agd-n8n-p-1-redis"]
    assert redis.config["HostConfig"]["Binds"] == ["agd-n8n-p-1-redis:/data"]


def test_advanced_fields_land_in_the_execution_policy():
    by = build(workers=1, execution_timeout=120, save_on_success="none", save_on_progress="true",
               prune_max_age_hours=48, prune_max_count=500, concurrency_limit=8)
    main = env_of(by["n8n"])
    assert main["EXECUTIONS_TIMEOUT"] == "120" and main["EXECUTIONS_DATA_SAVE_ON_SUCCESS"] == "none"
    assert main["EXECUTIONS_DATA_SAVE_ON_PROGRESS"] == "true" and main["EXECUTIONS_DATA_MAX_AGE"] == "48"
    assert main["EXECUTIONS_DATA_PRUNE_MAX_COUNT"] == "500" and main["N8N_CONCURRENCY_PRODUCTION_LIMIT"] == "8"
    worker = env_of(by["worker-1"])
    assert worker["EXECUTIONS_TIMEOUT"] == "120" and "EXECUTIONS_DATA_MAX_AGE" not in worker
    # Untouched form: nothing extra.
    assert not any(k.startswith("EXECUTIONS_DATA") for k in env_of(build()["n8n"]))
    # Garbage is ignored, not fatal.
    assert "EXECUTIONS_TIMEOUT" not in env_of(build(execution_timeout="abc")["n8n"])


def test_template_exposes_the_advanced_group():
    j = {x["id"]: x for x in templates.as_json()}["n8n"]
    groups = {f["id"]: f["group"] for f in j["fields"]}
    assert groups["workers"] == "" and groups["worker_concurrency"] == "advanced"
    assert groups["execution_timeout"] == "advanced" and groups["concurrency_limit"] == "advanced"
    assert all(not f["required"] for f in j["fields"] if f["group"] == "advanced")


def test_bundle_round_trips_through_the_topology_model():
    by = build(workers=2, worker_concurrency=3, execution_timeout=60)
    members = [nt.Member(name=s.name, image=s.config.get("Image", ""), env=tuple(s.config.get("Env") or []),
                         cmd=tuple(s.config.get("Cmd") or [])) for s in by.values()]
    t = nt.from_members(members)
    assert t.mode == "queue" and t.workers == 2 and t.worker_concurrency == 3
    assert t.executions.timeout == 60 and t.database.kind == "private" and t.redis.kind == "private"
    assert t.version == "2.36.5" and t.validate() == []
