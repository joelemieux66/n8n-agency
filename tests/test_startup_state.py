"""Start-up state: the per-subsystem record, GET /readyz, and the subsystems that abort start-up."""

import pytest

from backend import startup_state
from backend.config import settings


@pytest.fixture(autouse=True)
def _clean_state():
    startup_state.reset()
    yield
    startup_state.reset()


def test_snapshot_reports_starting_ok_degraded_and_not_ready():
    assert startup_state.snapshot()["status"] == "starting"
    startup_state.ok("database")
    startup_state.ok("scheduler")
    startup_state.complete()
    assert startup_state.snapshot() == {"status": "ok", "failed": [],
                                        "critical": ["database", "state_store", "auth_bootstrap"],
                                        "subsystems": {"database": "ok", "scheduler": "ok"}}
    startup_state.failed("scheduler", RuntimeError("secret detail"))
    snap = startup_state.snapshot()
    assert (snap["status"], snap["failed"], snap["subsystems"]["scheduler"]) == ("degraded", ["scheduler"], "failed")
    assert "secret detail" not in str(snap)
    startup_state.failed("database")
    assert startup_state.snapshot()["status"] == "not_ready"


def test_auth_bootstrap_failures_names_the_required_steps():
    done = {"org": "default", "workspaces": {"imported": 0}, "users": {"imported": 0}, "api_keys": 0,
            "edge_admins": 0, "stale_signups": 0}
    assert startup_state.auth_bootstrap_failures(done) == []
    assert startup_state.auth_bootstrap_failures({**done, "stale_signups": None}) == []
    assert startup_state.auth_bootstrap_failures({**done, "users": None}) == ["users"]
    no_org = {k: v for k, v in done.items() if k != "org"}
    assert startup_state.auth_bootstrap_failures(no_org) == ["org"]
    assert startup_state.auth_bootstrap_failures(None) == list(startup_state.AUTH_REQUIRED_STEPS)


async def test_readyz_is_503_until_startup_finishes(client):
    r = await client.get("/readyz")
    assert r.status_code == 503 and r.json()["status"] == "starting"


async def test_readyz_reports_ok_then_degraded_with_200(client):
    startup_state.ok("database")
    startup_state.ok("auth_bootstrap")
    startup_state.complete()
    r = await client.get("/readyz")
    assert r.status_code == 200 and r.json()["status"] == "ok"
    startup_state.failed("scheduler", RuntimeError("boom"))
    r = await client.get("/readyz")
    assert r.status_code == 200
    assert (r.json()["status"], r.json()["failed"]) == ("degraded", ["scheduler"])
    assert "boom" not in r.text


async def test_readyz_is_503_when_the_database_stops_answering(client, monkeypatch):
    from backend import main

    startup_state.ok("database")
    startup_state.complete()

    async def down():
        raise OSError("connection refused")

    monkeypatch.setattr(main, "get_db", down)
    r = await client.get("/readyz")
    assert r.status_code == 503
    assert (r.json()["status"], r.json()["subsystems"]["database"]) == ("not_ready", "failed")


async def test_readyz_needs_no_session(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_auth_mode", "local")
    monkeypatch.setattr(settings, "agd_require_auth", True)
    startup_state.complete()
    assert (await client.get("/api/status")).status_code == 401
    assert (await client.get("/readyz")).status_code == 200


async def test_lifespan_refuses_to_start_when_auth_bootstrap_does_not_finish(test_db, monkeypatch):
    from backend import main
    from backend.auth import bootstrap

    async def partial(db):
        return {"org": "default", "workspaces": {}, "users": None, "api_keys": 0, "edge_admins": 0,
                "stale_signups": 0}

    monkeypatch.setattr(bootstrap, "bootstrap", partial)
    with pytest.raises(RuntimeError, match="auth bootstrap steps did not finish: users"):
        async with main.lifespan(main.app):
            pytest.fail("the app started with a failed auth bootstrap")
    snap = startup_state.snapshot()
    assert snap["subsystems"] == {"database": "ok", "state_store": "ok", "auth_bootstrap": "failed"}
    assert snap["status"] == "starting"


async def test_lifespan_refuses_to_start_without_a_database(monkeypatch):
    from backend import main

    async def down():
        raise OSError("connection refused")

    monkeypatch.setattr(main, "get_db", down)
    with pytest.raises(OSError):
        async with main.lifespan(main.app):
            pytest.fail("the app started without a database")
    assert startup_state.snapshot()["subsystems"] == {"database": "failed"}


@pytest.fixture
def full_lifespan(monkeypatch):
    """Let a test run the whole lifespan: no outbound fetches, a fresh MCP session manager, and no
    shutdown of a module bridge another test started on its own event loop."""
    from fastapi import FastAPI

    from backend.modules._runtime import bridge
    from backend.modules.dashboard_mcp.server import mount_on

    async def not_ours():
        return None

    monkeypatch.setenv("AGD_PRICEBOOK_DISABLE_REFRESH", "1")
    monkeypatch.setenv("AGD_LIFECYCLE_DISABLE_FETCH", "1")
    monkeypatch.setattr(bridge, "stop_bridge", not_ours)
    # An MCP session manager starts once, so each lifespan run gets a new one.
    mount_on(FastAPI())


@pytest.mark.parametrize("mode,warns", [("edge", True), ("local", False), ("cloud", False)])
async def test_open_edge_warning_prints_in_edge_mode_only(test_db, monkeypatch, full_lifespan, mode, warns):
    from backend import main, startup_checks

    monkeypatch.setattr(settings, "agd_auth_mode", mode)
    monkeypatch.setattr(settings, "agd_require_auth", False)
    monkeypatch.setattr(settings, "agd_allow_open_edge", True)
    monkeypatch.setenv("SECRET_KEY", "x" * 44)
    # Recorded on the logger itself: other tests leave the logging tree in different states.
    warned: list[str] = []
    monkeypatch.setattr(startup_checks.logger, "warning", lambda msg, *a, **k: warned.append(str(msg)))
    async with main.lifespan(main.app):
        pass
    assert any("AGD_REQUIRE_AUTH off" in m for m in warned) is warns


async def test_lifespan_keeps_an_optional_subsystem_failure_soft(test_db, monkeypatch, full_lifespan):
    import importlib

    from backend import main

    # The package attribute `router` is the APIRouter, so fetch the module by name.
    notifications_router = importlib.import_module("backend.modules.notifications.router")

    async def broken():
        raise RuntimeError("routes table unreadable")

    monkeypatch.setattr(notifications_router, "init_routes", broken)
    async with main.lifespan(main.app):
        snap = startup_state.snapshot()
        assert snap["status"] == "degraded" and snap["failed"] == ["notification_routes"]
        assert snap["subsystems"]["database"] == "ok" and snap["subsystems"]["auth_bootstrap"] == "ok"


# ── State stores at boot (issue #30) ──────────────────────────────────────────


async def test_lifespan_imports_config_json_once_and_serves_it_from_postgres(
        test_db, tmp_data_dir, monkeypatch, full_lifespan):
    import json

    from backend import config, main

    monkeypatch.setenv("SECRET_KEY", "x" * 44)
    path = tmp_data_dir / "config.json"
    path.write_text(json.dumps({"instances": [{"id": "a", "name": "A", "url": "http://a.test", "api_key": "$A_KEY"}],
                                "active_instance": "a", "theme": "n8n-light"}))
    async with main.lifespan(main.app):
        assert startup_state.snapshot()["subsystems"]["state_store"] == "ok"
        assert [i["id"] for i in config.get_instances()] == ["a"]
        assert config.get_active_theme() == "n8n-light"
        rows = await test_db.fetch("SELECT key FROM n8n_instances")
        assert [r["key"] for r in rows] == ["a"]
    assert not path.exists()
    assert len([p for p in tmp_data_dir.iterdir() if p.name.startswith("config.json.imported-")]) == 1


async def test_lifespan_refuses_to_start_on_an_unreadable_config_json(test_db, tmp_data_dir, monkeypatch):
    from backend import main

    path = tmp_data_dir / "config.json"
    path.write_text("{not json")
    with pytest.raises(ValueError):
        async with main.lifespan(main.app):
            pytest.fail("the app started with a config.json it could not import")
    assert path.read_text() == "{not json"
    snap = startup_state.snapshot()
    assert snap["subsystems"] == {"database": "ok", "state_store": "failed"}
    assert await test_db.fetch("SELECT 1 FROM n8n_instances") == []
