"""Templates API: instance groups, versioned workflow templates, sync status and rollouts."""

from __future__ import annotations

from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from backend import audit
from backend.auth_gate import require_trusted_request
from backend.config import ALL_WORKSPACES, get_active_instance_id, get_instance_by_id, get_instances
from backend.modules.n8n_promote.router import _authorize_instance
from backend.modules.n8n_proxy.router import _browser_address
from backend.modules.n8n_templates import bundle, service, storage
from backend.modules.n8n_templates.service import TemplateError
from backend.roles import require_install_role, require_role
from backend.workspaces import can_read_org_wide, current_org, current_workspace, scope_filter

router = APIRouter(prefix="/api/templates", tags=["templates"],
                   dependencies=[Depends(require_trusted_request), Depends(current_workspace),
                                 Depends(require_role("viewer"))])
_write = [Depends(require_role("operator"))]


def _org() -> str:
    return current_org() or "default"


def _visible(row: Optional[dict], what: str) -> dict:
    """The row when the caller's org owns it; a 404 that says nothing about other orgs otherwise."""
    org = current_org()
    if not row or (org is not None and row.get("org_id", "default") != org):
        raise HTTPException(status_code=404, detail=f"{what} not found")
    return row


def _reach() -> Optional[set[str]]:
    """Instance ids a member held to some of the org's workspaces can reach; None when the org is theirs to read."""
    if can_read_org_wide():
        return None
    return set(scope_filter(ALL_WORKSPACES) or [])


async def _reaches_template(t: dict, reach: Optional[set[str]]) -> bool:
    """A template is seen by whoever reaches its source instance or one of its copies."""
    if reach is None or t["source_instance_id"] in reach:
        return True
    return bool(reach) and bool(await storage.list_links(template_id=t["id"], instance_ids=sorted(reach)))


async def _template(template_id: str) -> dict:
    t = _visible(await storage.get_template(template_id), "Template")
    if not await _reaches_template(t, _reach()):
        raise HTTPException(status_code=404, detail="Template not found")
    return t


async def _link(link_id: str) -> dict:
    return _visible(await storage.get_link(link_id), "Linked copy")


def _bad(e: TemplateError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(e))


def _instance_names() -> dict[str, str]:
    return {i["id"]: i.get("name", i["id"]) for i in get_instances()}


class _Editor:
    """The n8n editor address of a workflow, as the browser opens it ("" when unknown).

    One resolved base per instance: the instance's login address if set, else its API address.
    """

    def __init__(self) -> None:
        self._bases: dict[str, str] = {}

    def base(self, instance_id: str) -> str:
        if instance_id not in self._bases:
            inst = get_instance_by_id(instance_id) or {}
            self._bases[instance_id] = _browser_address(inst.get("login_url") or inst.get("url") or "")
        return self._bases[instance_id]

    def url(self, instance_id: str, workflow_id: str) -> str:
        base = self.base(instance_id) if instance_id and workflow_id else ""
        return f"{base}/workflow/{quote(str(workflow_id), safe='')}" if base else ""


# ── Groups ───────────────────────────────────────────────────────────────────


class ProjectRef(BaseModel):
    """One n8n project on an instance. project_id '' is the instance as a whole (all its team
    projects); "personal" is the API key owner's personal project."""
    instance_id: str = Field(min_length=1, max_length=200)
    project_id: str = Field(default="", max_length=200)
    project_name: str = Field(default="", max_length=255)


class GroupBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    color: str = Field(default="", max_length=20)
    instance_ids: list[str] = Field(default_factory=list)
    # Members in specific projects (an instance listed here and in instance_ids is in both ways).
    members: list[ProjectRef] = Field(default_factory=list)

    def all_instance_ids(self) -> list[str]:
        return sorted(set(self.instance_ids) | {m.instance_id for m in self.members})

    def member_dicts(self) -> list[dict]:
        return [m.model_dump() for m in self.members]


def _check_members(request: Request, ids: list[str]) -> None:
    for iid in ids:
        if not get_instance_by_id(iid):
            raise HTTPException(status_code=400, detail=f"Instance {iid} is not registered.")
        _authorize_instance(request, iid, "viewer")


