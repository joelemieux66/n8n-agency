"""Shared fixtures for AgeniusDesk tests."""

import os
import secrets
import sys
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

# The suite runs edge mode with the gate off. A test that boots the app lifespan needs the opt-out.
os.environ.setdefault("AGD_ALLOW_OPEN_EDGE", "true")
# Cloud mode refuses to start without this. The cloud-mode tests need it.
os.environ.setdefault("AGD_ALLOW_CLOUD_MODE", "true")

# ── Isolated data directory ──────────────────────────────────────────────────

@pytest.fixture()
def tmp_data_dir(tmp_path):
    """Provide a temp directory for data files, patching config module paths."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    config_file = data_dir / "config.json"
    config_file.write_text("{}")
    from backend import config as _config

    _config.set_workspace_cache(None)  # workspace rows are per test database

    # Import modules to ensure they're in sys.modules before patching.
    # The __init__.py re-exports `router`, shadowing the module name,
    # so we must use patch.object on the actual module from sys.modules.
    import backend.modules.admin.router  # noqa
    admin_mod = sys.modules["backend.modules.admin.router"]

    # SECRETS_FILE was moved from admin.router to backend.config during the
    # inline-to-secrets refactor. Patch it there. USERS_FILE still lives on
    # admin.router, and DATA_DIR is imported into that module at import time
    # so it's re-bound on the module even though its source is backend.config.
    with patch("backend.config.DATA_DIR", data_dir), \
         patch("backend.config.CONFIG_FILE", config_file), \
         patch("backend.config.SECRETS_FILE", data_dir / "secrets.json"), \
         patch("backend.config.SECRET_SCOPE_FILE", data_dir / "secret_scope.json"), \
         patch.object(admin_mod, "USERS_FILE", data_dir / "users.json"), \
         patch.object(admin_mod, "DATA_DIR", data_dir):
        yield data_dir
    _config.set_workspace_cache(None)


# -- Database ---------------------------------------------------------------
#
# Postgres-backed. Fixtures live in tests/conftest_db.py; they are re-exported
# here so every test module picks them up without importing anything.

from tests.conftest_db import pg_schema, reset_db_globals, test_db  # noqa: E402,F401

# ── HTTP client ──────────────────────────────────────────────────────────────

@pytest.fixture()
async def client(tmp_data_dir, test_db):  # noqa: F811
    """Async HTTP client wired to the FastAPI app with isolated data."""
    from backend.main import app

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as ac:
        yield ac


@pytest.fixture()
def install_admin_client(client, monkeypatch):
    """An HTTP client authenticated as the installation service principal."""
    from backend.config import settings

    token = secrets.token_urlsafe(32)
    monkeypatch.setattr(settings, "agd_admin_token", token)
    client.headers["Authorization"] = f"Bearer {token}"
    return client


# ── Module runtime paths ─────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def isolate_module_paths(tmp_path, monkeypatch):
    """Point every relative data path the module runtime uses at tmp_path."""
    from backend import module_registry
    from backend.modules import _runtime
    from backend.modules._runtime import endpoints, supervisor
    from backend.modules.modules import installer, static_router
    from backend.modules.notes import storage

    mods = tmp_path / "modules"
    for target in (module_registry, installer, static_router, supervisor, _runtime):
        if hasattr(target, "COMMUNITY_MODULES_DIR"):
            monkeypatch.setattr(target, "COMMUNITY_MODULES_DIR", mods)
    import backend.modules as modules_pkg
    if hasattr(modules_pkg, "COMMUNITY_MODULES_DIR"):
        monkeypatch.setattr(modules_pkg, "COMMUNITY_MODULES_DIR", mods)
    monkeypatch.setattr(installer, "LOCK_FILE", tmp_path / "modules-lock.json")
    monkeypatch.setattr(endpoints, "STORE_FILE", tmp_path / "module-endpoints.json")
    monkeypatch.setattr(supervisor, "RUN_DIR", tmp_path / "run")
    monkeypatch.setattr(supervisor, "PIDFILE", tmp_path / "run" / "workers.json")
    monkeypatch.setattr(storage, "VAULT_DIR", tmp_path / "workspace")
    monkeypatch.setattr(storage, "LEGACY_VAULT_DIR", tmp_path / "notes-legacy")
    yield


@pytest.fixture(autouse=True)
def isolate_registry_files(tmp_path, monkeypatch):
    """Point the registry files a boot imports and renames at tmp_path, never at the checkout's data/."""
    import importlib

    from backend.modules.docker_mgr import hosts
    from backend.modules.k8s_mgr import clusters

    credentials = importlib.import_module("backend.modules.n8n_credentials.router")
    monkeypatch.setattr(hosts, "HOSTS_FILE", tmp_path / "docker_hosts.json")
    monkeypatch.setattr(clusters, "CLUSTERS_FILE", tmp_path / "clusters.json")
    monkeypatch.setattr(credentials, "MIRRORS_FILE", tmp_path / "credential_mirrors.json")
    yield


@pytest.fixture(autouse=True)
def open_ingest(monkeypatch):
    """The suite posts to the webhook and OTLP receivers without a token (AGD_OPEN_INGEST).

    A test of the refusal sets `settings.agd_open_ingest` to False itself.
    """
    from backend.config import settings

    monkeypatch.setattr(settings, "agd_open_ingest", True)


@pytest.fixture(autouse=True)
def agents_on(monkeypatch):
    """The suite calls the agent routes without the langgraph extra installed (AGD_AGENTS_ENABLED=true).

    A test of the switch sets `settings.agd_agents_enabled` itself.
    """
    from backend.config import settings

    monkeypatch.setattr(settings, "agd_agents_enabled", True)


@pytest.fixture(autouse=True)
def reset_n8n_read_cache():
    """The n8n read cache is process-wide; no test may see another test's entries."""
    from backend.modules.n8n_proxy import cache as n8n_cache

    n8n_cache._reset_for_tests()
    yield
    n8n_cache._reset_for_tests()


# ── Sample data ──────────────────────────────────────────────────────────────

@pytest.fixture()
def sample_error():
    """A valid error payload matching ErrorPayload schema."""
    return {
        "workflow_id": "wf_abc123",
        "workflow_name": "Test Workflow",
        "execution_id": "exec_001",
        "node_name": "HTTP Request",
        "error_message": "Connection refused: ECONNREFUSED",
        "error_type": "NodeApiError",
    }


@pytest.fixture()
def sample_instance():
    """A valid n8n instance config."""
    return {
        "id": "inst_test001",
        "name": "test-n8n",
        "url": "http://localhost:5678",
        "api_key": "test-api-key-12345",
        "color": "#ff6d5a",
    }


@pytest.fixture()
def sample_user():
    """A valid user creation payload."""
    return {
        "username": "testadmin",
        "display_name": "Test Admin",
        "role": "admin",
        "password": "secure-password-123",
    }
