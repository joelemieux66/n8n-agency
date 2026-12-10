"""Host-side contract for the bundled youtube-research module: manifest shape,
scan outcome, endpoint seeding with per-endpoint timeouts, and the one-time
import of the retired built-in's `research_jobs` rows into the module store."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

from backend.module_registry import load_manifest
from backend.modules._runtime import endpoints
from backend.modules.modules import installer, scanner

MODULES_DIR = Path(__file__).resolve().parents[1] / "modules"
MODULE_DIR = MODULES_DIR / "youtube-research"


@pytest.fixture()
def manifest():
    m = load_manifest(MODULE_DIR)
    assert m is not None
    return m


def test_manifest_declares_both_sidecars_with_timeouts(manifest):
    eps = {e.id: e for e in manifest.capabilities.host.http.endpoints}
    assert set(eps) == {"whisper", "captions"}
    assert eps["whisper"].methods == ["POST"] and eps["whisper"].timeout_s == 1800
    assert eps["captions"].timeout_s == 120
    assert manifest.capabilities.host.assistant is True
    assert "research" in manifest.capabilities.filesystem.write_paths


def test_bundled_listing_and_scan_never_critical():
    rows = {m["id"]: m for m in installer.list_bundled()}
    assert "youtube-research" in rows and rows["youtube-research"]["compatible"] is True
    report = scanner.scan_module(MODULE_DIR, load_manifest(MODULE_DIR))
    assert report.max_severity != "CRITICAL", [f.model_dump() for f in report.findings]


def test_auto_install_seeds_endpoints_pending_with_timeouts(tmp_data_dir):
    assert installer.auto_install_bundled(["youtube-research"]) == ["youtube-research"]
    whisper = endpoints.get("youtube-research", "whisper")
    captions = endpoints.get("youtube-research", "captions")
    assert whisper["status"] == endpoints.STATUS_PENDING and whisper["timeout_s"] == 1800
    assert captions["timeout_s"] == 120 and captions["base_url"] == "http://youtube-transcribe:8095"


# ── legacy research_jobs import ──────────────────────────────────────────────


@pytest.fixture()
def module_store(tmp_path, monkeypatch):
    monkeypatch.delenv("AGD_BRIDGE_URL", raising=False)
    if str(MODULES_DIR) not in sys.path:
        sys.path.insert(0, str(MODULES_DIR))
    store = importlib.import_module("youtube-research.store")
    monkeypatch.setattr(store, "_DB_PATH", tmp_path / "jobs.db")
    monkeypatch.setattr(store, "_ready", False)
    return store


async def test_legacy_rows_import_once_without_artifact_dir(test_db, module_store):
    from backend.db import execute

    await execute(
        "INSERT INTO research_jobs (id, url, video_id, title, channel, engine, engine_used, depth, status, "
        "breakdown_md, artifact_dir, destination) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("legacy1", "https://youtu.be/dQw4w9WgXcQ", "dQw4w9WgXcQ", "Old run", "Chan", "whisper", "whisper",
         "single", "done", "# Breakdown", "/app/research-output/ai/_youtube/chan/x", "ai"),
    )
    jobs = await module_store.list_jobs()
    assert [j["id"] for j in jobs] == ["legacy1"]
    full = await module_store.get("legacy1")
    assert full["breakdown_md"] == "# Breakdown" and full["artifact_dir"] == "" and full["destination"] == "ai"
    assert full["engine_used"] == "whisper" and len(full["created_at"]) == 19

    # A populated store never re-imports, even after the flag resets.
    await module_store.delete("legacy1")
    await module_store.create({"id": "new1", "url": "u", "video_id": "v", "created_at": module_store.now(),
                               "updated_at": module_store.now()})
    module_store._ready = False
    assert [j["id"] for j in await module_store.list_jobs()] == ["new1"]


async def test_legacy_import_is_a_noop_without_rows(test_db, module_store):
    assert await module_store.list_jobs() == []
