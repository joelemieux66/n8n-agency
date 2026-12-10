"""Template bundles: a template carries the workflows its root calls, its error workflow and
its Data Tables, and deploys them all or nothing with ids rewritten per copy.

Pure reference handling first (bundle.py), then rollouts against fake n8n instances that
also serve the Data Tables API.
"""

from __future__ import annotations

import copy
import itertools
import json

import httpx
import pytest
import respx

from backend.modules.n8n_templates import bundle, service, storage
from tests.test_templates import FakeN8n

ROOT, HELPER, LEAF, ERR, TABLE = "wf-root", "wf-helper", "wf-leaf", "wf-err", "dt-src-1"


def _rl(wid: str, name: str = "") -> dict:
    return {"__rl": True, "mode": "list", "value": wid, "cachedResultName": name,
            "cachedResultUrl": f"/workflow/{wid}"}


def _root(helper: str = HELPER, table: str = TABLE, err: str = "") -> dict:
    settings = {"executionOrder": "v1"}
    if err:
        settings["errorWorkflow"] = err
    return {
        "id": ROOT, "name": "Orchestrator", "active": False,
        "nodes": [
            {"id": "r1", "name": "Start", "type": "n8n-nodes-base.manualTrigger", "typeVersion": 1,
             "position": [0, 0], "parameters": {}},
            {"id": "r2", "name": "Call helper", "type": "n8n-nodes-base.executeWorkflow", "typeVersion": 1.2,
             "position": [200, 0], "parameters": {"workflowId": _rl(helper, "Helper")}},
            {"id": "r3", "name": "Log", "type": "n8n-nodes-base.dataTable", "typeVersion": 1.1,
             "position": [400, 0], "parameters": {"dataTableId": {"__rl": True, "mode": "id", "value": table,
                                                                 "cachedResultName": "runs"}}},
        ],
        "connections": {"Start": {"main": [[{"node": "Call helper", "type": "main", "index": 0}]]},
                        "Call helper": {"main": [[{"node": "Log", "type": "main", "index": 0}]]}},
        "settings": settings,
    }


def _helper(code: str = "return items;") -> dict:
    return {
        "id": HELPER, "name": "Helper", "active": False,
        "nodes": [
            {"id": "h1", "name": "When called", "type": "n8n-nodes-base.executeWorkflowTrigger", "typeVersion": 1.1,
             "position": [0, 0], "parameters": {}},
            {"id": "h2", "name": "Shape", "type": "n8n-nodes-base.code", "typeVersion": 2,
             "position": [200, 0], "parameters": {"jsCode": code}},
            {"id": "h3", "name": "Call leaf", "type": "n8n-nodes-base.executeWorkflow", "typeVersion": 1,
             "position": [400, 0], "parameters": {"workflowId": LEAF}},
        ],
        "connections": {"When called": {"main": [[{"node": "Shape", "type": "main", "index": 0}]]},
                        "Shape": {"main": [[{"node": "Call leaf", "type": "main", "index": 0}]]}},
        "settings": {"executionOrder": "v1", "callerPolicy": "workflowsFromAList", "callerIds": f"{ROOT},other-9"},
    }


def _leaf(url: str = "https://api.example.com/v1") -> dict:
    return {
        "id": LEAF, "name": "Leaf", "active": False,
        "nodes": [
            {"id": "l1", "name": "When called", "type": "n8n-nodes-base.executeWorkflowTrigger", "typeVersion": 1.1,
             "position": [0, 0], "parameters": {}},
            {"id": "l2", "name": "Post", "type": "n8n-nodes-base.httpRequest", "typeVersion": 4,
             "position": [200, 0], "parameters": {"url": url}},
        ],
        "connections": {"When called": {"main": [[{"node": "Post", "type": "main", "index": 0}]]}},
        "settings": {"executionOrder": "v1"},
    }