def _group_view(g: dict, reach: Optional[set[str]], names: Optional[dict] = None) -> dict:
    """A group as the caller may see it: members in workspaces they are not on are counted, never named."""
    if reach is not None:
        # The edit keeps those members (update_group).
        g["hidden_members"] = sum(1 for m in g["members"] if m["instance_id"] not in reach)
        g["members"] = [m for m in g["members"] if m["instance_id"] in reach]
        g["instance_ids"] = [i for i in g["instance_ids"] if i in reach]
    if names is not None:
        g["instances"] = [{"id": i, "name": names.get(i, i)} for i in g["instance_ids"]]
        for m in g["members"]:
            m["instance_name"] = names.get(m["instance_id"], m["instance_id"])
    return g


def _check_group_members(ids: list[str], scope: Optional[list[str]], reach: Optional[set[str]]) -> None:
    """A group can only be given instances the caller sees in the current workspace and can reach."""
    outside = [i for i in ids if (scope is not None and i not in scope) or (reach is not None and i not in reach)]
    if outside:
        raise HTTPException(status_code=403, detail=f"Instance {outside[0]} is not in your workspace.")


@router.get("/groups")
async def list_groups():
    names = _instance_names()
    reach = _reach()
    return {"groups": [_group_view(g, reach, names) for g in await storage.list_groups(current_org())]}


@router.post("/groups", dependencies=_write)
async def create_group(body: GroupBody, request: Request, workspace: str = Depends(current_workspace)):
    _check_members(request, body.all_instance_ids())
    _check_group_members(body.all_instance_ids(), scope_filter(workspace), _reach())
    try:
        gid = await storage.save_group(_org(), body.name.strip(), body.description, body.color, body.instance_ids,
                                       members=body.member_dicts())
    except Exception as e:  # unique (org, name)
        if "unique" in str(e).lower() or "duplicate" in str(e).lower():
            raise HTTPException(status_code=409, detail=f"A group named '{body.name}' already exists.") from None
        raise
    audit.record("template_group.created", group_id=gid, name=body.name,
                 members=len(storage.member_rows(body.instance_ids, body.member_dicts())))
    return _group_view(await storage.get_group(gid), _reach(), _instance_names())


@router.put("/groups/{group_id}", dependencies=_write)
async def update_group(group_id: str, body: GroupBody, request: Request,
                       workspace: str = Depends(current_workspace)):
    g = _visible(await storage.get_group(group_id), "Group")
    _check_members(request, body.all_instance_ids())
    # The editor lists only the instances in the caller's scope: members outside it are kept, not dropped.
    scope = scope_filter(workspace)
    reach = _reach()
    _check_group_members(body.all_instance_ids(), scope, reach)
    kept = [m for m in g["members"]
            if (scope is not None and m["instance_id"] not in scope)
            or (reach is not None and m["instance_id"] not in reach)]
    rows = storage.member_rows(body.instance_ids, body.member_dicts() + kept)
    members = len(rows)
    try:
        await storage.save_group(_org(), body.name.strip(), body.description, body.color, [],
                                 group_id=group_id, members=rows)
    except Exception as e:
        if "unique" in str(e).lower() or "duplicate" in str(e).lower():
            raise HTTPException(status_code=409, detail=f"A group named '{body.name}' already exists.") from None
        raise
    audit.record("template_group.updated", group_id=group_id, name=body.name, members=members)
    return _group_view(await storage.get_group(group_id), reach, _instance_names())


@router.delete("/groups/{group_id}", dependencies=_write)
async def delete_group(group_id: str):
    g = _visible(await storage.get_group(group_id), "Group")
    reach = _reach()
    if reach is not None and any(m["instance_id"] not in reach for m in g["members"]):
        raise HTTPException(status_code=403, detail="The group has instances in workspaces you are not on.")
    await storage.delete_group(group_id)
    audit.record("template_group.deleted", group_id=group_id)
    return {"ok": True}


