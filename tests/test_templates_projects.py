"""Template copies per n8n project: one instance, several copies of one template, each in its own project.

The fake instances keep a project per workflow and per Data Table, honour `projectId` on
create and as a list filter, and list projects, as n8n's Public API does.
"""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from backend.modules.n8n_templates import service, storage
from tests.test_templates import _node, _wf
from tests.test_templates_bundle import FakeTables

PERSONAL = "p-personal"


class FakeProjects(FakeTables):
    """An n8n with projects. `legacy` is an n8n whose create endpoint has no projectId (moved by transfer)."""

    def __init__(self, host: str, prefix: str, projects: dict[str, str], legacy: bool = False,
                 can_list: bool = True) -> None:
        super().__init__(host, prefix)
        self.projects = {PERSONAL: "Owner (personal)", **projects}
        self.project_of: dict[str, str] = {}
        self.legacy = legacy
        self.can_list = can_list
        self.transfers: list[tuple[str, str]] = []

    def create(self, request):
        body = json.loads(request.content)
        pid = body.pop("projectId", None)
        if pid and self.legacy:
            return httpx.Response(400, json={"message": "request/body must NOT have additional properties: projectId"})
        if pid and pid not in self.projects:
            return httpx.Response(404, json={"message": "project not found"})
        resp = super().create(httpx.Request("POST", request.url, content=json.dumps(body)))
        if resp.status_code < 300:
            wid = resp.json()["id"]
            self.project_of[wid] = pid or PERSONAL
        return resp

    def _with_shared(self, wf: dict) -> dict:
        pid = self.project_of.get(wf["id"], PERSONAL)
        return {**wf, "shared": [{"role": "workflow:owner", "workflowId": wf["id"], "projectId": pid,
                                  "project": {"id": pid, "name": self.projects.get(pid, ""),
                                              "type": "personal" if pid == PERSONAL else "team"}}]}

    def list(self, request):
        if self.down:
            return httpx.Response(503, json={"message": "down"})
        pid = request.url.params.get("projectId")
        rows = [self._with_shared(w) for w in self.workflows.values()
                if not pid or self.project_of.get(w["id"], PERSONAL) == pid]
        return httpx.Response(200, json={"data": rows, "nextCursor": None})

    def get(self, request, wf_id):
        resp = super().get(request, wf_id)
        return httpx.Response(200, json=self._with_shared(resp.json())) if resp.status_code == 200 else resp

    def transfer(self, request, wf_id):
        dest = json.loads(request.content)["destinationProjectId"]
        self.project_of[wf_id] = dest
        self.transfers.append((wf_id, dest))
        return httpx.Response(204)

    def t_create(self, request):
        body = json.loads(request.content)
        pid = body.pop("projectId", None) or PERSONAL
        resp = super().t_create(httpx.Request("POST", request.url, content=json.dumps(body)))
        tid = resp.json()["id"]
        self.tables[tid]["projectId"] = pid
        return httpx.Response(200, json=self.tables[tid])

    def p_list(self, request):
        if not self.can_list:
            return httpx.Response(403, json={"message": "Your license does not allow for feat:projectRole:admin"})
        data = [{"id": k, "name": v, "type": "personal" if k == PERSONAL else "team"} for k, v in self.projects.items()]
        return httpx.Response(200, json={"data": data, "nextCursor": None})

    def route(self, router) -> None:
        super().route(router)
        h = self.host
        router.get(host=h, path="/api/v1/projects").mock(side_effect=self.p_list)
        router.put(host=h, path__regex=r"^/api/v1/workflows/(?P<wf_id>[^/]+)/transfer$").mock(
            side_effect=self.transfer)

    def in_project(self, pid: str) -> list[dict]:
        return [w for wid, w in self.workflows.items() if self.project_of.get(wid, PERSONAL) == pid]


@pytest.fixture()
def fleet(tmp_data_dir, test_db):
    from backend.config import add_instance

    nodes = {
        "src": FakeProjects("src.test", "s", {"p-src": "Templates", "p-src-ops": "Ops"}),
        "acme": FakeProjects("acme.test", "a", {"p-sales": "Sales", "p-ops": "Ops"}),
        "old": FakeProjects("old.test", "o", {"p-old": "Legacy"}, legacy=True, can_list=False),
        "solo": FakeProjects("solo.test", "z", {}),          # lists projects, has only the personal one
    }
    for iid, fake in nodes.items():
        add_instance({"id": iid, "name": iid.upper(), "url": f"http://{fake.host}:5678", "api_key": f"{iid}-key"})
    nodes["src"].workflows["wf-src"] = _wf()
    nodes["src"].project_of["wf-src"] = "p-src"
    with respx.mock(assert_all_called=False) as router:
        router.get(path__regex=r"^/api/v1/credentials/schema/.*").mock(return_value=httpx.Response(404))
        for fake in nodes.values():
            fake.route(router)
        yield nodes