def _err() -> dict:
    return {
        "id": ERR, "name": "Orchestrator errors", "active": False,
        "nodes": [{"id": "e1", "name": "Error Trigger", "type": "n8n-nodes-base.errorTrigger", "typeVersion": 1,
                   "position": [0, 0], "parameters": {}}],
        "connections": {}, "settings": {"executionOrder": "v1"},
    }


# ── References (pure) ────────────────────────────────────────────────────────


def test_refs_finds_calls_tables_callers_and_expressions():
    wf = _root(err=ERR)
    wf["nodes"].append({"name": "Dynamic", "type": "@n8n/n8n-nodes-langchain.toolWorkflow",
                        "parameters": {"workflowId": {"__rl": True, "value": "={{ $json.id }}"}}})
    wf["nodes"].append({"name": "Inline", "type": "n8n-nodes-base.executeWorkflow",
                        "parameters": {"source": "parameter", "workflowJson": "{}"}})
    r = bundle.refs(wf)
    assert r["calls"] == [{"node": "Call helper", "id": HELPER}]
    assert r["tables"] == [{"node": "Log", "id": TABLE, "name": "runs"}]
    assert r["error_workflow"] == ERR
    assert r["expressions"] == [{"node": "Dynamic", "kind": "workflow"}]
    assert bundle.refs(_helper())["caller_ids"] == [ROOT, "other-9"]
    assert bundle.called_ids(_helper()) == [LEAF]


def test_rewrite_maps_locators_strings_callers_tables_and_error_workflow():
    wf = _helper()
    wf["settings"]["errorWorkflow"] = ERR
    out, notes = bundle.rewrite(wf, {LEAF: "t-leaf", ROOT: "t-root", ERR: "t-err"})
    assert out["nodes"][2]["parameters"]["workflowId"] == "t-leaf"
    assert out["settings"]["callerIds"] == "t-root"
    assert out["settings"]["errorWorkflow"] == "t-err"
    assert notes and "dropped" in notes[0]
    assert wf["nodes"][2]["parameters"]["workflowId"] == LEAF, "the input is never changed"

    root, _ = bundle.rewrite(_root(), {HELPER: "t-helper"}, {TABLE: "t-table"})
    loc = root["nodes"][1]["parameters"]["workflowId"]
    assert loc["value"] == "t-helper" and loc["cachedResultUrl"] == "/workflow/t-helper"
    assert root["nodes"][2]["parameters"]["dataTableId"]["value"] == "t-table"


def test_rewrite_keeps_pending_and_target_ids_in_a_caller_list():
    out, notes = bundle.rewrite(_helper(), {}, keep={ROOT})
    assert out["settings"]["callerIds"] == ROOT and notes
    already, _ = bundle.rewrite({"settings": {"callerPolicy": "workflowsFromAList", "callerIds": "t-root"}},
                                {ROOT: "t-root"})
    assert already["settings"]["callerIds"] == "t-root"


def test_expression_ids_are_never_rewritten():
    wf = {"nodes": [{"name": "X", "type": "n8n-nodes-base.executeWorkflow",
                     "parameters": {"workflowId": "={{ $json.wf }}"}}]}
    assert bundle.rewrite(wf, {"={{ $json.wf }}": "nope"})[0] == wf


def test_callees_come_first_and_cycles_terminate():
    a = {"key": "a", "definition": {"nodes": [{"type": "n8n-nodes-base.executeWorkflow",
                                               "parameters": {"workflowId": "b"}}]}}
    b = {"key": "b", "definition": {"nodes": [{"type": "n8n-nodes-base.executeWorkflow",
                                               "parameters": {"workflowId": "c"}}]}}
    c = {"key": "c", "definition": {"nodes": [{"type": "n8n-nodes-base.executeWorkflow",
                                               "parameters": {"workflowId": "a"}}]}}
    assert [m["key"] for m in bundle.callees_first([a, b])] == ["b", "a"]
    assert sorted(m["key"] for m in bundle.callees_first([a, b, c])) == ["a", "b", "c"]


