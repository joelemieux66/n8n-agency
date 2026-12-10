"""Workflow templates: fingerprint, diff and merge, and rollouts against fake n8n instances.

The fakes enforce what n8n's Public API enforces on POST/PUT /workflows (only
name, nodes, connections, settings, staticData), so a body the real API would
refuse fails here too. Every host is served by respx; nothing needs a network.
"""

from __future__ import annotations

import asyncio
import copy
import itertools
import json

import httpx
import pytest
import respx

from backend.modules.n8n_templates import diff as wfdiff
from backend.modules.n8n_templates import service, storage
from backend.modules.n8n_templates.fingerprint import MANAGED_TAG, MARKER_NODE_NAME, canonical, fingerprint

_ALLOWED = {"name", "nodes", "connections", "settings", "staticData"}


def _wf(url: str = "https://api.example.com/v1", batch: int = 50, code: str = "return items;",
        cred_id: str = "cred-src-1") -> dict:
    return {
        "id": "wf-src",
        "name": "Order sync",
        "active": False,
        "nodes": [
            {"id": "n1", "name": "Schedule", "type": "n8n-nodes-base.scheduleTrigger", "typeVersion": 1,
             "position": [0, 0], "parameters": {"rule": {"interval": [{"field": "hours"}]}}},
            {"id": "n2", "name": "Fetch orders", "type": "n8n-nodes-base.httpRequest", "typeVersion": 4,
             "position": [220, 0], "parameters": {"url": url, "batchSize": batch},
             "credentials": {"httpHeaderAuth": {"id": cred_id, "name": "Orders API"}}},
            {"id": "n3", "name": "Shape", "type": "n8n-nodes-base.code", "typeVersion": 2,
             "position": [440, 0], "parameters": {"jsCode": code}},
        ],
        "connections": {
            "Schedule": {"main": [[{"node": "Fetch orders", "type": "main", "index": 0}]]},
            "Fetch orders": {"main": [[{"node": "Shape", "type": "main", "index": 0}]]},
        },
        "settings": {"executionOrder": "v1"},
        "tags": [{"id": "t1", "name": "orders"}],
        "pinData": {},
        "meta": {"instanceId": "x"},
        "versionId": "v1",
    }


def _node(wf: dict, name: str) -> dict:
    return next(n for n in wf["nodes"] if n["name"] == name)


# ── Fingerprint ──────────────────────────────────────────────────────────────


def test_fingerprint_ignores_where_a_copy_lives():
    a = _wf()
    b = copy.deepcopy(a)
    for n in b["nodes"]:
        n["id"] = "other-" + n["id"]
        n["position"] = [n["position"][0] + 500, 90]
    _node(b, "Fetch orders")["credentials"]["httpHeaderAuth"] = {"id": "cred-tgt-9", "name": "Orders (target)"}
    b["settings"]["errorWorkflow"] = "err-123"
    b["nodes"].append({"id": "m", "name": MARKER_NODE_NAME, "type": "n8n-nodes-base.stickyNote",
                       "position": [0, -200], "parameters": {"content": "managed"}})
    b["pinData"] = {"Schedule": [{"json": {}}]}
    assert fingerprint(a) == fingerprint(b)


def test_fingerprint_sees_a_parameter_change():
    assert fingerprint(_wf()) != fingerprint(_wf(batch=10))


def test_credential_type_change_counts():
    b = _wf()
    _node(b, "Fetch orders")["credentials"] = {"httpBasicAuth": {"id": "x", "name": "x"}}
    assert canonical(_wf())["nodes"]["Fetch orders"] != canonical(b)["nodes"]["Fetch orders"]


# ── Diff ─────────────────────────────────────────────────────────────────────


def test_diff_lists_each_changed_field_by_node():
    d = wfdiff.diff(_wf(), _wf(url="https://api.example.com/v2", batch=10))
    assert d["summary"]["nodes_modified"] == 1 and d["summary"]["total"] == 1
    node = d["nodes"][0]
    assert node["name"] == "Fetch orders" and node["change"] == "modified"
    by_path = {f["path"]: f for f in node["fields"]}
    assert by_path["parameters.url"]["before"] == "https://api.example.com/v1"
    assert by_path["parameters.url"]["after"] == "https://api.example.com/v2"
    assert by_path["parameters.batchSize"]["after"] == 10
    assert wfdiff.summarize(d) == "1 node modified"


def test_diff_marks_code_as_multiline_and_reports_added_nodes_and_edges():
    b = _wf(code="const x = 1;\nreturn items;")
    b["nodes"].append({"id": "n4", "name": "Notify", "type": "n8n-nodes-base.slack", "typeVersion": 2,
                       "position": [660, 0], "parameters": {"text": "done"}})
    b["connections"]["Shape"] = {"main": [[{"node": "Notify", "type": "main", "index": 0}]]}
    d = wfdiff.diff(_wf(), b)
    s = d["summary"]
    assert (s["nodes_added"], s["nodes_modified"], s["connections_changed"]) == (1, 1, 1)
    code = next(n for n in d["nodes"] if n["name"] == "Shape")["fields"][0]
    assert code["multiline"] is True
    assert {"from": "Shape", "output": 0, "kind": "main", "to": "Notify", "change": "added"} in d["connections"]
    assert next(n for n in d["map"]["nodes"] if n["name"] == "Notify")["change"] == "added"


# ── Merge ────────────────────────────────────────────────────────────────────


def test_merge_keeps_local_edits_that_touch_other_fields():
    base = _wf()
    theirs = _wf(url="https://api.example.com/v2")      # template changed the URL
    mine = _wf(batch=10)                                # the copy changed the batch size
    _node(mine, "Fetch orders")["position"] = [999, 999]
    merged, conflicts = wfdiff.merge(base, theirs, mine)
    assert conflicts == []
    fetch = _node(merged, "Fetch orders")
    assert fetch["parameters"] == {"url": "https://api.example.com/v2", "batchSize": 10}
    assert fetch["position"] == [999, 999], "the copy's canvas layout is kept"


def test_merge_takes_template_node_additions_and_untouched_node_changes():
    base = _wf()
    theirs = _wf(code="return items.slice(0, 5);")
    theirs["nodes"].append({"id": "n9", "name": "Log", "type": "n8n-nodes-base.noOp", "parameters": {}})
    mine = _wf(batch=10)
    merged, conflicts = wfdiff.merge(base, theirs, mine)
    assert not conflicts
    assert _node(merged, "Shape")["parameters"]["jsCode"] == "return items.slice(0, 5);"
    assert _node(merged, "Log")
    assert _node(merged, "Fetch orders")["parameters"]["batchSize"] == 10


def test_merge_refuses_to_guess_when_both_changed_the_same_field():
    merged, conflicts = wfdiff.merge(_wf(), _wf(batch=25), _wf(batch=10))
    assert merged is None
    assert conflicts[0]["field"] == "batchSize" and conflicts[0]["template"] == 25 and conflicts[0]["local"] == 10


def test_merge_conflicts_when_template_removes_a_node_the_copy_changed():
    theirs = _wf()
    theirs["nodes"] = [n for n in theirs["nodes"] if n["name"] != "Shape"]
    theirs["connections"].pop("Fetch orders")
    merged, conflicts = wfdiff.merge(_wf(), theirs, _wf(code="return [];"))
    assert merged is None
    assert any("removed by the template" in (c.get("note") or "") for c in conflicts)


# ── Fake n8n ─────────────────────────────────────────────────────────────────