async def _template() -> dict:
    t = await service.create_template("default", "Order sync", "", "src", "wf-src")
    return await storage.get_template(t["id"])


def _t(iid: str, pid: str = "", name: str = "") -> dict:
    return service.make_target(service.get_instance_by_id(iid), pid, name)


async def _rollout(template_id: str, targets: list[dict], **opts) -> dict:
    rid = await service.start_rollout("default", template_id, None, targets, opts, background=False)
    return await storage.get_rollout(rid)


async def test_two_projects_on_one_instance_get_two_tracked_copies(fleet):
    t = await _template()
    r = await _rollout(t["id"], [_t("acme", "p-sales", "Sales"), _t("acme", "p-ops", "Ops")])
    assert r["status"] == "completed"
    assert [(x["project_id"], x["status"], x["action"]) for x in r["targets"]] == [
        ("p-sales", "succeeded", "created"), ("p-ops", "succeeded", "created")]
    acme = fleet["acme"]
    assert len(acme.in_project("p-sales")) == 1 and len(acme.in_project("p-ops")) == 1
    links = await storage.list_links(template_id=t["id"])
    assert sorted((lk["project_id"], lk["project_name"], lk["status"]) for lk in links) == [
        ("p-ops", "Ops", "in_sync"), ("p-sales", "Sales", "in_sync")]
    sales = await storage.get_link_for(t["id"], "acme", "p-sales")
    assert acme.project_of[sales["workflow_id"]] == "p-sales"
    assert await storage.get_link_for(t["id"], "acme") is None, "no copy outside a project was made"

    # A second rollout updates each copy in its own project; nothing new is created.
    fleet["src"].workflows["wf-src"] = _wf(url="https://api.example.com/v2")
    await service.publish_version(t["id"])
    r = await _rollout(t["id"], [_t("acme", "p-sales", "Sales"), _t("acme", "p-ops", "Ops")])
    assert [x["action"] for x in r["targets"]] == ["updated", "updated"]
    assert len(acme.workflows) == 2
    for w in acme.workflows.values():
        assert _node(w, "Fetch orders")["parameters"]["url"].endswith("/v2")


async def test_same_name_in_another_project_is_not_a_clash(fleet):
    acme = fleet["acme"]
    acme.workflows["hand-1"] = {**_wf(), "id": "hand-1"}
    acme.project_of["hand-1"] = "p-ops"
    t = await _template()
    pf = await service.preflight(t["id"], None, [_t("acme", "p-sales"), _t("acme", "p-ops")], {})
    by = {x["project_id"]: x for x in pf["targets"]}
    assert by["p-sales"]["status"] == "ready"
    assert by["p-ops"]["status"] == "blocked" and "already exists" in by["p-ops"]["message"]
    assert by["p-ops"]["existing_workflow_id"] == "hand-1"


async def test_other_projects_on_the_source_instance_are_targets(fleet):
    t = await _template()
    assert t["source_project_id"] == "p-src", "publishing records the project the source lives in"
    pf = await service.preflight(t["id"], None, [_t("src", "p-src"), _t("src", "p-src-ops"), _t("src")], {})
    by = {x["target_key"]: x["status"] for x in pf["targets"]}
    # The source lives in a team project: the instance target (its key owner's personal project) is another place.
    assert by == {"src:p-src": "skipped", "src:p-src-ops": "ready", "src": "ready"}
    r = await _rollout(t["id"], [_t("src", "p-src-ops", "Ops")])
    assert r["targets"][0]["status"] == "succeeded"
    copy_wf = fleet["src"].in_project("p-src-ops")[0]
    # Another project does not inherit the source project's credential: it is left to map.
    assert r["targets"][0]["unmapped"]
    assert copy_wf["id"] != "wf-src"