def test_version_fingerprint_is_the_root_fingerprint_without_members():
    assert bundle.version_fingerprint("abc", [], []) == "abc"
    assert bundle.version_fingerprint("abc", [{"key": "k", "fingerprint": "f"}], []) != "abc"


def test_old_templates_have_bundling_off():
    assert bundle.options_of({"bundle": {}}) == {"include_subworkflows": False, "data_tables": False,
                                                 "error_workflow": "instance"}
    assert bundle.options_of({"bundle": bundle.default_options()})["include_subworkflows"] is True


# ── Fake n8n with Data Tables ────────────────────────────────────────────────


class FakeTables(FakeN8n):
    def __init__(self, host: str, prefix: str) -> None:
        super().__init__(host, prefix)
        self.tables: dict[str, dict] = {}
        self._tids = itertools.count(1)
        self.refuse_names: set[str] = set()     # workflow names this instance refuses to create
        self.refuse_delete: set[str] = set()    # workflow names this instance refuses to delete

    def delete(self, request, wf_id):
        if self.workflows.get(wf_id, {}).get("name") in self.refuse_delete:
            return httpx.Response(400, json={"message": "refused"})
        return super().delete(request, wf_id)

    def create(self, request):
        if json.loads(request.content).get("name") in self.refuse_names:
            return httpx.Response(400, json={"message": "refused"})
        return super().create(request)

    def t_list(self, request):
        return httpx.Response(200, json={"data": list(self.tables.values()), "nextCursor": None})

    def t_get(self, request, t_id):
        if t_id not in self.tables:
            return httpx.Response(404, json={"message": "not found"})
        return httpx.Response(200, json=self.tables[t_id])

    def t_create(self, request):
        body = json.loads(request.content)
        tid = f"{self._prefix}-dt-{next(self._tids)}"
        self.tables[tid] = {"id": tid, "name": body["name"],
                            "columns": [{**c, "id": f"c{i}", "index": i} for i, c in enumerate(body["columns"])]}
        return httpx.Response(200, json=self.tables[tid])

    def route(self, router) -> None:
        super().route(router)
        h = self.host
        router.get(host=h, path="/api/v1/data-tables").mock(side_effect=self.t_list)
        router.post(host=h, path="/api/v1/data-tables").mock(side_effect=self.t_create)
        router.get(host=h, path__regex=r"^/api/v1/data-tables/(?P<t_id>[^/]+)$").mock(side_effect=self.t_get)


@pytest.fixture()
def fleet(tmp_data_dir, test_db):
    from backend.config import add_instance

    nodes = {"src": FakeTables("src.test", "s"), "t1": FakeTables("t1.test", "a")}
    for iid, fake in nodes.items():
        add_instance({"id": iid, "name": iid.upper(), "url": f"http://{fake.host}:5678", "api_key": f"{iid}-key"})
    src = nodes["src"]
    for wf in (_root(), _helper(), _leaf(), _err()):
        src.workflows[wf["id"]] = wf
    src.tables[TABLE] = {"id": TABLE, "name": "runs", "columns": [
        {"id": "c1", "name": "status", "type": "string", "index": 0},
        {"id": "c2", "name": "count", "type": "number", "index": 1}]}
    with respx.mock(assert_all_called=False) as router:
        router.get(path__regex=r"^/api/v1/credentials/schema/.*").mock(return_value=httpx.Response(404))
        for fake in nodes.values():
            fake.route(router)
        yield nodes


async def _template(**opts) -> dict:
    """A template on the orchestrator; with `opts`, those bundle options, republished."""
    t = await service.create_template("default", "Orchestrator", "", "src", ROOT)
    if opts:
        await service.save_bundle_options(t["id"], opts)
        await service.publish_version(t["id"], force=True)
        t = await storage.get_template(t["id"])
    return t


async def _rollout(template_id: str, **opts) -> dict:
    rid = await service.start_rollout("default", template_id, None, [service.get_instance_by_id("t1")], opts,
                                      background=False)
    return await storage.get_rollout(rid)


