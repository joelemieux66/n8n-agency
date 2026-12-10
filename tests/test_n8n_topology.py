"""The n8n topology model: JSON round trip, env mapping per role, and recovery
from a running Docker bundle (spec 2026-09-07, section 4.1 and 4.2)."""

from __future__ import annotations

import pytest

from backend import n8n_topology as nt
from backend.modules.docker_mgr import templates

# ── Model ────────────────────────────────────────────────────────────────────


def test_defaults_are_a_standalone_postgres_instance_with_runners():
    t = nt.Topology()
    assert t.mode == "standalone" and t.workers == 0 and t.runners is True
    assert t.database.kind == "private" and t.redis.kind == "none"
    assert t.validate() == []
    assert t.summary() == "standalone · runners · postgres (private)"


def test_round_trip_and_tolerant_decode():
    t = nt.Topology(mode="queue", workers=2, redis=nt.RedisRef(kind="private"),
                    executions=nt.ExecutionPolicy(timeout=120))
    d = nt.to_dict(t)
    assert nt.from_dict(d) == t
    # Unknown keys and partial sub-objects are ignored, not fatal.
    d["bogus"] = 1
    d["database"]["extra"] = "x"
    del d["executions"]["prune"]
    assert nt.from_dict(d).mode == "queue"
    assert nt.from_dict(None) == nt.Topology()


@pytest.mark.parametrize("t, problem", [
    (nt.Topology(mode="queue"), "needs Redis"),
    (nt.Topology(mode="queue", database=nt.DatabaseRef(kind="sqlite"), redis=nt.RedisRef(kind="private")), "sqlite"),
    (nt.Topology(workers=2), "need queue mode"),
    (nt.Topology(database=nt.DatabaseRef(kind="external")), "needs a host"),
    (nt.Topology(mode="bogus"), "mode must be"),
])
def test_validate_catches_inconsistent_shapes(t, problem):
    assert any(problem in e for e in t.validate()), t.validate()


def test_summary_lists_the_roles():
    t = nt.Topology(mode="queue", workers=3, webhook_processors=1,
                    redis=nt.RedisRef(kind="external", host="r"),
                    database=nt.DatabaseRef(kind="external", host="db"), binary_data="s3")
    assert t.summary() == "queue · 3 workers · 1 webhook · runners · postgres (external) · redis (external) · s3"


# ── env_for ──────────────────────────────────────────────────────────────────


def _ctx(**over):
    base = dict(encryption_key="KEY", runners_token="TOK", db_password="PW", timezone="America/New_York",
                basic_auth_user="admin", basic_auth_password="pw")
    base.update(over)
    return nt.EnvContext(**base)


def test_standalone_main_env_matches_the_docker_bundle_today():
    """Byte-for-byte what `_build_n8n` emits for its defaults, so switching the
    builder onto env_for (phase 1) cannot change a running instance."""
    env = nt.env_for(nt.Topology(), "main", _ctx())
    assert env == [
        "N8N_BASIC_AUTH_ACTIVE=true", "N8N_BASIC_AUTH_USER=admin", "N8N_BASIC_AUTH_PASSWORD=pw",
        "N8N_ENCRYPTION_KEY=KEY", "GENERIC_TIMEZONE=America/New_York", "N8N_PROTOCOL=http",
        "N8N_HOST=0.0.0.0", "N8N_PORT=5678", "N8N_PUBLIC_API_DISABLED=false", "N8N_SECURE_COOKIE=false",
        "N8N_RUNNERS_ENABLED=true", "N8N_RUNNERS_MODE=external", "N8N_RUNNERS_BROKER_LISTEN_ADDRESS=0.0.0.0",
        "N8N_RUNNERS_AUTH_TOKEN=TOK", "N8N_NATIVE_PYTHON_RUNNER=true",
        "DB_TYPE=postgresdb", "DB_POSTGRESDB_DATABASE=n8n", "DB_POSTGRESDB_HOST=postgres",
        "DB_POSTGRESDB_PORT=5432", "DB_POSTGRESDB_USER=n8n", "DB_POSTGRESDB_PASSWORD=PW",
        "N8N_DIAGNOSTICS_ENABLED=false", "N8N_VERSION_NOTIFICATIONS_ENABLED=false",
    ]