class FakeN8n:
    def __init__(self, host: str, prefix: str) -> None:
        self.host = host
        self.workflows: dict[str, dict] = {}
        self.tags: dict[str, str] = {}
        self.workflow_tags: dict[str, list[str]] = {}
        self.down = False
        # Settings keys this n8n does not support: dropped on write, as a real
        # instance on another version does.
        self.drop_settings: set[str] = set()
        self.credentials: list[dict] = []          # what GET /credentials lists
        self._ids = itertools.count(1)
        self._prefix = prefix

    def _strict(self, body: dict) -> httpx.Response | None:
        extra = sorted(set(body) - _ALLOWED)
        if extra:
            return httpx.Response(400, json={"message": "must NOT have additional properties: " + ", ".join(extra)})
        if "settings" not in body:
            return httpx.Response(400, json={"message": "must have required property 'settings'"})
        body["settings"] = {k: v for k, v in body["settings"].items() if k not in self.drop_settings}
        return None

    def list(self, request):
        if self.down:
            return httpx.Response(503, json={"message": "down"})
        return httpx.Response(200, json={"data": list(self.workflows.values()), "nextCursor": None})

    def create(self, request):
        body = json.loads(request.content)
        bad = self._strict(body)
        if bad:
            return bad
        wid = f"{self._prefix}-{next(self._ids)}"
        # Read-only fields a real export carries; the client must never send them back.
        self.workflows[wid] = {**body, "id": wid, "active": False, "tags": [], "isArchived": False,
                               "versionId": f"v-{wid}"}
        return httpx.Response(200, json=self.workflows[wid])

    def get(self, request, wf_id):
        if wf_id not in self.workflows:
            return httpx.Response(404, json={"message": "not found"})
        wf = self.workflows[wf_id]
        tags = [{"id": t, "name": t} for t in self.workflow_tags.get(wf_id, [])]
        return httpx.Response(200, json={**wf, "tags": tags})

    def update(self, request, wf_id):
        if wf_id not in self.workflows:
            return httpx.Response(404, json={"message": "not found"})
        body = json.loads(request.content)
        bad = self._strict(body)
        if bad:
            return bad
        self.workflows[wf_id].update(body)
        return httpx.Response(200, json=self.workflows[wf_id])

    def delete(self, request, wf_id):
        self.workflows.pop(wf_id, None)
        return httpx.Response(200, json={})

    def set_active(self, value: bool):
        def handler(request, wf_id):
            self.workflows[wf_id]["active"] = value
            return httpx.Response(200, json=self.workflows[wf_id])
        return handler

    def tag_list(self, request):
        return httpx.Response(200, json={"data": [{"id": v, "name": k} for k, v in self.tags.items()]})

    def tag_create(self, request):
        name = json.loads(request.content)["name"]
        self.tags[name] = name
        return httpx.Response(200, json={"id": name, "name": name})

    def tag_attach(self, request, wf_id):
        self.workflow_tags[wf_id] = [t["id"] for t in json.loads(request.content)]
        return httpx.Response(200, json=[])

    def cred_list(self, request):
        return httpx.Response(200, json={"data": self.credentials, "nextCursor": None})

    def route(self, router) -> None:
        h = self.host
        wid = r"(?P<wf_id>[^/]+)"
        router.get(host=h, path="/api/v1/credentials").mock(side_effect=self.cred_list)
        # An n8n without the projects API (see tests/test_templates_projects.py for one with it).
        router.get(host=h, path="/api/v1/projects").mock(return_value=httpx.Response(404, json={"message": "no"}))
        router.get(host=h, path="/api/v1/workflows").mock(side_effect=self.list)
        router.post(host=h, path="/api/v1/workflows").mock(side_effect=self.create)
        router.get(host=h, path="/api/v1/tags").mock(side_effect=self.tag_list)
        router.post(host=h, path="/api/v1/tags").mock(side_effect=self.tag_create)
        router.put(host=h, path__regex=rf"^/api/v1/workflows/{wid}/tags$").mock(side_effect=self.tag_attach)
        router.post(host=h, path__regex=rf"^/api/v1/workflows/{wid}/activate$").mock(side_effect=self.set_active(True))
        router.post(host=h, path__regex=rf"^/api/v1/workflows/{wid}/deactivate$").mock(
            side_effect=self.set_active(False))
        router.get(host=h, path__regex=rf"^/api/v1/workflows/{wid}$").mock(side_effect=self.get)
        router.put(host=h, path__regex=rf"^/api/v1/workflows/{wid}$").mock(side_effect=self.update)
        router.delete(host=h, path__regex=rf"^/api/v1/workflows/{wid}$").mock(side_effect=self.delete)


@pytest.fixture()
def fleet(tmp_data_dir, test_db):
    from backend.config import add_instance

    nodes = {"src": FakeN8n("src.test", "s"), "t1": FakeN8n("t1.test", "a"), "t2": FakeN8n("t2.test", "b")}
    for iid, fake in nodes.items():
        add_instance({"id": iid, "name": iid.upper(), "url": f"http://{fake.host}:5678", "api_key": f"{iid}-key"})
    nodes["src"].workflows["wf-src"] = _wf()
    nodes["src"].workflow_tags["wf-src"] = ["orders"]
    with respx.mock(assert_all_called=False) as router:
        router.get(path__regex=r"^/api/v1/credentials/schema/.*").mock(return_value=httpx.Response(404))
        for fake in nodes.values():
            fake.route(router)
        yield nodes


async def _template(fleet) -> dict:
    return await service.create_template("default", "Order sync", "", "src", "wf-src")


async def _rollout(template_id: str, ids: list[str], **opts) -> dict:
    targets = [service.get_instance_by_id(i) for i in ids]
    rid = await service.start_rollout("default", template_id, None, targets, opts, background=False)
    return await storage.get_rollout(rid)


def _copy(fake: FakeN8n) -> dict:
    assert len(fake.workflows) == 1, fake.workflows
    return next(iter(fake.workflows.values()))


# ── Rollouts ─────────────────────────────────────────────────────────────────


async def test_rollout_to_a_group_creates_linked_in_sync_copies(fleet):
    t = await _template(fleet)
    own = [{"instance_id": i, "project_id": service.PERSONAL} for i in ("t1", "t2")]
    gid = await storage.save_group("default", "Tenants", "", "", [], members=own)
    targets, problems, _ = await service.resolve_targets([], [gid], own[:1])
    assert [(x["id"], x["project_id"]) for x in targets] == [("t1", ""), ("t2", "")] and not problems

    pf = await service.preflight(t["id"], None, targets, {})
    assert pf["ready"] == 2
    assert all(r["unmapped"] for r in pf["targets"]), "the HTTP credential has no match on the targets yet"
    assert fleet["t1"].workflows == {}, "preflight writes nothing"

    r = await _rollout(t["id"], ["t1", "t2"], cred_overrides={"t1": {"cred-src-1": "cred-t1"},
                                                              "t2": {"cred-src-1": "cred-t2"}})
    assert r["status"] == "completed"
    assert [x["status"] for x in r["targets"]] == ["succeeded", "succeeded"]
    assert all(x["promotion_run_id"] for x in r["targets"])

    copy1 = _copy(fleet["t1"])
    assert _node(copy1, "Fetch orders")["credentials"]["httpHeaderAuth"]["id"] == "cred-t1"
    assert any(n["name"] == MARKER_NODE_NAME for n in copy1["nodes"])
    assert set(fleet["t1"].workflow_tags[copy1["id"]]) == {"orders", MANAGED_TAG}
    links = {lk["instance_id"]: lk for lk in await storage.list_links(template_id=t["id"])}
    assert links["t1"]["status"] == links["t2"]["status"] == "in_sync"
    assert links["t1"]["cred_map"] == {"cred-src-1": "cred-t1"}


async def test_local_edit_shows_as_modified_with_a_readable_summary(fleet):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])
    _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] = 5
    link = await storage.get_link_for(t["id"], "t1")
    status = await service.check_link(link)
    assert status["status"] == "modified"
    assert status["summary"] == "1 node modified"
    detail = await service.link_detail(await storage.get_link_for(t["id"], "t1"))
    field = detail["local"]["nodes"][0]["fields"][0]
    assert (field["path"], field["before"], field["after"]) == ("parameters.batchSize", 50, 5)