def _by_name(fake: FakeN8n) -> dict:
    return {w["name"]: w for w in fake.workflows.values()}


def _node(wf: dict, name: str) -> dict:
    return next(n for n in wf["nodes"] if n["name"] == name)


# ── Publishing ───────────────────────────────────────────────────────────────


async def test_publish_captures_called_workflows_and_table_schemas(fleet):
    t = await _template()
    v = await storage.get_version(t["id"], 1)
    assert [(m["key"], m["role"]) for m in v["members"]] == [(HELPER, "sub"), (LEAF, "sub")]
    assert v["tables"][0]["name"] == "runs" and [c["name"] for c in v["tables"][0]["columns"]] == ["status", "count"]
    with pytest.raises(service.TemplateError, match="not changed"):
        await service.publish_version(t["id"])
    fleet["src"].workflows[LEAF] = _leaf(url="https://api.example.com/v2")
    assert (await service.publish_version(t["id"]))["version"] == 2, "a change in a member is a new version"


async def test_publish_refuses_a_workflow_another_template_owns(fleet):
    await _template()
    with pytest.raises(service.TemplateError, match="belongs to one template"):
        await service.create_template("default", "Other", "", "src", HELPER)
    # The refusal is about members: a callee may still be published as a template of its own.
    other = await service.create_template("default", "Leaf alone", "", "src", LEAF)
    assert other["latest_version"] == 1


async def test_a_called_workflow_missing_on_the_source_stops_publishing(fleet):
    del fleet["src"].workflows[LEAF]
    with pytest.raises(service.TemplateError, match="not on the source instance"):
        await service.create_template("default", "Orchestrator", "", "src", ROOT)
    assert await storage.list_templates(None) == []


# ── Deploying ────────────────────────────────────────────────────────────────


async def test_rollout_deploys_the_bundle_with_ids_rewritten(fleet):
    t = await _template()
    pf = await service.preflight(t["id"], None, [service.get_instance_by_id("t1")], {})
    row = pf["targets"][0]
    assert row["status"] == "ready" and "2 to create" in row["message"] and "'runs'" in row["message"]
    assert fleet["t1"].workflows == {} and fleet["t1"].tables == {}

    r = await _rollout(t["id"])
    assert r["targets"][0]["status"] == "succeeded", r["targets"][0]["message"]
    t1 = _by_name(fleet["t1"])
    assert set(t1) == {"Orchestrator", "Helper", "Leaf"}
    root, helper, leaf = t1["Orchestrator"], t1["Helper"], t1["Leaf"]
    loc = _node(root, "Call helper")["parameters"]["workflowId"]
    assert loc["value"] == helper["id"] and loc["cachedResultUrl"] == f"/workflow/{helper['id']}"
    assert _node(helper, "Call leaf")["parameters"]["workflowId"] == leaf["id"]
    assert helper["settings"]["callerIds"] == root["id"], "the root is allowed to call; other-9 dropped"
    (table,) = fleet["t1"].tables.values()
    assert table["name"] == "runs" and _node(root, "Log")["parameters"]["dataTableId"]["value"] == table["id"]

    link = await storage.get_link_for(t["id"], "t1")
    assert link["status"] == "in_sync", link["status_detail"]
    assert set(link["bundle_state"]["members"]) == {HELPER, LEAF}
    assert link["bundle_state"]["tables"] == {TABLE: table["id"]}

    again = await _rollout(t["id"])
    assert again["targets"][0]["status"] == "skipped" and "in sync" in again["targets"][0]["message"]


async def test_existing_table_is_used_by_name(fleet):
    fleet["t1"].tables["a-dt-x"] = {"id": "a-dt-x", "name": "Runs", "columns": [{"name": "status", "type": "string"}]}
    t = await _template()
    r = await _rollout(t["id"])
    assert r["targets"][0]["status"] == "succeeded"
    assert list(fleet["t1"].tables) == ["a-dt-x"]
    assert "lacks column(s) count" in r["targets"][0]["message"]