def test_n8n_telemetry_is_off_for_every_n8n_role_unless_allowed():
    off = ["N8N_DIAGNOSTICS_ENABLED=false", "N8N_VERSION_NOTIFICATIONS_ENABLED=false"]
    t = nt.Topology(mode="queue", workers=1, webhook_processors=1, redis=nt.RedisRef(kind="private"))
    for role in ("main", "worker", "webhook"):
        env = nt.env_for(t, role, _ctx())
        assert all(e in env for e in off), role
        allowed = nt.env_for(t, role, _ctx(n8n_telemetry=True))
        assert not any(e.startswith(("N8N_DIAGNOSTICS", "N8N_VERSION_NOTIFICATIONS")) for e in allowed), role
    assert not any(e.startswith("N8N_DIAGNOSTICS") for e in nt.env_for(t, "runners", _ctx()))
    assert nt.telemetry_env() == off and nt.telemetry_env(True) == []


def test_queue_mode_adds_redis_offload_and_worker_health():
    t = nt.Topology(mode="queue", workers=2, redis=nt.RedisRef(kind="private"))
    env = nt.env_for(t, "worker", _ctx())
    assert "EXECUTIONS_MODE=queue" in env
    assert "QUEUE_BULL_REDIS_HOST=redis" in env
    assert "OFFLOAD_MANUAL_EXECUTIONS_TO_WORKERS=true" in env
    assert "QUEUE_HEALTH_CHECK_ACTIVE=true" in env
    # Workers never get the basic-auth or the main-only disable flag.
    assert not any(e.startswith("N8N_BASIC_AUTH") for e in env)
    assert "N8N_DISABLE_PRODUCTION_MAIN_PROCESS=true" not in env


def test_webhook_processors_disable_production_webhooks_on_main_only():
    t = nt.Topology(mode="queue", workers=1, webhook_processors=2, redis=nt.RedisRef(kind="private"))
    assert "N8N_DISABLE_PRODUCTION_MAIN_PROCESS=true" in nt.env_for(t, "main", _ctx())
    assert "N8N_DISABLE_PRODUCTION_MAIN_PROCESS=true" not in nt.env_for(t, "webhook", _ctx())
    assert "EXECUTIONS_MODE=queue" in nt.env_for(t, "webhook", _ctx())


def test_external_services_carry_ssl_tls_and_prefix():
    t = nt.Topology(
        mode="queue", workers=1,
        database=nt.DatabaseRef(kind="external", host="rds", schema="n8n", ssl=True),
        redis=nt.RedisRef(kind="external", host="cache", prefix="client-a", tls=True, db=2),
    )
    ctx = _ctx(db_host="rds", redis_host="cache", redis_password="RP", db_ssl_ca="/certs/rds.pem")
    env = nt.env_for(t, "main", ctx)
    for expected in ("DB_POSTGRESDB_HOST=rds", "DB_POSTGRESDB_SCHEMA=n8n", "DB_POSTGRESDB_SSL_ENABLED=true",
                     "DB_POSTGRESDB_SSL_CA_FILE=/certs/rds.pem", "QUEUE_BULL_REDIS_HOST=cache",
                     "QUEUE_BULL_REDIS_PREFIX=client-a", "QUEUE_BULL_REDIS_TLS=true", "QUEUE_BULL_REDIS_DB=2",
                     "QUEUE_BULL_REDIS_PASSWORD=RP"):
        assert expected in env, expected


def test_execution_policy_emits_only_non_defaults():
    env = nt.env_for(nt.Topology(), "main", _ctx())
    assert not any(e.startswith("EXECUTIONS_") for e in env)
    p = nt.ExecutionPolicy(timeout=300, save_on_success="none", prune_max_age_hours=72, concurrency_limit=20)
    main = nt.env_for(nt.Topology(executions=p), "main", _ctx())
    worker = nt.env_for(nt.Topology(mode="queue", workers=1, redis=nt.RedisRef(kind="private"), executions=p),
                        "worker", _ctx())
    assert {"EXECUTIONS_TIMEOUT=300", "EXECUTIONS_DATA_SAVE_ON_SUCCESS=none",
            "EXECUTIONS_DATA_MAX_AGE=72", "N8N_CONCURRENCY_PRODUCTION_LIMIT=20"} <= set(main)
    # Pruning is a main-process concern.
    assert "EXECUTIONS_DATA_MAX_AGE=72" not in worker and "EXECUTIONS_TIMEOUT=300" in worker


def test_runners_sidecar_env_and_sqlite_drops_the_database_block():
    ctx = _ctx(broker_uri="http://worker-1:5679", runners_config_path="/c/x.json")
    assert nt.env_for(nt.Topology(), "runners", ctx) == [
        "N8N_RUNNERS_TASK_BROKER_URI=http://worker-1:5679", "N8N_RUNNERS_AUTH_TOKEN=TOK",
        "N8N_RUNNERS_CONFIG_PATH=/c/x.json",
    ]
    assert nt.env_for(nt.Topology(runners=False), "runners", _ctx()) == []
    env = nt.env_for(nt.Topology(database=nt.DatabaseRef(kind="sqlite")), "main", _ctx())
    assert not any(e.startswith("DB_") for e in env)
    assert nt.env_for(nt.Topology(), "postgres", _ctx()) == []
    with pytest.raises(ValueError):
        nt.env_for(nt.Topology(), "nope", _ctx())


