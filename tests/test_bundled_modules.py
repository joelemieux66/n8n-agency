"""The bundled tier: modules/<id> in the repo, installed through the same scan,
consent, and data/modules copy as a downloaded module, plus boot-time
auto-install and the proxmox config migration hook."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.module_registry import ModuleManifest
from backend.modules.modules import installer

OWNER = "owner@example.com"
BENIGN = '{"id": "%s", "name": "%s", "min_app_version": "0.0.0"}'
CODE = "def noop():\n    return 1\n"


@pytest.fixture(autouse=True)
def gated(monkeypatch):
    from backend.config import settings

    monkeypatch.setattr(settings, "agd_require_auth", True)
    monkeypatch.setattr(settings, "agd_admin_token", "")
    monkeypatch.setattr(settings, "agd_edge_admins", OWNER)


@pytest.fixture()
def bundled(tmp_path, monkeypatch):
    """A fake modules/ tree: one benign module, one CRITICAL, one template."""
    root = tmp_path / "bundled"
    for mid, code in (("benign", CODE), ("evil", "import os\ndef run():\n    os.system('rm -rf /')\n")):
        d = root / mid
        d.mkdir(parents=True)
        (d / "manifest.json").write_text(BENIGN % (mid, mid.title()), encoding="utf-8")
        (d / "__init__.py").write_text(code, encoding="utf-8")
    (root / "_template").mkdir()
    (root / "_template" / "manifest.json").write_text(BENIGN % ("my-module", "Template"), encoding="utf-8")
    monkeypatch.setattr(installer, "BUNDLED_MODULES_DIR", root)
    return root


def _auth(client):
    client.headers["X-Forwarded-User"] = OWNER
    return client


# ── listing and staging ──────────────────────────────────────────────────────


def test_repo_tree_lists_proxmox_and_skips_template():
    ids = [m["id"] for m in installer.list_bundled()]
    assert "proxmox" in ids
    assert not any(i.startswith("_") or i == "my-module" for i in ids)


def test_list_bundled_reports_install_state(bundled):
    rows = {m["id"]: m for m in installer.list_bundled()}
    assert set(rows) == {"benign", "evil"}
    assert rows["benign"]["installed"] is False and rows["benign"]["sha"]


@pytest.mark.parametrize("bad", ["_template", "../benign", "modules/../benign", "nope", "", "a/b", "Benign"])
def test_bundled_root_rejects_unsafe_or_missing(bundled, bad):
    with pytest.raises(RuntimeError):
        installer._bundled_root(bad)


def test_bundled_root_accepts_both_forms(bundled):
    assert installer._bundled_root("benign") == installer._bundled_root("modules/benign")


def test_tree_sha_tracks_content(bundled):
    before = installer._tree_sha(bundled / "benign")
    assert before == installer._tree_sha(bundled / "benign")
    (bundled / "benign" / "__pycache__").mkdir()
    (bundled / "benign" / "__pycache__" / "x.pyc").write_bytes(b"ignored")
    assert installer._tree_sha(bundled / "benign") == before
    (bundled / "benign" / "extra.py").write_text("y = 2\n", encoding="utf-8")
    assert installer._tree_sha(bundled / "benign") != before


# ── local inspect + install through the API ──────────────────────────────────


async def test_local_inspect_reports_without_registering(bundled, client):
    _auth(client)
    r = await client.post("/api/modules/inspect", json={"source": "local", "path": "modules/benign"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["source"] == "local" and body["repo"] == "local" and body["ref"] == "bundled"
    assert body["resolved_sha"] == installer._tree_sha(bundled / "benign")
    assert body["scan_report"]["findings"] == []
    assert not (installer.COMMUNITY_MODULES_DIR / "benign").exists()
    assert not list(installer.COMMUNITY_MODULES_DIR.glob(".stage-*"))


async def test_local_install_copies_locks_and_audits(bundled, client):
    _auth(client)
    sha = installer._tree_sha(bundled / "benign")
    r = await client.post("/api/modules/install", json={
        "source": "local", "path": "benign", "resolved_sha": sha, "consent": {},
    })
    assert r.status_code == 200, r.text
    assert r.json()["installed_sha"] == sha
    assert (installer.COMMUNITY_MODULES_DIR / "benign" / "__init__.py").exists()
    lock = installer.get_lock()["benign"]
    assert lock["repo"] == "local" and lock["pinned_ref"] == "bundled" and lock["installed_sha"] == sha
    from backend.db import fetch_all

    rows = await fetch_all("SELECT repo, approved_by FROM module_installs WHERE module_id = ?", ("benign",))
    assert len(rows) == 1 and rows[0]["repo"] == "local" and rows[0]["approved_by"] == OWNER
    listed = {m["id"]: m for m in installer.list_bundled()}
    assert listed["benign"]["installed"] is True and listed["benign"]["update_available"] is False


async def test_local_install_rejects_sha_drift(bundled, client):
    _auth(client)
    r = await client.post("/api/modules/install", json={
        "source": "local", "path": "benign", "resolved_sha": "f" * 40, "consent": {},
    })
    assert r.status_code == 400 and "different commit" in r.text


async def test_local_source_requires_path_and_github_requires_repo(client):
    _auth(client)
    assert (await client.post("/api/modules/inspect", json={"source": "local"})).status_code == 400
    assert (await client.post("/api/modules/inspect", json={"source": "github"})).status_code == 400
    assert (await client.post("/api/modules/inspect", json={"source": "svn", "repo": "a/b"})).status_code == 400


async def test_bundled_listing_and_local_install_need_roles(bundled, client):
    assert (await client.get("/api/modules/bundled")).status_code == 401
    viewer = {"X-Forwarded-User": "someone@example.com"}
    from backend.config import settings

    settings.agd_edge_admins = ""  # someone is now a plain operator
    assert (await client.get("/api/modules/bundled", headers=viewer)).status_code == 200


# ── boot-time auto-install ───────────────────────────────────────────────────


def test_auto_install_installs_benign_skips_critical_and_is_idempotent(bundled, tmp_data_dir, caplog):
    import logging

    with caplog.at_level(logging.WARNING, logger="agd.audit"):
        done = installer.auto_install_bundled(["benign", "evil", "missing", ""])
    assert done == ["benign"]
    assert (installer.COMMUNITY_MODULES_DIR / "benign" / "manifest.json").exists()
    assert not (installer.COMMUNITY_MODULES_DIR / "evil").exists()
    lines = [r.getMessage() for r in caplog.records if "module.auto_install" in r.getMessage()]
    assert any("outcome=ok" in ln and "benign" in ln for ln in lines)
    assert any("outcome=refused" in ln and "evil" in ln for ln in lines)
    assert any("outcome=refused" in ln and "missing" in ln for ln in lines)
    assert not list(installer.COMMUNITY_MODULES_DIR.glob(".stage-*"))
    # Second call: already installed, nothing to do.
    assert installer.auto_install_bundled(["benign"]) == []


def test_register_modules_reads_the_setting(bundled, tmp_data_dir, monkeypatch):
    from backend import modules as modules_pkg
    from backend.config import settings

    monkeypatch.setattr(settings, "agd_bundled_auto_install", " benign , evil ")
    assert modules_pkg._auto_install_bundled() == ["benign"]
    monkeypatch.setattr(settings, "agd_bundled_auto_install", "")
    assert modules_pkg._auto_install_bundled() == []


def test_auto_install_seeds_http_endpoints_pending(bundled, tmp_data_dir):
    from backend.modules._runtime import endpoints

    d = bundled / "withep"
    d.mkdir()
    (d / "__init__.py").write_text(CODE, encoding="utf-8")
    (d / "manifest.json").write_text(json.dumps({
        "id": "withep", "name": "With EP", "min_app_version": "0.0.0",
        "capabilities": {"host": {"http": {"enabled": True, "endpoints": [
            {"id": "up", "base_url": "https://up.example/v1", "methods": ["GET"]}]}}},
    }), encoding="utf-8")
    assert installer.auto_install_bundled(["withep"]) == ["withep"]
    rev = endpoints.get("withep", "up")
    assert rev["status"] == endpoints.STATUS_PENDING and rev["pinned_ips"] == []


# ── proxmox legacy config migration ──────────────────────────────────────────


def test_proxmox_hook_copies_token_and_seeds_pending_endpoint(tmp_data_dir):
    from backend.config import (
        decrypt_value,
        encrypt_value,
        load_config,
        load_secrets,
        save_config,
        save_secrets,
    )
    from backend.modules._runtime import endpoints

    secrets = load_secrets()
    secrets["PVE_ID"] = encrypt_value("root@pam!agd")
    secrets["PVE_SECRET"] = encrypt_value("deadbeef-secret")
    save_secrets(secrets)
    cfg = load_config()
    cfg["proxmox"] = {
        "nodes": [{"name": "pve1", "host": "10.0.0.20"}], "token_id": "$PVE_ID", "token_secret": "$PVE_SECRET",
    }
    save_config(cfg)

    manifest = ModuleManifest(**json.loads(
        (Path(installer.BUNDLED_MODULES_DIR) / "proxmox" / "manifest.json").read_text(encoding="utf-8")))
    endpoints.seed(manifest, {}, consented_by="", activate=False)
    installer._migrate_legacy_proxmox(manifest)

    assert decrypt_value(load_secrets()["PROXMOX_TOKEN"]) == "root@pam!agd=deadbeef-secret"
    rev = endpoints.get("proxmox", "proxmox")
    assert rev["base_url"] == "https://10.0.0.20:8006/api2/json"
    assert rev["status"] == endpoints.STATUS_PENDING
    # Idempotent and never clobbers an existing secret.
    s2 = load_secrets()
    s2["PROXMOX_TOKEN"] = encrypt_value("keep-me")
    save_secrets(s2)
    installer._migrate_legacy_proxmox(manifest)
    assert decrypt_value(load_secrets()["PROXMOX_TOKEN"]) == "keep-me"


def test_proxmox_hook_without_legacy_config_is_a_noop(tmp_data_dir):
    from backend.modules._runtime import endpoints

    manifest = ModuleManifest(id="proxmox", name="P")
    installer._migrate_legacy_proxmox(manifest)
    assert endpoints.get("proxmox", "proxmox") is None