async def test_settings_n8n_drops_on_write_are_not_a_local_change(fleet):
    fleet["src"].workflows["wf-src"]["settings"] = {"executionOrder": "v1", "binaryMode": "separate"}
    fleet["t1"].drop_settings = {"binaryMode"}
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])
    assert "binaryMode" not in _copy(fleet["t1"])["settings"]
    link = await storage.get_link_for(t["id"], "t1")
    assert link["status"] == "in_sync"

    # A real edit after that still shows, and a merge update keeps showing it.
    _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] = 5
    assert (await service.check_link(link))["summary"] == "1 node modified"
    fleet["src"].workflows["wf-src"] = _wf(url="https://api.example.com/v2")
    await service.publish_version(t["id"])
    rid = await service.update_copy("default", await storage.get_link_for(t["id"], "t1"), "merge")
    assert (await storage.get_rollout(rid))["targets"][0]["action"] == "merged"
    link = await storage.get_link_for(t["id"], "t1")
    assert link["status"] == "modified" and link["status_detail"]["summary"] == "1 node modified"


async def test_new_version_marks_copies_behind_and_skip_mode_spares_local_edits(fleet):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1", "t2"])
    _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] = 5      # local edit on t1
    fleet["src"].workflows["wf-src"] = _wf(url="https://api.example.com/v2")       # template change
    v = await service.publish_version(t["id"], "v2 endpoint")
    assert v["version"] == 2
    links = {lk["instance_id"]: lk for lk in await storage.list_links(template_id=t["id"])}
    assert links["t1"]["status"] == "diverged" and links["t2"]["status"] == "update_available"

    r = await _rollout(t["id"], ["t1", "t2"])                                       # default: skip local edits
    by = {x["instance_id"]: x for x in r["targets"]}
    assert by["t1"]["status"] == "skipped" and "local change" in by["t1"]["message"]
    assert by["t2"]["status"] == "succeeded" and by["t2"]["action"] == "updated"
    assert _node(_copy(fleet["t2"]), "Fetch orders")["parameters"]["url"].endswith("/v2")
    assert _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["url"].endswith("/v1")


async def test_update_and_keep_local_changes(fleet):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])
    _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] = 5
    fleet["src"].workflows["wf-src"] = _wf(url="https://api.example.com/v2")
    await service.publish_version(t["id"])

    link = await storage.get_link_for(t["id"], "t1")
    detail = await service.link_detail(link)
    assert detail["overlap"] == ["Fetch orders"] and detail["merge_conflicts"] == []

    rid = await service.update_copy("default", link, "merge")
    row = (await storage.get_rollout(rid))["targets"][0]
    assert row["status"] == "succeeded" and row["action"] == "merged"
    params = _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]
    assert params == {"url": "https://api.example.com/v2", "batchSize": 5}
    link = await storage.get_link_for(t["id"], "t1")
    assert link["version"] == 2 and link["status"] == "modified", "the local edit stays visible"


async def test_merge_conflict_writes_nothing(fleet):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])
    _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] = 5
    fleet["src"].workflows["wf-src"] = _wf(batch=25)
    await service.publish_version(t["id"])
    before = copy.deepcopy(_copy(fleet["t1"]))
    r = await _rollout(t["id"], ["t1"], on_local_changes="merge")
    assert r["targets"][0]["status"] == "failed" and "conflict" in r["targets"][0]["message"]
    assert _copy(fleet["t1"]) == before


async def test_rollback_restores_previous_copy_and_link(fleet):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])
    fleet["src"].workflows["wf-src"] = _wf(url="https://api.example.com/v2")
    await service.publish_version(t["id"])
    r = await _rollout(t["id"], ["t1"])
    assert r["targets"][0]["status"] == "succeeded"

    out = await service.rollback_rollout(r["id"])
    assert out == {"rolled_back": 1, "failed": 0, "status": "rolled_back"}
    assert _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["url"].endswith("/v1")
    link = await storage.get_link_for(t["id"], "t1")
    assert link["version"] == 1 and link["status"] == "update_available"


async def test_rollback_of_a_first_rollout_deletes_copies_and_links(fleet):
    t = await _template(fleet)
    r = await _rollout(t["id"], ["t1"])
    await service.rollback_rollout(r["id"])
    assert fleet["t1"].workflows == {}
    assert await storage.get_link_for(t["id"], "t1") is None


async def test_same_named_unmanaged_workflow_is_not_taken_over_by_default(fleet):
    fleet["t1"].workflows["own"] = {**_wf(), "id": "own", "active": True}
    t = await _template(fleet)
    r = await _rollout(t["id"], ["t1"])
    assert r["targets"][0]["status"] == "failed" and "not linked" in r["targets"][0]["message"]
    r = await _rollout(t["id"], ["t1"], replace_unmanaged=True)
    assert r["targets"][0]["status"] == "failed" and "live" in r["targets"][0]["message"], (
        "a live workflow is never replaced by one with unresolved credentials")
    r = await _rollout(t["id"], ["t1"], replace_unmanaged=True, cred_overrides={"t1": {"cred-src-1": "cred-t1"}})
    assert r["targets"][0]["status"] == "succeeded" and r["targets"][0]["workflow_id"] == "own"
    assert fleet["t1"].workflows["own"]["active"] is True, "a live workflow stays live"


async def test_canary_failure_stops_the_rest(fleet):
    fleet["t1"].down = True
    t = await _template(fleet)
    r = await _rollout(t["id"], ["t1", "t2"], canary=1)
    assert r["status"] == "halted"
    assert [x["status"] for x in r["targets"]] == ["failed", "skipped"]
    assert fleet["t2"].workflows == {}


async def test_pinned_copy_is_skipped(fleet):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])
    link = await storage.get_link_for(t["id"], "t1")
    await storage.set_link_pinned(link["id"], True)
    fleet["src"].workflows["wf-src"] = _wf(batch=99)
    await service.publish_version(t["id"])
    r = await _rollout(t["id"], ["t1"], on_local_changes="overwrite")
    assert r["targets"][0]["status"] == "skipped" and "Pinned" in r["targets"][0]["message"]


async def test_adopt_publishes_a_copy_as_the_next_version(fleet):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1", "t2"], cred_overrides={"t1": {"cred-src-1": "cred-t1"}})
    _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] = 7
    out = await service.adopt_copy(await storage.get_link_for(t["id"], "t1"))
    assert out["version"] == 2 and out["unmapped_credentials"] == []
    v2 = await storage.get_version(t["id"], 2)
    fetch = _node(v2["definition"], "Fetch orders")
    assert fetch["parameters"]["batchSize"] == 7
    assert fetch["credentials"]["httpHeaderAuth"]["id"] == "cred-src-1", "mapped back to the source id"
    assert not any(n["name"] == MARKER_NODE_NAME for n in v2["definition"]["nodes"])
    links = {lk["instance_id"]: lk for lk in await storage.list_links(template_id=t["id"])}
    assert links["t1"]["status"] == "in_sync" and links["t2"]["status"] == "update_available"


async def test_publishing_an_unchanged_source_is_refused(fleet):
    t = await _template(fleet)
    with pytest.raises(service.TemplateError, match="has not changed"):
        await service.publish_version(t["id"])


async def test_deleted_copy_reads_as_missing(fleet):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])
    fleet["t1"].workflows.clear()
    status = await service.check_link(await storage.get_link_for(t["id"], "t1"))
    assert status["status"] == "missing"


async def test_source_instance_is_never_a_target(fleet):
    t = await _template(fleet)
    r = await _rollout(t["id"], ["src"])
    assert r["targets"][0]["status"] == "skipped"
    assert list(fleet["src"].workflows) == ["wf-src"]


# ── Drift alerts and badges ──────────────────────────────────────────────────


async def test_drift_opens_an_alert_once_and_resolving_it_closes_it(fleet):
    from backend.modules.alerts import store as alert_store

    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])
    link = await storage.get_link_for(t["id"], "t1")
    drift_key = f"template|{link['id']}|drift"
    assert await alert_store.open_by_key(drift_key) is None

    _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] = 5
    await service.check_link(link)
    await service.check_link(link)                       # the next scan touches, it does not reopen
    alert = await alert_store.open_by_key(drift_key)
    assert alert and alert["kind"] == "system" and alert["instance_id"] == "t1"
    assert "Order sync" in alert["title"]

    await _rollout(t["id"], ["t1"], on_local_changes="overwrite")
    assert (await storage.get_link_for(t["id"], "t1"))["status"] == "in_sync"
    assert await alert_store.open_by_key(drift_key) is None