async def test_groups_hold_projects_and_expand_to_project_targets(fleet):
    gid = await storage.save_group("default", "All sales", "", "", ["old"], members=[
        {"instance_id": "acme", "project_id": "p-sales", "project_name": "Sales"},
        {"instance_id": "acme", "project_id": "p-ops", "project_name": "Ops"}])
    g = await storage.get_group(gid)
    assert g["instance_ids"] == ["acme", "old"]
    assert [(m["instance_id"], m["project_id"]) for m in g["members"]] == [
        ("acme", "p-ops"), ("acme", "p-sales"), ("old", "")]
    targets, problems, notes = await service.resolve_targets(["acme"], [gid], [
        {"instance_id": "acme", "project_id": "p-sales"}, {"instance_id": "acme", "project_id": service.PERSONAL}])
    assert not problems
    # 'old' as a whole means its team projects, and it cannot list them: a note, no target.
    assert [service.tkey(x) for x in targets] == ["acme:p-ops", "acme:p-sales", "acme"]
    assert len(notes) == 1 and notes[0].startswith("OLD: its projects could not be listed")
    assert next(x for x in targets if x["project_id"] == "p-sales")["project_name"] == "Sales"
    labels = await storage.group_names_by_instance("default")
    assert labels["acme:p-sales"] == labels["old"] == ["All sales"]
    assert "acme" not in labels, "a group holding projects does not label the instance's other copies"


async def test_values_and_credential_picks_per_project_fall_back_to_the_instance(fleet):
    t = await _template()
    r = await _rollout(t["id"], [_t("acme", "p-sales"), _t("acme", "p-ops")], cred_overrides={
        "acme": {"cred-src-1": "cred-any"}, "acme:p-ops": {"cred-src-1": "cred-ops"}})
    assert all(x["status"] == "succeeded" for x in r["targets"])
    sales = await storage.get_link_for(t["id"], "acme", "p-sales")
    ops = await storage.get_link_for(t["id"], "acme", "p-ops")
    assert sales["cred_map"] == {"cred-src-1": "cred-any"}
    assert ops["cred_map"] == {"cred-src-1": "cred-ops"}


async def test_data_tables_are_found_and_created_per_project(fleet):
    src, acme = fleet["src"], fleet["acme"]
    src.tables["dt-1"] = {"id": "dt-1", "name": "runs", "projectId": "p-src",
                          "columns": [{"id": "c1", "name": "status", "type": "string", "index": 0}]}
    src.workflows["wf-src"]["nodes"].append({
        "id": "n9", "name": "Log", "type": "n8n-nodes-base.dataTable", "typeVersion": 1, "position": [660, 0],
        "parameters": {"dataTableId": {"__rl": True, "mode": "id", "value": "dt-1"}}})
    # Ops already has a 'runs' table; Sales does not.
    acme.tables["a-dt-ops"] = {"id": "a-dt-ops", "name": "runs", "projectId": "p-ops",
                               "columns": [{"id": "c1", "name": "status", "type": "string", "index": 0}]}
    t = await service.create_template("default", "Order sync", "", "src", "wf-src")
    await service.save_bundle_options(t["id"], {"data_tables": True})
    await service.publish_version(t["id"], force=True)
    r = await _rollout(t["id"], [_t("acme", "p-sales"), _t("acme", "p-ops")])
    assert all(x["status"] == "succeeded" for x in r["targets"]), r["targets"]
    made = [x for x in acme.tables.values() if x["id"] != "a-dt-ops"]
    assert [(x["name"], x["projectId"]) for x in made] == [("runs", "p-sales")]
    ops = await storage.get_link_for(t["id"], "acme", "p-ops")
    sales = await storage.get_link_for(t["id"], "acme", "p-sales")
    assert ops["bundle_state"]["tables"] == {"dt-1": "a-dt-ops"}
    assert sales["bundle_state"]["tables"] == {"dt-1": made[0]["id"]}


async def test_an_n8n_without_project_id_on_create_gets_the_copy_moved(fleet):
    t = await _template()
    r = await _rollout(t["id"], [_t("old", "p-old", "Legacy")])
    assert r["targets"][0]["status"] == "succeeded", r["targets"][0]["message"]
    old = fleet["old"]
    (wid,) = old.workflows
    assert old.transfers == [(wid, "p-old")] and old.project_of[wid] == "p-old"