@router.get("/instances/{instance_id}/projects")
async def list_projects(instance_id: str, request: Request, workspace: str = Depends(current_workspace)):
    """The n8n projects on one instance, for picking where copies go.

    `projects` is null with a `note` when the instance cannot list them (Community edition has
    only personal projects, or the API key lacks the project:list scope).
    """
    inst = get_instance_by_id(instance_id)
    scope = scope_filter(workspace)
    if not inst or (scope is not None and instance_id not in scope):
        raise HTTPException(status_code=404, detail="Instance not found")
    _authorize_instance(request, instance_id, "viewer")
    projects, note = await service.list_projects(inst)
    return {"instance_id": instance_id, "projects": projects, "note": note}


@router.get("/instances")
async def list_instances(workspace: str = Depends(current_workspace)):
    """Instances in scope with the groups each belongs to: the target picker's data."""
    scope = scope_filter(workspace)
    groups = await storage.group_names_by_instance(current_org())
    out = []
    for i in get_instances():
        if scope is not None and i["id"] not in scope:
            continue
        out.append({"id": i["id"], "name": i.get("name", ""), "groups": groups.get(i["id"], [])})
    return {"instances": out}


# ── Rollouts ─────────────────────────────────────────────────────────────────


@router.get("/rollouts")
async def list_rollouts(template_id: str = "", limit: int = 50, workspace: str = Depends(current_workspace)):
    """Recent rollouts with a target in the caller's scope."""
    await service.recover_interrupted(template_id or None)
    return {"rollouts": await storage.list_rollouts(current_org(), template_id or None, limit,
                                                    instance_ids=scope_filter(workspace))}


@router.get("/rollouts/{rollout_id}")
async def get_rollout(rollout_id: str, workspace: str = Depends(current_workspace)):
    r = _visible(await storage.get_rollout(rollout_id), "Rollout")
    if r["status"] in storage.ACTIVE and await service.recover_interrupted(r["template_id"]):
        r = _visible(await storage.get_rollout(rollout_id), "Rollout")
    scope = scope_filter(workspace)
    if scope is not None and r["targets"] and not any(t["instance_id"] in scope for t in r["targets"]):
        raise HTTPException(status_code=404, detail="Rollout not found")
    reach = _reach()
    if reach is not None:
        # Targets in workspaces the caller is not on are left out, not just unnamed.
        r["targets"] = [t for t in r["targets"] if t["instance_id"] in reach]
    editor = _Editor()
    for t in r["targets"]:
        t.pop("prev_link", None)
        t["workflow_url"] = editor.url(t["instance_id"], t.get("workflow_id", ""))
    return r


@router.post("/rollouts/{rollout_id}/rollback", dependencies=_write)
async def rollback_rollout(rollout_id: str, request: Request):
    r = _visible(await storage.get_rollout(rollout_id), "Rollout")
    for t in r["targets"]:
        if service.undoable(t) and get_instance_by_id(t["instance_id"]):
            _authorize_instance(request, t["instance_id"], "operator")
    try:
        result = await service.rollback_rollout(rollout_id)
    except TemplateError as e:
        raise _bad(e) from None
    audit.record("template_rollout.rolled_back", rollout_id=rollout_id, **result)
    return result


# ── Links (deployed copies) ──────────────────────────────────────────────────


@router.get("/badges")
async def badges(instance_id: str = "", workspace: str = Depends(current_workspace)):
    """Managed copies, for the badge in workflow lists. `instance_id=active` is the caller's active instance."""
    if instance_id == "active":
        instance_id = get_active_instance_id() or "-"
    scope = scope_filter(workspace)
    ids = [instance_id] if instance_id else scope
    if instance_id and scope is not None and instance_id not in scope:
        ids = []
    sources = [{
        "template_id": t["id"], "template_name": t["name"], "instance_id": t["source_instance_id"],
        "workflow_id": t["source_workflow_id"], "latest_version": t["latest_version"],
        "copies": t["link_count"], "drifted": t["modified"],
    } for t in await storage.list_templates(current_org()) if ids is None or t["source_instance_id"] in ids]
    return {"copies": await _visible_copies(ids), "sources": sources}


async def _visible_copies(ids: Optional[list[str]]) -> list[dict]:
    return await storage.badge_rows(ids, current_org())


@router.get("/summary")
async def summary(workspace: str = Depends(current_workspace)):
    """Counts for the Overview card: managed copies and how many drifted from their template."""
    s = await storage.copy_summary(scope_filter(workspace), current_org(), service.DRIFTED)
    n = s["counts"]
    names = _instance_names()
    return {
        "copies": sum(n.values()),
        "in_sync": n.get("in_sync", 0),
        "drifted": sum(n.get(st, 0) for st in service.DRIFTED),
        "behind": n.get("update_available", 0) + n.get("diverged", 0),
        "broken": n.get("missing", 0) + n.get("error", 0),
        "top": [{**r, "instance_name": names.get(r["instance_id"], r["instance_id"])} for r in s["top"]],
    }


@router.get("/links/{link_id}")
async def get_link(link_id: str, request: Request):
    link = await _link(link_id)
    _authorize_instance(request, link["instance_id"], "viewer")
    editor = _Editor()
    link["workflow_url"] = editor.url(link["instance_id"], link["workflow_id"])
    try:
        out = await service.link_detail(link)
    except Exception as e:  # noqa: BLE001 - an unreachable instance is reported, not a 500
        out = {"link": link, "error": f"Could not read the copy: {e}"}
    for m in out.get("members") or []:
        m["workflow_url"] = editor.url(link["instance_id"], m.get("workflow_id", ""))
    # The member baselines are internal and large; the page reads the member list instead.
    out["link"] = {k: v for k, v in out["link"].items() if k != "bundle_state"}
    return out


class PinBody(BaseModel):
    pinned: bool


@router.post("/links/{link_id}/pin", dependencies=_write)
async def pin_link(link_id: str, body: PinBody, request: Request):
    link = await _link(link_id)
    _authorize_instance(request, link["instance_id"], "operator")
    await storage.set_link_pinned(link_id, body.pinned)
    fresh = await storage.get_link(link_id)
    if fresh:
        await service.check_link(fresh)          # a pinned copy may differ: its alert closes
    audit.record("template_link.pinned" if body.pinned else "template_link.unpinned", link_id=link_id)
    return {"ok": True, "pinned": body.pinned}


class UpdateBody(BaseModel):
    mode: str = "merge"


@router.post("/links/{link_id}/update", dependencies=_write)
async def update_link(link_id: str, body: UpdateBody, request: Request):
    link = await _link(link_id)
    _authorize_instance(request, link["instance_id"], "operator")
    try:
        rid = await service.update_copy(_org(), link, body.mode)
    except TemplateError as e:
        raise _bad(e) from None
    audit.record("template_link.updated", link_id=link_id, mode=body.mode, rollout_id=rid)
    return await storage.get_rollout(rid)


class ValuesBody(BaseModel):
    values: dict = Field(default_factory=dict)


@router.put("/links/{link_id}/params", dependencies=_write)
async def set_link_values(link_id: str, body: ValuesBody, request: Request):
    """Set one copy's customer values and write them to the copy now (it stays on its version)."""
    link = await _link(link_id)
    _authorize_instance(request, link["instance_id"], "operator")
    try:
        rid = await service.set_copy_values(_org(), link, body.values)
    except TemplateError as e:
        raise _bad(e) from None
    audit.record("template_link.values_set", link_id=link_id, keys=sorted(body.values), rollout_id=rid)
    return await storage.get_rollout(rid)


@router.get("/links/{link_id}/credentials")
async def get_link_credentials(link_id: str, request: Request):
    """The credentials this copy needs and the ones of the right type on its instance."""
    link = await _link(link_id)
    _authorize_instance(request, link["instance_id"], "viewer")
    try:
        return await service.copy_credentials(link)
    except TemplateError as e:
        raise _bad(e) from None


class CredentialsBody(BaseModel):
    credentials: dict = Field(default_factory=dict)   # source credential id -> credential id on the instance
    activate: bool = False                             # activate the copy once nothing is unresolved


@router.put("/links/{link_id}/credentials", dependencies=_write)
async def set_link_credentials(link_id: str, body: CredentialsBody, request: Request):
    """Pick the credentials one copy uses on its instance, and write them to the copy now."""
    link = await _link(link_id)
    _authorize_instance(request, link["instance_id"], "operator")
    try:
        rid = await service.set_copy_credentials(_org(), link, body.credentials, body.activate)
    except TemplateError as e:
        raise _bad(e) from None
    audit.record("template_link.credentials_set", link_id=link_id, slots=sorted(body.credentials), rollout_id=rid)
    return await storage.get_rollout(rid)


class AdoptBody(BaseModel):
    note: str = Field(default="", max_length=500)


@router.post("/links/{link_id}/adopt", dependencies=_write)
async def adopt_link(link_id: str, body: AdoptBody, request: Request):
    link = await _link(link_id)
    _authorize_instance(request, link["instance_id"], "viewer")
    try:
        result = await service.adopt_copy(link, body.note)
    except TemplateError as e:
        raise _bad(e) from None
    audit.record("template.version_adopted", template_id=link["template_id"], link_id=link_id,
                 version=result["version"])
    return result


@router.delete("/links/{link_id}", dependencies=_write)
async def unlink(link_id: str, request: Request):
    """Stop tracking a copy. The workflow stays on the instance as it is."""
    link = await _link(link_id)
    _authorize_instance(request, link["instance_id"], "operator")
    await storage.delete_link(link_id)
    await service.clear_alerts(link_id)
    audit.record("template_link.removed", link_id=link_id, template_id=link["template_id"])
    return {"ok": True}


# ── Templates ────────────────────────────────────────────────────────────────


class CreateBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    source_instance_id: str
    source_workflow_id: str
    note: str = Field(default="", max_length=500)


@router.get("")
async def list_templates():
    names = _instance_names()
    reach = _reach()
    rows = await storage.list_templates(current_org())
    if reach is not None:
        mine = {lk["template_id"] for lk in await storage.list_links(instance_ids=sorted(reach))} if reach else set()
        rows = [t for t in rows if t["source_instance_id"] in reach or t["id"] in mine]
    for t in rows:
        t["source_instance_name"] = names.get(t["source_instance_id"], t["source_instance_id"])
    return {"templates": rows}


@router.post("", dependencies=_write)
async def create_template(body: CreateBody, request: Request):
    _authorize_instance(request, body.source_instance_id, "viewer")
    try:
        t = await service.create_template(_org(), body.name.strip(), body.description, body.source_instance_id,
                                          body.source_workflow_id, body.note)
    except TemplateError as e:
        raise _bad(e) from None
    audit.record("template.created", template_id=t["id"], name=t["name"])
    return t


@router.get("/{template_id}")
async def get_template(template_id: str, workspace: str = Depends(current_workspace)):
    t = await _template(template_id)
    names = _instance_names()
    groups = await storage.group_names_by_instance(current_org())
    scope = scope_filter(workspace)
    links = await storage.list_links(template_id=template_id, instance_ids=scope)
    editor = _Editor()
    for lk in links:
        lk["instance_name"] = names.get(lk["instance_id"], lk["instance_id"])
        lk["workflow_url"] = editor.url(lk["instance_id"], lk["workflow_id"])
        # A whole-instance member stands for the instance's team projects; a personal copy
        # (project '') is labelled only by groups holding that personal project.
        iid, pid = lk["instance_id"], lk.get("project_id") or ""
        held = (groups.get(iid, []) + groups.get(f"{iid}:{pid}", [])) if pid else groups.get(f"{iid}:personal", [])
        lk["groups"] = list(dict.fromkeys(held))
        # The page never shows a copy's baseline; at fleet scale it was most of the payload.
        lk.pop("baseline", None)
        lk.pop("template_parameters", None)
        members = (lk.get("bundle_state") or {}).get("members") or {}
        lk["members"] = [{"key": k, "name": m.get("name", ""), "role": m.get("role", "sub"),
                          "workflow_id": m.get("workflow_id", ""),
                          "workflow_url": editor.url(lk["instance_id"], m.get("workflow_id", ""))}
                         for k, m in members.items()]
        lk.pop("bundle_state", None)
    t["source_instance_name"] = names.get(t["source_instance_id"], t["source_instance_id"])
    t["source_workflow_url"] = editor.url(t["source_instance_id"], t["source_workflow_id"])
    t["bundle"] = bundle.options_of(t)
    latest = await storage.get_version(template_id, t["latest_version"]) if t.get("latest_version") else None
    contents = {
        "root_name": ((latest or {}).get("definition") or {}).get("name", ""),
        "members": [{"key": m["key"], "name": m.get("name", ""), "role": m.get("role", "sub"),
                     "workflow_url": editor.url(t["source_instance_id"], m["key"])}
                    for m in (latest or {}).get("members") or []],
        "tables": [{"key": x["key"], "name": x.get("name", ""), "columns": len(x.get("columns") or [])}
                   for x in (latest or {}).get("tables") or []],
    }
    return {"template": t, "versions": await storage.list_versions(template_id), "links": links,
            "contents": contents}


class BundleBody(BaseModel):
    include_subworkflows: Optional[bool] = None
    data_tables: Optional[bool] = None
    error_workflow: Optional[str] = Field(default=None, pattern="^(instance|bundle|none)$")


@router.put("/{template_id}/bundle", dependencies=_write)
async def save_bundle(template_id: str, body: BundleBody, request: Request):
    """What the next published version captures with the root workflow. Takes effect on publish."""
    t = await _template(template_id)
    _authorize_instance(request, t["source_instance_id"], "operator")
    try:
        result = await service.save_bundle_options(
            template_id, {k: v for k, v in body.model_dump().items() if v is not None})
    except TemplateError as e:
        raise _bad(e) from None
    audit.record("template.bundle_saved", template_id=template_id, **result)
    return result


class EditBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)


@router.put("/{template_id}", dependencies=_write)
async def edit_template(template_id: str, body: EditBody):
    await _template(template_id)
    await storage.update_template(template_id, body.name.strip(), body.description)
    audit.record("template.updated", template_id=template_id, name=body.name)
    return await storage.get_template(template_id)


@router.delete("/{template_id}", dependencies=_write)
async def delete_template(template_id: str, request: Request):
    """Delete the template and its links. Deployed workflows stay on their instances.

    Needs the operator role on the source and on every instance holding a copy, and no active rollout.
    """
    t = await _template(template_id)
    links = await storage.list_links(template_id=template_id)
    for iid in {t["source_instance_id"], *(lk["instance_id"] for lk in links)}:
        if get_instance_by_id(iid):
            _authorize_instance(request, iid, "operator")
    await service.recover_interrupted(template_id)
    if not await storage.delete_template_if_idle(template_id):
        raise HTTPException(status_code=409, detail="A rollout or rollback of this template is running. "
                                                    "Delete it when that finishes.")
    for lk in links:
        await service.clear_alerts(lk["id"])
    audit.record("template.deleted", template_id=template_id)
    return {"ok": True}


class ParametersBody(BaseModel):
    parameters: list[dict] = Field(default_factory=list)


@router.get("/{template_id}/parameters/candidates")
async def parameter_candidates(template_id: str):
    """Every single-value node field of the latest version, for the parameter picker."""
    return await service.parameter_candidates(await _template(template_id))


@router.put("/{template_id}/parameters", dependencies=_write)
async def save_parameters(template_id: str, body: ParametersBody):
    await _template(template_id)
    try:
        result = await service.save_parameters(template_id, body.parameters)
    except TemplateError as e:
        raise _bad(e) from None
    audit.record("template.parameters_saved", template_id=template_id,
                 keys=[p["key"] for p in result["parameters"]])
    return result


@router.get("/{template_id}/source")
async def source_status(template_id: str, request: Request):
    t = await _template(template_id)
    _authorize_instance(request, t["source_instance_id"], "viewer")
    return await service.source_status(t)


class PublishBody(BaseModel):
    note: str = Field(default="", max_length=500)
    force: bool = False


@router.post("/{template_id}/versions", dependencies=_write)
async def publish(template_id: str, body: PublishBody, request: Request):
    t = await _template(template_id)
    _authorize_instance(request, t["source_instance_id"], "viewer")
    try:
        result = await service.publish_version(template_id, body.note, body.force)
    except TemplateError as e:
        raise _bad(e) from None
    audit.record("template.version_published", template_id=template_id, version=result["version"])
    return result


@router.get("/{template_id}/versions/{version}")
async def get_version(template_id: str, version: int, against: int = 0):
    """A version's definition, and with `against` the diff from that version to this one."""
    await _template(template_id)
    v = await storage.get_version(template_id, version)
    if not v:
        raise HTTPException(status_code=404, detail="Version not found")
    out = {"version": v["version"], "note": v["note"], "created_at": v["created_at"],
           "fingerprint": v["fingerprint"], "definition": v["definition"]}
    if against:
        other = await storage.get_version(template_id, against)
        if not other:
            raise HTTPException(status_code=404, detail="Version to compare against not found")
        from backend.modules.n8n_templates import diff as wfdiff
        d = wfdiff.diff(other["definition"], v["definition"])
        d["text"] = wfdiff.summarize(d)
        out["diff"] = d
    return out


@router.post("/{template_id}/refresh")
async def refresh(template_id: str):
    await _template(template_id)
    await service.refresh_template(template_id)
    return {"ok": True}


class RolloutBody(BaseModel):
    version: Optional[int] = None
    instance_ids: list[str] = Field(default_factory=list)
    group_ids: list[str] = Field(default_factory=list)
    # Copies in specific n8n projects: one target per (instance, project).
    projects: list[ProjectRef] = Field(default_factory=list)
    options: dict = Field(default_factory=dict)


async def _targets(body: RolloutBody, request: Request, minimum: str) -> tuple[list[dict], list[str], list[str]]:
    """(targets, problems, notes); see service.resolve_targets. Problems stop a rollout, notes do not."""
    # Every instance named, directly or through a group, is authorized before its projects are
    # read: a whole instance can expand to nothing, and its note must not reach a caller without
    # the role on it.
    named = set(body.instance_ids) | {p.instance_id for p in body.projects}
    for gid in body.group_ids:
        named |= {m["instance_id"] for m in _visible(await storage.get_group(gid), "Group")["members"]}
    for iid in sorted(named):
        if get_instance_by_id(iid):
            _authorize_instance(request, iid, minimum)
    targets, problems, notes = await service.resolve_targets(body.instance_ids, body.group_ids,
                                                             [p.model_dump() for p in body.projects])
    for t in targets:
        _authorize_instance(request, t["id"], minimum)
    return targets, problems, notes


async def _guard_options(body: RolloutBody, request: Request) -> None:
    # Creating credentials from the installation's secret store is the credential
    # mirror's act: an operator of the install's own org only.
    if body.options.get("auto_provision"):
        await require_install_role("operator")(request)


@router.post("/{template_id}/preflight", dependencies=_write)
async def preflight(template_id: str, body: RolloutBody, request: Request):
    await _template(template_id)
    targets, problems, notes = await _targets(body, request, "operator")
    if not targets:
        raise HTTPException(status_code=400, detail="No targets selected. " + " ".join(problems + notes))
    try:
        result = await service.preflight(template_id, body.version, targets, body.options)
    except TemplateError as e:
        raise _bad(e) from None
    result["problems"] = problems + notes
    return result


@router.post("/{template_id}/credential-plan", dependencies=_write)
async def credential_plan(template_id: str, body: RolloutBody, request: Request):
    """Per target: what each credential of the version maps to now, and the instance's credentials to pick from."""
    await _template(template_id)
    targets, problems, notes = await _targets(body, request, "operator")
    if not targets:
        raise HTTPException(status_code=400, detail="No targets selected. " + " ".join(problems + notes))
    try:
        result = await service.credential_plan(template_id, body.version, targets)
    except TemplateError as e:
        raise _bad(e) from None
    result["problems"] = problems + notes
    return result


@router.post("/{template_id}/rollouts", dependencies=_write)
async def start_rollout(template_id: str, body: RolloutBody, request: Request):
    await _template(template_id)
    await _guard_options(body, request)
    targets, problems, notes = await _targets(body, request, "operator")
    if problems or not targets:
        raise HTTPException(status_code=400, detail=" ".join(problems or notes) or "No targets selected.")
    try:
        rid = await service.start_rollout(_org(), template_id, body.version, targets, body.options)
    except TemplateError as e:
        raise _bad(e) from None
    audit.record("template_rollout.started", template_id=template_id, rollout_id=rid, targets=len(targets),
                 version=body.version or "latest")
    return {"rollout_id": rid}