async def test_pinned_copy_does_not_alert_and_a_deleted_copy_does(fleet):
    from backend.modules.alerts import store as alert_store

    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])
    link = await storage.get_link_for(t["id"], "t1")
    await storage.set_link_pinned(link["id"], True)
    _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] = 5
    await service.check_link(await storage.get_link_for(t["id"], "t1"))
    assert await alert_store.open_by_key(f"template|{link['id']}|drift") is None

    await storage.set_link_pinned(link["id"], False)
    fleet["t1"].workflows.clear()
    await service.check_link(await storage.get_link_for(t["id"], "t1"))
    missing = await alert_store.open_by_key(f"template|{link['id']}|missing")
    assert missing and missing["severity"] == "high"
    await service.clear_alerts(link["id"])
    assert await alert_store.open_by_key(f"template|{link['id']}|missing") is None


async def test_badges_name_the_link_so_the_list_can_open_its_diff(fleet):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])
    rows = await service.instance_badges(["t1"])
    link = await storage.get_link_for(t["id"], "t1")
    assert [(r["link_id"], r["template_name"], r["status"]) for r in rows] == [(link["id"], "Order sync", "in_sync")]


# ── Per-customer parameters ──────────────────────────────────────────────────

_URL = {"key": "base_url", "label": "Orders API URL", "node": "Fetch orders", "path": "url", "required": True}
_BATCH = {"key": "batch", "label": "Batch size", "node": "Fetch orders", "path": "batchSize"}


async def _param_template(fleet, *spec) -> dict:
    t = await _template(fleet)
    await service.save_parameters(t["id"], list(spec or [_URL]))
    return await storage.get_template(t["id"])


def test_parameter_spec_is_checked_against_the_workflow():
    from backend.modules.n8n_templates import params

    spec, errors = params.validate_spec([
        _URL,
        {"key": "Bad Key", "node": "Fetch orders", "path": "url"},
        {"key": "nope", "node": "Fetch orders", "path": "missing"},
        {"key": "rule", "node": "Schedule", "path": "rule"},
        {"key": "dup", "node": "Fetch orders", "path": "url"},
    ], _wf())
    assert [p["key"] for p in spec] == ["base_url"] and spec[0]["kind"] == "string"
    assert len(errors) == 4
    assert any("not a single value" in e for e in errors)

    fields = {(f["node"], f["path"]) for f in params.candidates(_wf())}
    assert ("Fetch orders", "url") in fields and ("Schedule", "rule.interval.0.field") in fields
    # Values past 200 characters are cut for display; the digest still tells two of them apart.
    wf = _wf()
    _node(wf, "Shape")["parameters"]["long"] = "x" * 250 + "a"
    _node(wf, "Fetch orders")["parameters"]["long"] = "x" * 250 + "b"
    long = [f for f in params.candidates(wf) if f["path"] == "long"]
    assert len(long) == 2 and long[0]["value"] == long[1]["value"] and long[0]["digest"] != long[1]["digest"]

    batch = params.validate_spec([_BATCH], _wf())[0]
    out, problems = params.apply(_wf(), batch, {"batch": "25"})
    assert _node(out, "Fetch orders")["parameters"]["batchSize"] == 25 and not problems
    assert params.check_values(batch, {"batch": "lots"}, _wf()) == ["Batch size: 'lots' is not a number"]

    # One parameter, two fields holding the same id; mixing kinds is refused.
    wf = _wf()
    _node(wf, "Shape")["parameters"]["table"] = "tbl-1"
    _node(wf, "Fetch orders")["parameters"]["table"] = "tbl-1"
    table, errors = params.validate_spec([{"key": "table", "fields": [
        {"node": "Shape", "path": "table"}, {"node": "Fetch orders", "path": "table"}]}], wf)
    assert not errors
    out, _ = params.apply(wf, table, {"table": "tbl-acme"})
    assert _node(out, "Shape")["parameters"]["table"] == _node(out, "Fetch orders")["parameters"]["table"] == "tbl-acme"
    assert params.validate_spec([{"key": "x", "fields": [{"node": "Shape", "path": "table"},
                                                         {"node": "Fetch orders", "path": "batchSize"}]}], wf)[1]


async def test_each_copy_gets_its_own_values_and_they_are_not_drift(fleet):
    t = await _param_template(fleet)
    pf = await service.preflight(t["id"], None, [service.get_instance_by_id("t1")], {})
    assert pf["targets"][0]["status"] == "blocked" and "Orders API URL" in pf["targets"][0]["message"]

    r = await _rollout(t["id"], ["t1", "t2"], params={"t1": {"base_url": "https://acme.example/api"},
                                                      "t2": {"base_url": "https://globex.example/api"}})
    assert [x["status"] for x in r["targets"]] == ["succeeded", "succeeded"]
    assert _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["url"] == "https://acme.example/api"
    assert _node(_copy(fleet["t2"]), "Fetch orders")["parameters"]["url"] == "https://globex.example/api"
    assert _node(fleet["src"].workflows["wf-src"], "Fetch orders")["parameters"]["url"].endswith("/v1")
    links = {lk["instance_id"]: lk for lk in await storage.list_links(template_id=t["id"])}
    assert links["t1"]["status"] == links["t2"]["status"] == "in_sync"
    assert links["t1"]["params"] == {"base_url": "https://acme.example/api"}

    # A hand edit still shows, and only that edit.
    _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] = 5
    detail = await service.link_detail(await storage.get_link_for(t["id"], "t1"))
    assert [f["path"] for f in detail["local"]["nodes"][0]["fields"]] == ["parameters.batchSize"]
    assert detail["parameters"]["values"] == {"base_url": "https://acme.example/api"}


async def test_a_new_version_keeps_each_copys_values(fleet):
    t = await _param_template(fleet)
    await _rollout(t["id"], ["t1"], params={"t1": {"base_url": "https://acme.example/api"}})
    fleet["src"].workflows["wf-src"] = _wf(code="return items.slice(0, 5);")
    await service.publish_version(t["id"])

    detail = await service.link_detail(await storage.get_link_for(t["id"], "t1"))
    assert [n["name"] for n in detail["update"]["nodes"]] == ["Shape"], "the customer's URL is not an update"

    r = await _rollout(t["id"], ["t1"])
    assert r["targets"][0]["status"] == "succeeded"
    wf = _copy(fleet["t1"])
    assert _node(wf, "Fetch orders")["parameters"]["url"] == "https://acme.example/api"
    assert _node(wf, "Shape")["parameters"]["jsCode"] == "return items.slice(0, 5);"
    assert (await storage.get_link_for(t["id"], "t1"))["status"] == "in_sync"


async def test_changing_a_copys_value_writes_it_and_keeps_local_edits(fleet):
    t = await _param_template(fleet)
    await _rollout(t["id"], ["t1"], params={"t1": {"base_url": "https://acme.example/api"}})
    _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] = 5

    link = await storage.get_link_for(t["id"], "t1")
    rid = await service.set_copy_values("default", link, {"base_url": "https://acme.example/v2"})
    row = (await storage.get_rollout(rid))["targets"][0]
    assert row["status"] == "succeeded" and row["action"] == "merged"
    params = _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]
    assert params == {"url": "https://acme.example/v2", "batchSize": 5}
    link = await storage.get_link_for(t["id"], "t1")
    assert link["version"] == 1 and link["params"] == {"base_url": "https://acme.example/v2"}
    assert link["status"] == "modified" and link["change_count"] == 1

    # Someone also edited that very field by hand: refused, nothing written, values unchanged.
    _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["url"] = "https://hand.example"
    rid = await service.set_copy_values("default", link, {"base_url": "https://acme.example/v3"})
    row = (await storage.get_rollout(rid))["targets"][0]
    assert row["status"] == "failed" and "conflict" in row["message"]
    assert _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["url"] == "https://hand.example"
    assert (await storage.get_link_for(t["id"], "t1"))["params"] == {"base_url": "https://acme.example/v2"}


