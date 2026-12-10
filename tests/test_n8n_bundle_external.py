"""n8n bundle with external Postgres and Redis, and $ref secrets resolved at build
time (spec 2026-09-07, phase 2)."""

from __future__ import annotations

import pytest

from backend import config as cfg
from backend import n8n_topology as nt
from backend.modules.docker_mgr import bundle as bundle_mod
from backend.modules.docker_mgr import templates


@pytest.fixture(autouse=True)
def _no_disk(monkeypatch):
    monkeypatch.setattr(templates.template_state, "update_field", lambda *a, **k: None)
    monkeypatch.setattr(templates.template_state, "load", lambda *a, **k: {})


def build(**over):
    f = {"instance_name": "x-1", "port": 5678, "username": "admin", "password": "hunter2hunter2",
         "timezone": "UTC", "n8n_version": "2.36.5", "runners_auth_token": "tok",
         "db_password": "pgpass", "encryption_key": "enc"}
    f.update(over)
    return {s.name: s for s in templates._build_n8n(f)}


def env_of(spec):
    return dict(e.split("=", 1) for e in spec.config["Env"])


EXTERNAL_DB = dict(database="external", db_host="rds.internal", db_port=5433, db_name="client_a",
                   db_user="n8n_a", db_password_ref="$CLIENT_A_PG", db_schema="n8n", db_ssl="true",
                   db_ssl_reject_unauthorized="false")


def test_external_postgres_drops_the_container_and_maps_the_env(tmp_data_dir):
    cfg.set_secret("CLIENT_A_PG", "rds-pw")
    by = build(**EXTERNAL_DB)
    assert "postgres" not in by and by["n8n"].depends_on == []
    env = env_of(by["n8n"])
    assert env["DB_POSTGRESDB_HOST"] == "rds.internal" and env["DB_POSTGRESDB_PORT"] == "5433"
    assert env["DB_POSTGRESDB_DATABASE"] == "client_a" and env["DB_POSTGRESDB_USER"] == "n8n_a"
    assert env["DB_POSTGRESDB_PASSWORD"] == "rds-pw" and env["DB_POSTGRESDB_SCHEMA"] == "n8n"
    assert env["DB_POSTGRESDB_SSL_ENABLED"] == "true" and env["DB_POSTGRESDB_SSL_REJECT_UNAUTHORIZED"] == "false"
    bundle_mod.validate_bundle(bundle_mod.normalise_build_result(list(by.values()), fallback_name="x-1"))


def test_external_postgres_needs_a_host():
    with pytest.raises(ValueError, match="external database needs a host"):
        build(database="external", db_host="")
    with pytest.raises(ValueError, match="database must be"):
        build(database="mysql")


def test_external_redis_in_queue_mode(tmp_data_dir):
    cfg.set_secret("CACHE_PW", "redis-pw")
    by = build(workers=2, redis="external", redis_host="cache.internal", redis_port=6380,
               redis_password_ref="$CACHE_PW", redis_prefix="client-a", redis_tls="true")
    assert "redis" not in by
    assert by["n8n"].depends_on == ["postgres"]
    assert by["worker-1"].depends_on == ["n8n"]
    for name in ("n8n", "worker-1", "worker-2"):
        env = env_of(by[name])
        assert env["QUEUE_BULL_REDIS_HOST"] == "cache.internal" and env["QUEUE_BULL_REDIS_PORT"] == "6380"
        assert env["QUEUE_BULL_REDIS_PASSWORD"] == "redis-pw" and env["QUEUE_BULL_REDIS_PREFIX"] == "client-a"
        assert env["QUEUE_BULL_REDIS_TLS"] == "true"
    with pytest.raises(ValueError, match="external redis needs a host"):
        build(workers=1, redis="external", redis_host="")
    # The redis selector is ignored without workers.
    assert "redis" not in build(redis="external") and "EXECUTIONS_MODE" not in env_of(build(redis="external")["n8n"])


