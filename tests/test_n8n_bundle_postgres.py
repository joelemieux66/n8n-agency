"""n8n bundle: Postgres default and queue-mode composition."""

import pytest

from backend.modules.docker_mgr import templates


def build(**overrides):
    fields = {
        "instance_name": "test-1",
        "port": 5678,
        "username": "admin",
        "password": "hunter2hunter2",
        "timezone": "UTC",
        "n8n_version": "2.36.5",
        "runners_auth_token": "tok",
        "db_password": "pgpass",
        "encryption_key": "enc",
    }
    fields.update(overrides)
    return {s.name: s for s in templates._build_n8n(fields)}


def env_of(spec):
    return dict(e.split("=", 1) for e in spec.config["Env"])


def test_postgres_is_the_default():
    specs = build()
    assert "postgres" in specs, "Postgres should not require opting in"
    env = env_of(specs["n8n"])
    assert env["DB_TYPE"] == "postgresdb"
    assert env["DB_POSTGRESDB_HOST"] == "postgres"
    assert env["DB_POSTGRESDB_PORT"] == "5432"


def test_postgres_credentials_match_between_n8n_and_the_database():
    specs = build()
    n8n, pg = env_of(specs["n8n"]), env_of(specs["postgres"])
    assert n8n["DB_POSTGRESDB_USER"] == pg["POSTGRES_USER"]
    assert n8n["DB_POSTGRESDB_PASSWORD"] == pg["POSTGRES_PASSWORD"]
    assert n8n["DB_POSTGRESDB_DATABASE"] == pg["POSTGRES_DB"]


def test_postgres_port_is_never_published():
    pg = build()["postgres"]
    assert "PortBindings" not in pg.config["HostConfig"]


def test_n8n_waits_for_the_database():
    assert build()["n8n"].depends_on == ["postgres"]


def test_sqlite_opt_out_drops_the_database_container():
    specs = build(database="sqlite")
    assert "postgres" not in specs
    assert "DB_TYPE" not in env_of(specs["n8n"])


def test_no_workers_means_no_queue_mode():
    specs = build()
    assert "redis" not in specs
    assert not [n for n in specs if n.startswith("worker-")]
    assert "EXECUTIONS_MODE" not in env_of(specs["n8n"])


def test_workers_enable_queue_mode_with_redis():
    specs = build(workers=3)
    assert "redis" in specs
    assert sorted(n for n in specs if n.startswith("worker-")) == [
        "worker-1", "worker-2", "worker-3",
    ]
    env = env_of(specs["n8n"])
    assert env["EXECUTIONS_MODE"] == "queue"
    assert env["QUEUE_BULL_REDIS_HOST"] == "redis"


def test_workers_share_the_encryption_key_and_database():
    """A worker with a different key silently fails to decrypt credentials."""
    specs = build(workers=2)
    main = env_of(specs["n8n"])
    for name in ("worker-1", "worker-2"):
        w = env_of(specs[name])
        assert w["N8N_ENCRYPTION_KEY"] == main["N8N_ENCRYPTION_KEY"]
        assert w["DB_POSTGRESDB_PASSWORD"] == main["DB_POSTGRESDB_PASSWORD"]
        assert w["QUEUE_BULL_REDIS_HOST"] == main["QUEUE_BULL_REDIS_HOST"]


def test_workers_run_the_worker_command_on_the_pinned_version():
    specs = build(workers=1)
    w = specs["worker-1"]
    assert w.config["Cmd"] == ["worker"]
    assert w.config["Image"] == "n8nio/n8n:2.36.5"


def test_workers_are_never_published():
    for spec in build(workers=2).values():
        if spec.name.startswith("worker-") or spec.name == "redis":
            assert "PortBindings" not in spec.config["HostConfig"]


def test_queue_mode_on_sqlite_is_refused():
    with pytest.raises(ValueError, match="queue mode needs Postgres"):
        build(database="sqlite", workers=2)


def test_only_n8n_is_primary():
    specs = build(workers=2)
    assert [n for n, s in specs.items() if s.role == "primary"] == ["n8n"]