async def test_clearing_a_value_goes_back_to_the_template_and_rollback_restores_it(fleet):
    t = await _param_template(fleet, _BATCH)
    await _rollout(t["id"], ["t1"], params={"t1": {"batch": "10"}})
    assert _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] == 10

    link = await storage.get_link_for(t["id"], "t1")
    rid = await service.set_copy_values("default", link, {"batch": ""})
    assert _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] == 50
    assert (await storage.get_link_for(t["id"], "t1"))["params"] == {}

    await service.rollback_rollout(rid)
    assert _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] == 10
    link = await storage.get_link_for(t["id"], "t1")
    assert link["params"] == {"batch": "10"}
    assert link["status"] == "in_sync"


async def test_adopting_a_copy_does_not_make_its_values_everyones_default(fleet):
    t = await _param_template(fleet)
    await _rollout(t["id"], ["t1"], params={"t1": {"base_url": "https://acme.example/api"}})
    _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] = 7
    out = await service.adopt_copy(await storage.get_link_for(t["id"], "t1"))
    v2 = _node((await storage.get_version(t["id"], out["version"]))["definition"], "Fetch orders")["parameters"]
    assert v2 == {"url": "https://api.example.com/v1", "batchSize": 7}
    link = await storage.get_link_for(t["id"], "t1")
    assert link["status"] == "in_sync" and link["params"] == {"base_url": "https://acme.example/api"}


# ── Per-copy credentials ─────────────────────────────────────────────────────


def _cred_of(fake: FakeN8n) -> str:
    return _node(_copy(fake), "Fetch orders")["credentials"]["httpHeaderAuth"]["id"]


async def test_picking_a_copys_credential_writes_it_and_is_not_drift(fleet):
    fleet["t1"].credentials = [{"id": "cred-t1", "name": "Acme orders key", "type": "httpHeaderAuth"},
                               {"id": "cred-x", "name": "Slack", "type": "slackApi"}]
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])
    assert _cred_of(fleet["t1"]) == "cred-src-1", "nothing to map to yet: left unresolved"

    link = await storage.get_link_for(t["id"], "t1")
    info = await service.copy_credentials(link)
    slot = info["slots"][0]
    assert info["listing"] and slot["source_id"] == "cred-src-1" and slot["nodes"] == ["Fetch orders"]
    assert slot["target_id"] == "" and [o["id"] for o in slot["options"]] == ["cred-t1"]

    with pytest.raises(service.TemplateError, match="not a httpHeaderAuth credential"):
        await service.set_copy_credentials("default", link, {"cred-src-1": "cred-x"})

    rid = await service.set_copy_credentials("default", link, {"cred-src-1": "cred-t1"})
    row = (await storage.get_rollout(rid))["targets"][0]
    assert row["status"] == "succeeded" and row["unmapped"] == []
    assert _cred_of(fleet["t1"]) == "cred-t1"
    link = await storage.get_link_for(t["id"], "t1")
    assert link["cred_map"] == {"cred-src-1": "cred-t1"} and link["version"] == 1 and link["status"] == "in_sync"
    assert (await service.copy_credentials(link))["slots"][0]["target_name"] == "Acme orders key"


async def test_repicking_a_credential_keeps_local_edits(fleet):
    fleet["t1"].credentials = [{"id": "cred-t1", "name": "Old key", "type": "httpHeaderAuth"},
                               {"id": "cred-t1b", "name": "New key", "type": "httpHeaderAuth"}]
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"], cred_overrides={"t1": {"cred-src-1": "cred-t1"}})
    _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] = 5

    rid = await service.set_copy_credentials("default", await storage.get_link_for(t["id"], "t1"),
                                             {"cred-src-1": "cred-t1b"})
    row = (await storage.get_rollout(rid))["targets"][0]
    assert row["status"] == "succeeded" and row["action"] == "merged"
    assert _cred_of(fleet["t1"]) == "cred-t1b"
    assert _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] == 5
    link = await storage.get_link_for(t["id"], "t1")
    assert link["cred_map"] == {"cred-src-1": "cred-t1b"} and link["status"] == "modified"


async def test_a_credential_switched_by_hand_is_drift_and_overwrite_puts_it_back(fleet):
    from backend.modules.alerts import store as alert_store

    t = await _template(fleet)
    await _rollout(t["id"], ["t1"], cred_overrides={"t1": {"cred-src-1": "cred-t1"}})
    _node(_copy(fleet["t1"]), "Fetch orders")["credentials"]["httpHeaderAuth"] = {"id": "cred-rogue", "name": "Rogue"}

    link = await storage.get_link_for(t["id"], "t1")
    status = await service.check_link(link)
    assert status["status"] == "modified" and status["summary"] == "1 credential switched"
    assert await alert_store.open_by_key(f"template|{link['id']}|drift")
    detail = await service.link_detail(await storage.get_link_for(t["id"], "t1"))
    sw = detail["local"]["credentials"][0]
    assert (sw["node"], sw["before_id"], sw["after_id"], sw["after"]) == ("Fetch orders", "cred-t1", "cred-rogue",
                                                                          "Rogue")

    r = await _rollout(t["id"], ["t1"], on_local_changes="overwrite")
    assert r["targets"][0]["status"] == "succeeded"
    assert _cred_of(fleet["t1"]) == "cred-t1"
    assert (await storage.get_link_for(t["id"], "t1"))["status"] == "in_sync"


async def test_a_merge_keeps_a_credential_switched_by_hand_even_where_the_template_changed_the_node(fleet):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"], cred_overrides={"t1": {"cred-src-1": "cred-t1"}})
    _node(_copy(fleet["t1"]), "Fetch orders")["credentials"]["httpHeaderAuth"] = {"id": "cred-rogue", "name": "Rogue"}

    fleet["src"].workflows["wf-src"] = _wf(batch=100)                    # v2 changes that same node
    await service.publish_version(t["id"])
    r = await _rollout(t["id"], ["t1"], on_local_changes="merge")
    assert r["targets"][0]["action"] == "merged"
    assert _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] == 100
    assert _cred_of(fleet["t1"]) == "cred-rogue", "a merge keeps local changes, the switched credential too"
    status = await service.check_link(await storage.get_link_for(t["id"], "t1"))
    assert status["status"] == "modified" and status["summary"] == "1 credential switched"


async def test_a_credential_filled_in_on_the_instance_is_learned_not_drift(fleet):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])                                     # nothing to map to: left unresolved
    _node(_copy(fleet["t1"]), "Fetch orders")["credentials"]["httpHeaderAuth"] = {"id": "cred-t1", "name": "Mine"}
    status = await service.check_link(await storage.get_link_for(t["id"], "t1"))
    assert status["status"] == "in_sync"
    assert (await storage.get_link_for(t["id"], "t1"))["cred_map"] == {"cred-src-1": "cred-t1"}

    # A new version keeps it.
    fleet["src"].workflows["wf-src"] = _wf(code="return items.slice(0, 5);")
    await service.publish_version(t["id"])
    r = await _rollout(t["id"], ["t1"])
    assert r["targets"][0]["status"] == "succeeded" and r["targets"][0]["unmapped"] == []
    assert _cred_of(fleet["t1"]) == "cred-t1"