def test_s3_binary_data_env():
    t = nt.Topology(binary_data="s3")
    env = nt.env_for(t, "main", _ctx(s3_bucket="b", s3_region="us-east-1"))
    assert "N8N_DEFAULT_BINARY_DATA_MODE=s3" in env and "N8N_EXTERNAL_STORAGE_S3_BUCKET_NAME=b" in env
    assert not any("ACCESS_KEY" in e for e in env)  # IRSA path: no keys


def test_worker_command_carries_concurrency():
    assert nt.worker_command(nt.Topology()) == ["worker"]
    assert nt.worker_command(nt.Topology(worker_concurrency=4)) == ["worker", "--concurrency=4"]


# ── from_members: round trip through the real Docker builder ─────────────────


@pytest.fixture(autouse=True)
def _no_disk(monkeypatch):
    monkeypatch.setattr(templates.template_state, "update_field", lambda *a, **k: None)
    monkeypatch.setattr(templates.template_state, "load", lambda *a, **k: {})


def _members_from_specs(specs):
    return [
        nt.Member(name=s.name, image=s.config.get("Image", ""), env=tuple(s.config.get("Env") or []),
                  cmd=tuple(s.config.get("Cmd") or []))
        for s in specs
    ]


def _fields(**over):
    base = {"instance_name": "n8n-1", "port": 5678, "username": "admin", "password": "supersecret",
            "timezone": "UTC", "webhook_url": "", "n8n_version": "2.25.6", "runners_auth_token": "T"}
    base.update(over)
    return base


def test_from_members_recovers_the_default_bundle():
    t = nt.from_members(_members_from_specs(templates._build_n8n(_fields())))
    assert t.mode == "standalone" and t.workers == 0 and t.runners is True
    assert t.database.kind == "private" and t.redis.kind == "none"
    assert t.version == "2.25.6"
    assert t.executions == nt.ExecutionPolicy()


def test_from_members_recovers_queue_mode_and_sqlite():
    t = nt.from_members(_members_from_specs(templates._build_n8n(_fields(workers=3))))
    assert t.mode == "queue" and t.workers == 3 and t.redis.kind == "private" and t.worker_concurrency == 10
    t2 = nt.from_members(_members_from_specs(templates._build_n8n(_fields(database="sqlite"))))
    assert t2.database.kind == "sqlite" and t2.mode == "standalone"


def test_from_members_reads_external_services_and_policy():
    members = [nt.Member(name="n8n", image="n8nio/n8n:2.30.0", env=(
        "EXECUTIONS_MODE=queue", "DB_TYPE=postgresdb", "DB_POSTGRESDB_HOST=rds.internal",
        "DB_POSTGRESDB_PORT=5433", "DB_POSTGRESDB_SSL_ENABLED=true", "QUEUE_BULL_REDIS_HOST=cache.internal",
        "QUEUE_BULL_REDIS_TLS=true", "QUEUE_BULL_REDIS_PREFIX=p", "EXECUTIONS_TIMEOUT=60",
        "N8N_RUNNERS_ENABLED=true", "N8N_DEFAULT_BINARY_DATA_MODE=s3",
    )), nt.Member(name="worker-1", cmd=("worker", "--concurrency=3")),
        nt.Member(name="worker-2", cmd=("worker", "--concurrency=3")), nt.Member(name="webhook-1", cmd=("webhook",))]
    t = nt.from_members(members)
    assert t.database == nt.DatabaseRef(kind="external", host="rds.internal", port=5433, ssl=True)
    assert t.redis.kind == "external" and t.redis.host == "cache.internal" and t.redis.tls and t.redis.prefix == "p"
    assert t.workers == 2 and t.worker_concurrency == 3 and t.webhook_processors == 1
    assert t.executions.timeout == 60 and t.binary_data == "s3" and t.version == "2.30.0"
    assert t.validate() == []


def test_member_from_inspect_and_missing_main():
    m = nt.member_from_inspect({"Name": "/agd-n8n-x-n8n", "Config": {
        "Image": "n8nio/n8n:latest", "Env": ["A=1"], "Cmd": None,
        "Labels": {"ageniusdesk.bundle.member": "n8n"}}})
    assert m == nt.Member(name="n8n", image="n8nio/n8n:latest", env=("A=1",), cmd=())
    with pytest.raises(ValueError):
        nt.from_members([nt.Member(name="worker-1")])