async def test_a_failed_write_leaves_nothing_behind(fleet):
    t = await _template()
    fleet["t1"].refuse_names = {"Orchestrator"}
    r = await _rollout(t["id"])
    row = r["targets"][0]
    assert row["status"] == "failed" and "rolled back" in row["message"]
    assert fleet["t1"].workflows == {}, "the members written before the root are gone"
    assert await storage.get_link_for(t["id"], "t1") is None


async def test_rollback_removes_every_workflow_of_the_bundle(fleet):
    t = await _template()
    r = await _rollout(t["id"])
    out = await service.rollback_rollout(r["id"])
    assert out["status"] == "rolled_back" and fleet["t1"].workflows == {}


async def test_member_drift_and_deletion_show_on_the_copy(fleet):
    t = await _template()
    await _rollout(t["id"])
    helper = _by_name(fleet["t1"])["Helper"]
    _node(helper, "Shape")["parameters"]["jsCode"] = "return [];"
    status = await service.check_link(await storage.get_link_for(t["id"], "t1"))
    assert status["status"] == "modified" and "'Helper'" in status["summary"]
    assert next(m for m in status["members"] if m["key"] == HELPER)["total"] == 1

    detail = await service.link_detail(await storage.get_link_for(t["id"], "t1"))
    assert next(m for m in detail["members"] if m["key"] == HELPER)["diff"]["summary"]["total"] == 1

    del fleet["t1"].workflows[_by_name(fleet["t1"])["Leaf"]["id"]]
    status = await service.check_link(await storage.get_link_for(t["id"], "t1"))
    assert status["status"] == "missing" and "'Leaf'" in status["message"]


async def test_a_new_version_updates_only_what_changed_and_keeps_ids(fleet):
    t = await _template()
    await _rollout(t["id"])
    before = {n: w["id"] for n, w in _by_name(fleet["t1"]).items()}
    helper_before = copy.deepcopy(_by_name(fleet["t1"])["Helper"])
    fleet["src"].workflows[LEAF] = _leaf(url="https://api.example.com/v2")
    await service.publish_version(t["id"])
    r = await _rollout(t["id"])
    assert r["targets"][0]["status"] == "succeeded", r["targets"][0]["message"]
    after = _by_name(fleet["t1"])
    assert {n: w["id"] for n, w in after.items()} == before
    assert _node(after["Leaf"], "Post")["parameters"]["url"].endswith("/v2")
    assert after["Helper"]["nodes"] == helper_before["nodes"], "an unchanged member is not rewritten"
    assert (await storage.get_link_for(t["id"], "t1"))["status"] == "in_sync"


async def test_a_member_with_local_changes_holds_the_whole_copy_in_skip_mode(fleet):
    t = await _template()
    await _rollout(t["id"])
    _node(_by_name(fleet["t1"])["Leaf"], "Post")["parameters"]["url"] = "https://local.example.com"
    fleet["src"].workflows[LEAF] = _leaf(url="https://api.example.com/v2")
    await service.publish_version(t["id"])
    r = await _rollout(t["id"])
    assert r["targets"][0]["status"] == "skipped" and "'Leaf'" in r["targets"][0]["message"]
    r = await _rollout(t["id"], on_local_changes="overwrite")
    assert r["targets"][0]["status"] == "succeeded"
    assert _node(_by_name(fleet["t1"])["Leaf"], "Post")["parameters"]["url"].endswith("/v2")


async def test_a_deleted_member_is_recreated_and_its_callers_follow(fleet):
    t = await _template()
    await _rollout(t["id"])
    old_leaf = _by_name(fleet["t1"])["Leaf"]["id"]
    del fleet["t1"].workflows[old_leaf]
    r = await _rollout(t["id"])
    assert r["targets"][0]["status"] == "succeeded", r["targets"][0]["message"]
    t1 = _by_name(fleet["t1"])
    assert t1["Leaf"]["id"] != old_leaf
    assert _node(t1["Helper"], "Call leaf")["parameters"]["workflowId"] == t1["Leaf"]["id"]
    assert (await storage.get_link_for(t["id"], "t1"))["status"] == "in_sync"


# ── Error workflow policy, member parameters, adopt ──────────────────────────


async def test_error_policy_bundle_deploys_the_error_workflow_with_the_template(fleet):
    fleet["src"].workflows[ROOT] = _root(err=ERR)
    t = await _template(include_subworkflows=True, data_tables=True, error_workflow="bundle")
    v = await storage.get_version(t["id"], t["latest_version"])
    assert any(m["key"] == ERR and m["role"] == "error" for m in v["members"])
    r = await _rollout(t["id"])
    assert r["targets"][0]["status"] == "succeeded", r["targets"][0]["message"]
    t1 = _by_name(fleet["t1"])
    assert t1["Orchestrator"]["settings"]["errorWorkflow"] == t1["Orchestrator errors"]["id"]
    assert "errorWorkflow" not in t1["Orchestrator errors"]["settings"]


async def test_error_policy_none_strips_the_error_workflow(fleet):
    fleet["src"].workflows[ROOT] = _root(err=ERR)
    t = await _template(include_subworkflows=True, data_tables=True, error_workflow="none")
    await _rollout(t["id"])
    assert "errorWorkflow" not in _by_name(fleet["t1"])["Orchestrator"]["settings"]


async def test_bundling_off_deploys_the_root_alone(fleet):
    t = await _template(include_subworkflows=False, data_tables=False)
    v = await storage.get_version(t["id"], t["latest_version"])
    assert v["members"] == [] and v["tables"] == []
    await _rollout(t["id"])
    assert set(_by_name(fleet["t1"])) == {"Orchestrator"}


async def test_a_parameter_can_set_a_field_in_a_member(fleet):
    t = await _template()
    await service.save_parameters(t["id"], [{"key": "endpoint", "fields": [
        {"workflow": LEAF, "node": "Post", "path": "url"}]}])
    cands = await service.parameter_candidates(await storage.get_template(t["id"]))
    assert any(f.get("workflow") == LEAF and f["path"] == "url" for f in cands["fields"])
    assert cands["defaults"]["endpoint"] == "https://api.example.com/v1"
    r = await _rollout(t["id"], params={"t1": {"endpoint": "https://customer.example.com"}})
    assert r["targets"][0]["status"] == "succeeded", r["targets"][0]["message"]
    assert _node(_by_name(fleet["t1"])["Leaf"], "Post")["parameters"]["url"] == "https://customer.example.com"
    assert (await storage.get_link_for(t["id"], "t1"))["status"] == "in_sync"


async def test_adopt_brings_member_edits_back_with_source_ids(fleet):
    t = await _template()
    await _rollout(t["id"])
    _node(_by_name(fleet["t1"])["Helper"], "Shape")["parameters"]["jsCode"] = "return items.slice(1);"
    out = await service.adopt_copy(await storage.get_link_for(t["id"], "t1"), "from t1")
    v = await storage.get_version(t["id"], out["version"])
    helper = next(m for m in v["members"] if m["key"] == HELPER)["definition"]
    assert _node(helper, "Shape")["parameters"]["jsCode"] == "return items.slice(1);"
    assert _node(helper, "Call leaf")["parameters"]["workflowId"] == LEAF
    assert helper["settings"]["callerIds"] == ROOT
    assert _node(v["definition"], "Call helper")["parameters"]["workflowId"]["value"] == HELPER
    assert _node(v["definition"], "Log")["parameters"]["dataTableId"]["value"] == TABLE
    assert (await storage.get_link_for(t["id"], "t1"))["status"] == "in_sync"


async def test_error_policy_none_applies_to_a_template_with_nothing_to_bundle(fleet):
    fleet["src"].workflows[LEAF]["settings"]["errorWorkflow"] = ERR
    t = await service.create_template("default", "Leaf", "", "src", LEAF)
    await service.save_bundle_options(t["id"], {"error_workflow": "none"})
    await service.publish_version(t["id"], force=True)
    r = await _rollout(t["id"])
    assert r["targets"][0]["status"] == "succeeded"
    assert "errorWorkflow" not in _by_name(fleet["t1"])["Leaf"]["settings"]


# ── Review fixes: rollback order, guards, activation, tables, notes ──────────


async def test_rollback_stops_at_the_first_failure_so_callees_outlive_their_caller(fleet):
    t = await _template()
    r = await _rollout(t["id"])
    fleet["t1"].refuse_delete = {"Orchestrator"}
    out = await service.rollback_rollout(r["id"])
    assert out["status"] == "partially_rolled_back"
    left = set(_by_name(fleet["t1"]))
    assert {"Orchestrator", "Leaf"} <= left, "the root still runs, so what it calls stays"
    run = (await storage.get_rollout(r["id"]))["targets"][0]["promotion_run_id"]
    fleet["t1"].refuse_delete = set()
    from backend.modules.n8n_promote import promote as promote_svc
    again = await promote_svc.rollback(run, dependent=True)
    assert again["status"] == "rolled_back" and fleet["t1"].workflows == {}


def test_a_value_must_fit_the_field_in_every_workflow():
    from backend.modules.n8n_templates import params as tparams
    spec = [{"key": "n", "fields": [{"node": "Post", "path": "url"},
                                   {"workflow": "m1", "node": "Count", "path": "limit"}]}]
    root = {"nodes": [{"name": "Post", "parameters": {"url": "https://x"}}]}
    member = {"nodes": [{"name": "Count", "parameters": {"limit": 5}}]}
    assert tparams.check_values(spec, {"n": "abc"}, root) == [], "without the member, the root alone fits"
    assert tparams.check_values(spec, {"n": "abc"}, root, {"m1": member}), "the member's number field refuses text"
    assert tparams.check_values(spec, {"n": "7"}, root, {"m1": member}) == []


async def test_a_live_member_is_not_written_with_credentials_missing(fleet):
    t = await _template()
    await _rollout(t["id"])
    _by_name(fleet["t1"])["Leaf"]["active"] = True
    leaf = _leaf(url="https://api.example.com/v2")
    _node(leaf, "Post")["credentials"] = {"httpHeaderAuth": {"id": "src-cred-1", "name": "Vendor key"}}
    fleet["src"].workflows[LEAF] = leaf
    await service.publish_version(t["id"])
    r = await _rollout(t["id"], on_local_changes="overwrite")
    row = r["targets"][0]
    assert row["status"] == "failed" and "'Leaf' is live here" in row["message"], row["message"]
    assert _node(_by_name(fleet["t1"])["Leaf"], "Post")["parameters"]["url"].endswith("/v1")


async def test_members_active_on_the_source_are_activated_on_the_copy(fleet):
    fleet["src"].workflows[LEAF]["active"] = True
    t = await _template()
    v = await storage.get_version(t["id"], 1)
    assert next(m for m in v["members"] if m["key"] == LEAF)["active"] is True
    r = await _rollout(t["id"], activate=True)
    assert r["targets"][0]["status"] == "succeeded", r["targets"][0]["message"]
    t1 = _by_name(fleet["t1"])
    assert t1["Leaf"]["active"] is True and t1["Helper"]["active"] is False


async def test_activating_an_unchanged_member_is_undone_by_rollback(fleet):
    t = await _template()
    await _rollout(t["id"])
    fleet["src"].workflows[LEAF]["active"] = True
    await service.publish_version(t["id"], force=True)
    r = await _rollout(t["id"], activate=True)
    assert r["targets"][0]["status"] == "succeeded", r["targets"][0]["message"]
    assert _by_name(fleet["t1"])["Leaf"]["active"] is True
    out = await service.rollback_rollout(r["id"])
    assert out["status"] == "rolled_back"
    assert _by_name(fleet["t1"])["Leaf"]["active"] is False, "the activation is part of the run"


def test_an_n8n_api_node_with_an_expression_is_an_expression_not_an_id():
    wf = {"nodes": [{"name": "Get", "type": "n8n-nodes-base.n8n",
                     "parameters": {"workflowId": "={{ $json.id }}"}}]}
    r = bundle.refs(wf)
    assert r["unsupported"] == [] and r["expressions"] == [{"node": "Get", "kind": "workflow"}]


async def test_an_error_workflow_that_is_also_called_keeps_the_error_role(fleet):
    fleet["src"].workflows[ROOT] = _root(err=HELPER)
    t = await _template(include_subworkflows=True, data_tables=True, error_workflow="bundle")
    v = await storage.get_version(t["id"], t["latest_version"])
    assert next(m for m in v["members"] if m["key"] == HELPER)["role"] == "error"
    r = await _rollout(t["id"])
    assert r["targets"][0]["status"] == "succeeded", r["targets"][0]["message"]
    t1 = _by_name(fleet["t1"])
    assert t1["Orchestrator"]["settings"]["errorWorkflow"] == t1["Helper"]["id"]


async def test_a_table_recreated_by_name_moves_every_copy_to_the_new_id(fleet):
    leaf = _leaf()
    leaf["nodes"].append({"id": "l3", "name": "Note", "type": "n8n-nodes-base.dataTable", "typeVersion": 1.1,
                          "position": [400, 0], "parameters": {"dataTableId": {"__rl": True, "mode": "id",
                                                                              "value": TABLE}}})
    fleet["src"].workflows[LEAF] = leaf
    t = await _template()
    await _rollout(t["id"])
    (old,) = fleet["t1"].tables
    fleet["t1"].tables = {"a-dt-new": {**fleet["t1"].tables[old], "id": "a-dt-new"}}
    r = await _rollout(t["id"])
    assert r["targets"][0]["status"] == "succeeded", r["targets"][0]["message"]
    t1 = _by_name(fleet["t1"])
    assert _node(t1["Orchestrator"], "Log")["parameters"]["dataTableId"]["value"] == "a-dt-new"
    assert _node(t1["Leaf"], "Note")["parameters"]["dataTableId"]["value"] == "a-dt-new"
    assert (await storage.get_link_for(t["id"], "t1"))["bundle_state"]["tables"] == {TABLE: "a-dt-new"}


async def test_an_n8n_api_node_naming_a_workflow_is_reported(fleet):
    root = _root()
    root["nodes"].append({"id": "r4", "name": "Read workflow", "type": "n8n-nodes-base.n8n", "typeVersion": 1,
                          "position": [600, 0], "parameters": {"resource": "workflow", "workflowId": "wf-other"}})
    fleet["src"].workflows[ROOT] = root
    assert bundle.refs(root)["unsupported"] == [{"node": "Read workflow", "id": "wf-other"}]
    t = await _template()
    r = await _rollout(t["id"])
    assert "names a workflow by its source id" in r["targets"][0]["message"]


async def test_a_changed_table_schema_on_the_source_is_unpublished(fleet):
    t = await _template()
    assert (await service.source_status(t))["unpublished_changes"] is False
    fleet["src"].tables[TABLE]["columns"].append({"id": "c3", "name": "note", "type": "string", "index": 2})
    st = await service.source_status(t)
    assert st["unpublished_changes"] is True and "Data Table runs" in st["members_changed"]


async def test_copy_detail_reads_member_parameters_from_the_member_copy(fleet):
    t = await _template()
    await service.save_parameters(t["id"], [{"key": "endpoint", "fields": [
        {"workflow": LEAF, "node": "Post", "path": "url"}]}])
    await _rollout(t["id"], params={"t1": {"endpoint": "https://customer.example.com"}})
    detail = await service.link_detail(await storage.get_link_for(t["id"], "t1"))
    assert detail["parameters"]["current"]["endpoint"] == "https://customer.example.com"
    assert detail["parameters"]["defaults"]["endpoint"] == "https://api.example.com/v1"