async def test_the_rollout_wizard_plans_credentials_per_target(fleet):
    fleet["t1"].credentials = [{"id": "cred-t1", "name": "Acme key", "type": "httpHeaderAuth"}]
    fleet["t2"].credentials = [{"id": "cred-t2a", "name": "Globex A", "type": "httpHeaderAuth"},
                               {"id": "cred-t2b", "name": "Globex B", "type": "httpHeaderAuth"}]
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"], cred_overrides={"t1": {"cred-src-1": "cred-t1"}})

    plan = await service.credential_plan(t["id"], None, [service.get_instance_by_id(i) for i in ("t1", "t2", "src")])
    assert plan["slots"] == [{"source_id": "cred-src-1", "cred_type": "httpHeaderAuth", "source_name": "Orders API"}]
    by = {r["instance_id"]: r for r in plan["targets"]}
    assert by["src"]["skipped"]
    assert by["t1"]["picks"] == {"cred-src-1": "cred-t1"}
    assert by["t2"]["picks"] == {"cred-src-1": ""}
    assert [o["id"] for o in by["t2"]["options"]["cred-src-1"]] == ["cred-t2a", "cred-t2b"]
    # Only the lone credential of the slot's type is suggested, and never over a pick.
    assert by["t1"]["suggest"] == {} and by["t2"]["suggest"] == {}
    fleet["t2"].credentials = [{"id": "cred-t2a", "name": "Globex A", "type": "httpHeaderAuth"},
                               {"id": "cred-t2-mail", "name": "Mail", "type": "smtp"}]
    lone = await service.credential_plan(t["id"], None, [service.get_instance_by_id("t2")])
    assert lone["targets"][0]["picks"] == {"cred-src-1": ""}
    assert lone["targets"][0]["suggest"] == {"cred-src-1": "cred-t2a"}

    r = await _rollout(t["id"], ["t2"], cred_overrides={"t2": {"cred-src-1": "cred-t2b"}}, activate=True)
    assert r["targets"][0]["status"] == "succeeded" and r["targets"][0]["activated"]
    assert _cred_of(fleet["t2"]) == "cred-t2b"


async def test_picking_the_last_credential_can_activate_the_copy(fleet):
    fleet["t1"].credentials = [{"id": "cred-t1", "name": "Acme key", "type": "httpHeaderAuth"}]
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"], activate=True)
    assert _copy(fleet["t1"])["active"] is False, "unresolved credential: not activated"
    rid = await service.set_copy_credentials("default", await storage.get_link_for(t["id"], "t1"),
                                             {"cred-src-1": "cred-t1"}, activate=True)
    row = (await storage.get_rollout(rid))["targets"][0]
    assert row["status"] == "succeeded" and row["activated"]
    assert _copy(fleet["t1"])["active"] is True


async def test_responses_link_each_copy_to_its_n8n_editor(fleet):
    import importlib

    # The package's `router` attribute is the APIRouter; the module holds the route functions.
    trouter = importlib.import_module("backend.modules.n8n_templates.router")

    t = await _template(fleet)
    r = await _rollout(t["id"], ["t1"], cred_overrides={"t1": {"cred-src-1": "cred-t1"}})
    wf_id = _copy(fleet["t1"])["id"]
    want = f"http://t1.test:5678/workflow/{wf_id}"

    shown = await trouter.get_rollout(r["id"], "all")
    assert shown["targets"][0]["workflow_url"] == want

    detail = await trouter.get_template(t["id"], workspace="all")
    assert detail["links"][0]["workflow_url"] == want
    assert detail["template"]["source_workflow_url"] == "http://src.test:5678/workflow/wf-src"

    editor = trouter._Editor()
    assert editor.url("t1", "") == "" and editor.url("nope", "x") == ""
    assert editor.url("t1", "a/b") == "http://t1.test:5678/workflow/a%2Fb"


# ── Error workflow (template bundles spec, phase 0) ──────────────────────────


def _copy_of(fake: FakeN8n) -> dict:
    """The managed copy on an instance that also holds other workflows."""
    return next(w for w in fake.workflows.values() if w.get("name") == "Order sync")


def _give_handler(fake: FakeN8n, wid: str) -> None:
    fake.workflows[wid] = {"id": wid, "name": "Global Error Handler → AgeniusDesk", "active": True, "nodes": [],
                           "connections": {}, "settings": {}, "tags": []}


async def test_a_copy_never_gets_the_sources_error_workflow(fleet):
    fleet["src"].workflows["wf-src"]["settings"]["errorWorkflow"] = "err-src"
    _give_handler(fleet["t1"], "handler-t1")
    t = await _template(fleet)

    pf = await service.preflight(t["id"], None, [service.get_instance_by_id(i) for i in ("t1", "t2")], {})
    by = {r["instance_id"]: r for r in pf["targets"]}
    assert by["t1"]["error_workflow"] == {"id": "handler-t1", "how": "handler"}
    assert "this instance's error handler" in by["t1"]["message"]
    assert by["t2"]["error_workflow"] == {"id": "", "how": "none"}
    assert "no error handler" in by["t2"]["message"]

    await _rollout(t["id"], ["t1", "t2"])
    assert _copy_of(fleet["t1"])["settings"]["errorWorkflow"] == "handler-t1"
    assert "errorWorkflow" not in _copy(fleet["t2"])["settings"]
    links = {lk["instance_id"]: lk for lk in await storage.list_links(template_id=t["id"])}
    assert links["t1"]["status"] == links["t2"]["status"] == "in_sync"
    assert "error_workflow_from_source" not in links["t1"]["status_detail"]


async def test_a_copy_holding_the_sources_id_is_reported_and_fixed_on_the_next_rollout(fleet):
    fleet["src"].workflows["wf-src"]["settings"]["errorWorkflow"] = "err-src"
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])
    # What rollouts wrote before this fix: the source's id.
    _copy(fleet["t1"])["settings"]["errorWorkflow"] = "err-src"
    link = await storage.get_link_for(t["id"], "t1")
    st = await service.check_link(link)
    assert st["status"] == "in_sync", "the copy did not choose it, so it is not a local change"
    assert st["error_workflow_from_source"] == "err-src"
    assert (await service.link_detail(await storage.get_link_for(t["id"], "t1")))["error_workflow"] == {
        "id": "err-src", "from_source": True}

    _give_handler(fleet["t1"], "handler-t1")
    r = await _rollout(t["id"], ["t1"])
    assert r["targets"][0]["status"] == "succeeded", "an otherwise in-sync copy is still rewritten"
    assert _copy_of(fleet["t1"])["settings"]["errorWorkflow"] == "handler-t1"
    assert "error_workflow_from_source" not in (await storage.get_link_for(t["id"], "t1"))["status_detail"]

    r = await _rollout(t["id"], ["t1"])
    assert r["targets"][0]["status"] == "skipped", "and once fixed, it is in sync again"


async def test_an_error_workflow_set_on_the_instance_is_kept(fleet):
    fleet["src"].workflows["wf-src"]["settings"]["errorWorkflow"] = "err-src"
    _give_handler(fleet["t1"], "handler-t1")
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])
    _copy_of(fleet["t1"])["settings"]["errorWorkflow"] = "their-own"
    st = await service.check_link(await storage.get_link_for(t["id"], "t1"))
    assert st["status"] == "in_sync" and "error_workflow_from_source" not in st

    await service.publish_version(t["id"], force=True)
    await _rollout(t["id"], ["t1"], on_local_changes="overwrite")
    assert _copy_of(fleet["t1"])["settings"]["errorWorkflow"] == "their-own"


async def test_light_badges_and_summary_match_the_full_link_rows(fleet):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1", "t2"])
    # Make one copy drift.
    _node(_copy(fleet["t1"]), "Shape")["parameters"]["jsCode"] = "return [];"
    await service.refresh_template(t["id"])

    full = sorted(await service.instance_badges(None), key=lambda r: r["link_id"])
    light = sorted(await storage.badge_rows(None, None), key=lambda r: r["link_id"])
    assert light == full
    assert await storage.badge_rows(["t2"], None) == [r for r in full if r["instance_id"] == "t2"]
    assert await storage.badge_rows([], None) == []
    assert await storage.badge_rows(None, "another-org") == []

    s = await storage.copy_summary(None, None, service.DRIFTED)
    assert s["counts"] == {"modified": 1, "in_sync": 1}
    assert [r["instance_id"] for r in s["top"]] == ["t1"] and s["top"][0]["change_count"] >= 1
    assert (await storage.copy_summary(["t2"], None, service.DRIFTED))["top"] == []