async def test_rollback_of_a_project_copy_forgets_only_that_copy(fleet):
    t = await _template()
    await _rollout(t["id"], [_t("acme", "p-sales")])
    r = await _rollout(t["id"], [_t("acme", "p-ops")])
    out = await service.rollback_rollout(r["id"])
    assert out["rolled_back"] == 1
    assert await storage.get_link_for(t["id"], "acme", "p-ops") is None
    assert await storage.get_link_for(t["id"], "acme", "p-sales") is not None
    assert fleet["acme"].in_project("p-ops") == [] and len(fleet["acme"].in_project("p-sales")) == 1


async def test_single_copy_actions_stay_in_the_copys_project(fleet):
    t = await _template()
    await _rollout(t["id"], [_t("acme", "p-sales", "Sales"), _t("acme", "p-ops", "Ops")])
    fleet["src"].workflows["wf-src"] = _wf(url="https://api.example.com/v2")
    await service.publish_version(t["id"])
    ops = await storage.get_link_for(t["id"], "acme", "p-ops")
    rid = await service.update_copy("default", ops, "overwrite")
    row = (await storage.get_rollout(rid))["targets"][0]
    assert (row["project_id"], row["status"], row["action"]) == ("p-ops", "succeeded", "updated")
    assert (await storage.get_link_for(t["id"], "acme", "p-ops"))["version"] == 2
    assert (await storage.get_link_for(t["id"], "acme", "p-sales"))["version"] == 1
    assert len(fleet["acme"].workflows) == 2


async def test_listing_projects(fleet):
    projects, note = await service.list_projects(service.get_instance_by_id("acme"))
    assert note == "" and [p["name"] for p in projects] == ["Ops", "Sales", "Owner (personal)"]
    projects, note = await service.list_projects(service.get_instance_by_id("old"))
    assert projects is None and "paid n8n plan" in note


async def test_projects_route_and_rollout_body(fleet, client):
    r = await client.get("/api/templates/instances/acme/projects")
    assert r.status_code == 200 and [p["id"] for p in r.json()["projects"]] == ["p-ops", "p-sales", PERSONAL]
    assert (await client.get("/api/templates/instances/nope/projects")).status_code == 404

    t = await _template()
    body = {"projects": [{"instance_id": "acme", "project_id": "p-sales", "project_name": "Sales"}]}
    pf = (await client.post(f"/api/templates/{t['id']}/preflight", json=body)).json()
    assert [(x["target_key"], x["status"]) for x in pf["targets"]] == [("acme:p-sales", "ready")]

    g = await client.post("/api/templates/groups", json={"name": "Sales", "members": body["projects"]})
    assert g.status_code == 200, g.text
    assert [(m["instance_id"], m["project_id"], m["instance_name"]) for m in g.json()["members"]] == [
        ("acme", "p-sales", "ACME")]
    listed = (await client.get("/api/templates/groups")).json()["groups"]
    assert listed[0]["members"][0]["project_name"] == "Sales" and listed[0]["instance_ids"] == ["acme"]


async def test_a_template_from_before_projects_learns_its_source_project(fleet):
    t = await _template()
    await storage.set_source_project(t["id"], "")
    await _exec_clear_source(t["id"])
    pf = await service.preflight(t["id"], None, [_t("src", "p-src"), _t("src", "p-src-ops")], {})
    assert {x["target_key"]: x["status"] for x in pf["targets"]} == {"src:p-src": "skipped", "src:p-src-ops": "ready"}
    assert (await storage.get_template(t["id"]))["source_project_id"] == "p-src"


async def _exec_clear_source(template_id: str) -> None:
    from backend.database import get_db
    db = await get_db()
    await db.execute("UPDATE workflow_templates SET source_project_id = '' WHERE id = ?", (template_id,))


async def test_while_the_source_project_is_unknown_every_source_target_is_skipped(fleet):
    t = await _template()
    await _exec_clear_source(t["id"])
    fleet["src"].down = True        # the source cannot be read, so its project stays unknown
    pf = await service.preflight(t["id"], None, [_t("src", "p-src-ops"), _t("src")], {})
    assert {x["target_key"]: x["status"] for x in pf["targets"]} == {"src:p-src-ops": "skipped", "src": "skipped"}
    assert (await storage.get_template(t["id"]))["source_project_id"] == ""
    assert not service.is_source(await storage.get_template(t["id"]), _t("acme", "p-sales"))


async def test_a_personal_project_named_by_id_is_refused(fleet):
    targets, problems, _ = await service.resolve_targets([], [], [
        {"instance_id": "acme", "project_id": PERSONAL, "project_name": "Owner"},
        {"instance_id": "acme", "project_id": "p-ops", "project_name": "Ops"}])
    assert [service.tkey(x) for x in targets] == ["acme:p-ops"]
    assert len(problems) == 1 and "personal project" in problems[0]


async def test_an_instance_target_looks_only_in_its_personal_project(fleet):
    acme = fleet["acme"]
    acme.workflows["hand-1"] = {**_wf(), "id": "hand-1"}
    acme.project_of["hand-1"] = "p-ops"                  # same name, but in a team project
    t = await _template()
    pf = await service.preflight(t["id"], None, [_t("acme")], {})
    assert pf["targets"][0]["status"] == "ready", pf["targets"][0]["message"]


async def test_an_instance_target_does_not_reuse_another_projects_table(fleet):
    src, acme = fleet["src"], fleet["acme"]
    src.tables["dt-1"] = {"id": "dt-1", "name": "runs", "projectId": "p-src",
                          "columns": [{"id": "c1", "name": "status", "type": "string", "index": 0}]}
    src.workflows["wf-src"]["nodes"].append({
        "id": "n9", "name": "Log", "type": "n8n-nodes-base.dataTable", "typeVersion": 1, "position": [660, 0],
        "parameters": {"dataTableId": {"__rl": True, "mode": "id", "value": "dt-1"}}})
    acme.tables["a-dt-ops"] = {"id": "a-dt-ops", "name": "runs", "projectId": "p-ops", "columns": []}
    t = await service.create_template("default", "Order sync", "", "src", "wf-src")
    await service.save_bundle_options(t["id"], {"data_tables": True})
    await service.publish_version(t["id"], force=True)
    r = await _rollout(t["id"], [_t("acme")])
    assert r["targets"][0]["status"] == "succeeded", r["targets"][0]["message"]
    made = [x for x in acme.tables.values() if x["id"] != "a-dt-ops"]
    assert [(x["name"], x["projectId"]) for x in made] == [("runs", PERSONAL)]


async def test_adopting_a_project_copy_updates_that_copy(fleet):
    t = await _template()
    await _rollout(t["id"], [_t("acme", "p-sales", "Sales"), _t("acme", "p-ops", "Ops")])
    ops = await storage.get_link_for(t["id"], "acme", "p-ops")
    _node(fleet["acme"].workflows[ops["workflow_id"]], "Fetch orders")["parameters"]["batchSize"] = 7
    out = await service.adopt_copy(ops)
    assert out["version"] == 2
    assert (await storage.get_link_for(t["id"], "acme", "p-ops"))["version"] == 2
    assert (await storage.get_link_for(t["id"], "acme", "p-sales"))["version"] == 1
    assert await storage.get_link_for(t["id"], "acme") is None


async def test_rolling_back_an_update_restores_the_project_copys_link(fleet):
    t = await _template()
    await _rollout(t["id"], [_t("acme", "p-ops", "Ops")])
    fleet["src"].workflows["wf-src"] = _wf(url="https://api.example.com/v2")
    await service.publish_version(t["id"])
    r = await _rollout(t["id"], [_t("acme", "p-ops", "Ops")])
    assert r["targets"][0]["prev_link"]["project_id"] == "p-ops"
    await service.rollback_rollout(r["id"])
    ops = await storage.get_link_for(t["id"], "acme", "p-ops")
    assert ops["version"] == 1 and ops["project_name"] == "Ops"
    assert await storage.get_link_for(t["id"], "acme") is None


async def test_an_instance_copy_moved_to_a_team_project_gets_new_tables_there(fleet):
    src, acme = fleet["src"], fleet["acme"]
    t = await _template()
    r = await _rollout(t["id"], [_t("acme")])
    assert r["targets"][0]["status"] == "succeeded", r["targets"][0]["message"]
    link = await storage.get_link_for(t["id"], "acme")
    acme.project_of[link["workflow_id"]] = "p-ops"       # someone moved the copy into a team project
    src.tables["dt-1"] = {"id": "dt-1", "name": "runs", "projectId": "p-src",
                          "columns": [{"id": "c1", "name": "status", "type": "string", "index": 0}]}
    src.workflows["wf-src"]["nodes"].append({
        "id": "n9", "name": "Log", "type": "n8n-nodes-base.dataTable", "typeVersion": 1, "position": [660, 0],
        "parameters": {"dataTableId": {"__rl": True, "mode": "id", "value": "dt-1"}}})
    await service.save_bundle_options(t["id"], {"data_tables": True})
    await service.publish_version(t["id"], force=True)
    r = await _rollout(t["id"], [_t("acme")])
    assert r["targets"][0]["status"] == "succeeded", r["targets"][0]["message"]
    assert [(x["name"], x["projectId"]) for x in acme.tables.values()] == [("runs", "p-ops")]
    assert acme.project_of[link["workflow_id"]] == "p-ops"


async def test_an_instance_picked_as_a_whole_gets_every_team_project_and_not_the_personal_one(fleet):
    targets, problems, notes = await service.resolve_targets(["acme"], [])
    assert sorted(service.tkey(x) for x in targets) == ["acme:p-ops", "acme:p-sales"]
    assert not problems and not notes
    t = await _template()
    r = await _rollout(t["id"], targets)
    assert all(x["status"] == "succeeded" for x in r["targets"]), r["targets"]
    acme = fleet["acme"]
    assert not acme.in_project(PERSONAL), "nothing goes to the personal project unless it is picked"
    assert len(acme.in_project("p-ops")) == len(acme.in_project("p-sales")) == 1


async def test_the_personal_project_is_a_target_only_when_picked(fleet):
    targets, problems, _ = await service.resolve_targets([], [], [
        {"instance_id": "acme", "project_id": service.PERSONAL, "project_name": "Personal project"}])
    assert [(x["id"], x["project_id"]) for x in targets] == [("acme", "")] and not problems
    t = await _template()
    r = await _rollout(t["id"], targets)
    assert r["targets"][0]["status"] == "succeeded", r["targets"][0]["message"]
    assert len(fleet["acme"].in_project(PERSONAL)) == 1


async def test_a_whole_instance_on_the_source_skips_the_source_project(fleet):
    t = await _template()
    targets, _, _ = await service.resolve_targets(["src"], [])
    pf = await service.preflight(t["id"], None, targets, {})
    assert {x["target_key"]: x["status"] for x in pf["targets"]} == {"src:p-src": "skipped", "src:p-src-ops": "ready"}


async def test_an_instance_with_no_team_projects_is_a_note_not_a_stop(fleet, client):
    t = await _template()
    body = {"instance_ids": ["old"], "projects": [{"instance_id": "acme", "project_id": "p-sales"}]}
    pf = (await client.post(f"/api/templates/{t['id']}/preflight", json=body)).json()
    assert [x["target_key"] for x in pf["targets"]] == ["acme:p-sales"]
    assert any("OLD" in p and "personal project" in p for p in pf["problems"])
    r = await client.post(f"/api/templates/{t['id']}/rollouts", json=body)
    assert r.status_code == 200, r.text
    only_old = await client.post(f"/api/templates/{t['id']}/rollouts", json={"instance_ids": ["old"]})
    assert only_old.status_code == 400 and "could not be listed" in only_old.json()["detail"]


async def test_an_instance_listing_only_its_personal_project_yields_a_note(fleet):
    targets, problems, notes = await service.resolve_targets(["solo"], [])
    assert not targets and not problems
    assert notes == ["SOLO has no team projects, so nothing is deployed there. "
                     "Pick its personal project to deploy there."]
    own = [{"instance_id": "solo", "project_id": service.PERSONAL}]
    targets, _, _ = await service.resolve_targets(["solo"], [], own)
    assert [(x["id"], x["project_id"]) for x in targets] == [("solo", "")]


async def test_instances_are_authorized_before_their_projects_are_read(fleet, client, monkeypatch):
    import importlib

    trouter = importlib.import_module("backend.modules.n8n_templates.router")

    seen: list[str] = []

    def deny(request, iid, minimum):
        seen.append(iid)
        if iid == "solo":
            raise trouter.HTTPException(status_code=403, detail="no role on solo")

    async def no_lookup(*a, **k):
        raise AssertionError("projects were read before authorization")

    monkeypatch.setattr(trouter, "_authorize_instance", deny)
    monkeypatch.setattr(service, "resolve_targets", no_lookup)
    t = await _template()
    r = await client.post(f"/api/templates/{t['id']}/preflight", json={"instance_ids": ["solo"]})
    assert r.status_code == 403 and "solo" in seen and "SOLO" not in r.text