def test_external_both_is_a_fully_external_topology(tmp_data_dir):
    cfg.set_secret("CLIENT_A_PG", "p")
    cfg.set_secret("CACHE_PW", "r")
    by = build(workers=1, redis="external", redis_host="cache", redis_password_ref="$CACHE_PW", **EXTERNAL_DB)
    assert set(by) == {"n8n", "runners", "worker-1", "runners-worker-1"}
    members = [nt.Member(name=s.name, image=s.config.get("Image", ""), env=tuple(s.config.get("Env") or []),
                         cmd=tuple(s.config.get("Cmd") or [])) for s in by.values()]
    t = nt.from_members(members)
    assert t.database == nt.DatabaseRef(kind="external", host="rds.internal", port=5433, name="client_a",
                                        user="n8n_a", schema="n8n", ssl=True, ssl_reject_unauthorized=False)
    assert t.redis.kind == "external" and t.redis.host == "cache" and t.summary().endswith("redis (external)")
    # Refs never leak into the topology; the env carries resolved values only.
    assert "$" not in " ".join(by["n8n"].config["Env"])


def test_refs_from_the_store_resolve_at_build_time(tmp_data_dir):
    cfg.set_secret("N8N_X_1_ENCRYPTION_KEY", "the-key")
    cfg.set_secret("N8N_X_1_DB_PASSWORD", "the-pw")
    cfg.set_secret("N8N_X_1_RUNNERS_TOKEN", "the-token")
    by = build(encryption_key="$N8N_X_1_ENCRYPTION_KEY", db_password="$N8N_X_1_DB_PASSWORD",
               runners_auth_token="$N8N_X_1_RUNNERS_TOKEN")
    env = env_of(by["n8n"])
    assert env["N8N_ENCRYPTION_KEY"] == "the-key" and env["DB_POSTGRESDB_PASSWORD"] == "the-pw"
    assert env["N8N_RUNNERS_AUTH_TOKEN"] == "the-token"
    assert "N8N_RUNNERS_AUTH_TOKEN=the-token" in by["runners"].config["Env"]
    assert env_of(by["postgres"])["POSTGRES_PASSWORD"] == "the-pw"


def test_refs_are_never_written_to_template_state(monkeypatch, tmp_data_dir):
    cfg.set_secret("N8N_X_1_ENCRYPTION_KEY", "k")
    cfg.set_secret("N8N_X_1_DB_PASSWORD", "p")
    written = []
    monkeypatch.setattr(templates.template_state, "update_field", lambda t, i, k, v: written.append((k, v)))
    build(encryption_key="$N8N_X_1_ENCRYPTION_KEY", db_password="$N8N_X_1_DB_PASSWORD")
    assert [k for k, _ in written] == ["pg_image"]
    # Raw values on a direct call still persist (the pre-store path).
    written.clear()
    build(encryption_key="raw-key", db_password="raw-pw")
    assert dict(written) == {"encryption_key": "raw-key", "db_password": "raw-pw", "pg_image": "postgres:18"}


def test_form_fields_are_conditional():
    j = {x["id"]: x for x in templates.as_json()}["n8n"]
    by_id = {f["id"]: f for f in j["fields"]}
    assert by_id["database"]["options"] == ["postgres", "sqlite", "external"]
    assert by_id["db_host"]["show_when"] == {"database": "external"} and by_id["db_host"]["group"] == "database"
    assert by_id["db_password_ref"]["type"] == "secret"
    assert by_id["redis_host"]["show_when"] == {"redis": "external"}
    assert by_id["workers"]["show_when"] == {}
    assert all(not by_id[k]["required"] for k in by_id if by_id[k]["show_when"])


def test_config_store_helpers(tmp_data_dir):
    assert not cfg.has_secret("PH2_X")
    assert cfg.set_secret("PH2_X", "v") == "$PH2_X" and cfg.has_secret("PH2_X")
    assert cfg.resolve_ref("$PH2_X") == "v" and cfg.resolve_ref("plain") == "plain" and cfg.resolve_ref("$") == "$"