# ── One active rollout per template; rollouts a restart interrupted ──────────


async def _age_rollout(rollout_id: str, status: str = "running") -> None:
    """Make a rollout look like one whose process died: active, heartbeat long gone."""
    from backend.database import get_db

    db = await get_db()
    await db.execute("UPDATE template_rollouts SET status = ?, heartbeat_at = agd_now('-10 minutes'), "
                     "created_at = agd_now('-10 minutes'), finished_at = NULL WHERE id = ?", (status, rollout_id))


async def test_a_second_rollout_of_a_template_is_refused_while_one_runs(fleet):
    t = await _template(fleet)
    running = await storage.create_rollout("default", t["id"], 1, {}, [service.get_instance_by_id("t1")])
    with pytest.raises(service.TemplateError, match="Another rollout of this template is running"):
        await _rollout(t["id"], ["t2"])
    assert fleet["t2"].workflows == {}, "nothing written"
    with pytest.raises(service.TemplateError, match="Another rollout"):
        await service.adopt_copy({"template_id": t["id"], "instance_id": "t1", "workflow_id": "x", "id": "x"})

    await storage.finish_rollout(running, "completed")
    assert (await _rollout(t["id"], ["t2"]))["status"] == "completed"


async def test_concurrent_starts_let_exactly_one_through(fleet):
    t = await _template(fleet)
    targets = [service.get_instance_by_id("t1")]
    results = await asyncio.gather(
        *(service.start_rollout("default", t["id"], None, targets, {}, background=False) for _ in range(3)),
        return_exceptions=True)
    assert sum(isinstance(r, str) for r in results) == 1
    assert all("Another rollout" in str(r) for r in results if not isinstance(r, str))


async def test_a_rollout_interrupted_by_a_restart_is_halted_and_can_be_rolled_back(fleet):
    import importlib

    trouter = importlib.import_module("backend.modules.n8n_templates.router")
    t = await _template(fleet)
    r = await _rollout(t["id"], ["t1", "t2"])
    assert {x["status"] for x in r["targets"]} == {"succeeded"}
    # Pretend the process died after t1: t2 never finished, the rollout still reads running.
    await storage.update_target(next(x["id"] for x in r["targets"] if x["instance_id"] == "t2"), status="running")
    await _age_rollout(r["id"])

    shown = await trouter.get_rollout(r["id"], "all")
    assert shown["status"] == "halted"
    by = {x["instance_id"]: x for x in shown["targets"]}
    assert by["t1"]["status"] == "succeeded"
    assert by["t2"]["status"] == "failed" and "Interrupted by a restart" in by["t2"]["message"]

    res = await service.rollback_rollout(r["id"])
    assert res["status"] == "rolled_back" and res["rolled_back"] == 2
    assert fleet["t1"].workflows == {}, "what t1 got is undone"
    assert fleet["t2"].workflows == {}, "and so is what the interrupted t2 had already written"


async def test_a_live_rollout_is_not_taken_for_an_interrupted_one(fleet):
    t = await _template(fleet)
    rid = await storage.create_rollout("default", t["id"], 1, {}, [service.get_instance_by_id("t1")])
    assert await service.recover_interrupted() == []
    assert (await storage.get_rollout(rid))["status"] == "running"
    with pytest.raises(service.TemplateError, match="still running"):
        await service.rollback_rollout(rid)


async def test_a_rollback_holds_the_template_and_a_stale_one_is_released(fleet):
    t = await _template(fleet)
    r = await _rollout(t["id"], ["t1"])
    other = await _rollout(t["id"], ["t2"])
    assert await storage.claim_for_rollback(r["id"]) is True
    with pytest.raises(service.TemplateError, match="rollback of this template is in progress"):
        await _rollout(t["id"], ["t1"])
    with pytest.raises(service.TemplateError, match="rollback of this template is in progress"):
        await service.rollback_rollout(other["id"])
    # The process doing that rollback dies: the template is released and the rollback can be retried.
    await _age_rollout(r["id"], status="rolling_back")
    res = await service.rollback_rollout(r["id"])
    assert res["status"] == "rolled_back"


async def test_a_copy_action_refuses_when_the_copy_moved_on_meanwhile(fleet):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])
    stale = await storage.get_link_for(t["id"], "t1")          # the panel reads the copy on v1...
    fleet["src"].workflows["wf-src"] = _wf(url="https://api.example.com/v2")
    await service.publish_version(t["id"])
    await _rollout(t["id"], ["t1"])                             # ...and a rollout moves it to v2 meanwhile
    assert (await storage.get_link_for(t["id"], "t1"))["version"] == 2
    with pytest.raises(service.TemplateError, match="changed while you were editing"):
        await service.start_rollout("default", t["id"], int(stale["version"]), [service.get_instance_by_id("t1")],
                                    {"on_local_changes": "merge"}, background=False, expect_link=stale)
    assert len(await storage.list_rollouts("default", t["id"])) == 2, "the refused rollout leaves no record"
    assert await storage.active_rollout(t["id"]) is None


async def test_learning_a_filled_credential_never_rewrites_a_newer_map(fleet):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"], cred_overrides={"t1": {"cred-src-1": "cred-t1"}})
    link = await storage.get_link_for(t["id"], "t1")
    # A rollout re-picked the slot after the drift check read the link...
    await storage.upsert_link(t["id"], "t1", link["workflow_id"], link["version"],
                              {"cred-src-1": "cred-new", "cred-src-2": "cred-b"},
                              link["deployed_fingerprint"], link["baseline"], link["params"])
    # ...and the drift check, still holding its old read, learns two slots.
    await storage.learn_link_creds(link["id"], {"cred-src-1": "cred-stale", "cred-src-3": "cred-c"})
    assert (await storage.get_link(link["id"]))["cred_map"] == {
        "cred-src-1": "cred-new", "cred-src-2": "cred-b", "cred-src-3": "cred-c"}


# ── Review fixes: interrupted writes, merges, renames, activation, locking, scope ──


async def test_a_target_interrupted_mid_write_still_rolls_back(fleet, monkeypatch):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])
    fleet["src"].workflows["wf-src"] = _wf(url="https://api.example.com/v2")
    await service.publish_version(t["id"])
    real = service.client.update_workflow

    async def dies_after_writing(*a, **kw):
        await real(*a, **kw)
        raise RuntimeError("process died")

    monkeypatch.setattr(service.client, "update_workflow", dies_after_writing)
    r = await _rollout(t["id"], ["t1"])
    monkeypatch.setattr(service.client, "update_workflow", real)
    row = r["targets"][0]
    assert row["promotion_run_id"], "the run is stored on the target before the write"
    assert _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["url"].endswith("/v2")
    await storage.update_target(row["id"], status="running")
    await _age_rollout(r["id"])
    await service.recover_interrupted(t["id"])
    res = await service.rollback_rollout(r["id"])
    assert res["rolled_back"] == 1
    assert _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["url"].endswith("/v1")


async def test_a_merge_never_writes_a_live_copy_with_an_unresolved_credential(fleet):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"], cred_overrides={"t1": {"cred-src-1": "cred-t1"}}, activate=True)
    assert _copy(fleet["t1"])["active"] is True
    _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] = 5
    v2 = _wf()
    v2["nodes"].append({"id": "n9", "name": "Notify", "type": "n8n-nodes-base.slack", "typeVersion": 2,
                        "position": [660, 0], "parameters": {"text": "done"},
                        "credentials": {"slackApi": {"id": "cred-src-2", "name": "Slack"}}})
    fleet["src"].workflows["wf-src"] = v2
    await service.publish_version(t["id"])
    before = copy.deepcopy(_copy(fleet["t1"]))
    r = await _rollout(t["id"], ["t1"], on_local_changes="merge")
    assert r["targets"][0]["status"] == "failed" and "live" in r["targets"][0]["message"]
    assert _copy(fleet["t1"]) == before


