"""The small registries as rows in Postgres: Docker hosts, clusters, module endpoints, credential mirrors
(issue #30). Plus the files that stay files and are now written atomically."""

import json
import stat

import pytest

from backend import state_store
from backend.modules._runtime import endpoints
from backend.modules.docker_mgr import hosts, template_state
from backend.modules.k8s_mgr import clusters

HOST = {"name": "Build box", "kind": "ssh", "url": "ssh://deploy@build.example.test", "ssh_key_ref": "$BUILD_KEY"}
CLUSTER = {"name": "Lab", "kubeconfig_ref": "$LAB_KUBECONFIG"}


@pytest.fixture()
def registry_files(tmp_path, monkeypatch):
    """Point every registry file at tmp_path, so nothing here reads the repo's data directory."""
    import importlib

    creds = importlib.import_module("backend.modules.n8n_credentials.router")
    monkeypatch.setattr(hosts, "HOSTS_FILE", tmp_path / "docker_hosts.json")
    monkeypatch.setattr(clusters, "CLUSTERS_FILE", tmp_path / "clusters.json")
    monkeypatch.setattr(creds, "MIRRORS_FILE", tmp_path / "credential_mirrors.json")
    monkeypatch.setattr(template_state, "STATE_DIR", tmp_path / "template_state")
    return tmp_path, creds


async def _rows(db, table):
    return {r["key"]: json.loads(r["value_json"]) for r in await db.fetch(
        f"SELECT key, value_json FROM {table} ORDER BY pos")}


# ── Docker hosts ──────────────────────────────────────────────────────────────


async def test_a_docker_host_is_one_row(test_db, registry_files):
    h = hosts.add_host(dict(HOST))
    other = hosts.add_host({**HOST, "name": "Edge box", "url": "ssh://deploy@edge.example.test"})
    assert set(await _rows(test_db, "docker_hosts")) == {h.id, other.id} == {"build-box", "edge-box"}
    with pytest.raises(ValueError, match="already exists"):
        hosts.add_host({**HOST, "id": h.id})
    assert hosts.update_host(h.id, {"notes": "rack 2"}).notes == "rack 2"
    with pytest.raises(ValueError):
        hosts.update_host(h.id, {"ssh_key_ref": "not-a-ref"})
    with pytest.raises(KeyError):
        hosts.update_host("nope", {"notes": "x"})
    assert hosts.archive_host(other.id) is True and hosts.archive_host(other.id) is False
    rows = await _rows(test_db, "docker_hosts")
    assert (rows[h.id]["notes"], rows[h.id]["ssh_key_ref"]) == ("rack 2", "$BUILD_KEY")
    assert rows[other.id]["archived"] is True
    assert [x.id for x in hosts.list_hosts()] == [h.id]
    assert not (registry_files[0] / "docker_hosts.json").exists()


async def test_host_edits_from_two_processes_both_survive(test_db, registry_files):
    h = hosts.add_host(dict(HOST))
    other = state_store.RowStore("docker_hosts", "docker_hosts", file=hosts._store._file)
    try:
        assert other.get(h.id)["notes"] == ""
        other.mutate(h.id, lambda row: {**row, "public_host": "build.example.test"})
        # This process has not seen that write yet; its own edit must not undo it.
        hosts.update_host(h.id, {"notes": "rack 2"})
        got = hosts.get_host(h.id)
        assert (got.notes, got.public_host) == ("rack 2", "build.example.test")
    finally:
        other.unregister()


# ── Kubernetes clusters ───────────────────────────────────────────────────────


async def test_a_cluster_is_one_row(test_db, registry_files):
    c = clusters.add_cluster(dict(CLUSTER))
    assert set(await _rows(test_db, "k8s_clusters")) == {"lab"}
    with pytest.raises(ValueError, match="already exists"):
        clusters.add_cluster({**CLUSTER, "id": c.id})
    assert clusters.update_cluster(c.id, {"ingress_class": "nginx", "archived": True}).ingress_class == "nginx"
    with pytest.raises(ValueError):
        clusters.update_cluster(c.id, {"auth": "nope"})
    assert clusters.get_cluster(c.id).archived is False
    assert clusters.archive_cluster(c.id) is True and clusters.archive_cluster(c.id) is False
    with pytest.raises(KeyError):
        clusters.update_cluster(c.id, {"notes": "archived clusters are not edited"})
    assert clusters.list_clusters() == []
    assert (await _rows(test_db, "k8s_clusters"))["lab"]["archived"] is True
    assert clusters.mint_id("Lab") != "lab"


# ── Module endpoints ──────────────────────────────────────────────────────────


async def test_module_endpoints_are_one_row_per_endpoint(test_db):
    first, second = endpoints._load(), endpoints._load()
    first.setdefault("mod-a", {})["api"] = {"base_url": "https://a.example.test", "revision": 1}
    second.setdefault("mod-a", {})["feed"] = {"base_url": "https://feed.example.test", "revision": 1}
    second.setdefault("mod-b", {})["api"] = {"base_url": "https://b.example.test", "revision": 1}
    endpoints._save(first)
    endpoints._save(second)
    assert set(await _rows(test_db, "module_endpoints")) == {"mod-a/api", "mod-a/feed", "mod-b/api"}
    assert endpoints.get("mod-a", "feed")["base_url"] == "https://feed.example.test"
    assert endpoints.get("mod-a", "nope") is None
    assert set(endpoints.list_for("mod-a")) == {"api", "feed"}
    endpoints.remove_module("mod-a")
    assert set(await _rows(test_db, "module_endpoints")) == {"mod-b/api"}


