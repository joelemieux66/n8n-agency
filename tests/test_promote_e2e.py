"""End-to-end promotion against a schema-strict fake n8n.

Re-runs the v0.1 promotion bug hunt (archive branch) against main's n8n_promote. The
fake enforces what the real n8n Public API enforces on POST /workflows: only
name, nodes, connections, settings, and staticData are accepted; anything
else is a 400. Both instances are served by respx, so nothing here needs a
server or a network.

Findings this file pins down:
  P0-3 (import payload rejected by strict n8n): closed. import_workflow strips
        the read-only fields and the strict fake accepts the body.
  P0-2 (rollback multiplies copies): closed, see below.
  P0-1 (promote duplicates instead of updating): fixed. A name that already
        exists on the target is refused unless replace=True, which updates the
        target workflow in place (PUT, same id). A live target with unmapped
        credentials is never replaced. name_suffix still sidesteps the clash.
  P0-2 (rollback multiplies copies): closed. Every non-dry run is recorded
        with a pre-write snapshot per workflow; rollback() restores replaced
        workflows and deletes created ones, never imports, and is idempotent.
"""

from __future__ import annotations

import itertools
import json

import httpx
import pytest
import respx

from backend.modules.n8n_promote import promote as promote_svc

SRC = "http://src.test:5678"
TGT = "http://tgt.test:5678"

# What n8n's Public API accepts on POST /api/v1/workflows.
_CREATE_ALLOWED = {"name", "nodes", "connections", "settings", "staticData"}


def _source_export(with_credential: bool = False) -> dict:
    """A workflow as GET /api/v1/workflows/{id} really returns it: full of read-only fields."""
    nodes = [
        {"id": "a", "name": "Manual Trigger", "type": "n8n-nodes-base.manualTrigger", "parameters": {}},
        {"id": "b", "name": "Set", "type": "n8n-nodes-base.set", "parameters": {}},
    ]
    if with_credential:
        nodes.append({
            "id": "c",
            "name": "Slack",
            "type": "n8n-nodes-base.slack",
            "parameters": {},
            "credentials": {"slackApi": {"id": "cred-src-1", "name": "Slack (source)"}},
        })
    return {
        "id": "wf-1",
        "name": "Clean Promo Workflow",
        "active": True,
        "nodes": nodes,
        "connections": {"Manual Trigger": {"main": [[{"node": "Set", "type": "main", "index": 0}]]}},
        "settings": {"executionOrder": "v1"},
        "staticData": None,
        "pinData": {},
        "meta": {"instanceId": "abc"},
        "tags": [],
        "shared": [{"role": "workflow:owner"}],
        "triggerCount": 1,
        "createdAt": "2026-08-01T00:00:00.000Z",
        "updatedAt": "2026-08-01T00:00:00.000Z",
        "versionId": "v-1",
    }


class FakeTarget:
    """Stateful target n8n: strict on create, tracks activation."""

    def __init__(self) -> None:
        self.workflows: dict[str, dict] = {}
        self.create_bodies: list[dict] = []
        self.update_bodies: list[dict] = []
        self.deleted: list[str] = []
        self._ids = itertools.count(101)

    def list(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": list(self.workflows.values()), "nextCursor": None})

    def create(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.create_bodies.append(body)
        extra = sorted(set(body) - _CREATE_ALLOWED)
        if extra:
            return httpx.Response(
                400, json={"message": "request/body must NOT have additional properties: " + ", ".join(extra)}
            )
        if "settings" not in body:
            return httpx.Response(400, json={"message": "request/body must have required property 'settings'"})
        wf_id = f"gen-{next(self._ids)}"
        stored = {**body, "id": wf_id, "active": False, "tags": []}
        self.workflows[wf_id] = stored
        return httpx.Response(200, json=stored)

    def get(self, request: httpx.Request, wf_id: str) -> httpx.Response:
        if wf_id not in self.workflows:
            return httpx.Response(404, json={"message": "not found"})
        return httpx.Response(200, json=self.workflows[wf_id])

    def delete(self, request: httpx.Request, wf_id: str) -> httpx.Response:
        if wf_id not in self.workflows:
            return httpx.Response(404, json={"message": "not found"})
        self.deleted.append(wf_id)
        return httpx.Response(200, json=self.workflows.pop(wf_id))

    def deactivate(self, request: httpx.Request, wf_id: str) -> httpx.Response:
        if wf_id not in self.workflows:
            return httpx.Response(404, json={"message": "not found"})
        self.workflows[wf_id]["active"] = False
        return httpx.Response(200, json=self.workflows[wf_id])

    def update(self, request: httpx.Request, wf_id: str) -> httpx.Response:
        if wf_id not in self.workflows:
            return httpx.Response(404, json={"message": "not found"})
        body = json.loads(request.content)
        self.update_bodies.append(body)
        extra = sorted(set(body) - _CREATE_ALLOWED)
        if extra:
            return httpx.Response(
                400, json={"message": "request/body must NOT have additional properties: " + ", ".join(extra)}
            )
        stored = self.workflows[wf_id]
        stored.update(body)
        return httpx.Response(200, json=stored)

    def activate(self, request: httpx.Request, wf_id: str) -> httpx.Response:
        if wf_id not in self.workflows:
            return httpx.Response(404, json={"message": "not found"})
        self.workflows[wf_id]["active"] = True
        return httpx.Response(200, json=self.workflows[wf_id])

    def active_named(self, name: str) -> list[str]:
        return [w["id"] for w in self.workflows.values() if w["name"] == name and w["active"]]


@pytest.fixture()
def instances(tmp_data_dir, test_db):
    from backend.config import add_instance

    add_instance({"id": "src", "name": "Source", "url": SRC, "api_key": "src-key"})
    add_instance({"id": "tgt", "name": "Target", "url": TGT, "api_key": "tgt-key"})
    return "src", "tgt"


@pytest.fixture()
def fake_n8n(instances):
    """Route both hosts. Source serves one exportable workflow; target is FakeTarget."""
    target = FakeTarget()
    with respx.mock(assert_all_called=False) as router:
        router.get(host="src.test", path="/api/v1/workflows").mock(
            return_value=httpx.Response(200, json={"data": [], "nextCursor": None})
        )
        router.get(host="src.test", path="/api/v1/workflows/wf-1").mock(
            side_effect=lambda request: httpx.Response(200, json=_source_export(target.with_credential))
        )
        router.get(host="tgt.test", path="/api/v1/workflows").mock(side_effect=target.list)
        router.post(host="tgt.test", path="/api/v1/workflows").mock(side_effect=target.create)
        router.post(host="tgt.test", path__regex=r"^/api/v1/workflows/(?P<wf_id>[^/]+)/activate$").mock(
            side_effect=target.activate
        )
        router.put(host="tgt.test", path__regex=r"^/api/v1/workflows/(?P<wf_id>[^/]+)$").mock(
            side_effect=target.update
        )
        router.get(host="tgt.test", path__regex=r"^/api/v1/workflows/(?P<wf_id>[^/]+)$").mock(
            side_effect=target.get
        )
        router.delete(host="tgt.test", path__regex=r"^/api/v1/workflows/(?P<wf_id>[^/]+)$").mock(
            side_effect=target.delete
        )
        router.post(host="tgt.test", path__regex=r"^/api/v1/workflows/(?P<wf_id>[^/]+)/deactivate$").mock(
            side_effect=target.deactivate
        )
        target.with_credential = False
        yield target


# ── P0-3: strict schema ───────────────────────────────────────────────────────


async def test_import_payload_is_accepted_by_schema_strict_n8n(fake_n8n, instances):
    src, tgt = instances
    result = await promote_svc.promote(src, tgt, ["wf-1"])

    assert result["promoted"] == 1, result
    body = fake_n8n.create_bodies[-1]
    assert set(body) <= _CREATE_ALLOWED
    assert "settings" in body
    for k in ("id", "active", "tags", "createdAt", "updatedAt", "versionId", "pinData", "meta", "shared"):
        assert k not in body


async def test_promote_lands_inactive_unless_asked(fake_n8n, instances):
    src, tgt = instances
    result = await promote_svc.promote(src, tgt, ["wf-1"])

    new_id = result["results"][0]["target_workflow_id"]
    assert fake_n8n.workflows[new_id]["active"] is False
    assert result["results"][0]["activated"] is False


async def test_promote_activates_when_asked(fake_n8n, instances):
    src, tgt = instances
    result = await promote_svc.promote(src, tgt, ["wf-1"], activate=True)

    new_id = result["results"][0]["target_workflow_id"]
    assert result["results"][0]["activated"] is True
    assert fake_n8n.workflows[new_id]["active"] is True


# ── Credential guard ──────────────────────────────────────────────────────────


async def test_unmapped_credentials_block_activation(fake_n8n, instances):
    src, tgt = instances
    fake_n8n.with_credential = True

    result = await promote_svc.promote(src, tgt, ["wf-1"], activate=True)

    r = result["results"][0]
    assert r["success"] is True
    assert r["unmapped_credentials"], "the Slack credential has no target mapping"
    assert r["activated"] is False
    assert "unmapped" in r["activation_error"]
    assert fake_n8n.workflows[r["target_workflow_id"]]["active"] is False


async def test_mapped_credentials_are_rewritten_and_activation_proceeds(fake_n8n, instances):
    src, tgt = instances
    fake_n8n.with_credential = True

    result = await promote_svc.promote(
        src, tgt, ["wf-1"], cred_map={"cred-src-1": "cred-tgt-9"}, activate=True
    )

    r = result["results"][0]
    assert r["activated"] is True
    slack = next(n for n in fake_n8n.create_bodies[-1]["nodes"] if n["name"] == "Slack")
    assert slack["credentials"]["slackApi"]["id"] == "cred-tgt-9"


# ── P0-1: re-promoting a workflow that already exists on the target ──────────

_LIVE = {
    "id": "tgt-1", "name": "Clean Promo Workflow", "active": True,
    "nodes": [], "connections": {}, "settings": {"executionOrder": "v0"}, "tags": [],
    "createdAt": "2026-01-01T00:00:00.000Z", "updatedAt": "2026-01-01T00:00:00.000Z",
}


def _seed(fake_n8n, active: bool = True) -> None:
    fake_n8n.workflows["tgt-1"] = {**_LIVE, "active": active}


async def test_preflight_flags_existing_name_on_target(fake_n8n, instances, monkeypatch):
    src, tgt = instances
    _seed(fake_n8n)
    monkeypatch.setattr(promote_svc, "_target_supported_cred_types", _no_schema)

    pf = await promote_svc.preflight(src, tgt, ["wf-1"])

    plan = pf["workflows"][0]
    assert plan["duplicate_on_target"] is True
    assert plan["duplicate_target_id"] == "tgt-1"


async def test_repromote_is_refused_by_default(fake_n8n, instances):
    src, tgt = instances
    _seed(fake_n8n)

    result = await promote_svc.promote(src, tgt, ["wf-1"], activate=True)

    r = result["results"][0]
    assert result["promoted"] == 0 and result["failed"] == 1
    assert r["success"] is False
    assert r["duplicate_target_id"] == "tgt-1"
    assert "replace" in r["error"]
    assert fake_n8n.create_bodies == [] and fake_n8n.update_bodies == []
    assert fake_n8n.active_named("Clean Promo Workflow") == ["tgt-1"]


async def test_replace_updates_live_target_in_place(fake_n8n, instances):
    src, tgt = instances
    _seed(fake_n8n)

    result = await promote_svc.promote(src, tgt, ["wf-1"], replace=True)

    r = result["results"][0]
    assert r["success"] is True
    assert r["replaced"] is True
    assert r["target_workflow_id"] == "tgt-1"
    assert r["activated"] is True, "a live target stays live after an in-place update"
    assert fake_n8n.create_bodies == []
    body = fake_n8n.update_bodies[-1]
    assert set(body) <= _CREATE_ALLOWED
    assert list(fake_n8n.workflows) == ["tgt-1"]
    assert [n["name"] for n in fake_n8n.workflows["tgt-1"]["nodes"]] == ["Manual Trigger", "Set"]
    assert fake_n8n.active_named("Clean Promo Workflow") == ["tgt-1"]


async def test_replace_inactive_target_activates_only_when_asked(fake_n8n, instances):
    src, tgt = instances
    _seed(fake_n8n, active=False)

    quiet = await promote_svc.promote(src, tgt, ["wf-1"], replace=True)
    assert quiet["results"][0]["activated"] is False
    assert fake_n8n.workflows["tgt-1"]["active"] is False

    loud = await promote_svc.promote(src, tgt, ["wf-1"], replace=True, activate=True)
    assert loud["results"][0]["activated"] is True
    assert fake_n8n.workflows["tgt-1"]["active"] is True
    assert list(fake_n8n.workflows) == ["tgt-1"]


async def test_replace_never_breaks_a_live_target_with_unmapped_credentials(fake_n8n, instances):
    src, tgt = instances
    _seed(fake_n8n)
    fake_n8n.with_credential = True

    result = await promote_svc.promote(src, tgt, ["wf-1"], replace=True, activate=True)

    r = result["results"][0]
    assert r["success"] is False
    assert r["unmapped_credentials"]
    assert "Not replaced" in r["error"]
    assert fake_n8n.update_bodies == [] and fake_n8n.create_bodies == []
    assert fake_n8n.workflows["tgt-1"]["nodes"] == []


async def test_promote_sees_a_workflow_created_after_the_cache_was_filled(fake_n8n, instances, monkeypatch):
    """The target index skips the n8n read cache: a workflow created in n8n itself
    after a cached list read is still a duplicate, not a second import."""
    src, tgt = instances
    monkeypatch.setattr(promote_svc, "_target_supported_cred_types", _no_schema)
    listed = await promote_svc.list_instance_workflows(tgt)  # fills the cache with an empty target
    assert listed["workflows"] == []
    _seed(fake_n8n)  # created in n8n; nothing in Agency invalidates

    pf = await promote_svc.preflight(src, tgt, ["wf-1"])
    assert pf["workflows"][0]["duplicate_target_id"] == "tgt-1"

    result = await promote_svc.promote(src, tgt, ["wf-1"])
    r = result["results"][0]
    assert r["success"] is False and r["duplicate_target_id"] == "tgt-1"
    assert fake_n8n.create_bodies == []
    assert list(fake_n8n.workflows) == ["tgt-1"]


async def test_replace_refusal_sees_a_target_activated_after_the_cache_was_filled(fake_n8n, instances):
    """Activated in n8n itself after a cached list read: still live, still not
    replaced while credentials are unmapped."""
    src, tgt = instances
    _seed(fake_n8n, active=False)
    listed = await promote_svc.list_instance_workflows(tgt)  # cached as inactive
    assert [w["active"] for w in listed["workflows"]] == [False]
    fake_n8n.workflows["tgt-1"]["active"] = True
    fake_n8n.with_credential = True

    result = await promote_svc.promote(src, tgt, ["wf-1"], replace=True)

    r = result["results"][0]
    assert r["success"] is False
    assert "live on target" in r["error"]
    assert fake_n8n.update_bodies == [] and fake_n8n.create_bodies == []


async def test_name_suffix_sidesteps_the_existing_name(fake_n8n, instances):
    src, tgt = instances
    _seed(fake_n8n)

    result = await promote_svc.promote(src, tgt, ["wf-1"], name_suffix=" (prod)", activate=True)

    r = result["results"][0]
    assert r["success"] is True and r["replaced"] is False
    assert fake_n8n.workflows[r["target_workflow_id"]]["name"] == "Clean Promo Workflow (prod)"
    assert fake_n8n.workflows["tgt-1"]["nodes"] == []
    assert fake_n8n.active_named("Clean Promo Workflow") == ["tgt-1"]


async def test_dry_run_reports_replace_without_writing(fake_n8n, instances):
    src, tgt = instances
    _seed(fake_n8n)

    result = await promote_svc.promote(src, tgt, ["wf-1"], replace=True, dry_run=True)

    r = result["results"][0]
    assert r["dry_run"] is True
    assert r["would_replace"] is True
    assert r["target_workflow_id"] == "tgt-1"
    assert r["would_activate"] is True
    assert fake_n8n.update_bodies == [] and fake_n8n.create_bodies == []


# ── P0-2: rollback ───────────────────────────────────────────────────────────


async def test_rollback_restores_a_replaced_workflow(fake_n8n, instances):
    src, tgt = instances
    _seed(fake_n8n)

    run = await promote_svc.promote(src, tgt, ["wf-1"], replace=True)
    assert run["run_id"]
    assert fake_n8n.workflows["tgt-1"]["settings"] == {"executionOrder": "v1"}

    rb = await promote_svc.rollback(run["run_id"])

    assert rb["ok"] and rb["status"] == "rolled_back"
    assert rb["rolled_back"] == 1 and rb["failed"] == 0
    assert rb["results"][0]["detail"] == "restored"
    restored = fake_n8n.workflows["tgt-1"]
    assert restored["nodes"] == [] and restored["settings"] == {"executionOrder": "v0"}
    assert restored["active"] is True
    assert list(fake_n8n.workflows) == ["tgt-1"]
    assert set(fake_n8n.update_bodies[-1]) <= _CREATE_ALLOWED
    assert fake_n8n.create_bodies == []


async def test_rollback_restores_the_previous_active_state(fake_n8n, instances):
    src, tgt = instances
    _seed(fake_n8n, active=False)

    run = await promote_svc.promote(src, tgt, ["wf-1"], replace=True, activate=True)
    assert fake_n8n.workflows["tgt-1"]["active"] is True

    rb = await promote_svc.rollback(run["run_id"])

    assert rb["status"] == "rolled_back"
    assert fake_n8n.workflows["tgt-1"]["active"] is False


async def test_rollback_removes_a_created_copy(fake_n8n, instances):
    src, tgt = instances

    run = await promote_svc.promote(src, tgt, ["wf-1"], activate=True)
    new_id = run["results"][0]["target_workflow_id"]
    assert fake_n8n.workflows[new_id]["active"] is True

    rb = await promote_svc.rollback(run["run_id"])

    assert rb["status"] == "rolled_back"
    assert rb["results"][0]["detail"] == "deleted"
    assert fake_n8n.deleted == [new_id]
    assert fake_n8n.workflows == {}


async def test_rollback_is_idempotent_and_never_imports(fake_n8n, instances):
    src, tgt = instances
    _seed(fake_n8n)

    run = await promote_svc.promote(src, tgt, ["wf-1"], replace=True)
    first = await promote_svc.rollback(run["run_id"])
    creates_after_first = len(fake_n8n.create_bodies)
    updates_after_first = len(fake_n8n.update_bodies)

    second = await promote_svc.rollback(run["run_id"])

    assert first["rolled_back"] == 1
    assert second["ok"] and second["rolled_back"] == 0 and second["results"] == []
    assert len(fake_n8n.create_bodies) == creates_after_first == 0
    assert len(fake_n8n.update_bodies) == updates_after_first
    assert list(fake_n8n.workflows) == ["tgt-1"]


async def test_rollback_tolerates_a_created_copy_that_is_already_gone(fake_n8n, instances):
    src, tgt = instances

    run = await promote_svc.promote(src, tgt, ["wf-1"])
    new_id = run["results"][0]["target_workflow_id"]
    del fake_n8n.workflows[new_id]

    rb = await promote_svc.rollback(run["run_id"])

    assert rb["status"] == "rolled_back"
    assert rb["results"][0]["detail"] == "already gone"
    assert fake_n8n.deleted == []


async def test_rollback_reports_per_item_failure_and_keeps_the_item_pending(fake_n8n, instances):
    src, tgt = instances
    _seed(fake_n8n)

    run = await promote_svc.promote(src, tgt, ["wf-1"], replace=True)
    del fake_n8n.workflows["tgt-1"]  # restore target vanished

    rb = await promote_svc.rollback(run["run_id"])

    assert rb["ok"] and rb["status"] == "partially_rolled_back"
    assert rb["failed"] == 1
    stored = await promote_svc.storage.get_run(run["run_id"])
    assert stored["items"][0]["rolled_back_at"] is None
    assert stored["items"][0]["rollback_error"]


async def test_rollback_of_unknown_run_is_an_error(fake_n8n, instances):
    rb = await promote_svc.rollback("nope")
    assert rb["ok"] is False and "not found" in rb["error"]


async def test_dry_run_records_no_run(fake_n8n, instances):
    src, tgt = instances

    result = await promote_svc.promote(src, tgt, ["wf-1"], dry_run=True)

    assert result["run_id"] == ""
    assert await promote_svc.storage.list_runs() == []


async def test_run_ledger_lists_what_was_written(fake_n8n, instances):
    src, tgt = instances
    _seed(fake_n8n)

    run = await promote_svc.promote(src, tgt, ["wf-1"], replace=True, activate=True)

    runs = await promote_svc.storage.list_runs()
    assert [r["id"] for r in runs] == [run["run_id"]]
    assert runs[0]["item_count"] == 1 and runs[0]["pending_count"] == 1
    assert runs[0]["replace_mode"] is True
    stored = await promote_svc.storage.get_run(run["run_id"])
    item = stored["items"][0]
    assert item["action"] == "replaced"
    assert item["target_workflow_id"] == "tgt-1"
    assert item["snapshot"]["settings"] == {"executionOrder": "v0"}
    assert item["before_active"] is True and item["after_active"] is True


# ── HTTP surface ─────────────────────────────────────────────────────────────


async def test_runs_endpoints(client, fake_n8n, instances):
    src, tgt = instances
    _seed(fake_n8n)
    run = await promote_svc.promote(src, tgt, ["wf-1"], replace=True)

    listed = await client.get("/api/promote/runs")
    assert listed.status_code == 200
    assert [r["id"] for r in listed.json()["runs"]] == [run["run_id"]]

    one = await client.get(f"/api/promote/runs/{run['run_id']}")
    assert one.status_code == 200
    assert one.json()["items"][0]["action"] == "replaced"

    rolled = await client.post(f"/api/promote/runs/{run['run_id']}/rollback")
    assert rolled.status_code == 200
    assert rolled.json()["status"] == "rolled_back"
    assert fake_n8n.workflows["tgt-1"]["settings"] == {"executionOrder": "v0"}

    assert (await client.get("/api/promote/runs/nope")).status_code == 404
    assert (await client.post("/api/promote/runs/nope/rollback")).status_code == 404


async def _no_schema(target: dict) -> set[str]:
    return set()