async def test_a_renamed_copy_is_a_local_change_that_skip_keeps(fleet):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])
    _copy(fleet["t1"])["name"] = "Order sync (Acme)"
    fleet["src"].workflows["wf-src"] = _wf(url="https://api.example.com/v2")
    await service.publish_version(t["id"])
    r = await _rollout(t["id"], ["t1"])
    assert r["targets"][0]["status"] == "skipped" and "local change" in r["targets"][0]["message"]
    assert _copy(fleet["t1"])["name"] == "Order sync (Acme)"


async def test_the_copy_panel_can_activate_without_changing_a_credential(fleet):
    fleet["t1"].credentials = [{"id": "cred-t1", "name": "Acme key", "type": "httpHeaderAuth"}]
    t = await _template(fleet)
    await _rollout(t["id"], ["t2"])
    with pytest.raises(service.TemplateError, match="unresolved"):
        await service.set_copy_credentials("default", await storage.get_link_for(t["id"], "t2"), {}, activate=True)
    await _rollout(t["id"], ["t1"], cred_overrides={"t1": {"cred-src-1": "cred-t1"}})
    assert _copy(fleet["t1"])["active"] is False
    rid = await service.set_copy_credentials("default", await storage.get_link_for(t["id"], "t1"), {}, activate=True)
    row = (await storage.get_rollout(rid))["targets"][0]
    assert row["status"] == "succeeded" and row["activated"]
    assert _copy(fleet["t1"])["active"] is True


async def test_a_failed_first_publish_leaves_no_template(fleet, monkeypatch):
    async def boom(_wf_id):
        raise RuntimeError("source answered 500")

    monkeypatch.setattr(service, "_fetch_workflow_or_none", boom)
    with pytest.raises(RuntimeError):
        await _template(fleet)
    assert await storage.list_templates("default") == []


async def test_a_template_is_not_deleted_while_a_rollout_runs(fleet):
    import importlib

    from fastapi import HTTPException

    trouter = importlib.import_module("backend.modules.n8n_templates.router")
    t = await _template(fleet)
    running = await storage.create_rollout("default", t["id"], 1, {}, [service.get_instance_by_id("t1")])
    with pytest.raises(HTTPException) as e:
        await trouter.delete_template(t["id"], None)
    assert e.value.status_code == 409 and await storage.get_template(t["id"])
    await storage.finish_rollout(running, "completed")
    assert (await trouter.delete_template(t["id"], None)) == {"ok": True}


async def test_adopting_holds_the_template_against_a_rollout(fleet, monkeypatch):
    t = await _template(fleet)
    await _rollout(t["id"], ["t1"])
    _node(_copy(fleet["t1"]), "Fetch orders")["parameters"]["batchSize"] = 7
    real = service._adopt
    seen = []

    async def racing(link, inst, note):
        with pytest.raises(service.TemplateError, match="Another rollout"):
            await _rollout(t["id"], ["t2"])
        seen.append(True)
        return await real(link, inst, note)

    monkeypatch.setattr(service, "_adopt", racing)
    out = await service.adopt_copy(await storage.get_link_for(t["id"], "t1"))
    assert seen and out["version"] == 2
    assert await storage.active_rollout(t["id"]) is None, "the hold is released"
    assert fleet["t2"].workflows == {}


async def test_a_same_type_credential_switch_on_the_source_publishes(fleet):
    t = await _template(fleet)
    fleet["src"].workflows["wf-src"] = _wf(cred_id="cred-src-9")
    status = await service.source_status(t)
    assert status["unpublished_changes"] is True
    assert (await service.publish_version(t["id"]))["version"] == 2


@pytest.fixture()
def member_of_t1(fleet):
    """A member who holds the operator role on one workspace, holding only t1."""
    from types import SimpleNamespace

    from backend import config, workspaces

    config.set_workspace_cache([{"id": "ws_a", "org_id": "default", "name": "A"}])
    config.set_instance_workspace("t1", "ws_a")
    m = {"org_role": "member", "workspace_roles": {"ws_a": "operator"}}
    workspaces.set_org("default", m)
    yield SimpleNamespace(scope={"agd_session": {"org_id": "default", "membership": m}})
    workspaces.set_org(None)
    config.set_workspace_cache(None)


async def test_a_member_sees_only_what_their_workspaces_reach(fleet, member_of_t1):
    import importlib

    from fastapi import HTTPException

    from backend import workspaces

    trouter = importlib.import_module("backend.modules.n8n_templates.router")
    workspaces.set_org(None)
    t = await _template(fleet)
    gid = await storage.save_group("default", "Tenants", "", "", ["t1", "t2"])
    both = await _rollout(t["id"], ["t1", "t2"])
    only_t2 = await _rollout(t["id"], ["t2"])
    workspaces.set_org("default", member_of_t1.scope["agd_session"]["membership"])

    g = (await trouter.list_groups())["groups"][0]
    assert g["instance_ids"] == ["t1"] and g["hidden_members"] == 1
    body = trouter.GroupBody(name="Tenants", instance_ids=["t1"])
    await trouter.update_group(gid, body, member_of_t1, "all")
    assert (await storage.get_group(gid))["instance_ids"] == ["t1", "t2"], "the hidden member is kept"
    returned = await trouter.update_group(gid, body, member_of_t1, "all")
    assert returned["instance_ids"] == ["t1"] and returned["hidden_members"] == 1, "the response names no hidden member"
    with pytest.raises(HTTPException) as e:
        await trouter.update_group(gid, trouter.GroupBody(name="Tenants", instance_ids=["t1", "t2"]),
                                   member_of_t1, "all")
    assert e.value.status_code in (403, 404), "a member cannot add an instance outside their workspaces"
    with pytest.raises(HTTPException) as e:
        await trouter.create_group(trouter.GroupBody(name="Mine", instance_ids=["t2"]), member_of_t1, "all")
    assert e.value.status_code in (403, 404)

    with pytest.raises(HTTPException) as e:
        await trouter.delete_group(gid)
    assert e.value.status_code == 403

    listed = (await trouter.list_rollouts("", 50, "all"))["rollouts"]
    assert {r["id"] for r in listed} == {both["id"]}
    shown = await trouter.get_rollout(both["id"], "all")
    assert [x["instance_id"] for x in shown["targets"]] == ["t1"]
    with pytest.raises(HTTPException):
        await trouter.get_rollout(only_t2["id"], "all")
    # The template is seen through the copy on t1; deleting it needs the source and every copy.
    assert [x["id"] for x in (await trouter.list_templates())["templates"]] == [t["id"]]
    with pytest.raises(HTTPException):
        await trouter.delete_template(t["id"], member_of_t1)


async def test_a_group_takes_only_instances_in_the_current_workspace(fleet):
    """Operator on workspace A and viewer on B, working in A: B's instance cannot be added to a group."""
    import importlib
    from types import SimpleNamespace

    from fastapi import HTTPException

    from backend import config, workspaces

    trouter = importlib.import_module("backend.modules.n8n_templates.router")
    config.set_workspace_cache([{"id": "ws_a", "org_id": "default", "name": "A"},
                                {"id": "ws_b", "org_id": "default", "name": "B"}])
    config.set_instance_workspace("t1", "ws_a")
    config.set_instance_workspace("t2", "ws_b")
    m = {"org_role": "member", "workspace_roles": {"ws_a": "operator", "ws_b": "viewer"}}
    req = SimpleNamespace(scope={"agd_session": {"org_id": "default", "membership": m}})
    workspaces.set_org("default", m)
    try:
        with pytest.raises(HTTPException) as e:
            await trouter.create_group(trouter.GroupBody(name="A only", instance_ids=["t1", "t2"]), req, "ws_a")
        assert e.value.status_code == 403
        made = await trouter.create_group(trouter.GroupBody(name="A only", instance_ids=["t1"]), req, "ws_a")
        assert made["instance_ids"] == ["t1"]
    finally:
        workspaces.set_org(None)
        config.set_workspace_cache(None)