# ── Credential mirrors ────────────────────────────────────────────────────────


async def test_overlapping_mirror_runs_on_one_instance_both_survive(test_db, registry_files):
    """Each run loads the state, waits on n8n, then saves. The second save used to drop the first."""
    creds = registry_files[1]
    first, second = creds._load_mirrors(), creds._load_mirrors()
    first.setdefault("inst_a", {})["OPENAI_KEY"] = {"credential_id": "c1", "credential_type": "openAiApi"}
    second.setdefault("inst_a", {})["SLACK_TOKEN"] = {"credential_id": "c2", "credential_type": "slackApi"}
    creds._save_mirrors(first)
    creds._save_mirrors(second)
    assert set(await _rows(test_db, "credential_mirrors")) == {"inst_a/OPENAI_KEY", "inst_a/SLACK_TOKEN"}
    state = creds._load_mirrors()
    state["inst_a"].pop("OPENAI_KEY")
    creds._save_mirrors(state)
    assert creds._load_mirrors() == {"inst_a": {"SLACK_TOKEN": {"credential_id": "c2", "credential_type": "slackApi"}}}


# ── Import once ───────────────────────────────────────────────────────────────


async def test_registry_files_are_imported_once_and_archived(test_db, registry_files):
    tmp_path, creds = registry_files
    host_row = {"id": "build-box", **HOST}
    (tmp_path / "docker_hosts.json").write_text(json.dumps({"hosts": [host_row]}))
    (tmp_path / "clusters.json").write_text(json.dumps({"clusters": [{"id": "lab", **CLUSTER}]}))
    (tmp_path / "credential_mirrors.json").write_text(json.dumps({"inst_a": {"K": {"credential_id": "c1"}}}))
    endpoints.STORE_FILE.write_text(json.dumps({"mod-a": {"api": {"base_url": "https://a.example.test"}}}))
    done = state_store.run_imports()
    assert {k: done[k] for k in ("docker_hosts.json", "clusters.json", "credential_mirrors.json",
                                 "module-endpoints.json")} == {
        "docker_hosts.json": 1, "clusters.json": 1, "credential_mirrors.json": 1, "module-endpoints.json": 1}
    assert hosts.get_host("build-box").ssh_key_ref == "$BUILD_KEY"
    assert clusters.get_cluster("lab").kubeconfig_ref == "$LAB_KUBECONFIG"
    assert creds._load_mirrors() == {"inst_a": {"K": {"credential_id": "c1"}}}
    assert endpoints.get("mod-a", "api") == {"base_url": "https://a.example.test"}
    left = sorted(p.name.split(".imported-")[0] for p in tmp_path.iterdir() if ".imported-" in p.name)
    assert left == ["clusters.json", "credential_mirrors.json", "docker_hosts.json", "module-endpoints.json"]
    assert not (tmp_path / "docker_hosts.json").exists() and not endpoints.STORE_FILE.exists()
    assert state_store.run_imports() == {}


# ── Unbound: the files, written atomically ────────────────────────────────────


def test_unbound_registries_keep_their_file_shape(registry_files):
    tmp_path, creds = registry_files
    h = hosts.add_host(dict(HOST))
    hosts.update_host(h.id, {"notes": "rack 2"})
    c = clusters.add_cluster(dict(CLUSTER))
    doc = creds._load_mirrors()
    doc.setdefault("inst_a", {})["K"] = {"credential_id": "c1"}
    creds._save_mirrors(doc)
    eps = endpoints._load()
    eps.setdefault("mod-a", {})["api"] = {"base_url": "https://a.example.test"}
    endpoints._save(eps)
    assert json.loads((tmp_path / "docker_hosts.json").read_text())["hosts"][0]["notes"] == "rack 2"
    assert json.loads((tmp_path / "clusters.json").read_text())["clusters"][0]["id"] == c.id
    assert json.loads((tmp_path / "credential_mirrors.json").read_text()) == {"inst_a": {"K": {"credential_id": "c1"}}}
    assert json.loads(endpoints.STORE_FILE.read_text()) == {"mod-a": {"api": {"base_url": "https://a.example.test"}}}
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def test_template_state_stays_a_private_file(registry_files):
    tmp_path, _ = registry_files
    template_state.save("n8n", "lab", {"pg_image": "postgres:18"})
    template_state.update_field("n8n", "lab", "db_password", "$N8N_LAB_DB_PASSWORD")
    path = tmp_path / "template_state" / "n8n" / "lab.json"
    assert json.loads(path.read_text()) == {"pg_image": "postgres:18", "db_password": "$N8N_LAB_DB_PASSWORD"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in path.parent.iterdir()] == ["lab.json"]


def test_the_module_lock_is_replaced_atomically(tmp_path):
    from backend.modules.modules import installer

    installer._save_lock({"mod-a": {"version": "1.0.0"}})
    installer._save_lock({"mod-a": {"version": "1.0.1"}})
    assert installer._load_lock() == {"mod-a": {"version": "1.0.1"}}
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []
