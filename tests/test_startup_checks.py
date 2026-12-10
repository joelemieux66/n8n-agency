"""Startup checks (backend/startup_checks.py): refusals and warnings for unsafe configuration."""

from __future__ import annotations

import logging

import pytest

from backend import startup_checks
from backend.auth import mode
from backend.config import settings


@pytest.fixture()
def auth_mode(monkeypatch):
    def _set(value: str) -> None:
        mode.reset_warnings()
        monkeypatch.setattr(settings, "agd_auth_mode", value)

    return _set


# ── SECRET_KEY (issue #23) ────────────────────────────────────────────────────


@pytest.mark.parametrize("value", ["", "edge", "local"])
def test_file_key_warns_outside_cloud_mode(auth_mode, monkeypatch, caplog, value):
    auth_mode(value)
    monkeypatch.delenv("SECRET_KEY", raising=False)
    with caplog.at_level(logging.WARNING, logger="backend.startup_checks"):
        startup_checks.check_secret_key()
    assert any("SECRET_KEY IS NOT SET IN THE ENVIRONMENT" in r.getMessage() for r in caplog.records)


def test_cloud_mode_refuses_the_file_key(auth_mode, monkeypatch):
    auth_mode("cloud")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    with pytest.raises(startup_checks.StartupRefused, match="SECRET_KEY"):
        startup_checks.check_secret_key()


def test_cloud_mode_refuses_an_empty_key(auth_mode, monkeypatch):
    auth_mode("cloud")
    monkeypatch.setenv("SECRET_KEY", "")
    with pytest.raises(startup_checks.StartupRefused):
        startup_checks.check_secret_key()


@pytest.mark.parametrize("value", ["", "edge", "local", "cloud"])
def test_env_key_passes_without_a_warning(auth_mode, monkeypatch, caplog, value):
    auth_mode(value)
    monkeypatch.setenv("SECRET_KEY", "from-the-environment")
    with caplog.at_level(logging.WARNING, logger="backend.startup_checks"):
        startup_checks.check_secret_key()
    assert not caplog.records


async def test_lifespan_stops_before_the_database_on_a_refusal(auth_mode, monkeypatch):
    from backend import main

    auth_mode("cloud")
    monkeypatch.delenv("SECRET_KEY", raising=False)

    async def _no_db():
        raise AssertionError("the database was opened after a refusal")

    monkeypatch.setattr(main, "get_db", _no_db)
    with pytest.raises(startup_checks.StartupRefused):
        async with main.lifespan(main.app):
            pass


# ── cloud mode (issue #41) ────────────────────────────────────────────────────


def test_cloud_mode_refuses_to_start_without_the_escape_hatch(auth_mode, monkeypatch):
    auth_mode("cloud")
    monkeypatch.setattr(settings, "agd_allow_cloud_mode", False)
    with pytest.raises(startup_checks.StartupRefused) as refused:
        startup_checks.check_cloud_mode()
    message = str(refused.value)
    assert "AGD_AUTH_MODE=cloud is not supported in this release" in message
    assert "AGD_ALLOW_CLOUD_MODE" in message and "AGD_AUTH_MODE=local" in message


def test_the_escape_hatch_starts_cloud_mode_with_a_warning(auth_mode, monkeypatch, caplog):
    auth_mode("cloud")
    monkeypatch.setattr(settings, "agd_allow_cloud_mode", True)
    with caplog.at_level(logging.WARNING, logger="backend.startup_checks"):
        startup_checks.check_cloud_mode()
    assert any("not supported in this release" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("value", ["", "edge", "local", "not-a-mode"])
@pytest.mark.parametrize("allowed", [False, True])
def test_other_modes_ignore_the_cloud_escape_hatch(auth_mode, monkeypatch, caplog, value, allowed):
    auth_mode(value)
    monkeypatch.setattr(settings, "agd_allow_cloud_mode", allowed)
    with caplog.at_level(logging.WARNING, logger="backend.startup_checks"):
        startup_checks.check_cloud_mode()
    assert not [r for r in caplog.records if r.name == "backend.startup_checks"]


def test_the_cloud_escape_hatch_is_off_by_default():
    from backend.config import Settings

    assert Settings.model_fields["agd_allow_cloud_mode"].default is False


def test_run_refuses_cloud_mode_before_it_asks_for_a_secret_key(auth_mode, monkeypatch):
    auth_mode("cloud")
    monkeypatch.setattr(settings, "agd_allow_cloud_mode", False)
    monkeypatch.delenv("SECRET_KEY", raising=False)
    with pytest.raises(startup_checks.StartupRefused, match="not supported in this release"):
        startup_checks.run()


async def test_lifespan_refuses_cloud_mode(auth_mode, monkeypatch):
    from backend import main

    auth_mode("cloud")
    monkeypatch.setattr(settings, "agd_allow_cloud_mode", False)
    monkeypatch.setenv("SECRET_KEY", "from-the-environment")

    async def _no_db():
        raise AssertionError("the database was opened after a refusal")

    monkeypatch.setattr(main, "get_db", _no_db)
    with pytest.raises(startup_checks.StartupRefused, match="AGD_ALLOW_CLOUD_MODE"):
        async with main.lifespan(main.app):
            pass


# ── open edge mode (issue #15) ────────────────────────────────────────────────


@pytest.mark.parametrize("value", ["", "edge", "not-a-mode"])
def test_edge_mode_with_the_gate_off_refuses_to_start(auth_mode, monkeypatch, value):
    auth_mode(value)
    monkeypatch.setattr(settings, "agd_require_auth", False)
    monkeypatch.setattr(settings, "agd_allow_open_edge", False)
    with pytest.raises(startup_checks.StartupRefused, match="AGD_ALLOW_OPEN_EDGE"):
        startup_checks.check_open_edge()


def test_the_opt_out_starts_an_open_edge_install_with_a_warning(auth_mode, monkeypatch, caplog):
    auth_mode("edge")
    monkeypatch.setattr(settings, "agd_require_auth", False)
    monkeypatch.setattr(settings, "agd_allow_open_edge", True)
    with caplog.at_level(logging.WARNING, logger="backend.startup_checks"):
        startup_checks.check_open_edge()
    assert any("AGD_ALLOW_OPEN_EDGE is on" in r.getMessage() for r in caplog.records)


def test_the_gate_on_needs_no_opt_out(auth_mode, monkeypatch, caplog):
    auth_mode("edge")
    monkeypatch.setattr(settings, "agd_require_auth", True)
    monkeypatch.setattr(settings, "agd_allow_open_edge", False)
    with caplog.at_level(logging.WARNING, logger="backend.startup_checks"):
        startup_checks.check_open_edge()
    assert not caplog.records


@pytest.mark.parametrize("value", ["local", "cloud"])
def test_accounts_modes_need_no_opt_out(auth_mode, monkeypatch, value):
    auth_mode(value)
    monkeypatch.setattr(settings, "agd_require_auth", False)
    monkeypatch.setattr(settings, "agd_allow_open_edge", False)
    startup_checks.check_open_edge()


async def test_lifespan_refuses_an_open_edge_install(auth_mode, monkeypatch):
    from backend import main

    auth_mode("edge")
    monkeypatch.setattr(settings, "agd_require_auth", False)
    monkeypatch.setattr(settings, "agd_allow_open_edge", False)
    monkeypatch.setenv("SECRET_KEY", "from-the-environment")

    async def _no_db():
        raise AssertionError("the database was opened after a refusal")

    monkeypatch.setattr(main, "get_db", _no_db)
    with pytest.raises(startup_checks.StartupRefused):
        async with main.lifespan(main.app):
            pass


def test_the_opt_out_does_not_make_the_caller_an_installation_admin(auth_mode, monkeypatch):
    """Open edge mode: every caller is an operator, installation administration still needs the bearer."""
    from starlette.requests import Request

    from backend import roles

    auth_mode("edge")
    monkeypatch.setattr(settings, "agd_require_auth", False)
    monkeypatch.setattr(settings, "agd_allow_open_edge", True)
    monkeypatch.setattr(settings, "agd_admin_token", "s3cr3t-admin")
    monkeypatch.setattr(settings, "agd_edge_admins", "boss@example.com")

    def req(headers: dict) -> Request:
        raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
        return Request({"type": "http", "method": "GET", "path": "/api/status", "headers": raw,
                        "query_string": b"", "client": ("127.0.0.1", 1)})

    assert roles.resolve_role(req({})) == "operator"
    assert roles.is_install_admin(req({})) is False
    assert roles.is_install_admin(req({"X-Forwarded-User": "boss@example.com"})) is False
    assert roles.is_install_admin(req({"Authorization": "Bearer s3cr3t-admin"})) is True


# ── data directory ownership (issue #18) ──────────────────────────────────────


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    """A data directory holding the key and the two stores, wired into the check."""
    d = tmp_path / "data"
    d.mkdir()
    for name in (".secret_key", "config.json", "secrets.json"):
        (d / name).write_text("x")
    monkeypatch.setattr(startup_checks, "DATA_DIR", d)
    monkeypatch.setattr(startup_checks, "SECRET_KEY_FILE", d / ".secret_key")
    monkeypatch.setattr(startup_checks, "CONFIG_FILE", d / "config.json")
    monkeypatch.setattr(startup_checks, "SECRETS_FILE", d / "secrets.json")
    return d


def _deny(monkeypatch, *denied):
    """os.access answers False for the named paths, as it does for files another user owns."""
    names = {str(p) for p in denied}
    monkeypatch.setattr(startup_checks.os, "access", lambda path, _mode: str(path) not in names)


def test_data_the_process_owns_passes(data_dir):
    startup_checks.check_data_dir()


def test_a_missing_data_directory_passes(tmp_path, monkeypatch):
    monkeypatch.setattr(startup_checks, "DATA_DIR", tmp_path / "absent")
    startup_checks.check_data_dir()


def test_a_data_directory_another_user_owns_is_refused(data_dir, monkeypatch):
    _deny(monkeypatch, data_dir)
    with pytest.raises(startup_checks.StartupRefused, match="chown -R 10001:10001 /app/data") as refused:
        startup_checks.check_data_dir()
    assert str(data_dir) in str(refused.value) and "AGD_UID=0" in str(refused.value)


def test_an_unreadable_key_file_is_refused(data_dir, monkeypatch):
    _deny(monkeypatch, data_dir / ".secret_key")
    with pytest.raises(startup_checks.StartupRefused, match=r"\.secret_key"):
        startup_checks.check_data_dir()


def test_the_data_check_runs_first(data_dir, monkeypatch):
    """A refusal here must come before anything reads or generates the key."""
    _deny(monkeypatch, data_dir)
    monkeypatch.setattr(startup_checks, "check_secret_key", lambda: pytest.fail("the key check ran"))
    monkeypatch.setattr(startup_checks, "check_open_edge", lambda: pytest.fail("the edge check ran"))
    with pytest.raises(startup_checks.StartupRefused):
        startup_checks.run()


def test_an_unreachable_engine_socket_warns_with_the_group(tmp_path, monkeypatch, caplog):
    sock = tmp_path / "docker.sock"
    sock.write_text("")
    monkeypatch.setattr(startup_checks, "ENGINE_SOCKET", str(sock))
    monkeypatch.setattr(startup_checks.os, "access", lambda _path, _mode: False)
    with caplog.at_level(logging.WARNING, logger="backend.startup_checks"):
        startup_checks.check_engine_socket()
    assert any("DOCKER_GID=" in r.getMessage() for r in caplog.records)


def test_no_socket_or_a_reachable_one_is_silent(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(startup_checks, "ENGINE_SOCKET", str(tmp_path / "absent.sock"))
    with caplog.at_level(logging.WARNING, logger="backend.startup_checks"):
        startup_checks.check_engine_socket()
        sock = tmp_path / "docker.sock"
        sock.write_text("")
        monkeypatch.setattr(startup_checks, "ENGINE_SOCKET", str(sock))
        startup_checks.check_engine_socket()
    assert not caplog.records
