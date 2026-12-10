"""Templates, sync status and fan-out rollouts.

A template is a published, versioned copy of one source workflow. Deploying a
version to an instance creates (or updates) a copy there and links it to the
template. The link is what makes drift visible: every check compares the copy
on the instance with the template version it got and stores the result
(in_sync, modified, update_available, diverged, missing).

Local edits on a copy are allowed. They are never reverted behind anyone's
back; they are shown, field by field, and a later update either skips the copy,
merges the template's changes around the local edits, or overwrites it (with a
snapshot, through the promotion ledger, so it rolls back).

Writes reuse the promotion module's building blocks: its credential rewrite and
resolution, its reachability probe, and its run ledger, so a rollout target is a
normal promotion run and rolls back the same way.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from typing import Any, Awaitable, Callable, Optional

from backend.config import get_instance_by_id, get_instances
from backend.modules.n8n_promote import promote as promote_svc
from backend.modules.n8n_promote import storage as promote_storage
from backend.modules.n8n_promote.promote import (
    _extract_node_credentials,
    _fetch_workflow_or_none,
    _probe_instance,
    _rewrite_node_credentials,
    _target_workflow_index,
    resolve_target_credentials,
)
from backend.modules.n8n_proxy import client
from backend.modules.n8n_templates import bundle, storage
from backend.modules.n8n_templates import diff as wfdiff
from backend.modules.n8n_templates import params as tparams
from backend.modules.n8n_templates.fingerprint import (
    MANAGED_TAG,
    MARKER_NODE_NAME,
    definition_from_export,
    fingerprint,
    is_marker,
    source_fingerprint,
)

logger = logging.getLogger(__name__)

DEFAULT_CONCURRENCY = 4
MAX_CONCURRENCY = 10
ON_LOCAL_CHANGES = ("skip", "merge", "overwrite")

# Background rollout tasks, held so they are not garbage-collected mid-run.
_tasks: set[asyncio.Task] = set()


class TemplateError(Exception):
    """A request that cannot be carried out; the message is for the operator."""


def _inst_ref(inst: Optional[dict], fallback_id: str = "") -> dict:
    if not inst:
        return {"id": fallback_id, "name": fallback_id}
    return {"id": inst["id"], "name": inst.get("name", "")}


# ── Targets and groups ───────────────────────────────────────────────────────


# A target is an instance record plus `project_id` / `project_name`: the n8n project the copy
# lives in, '' for the API key owner's personal project (where n8n creates a workflow given
# no project; picked as PERSONAL, see resolve_targets). A
# template has one copy per (instance, project). `tkey` names a target in rollout options
# (per-target values and credential picks): the instance id alone, or "<instance>:<project>".


def tkey(target: dict) -> str:
    pid = target.get("project_id") or ""
    return f"{target['id']}:{pid}" if pid else str(target["id"])


def make_target(inst: dict, project_id: str = "", project_name: str = "") -> dict:
    return {**inst, "project_id": project_id or "", "project_name": project_name or ""}


def target_of(link: dict) -> Optional[dict]:
    """The target a copy lives on, or None when its instance is no longer registered."""
    inst = get_instance_by_id(link["instance_id"])
    return make_target(inst, link.get("project_id", ""), link.get("project_name", "")) if inst else None


def target_label(target: dict) -> str:
    name = target.get("name") or target.get("instance_name") or target.get("id") or target.get("instance_id", "")
    if not target.get("project_id"):
        return f"{name} › personal"
    return f"{name} › {target['project_name'] or target['project_id']}"


def _per_target(opts_map: dict, target: dict) -> dict:
    """A per-target option: the one given for this project, else the one given for its instance."""
    return opts_map.get(tkey(target)) or opts_map.get(str(target["id"])) or {}


# workflow_templates.source_project_id: the team project the source workflow lives in, PERSONAL
# when it lives in a personal project, '' when not known yet (a template made before 031, or an
# n8n that does not say). A target with no project deploys into the API key owner's personal
# project, so it is the source's place when the source is personal.
PERSONAL = "personal"


def is_source(template: dict, target: dict) -> bool:
    """The target is where the template's source workflow lives (same instance and project).

    While the source's project is unknown, every target on the source instance counts as the
    source: skipping a legitimate target is recoverable, writing over the source is not.
    """
    if target["id"] != template["source_instance_id"]:
        return False
    spid = template.get("source_project_id") or ""
    pid = target.get("project_id") or ""
    if not spid:
        return True
    if spid == PERSONAL:
        return not pid
    return pid == spid


async def ensure_source_project(template: dict) -> dict:
    """Learn the source workflow's project when the template does not know it yet. Never raises."""
    if template.get("source_project_id"):
        return template
    try:
        spid = _owner_project(await _export_source(template))
    except Exception:  # noqa: BLE001 - an unreachable source keeps the safe default
        logger.warning("could not read the source project of template %s", template.get("id"))
        return template
    if spid:
        await storage.set_source_project(template["id"], spid)
        template["source_project_id"] = spid
    return template


async def resolve_targets(instance_ids: list[str], group_ids: list[str],
                          projects: Optional[list[dict]] = None) -> tuple[list[dict], list[str], list[str]]:
    """Expand groups, instance ids and project picks into a deduplicated, ordered target list.

    A copy goes only where it was picked. An instance picked as a whole (in `instance_ids`, as
    a group member with no project, or a project pick with project_id '') means every team
    project on it, never a personal project. `projects`: [{instance_id, project_id,
    project_name}]; project_id PERSONAL is the API key owner's personal project (target
    project_id '', where n8n creates a workflow given no project).

    Returns (targets, problems, notes). Problems are picks that cannot be honoured (an
    unregistered instance, someone's personal project named by id) and stop a rollout. Notes
    say where a whole instance yielded nothing (no team projects, or none listable); the
    rest of the rollout goes ahead.
    """
    wanted: list[tuple[str, str, str]] = []
    problems: list[str] = []
    notes: list[str] = []
    for gid in group_ids:
        g = await storage.get_group(gid)
        if not g:
            problems.append(f"Group {gid} not found.")
            continue
        wanted.extend((m["instance_id"], m["project_id"], m["project_name"]) for m in g["members"])
    wanted.extend((iid, "", "") for iid in instance_ids)
    wanted.extend((p["instance_id"], p.get("project_id") or "", p.get("project_name") or "") for p in projects or [])

    # Each instance's projects, read once and in parallel (a group can hold the whole fleet).
    listed: dict[str, Optional[list[dict]]] = {}
    why: dict[str, str] = {}
    sem = asyncio.Semaphore(16)

    async def load(inst: dict) -> None:
        async with sem:
            try:
                listed[inst["id"]], why[inst["id"]] = await client.list_projects(inst)
            except Exception as e:  # noqa: BLE001 - reported per instance
                listed[inst["id"]], why[inst["id"]] = None, str(e) or type(e).__name__

    need = {iid for iid, pid, _ in wanted if pid != PERSONAL}
    await asyncio.gather(*(load(inst) for iid in need if (inst := get_instance_by_id(iid))))

    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    done: set[str] = set()          # instances reported once (unregistered, or a whole instance expanded)

    def add(inst: dict, pid: str, pname: str) -> None:
        if (inst["id"], pid) not in seen:
            seen.add((inst["id"], pid))
            out.append(make_target(inst, pid, pname))

    for iid, pid, pname in wanted:
        inst = get_instance_by_id(iid)
        if not inst:
            if iid not in done:
                done.add(iid)
                problems.append(f"Instance {iid} is not registered.")
            continue
        name = inst.get("name") or iid
        if pid == PERSONAL:
            add(inst, "", "")
            continue
        ps = listed.get(iid)
        if not pid:
            if iid in done:
                continue
            done.add(iid)
            team = [p for p in ps or [] if p.get("type") != "personal"]
            if ps is None:
                notes.append(f"{name}: its projects could not be listed ({why.get(iid) or 'no detail'}), so nothing "
                             "is deployed there. Pick its personal project to deploy there.")
            elif not team:
                notes.append(f"{name} has no team projects, so nothing is deployed there. "
                             "Pick its personal project to deploy there.")
            for p in team:
                add(inst, str(p["id"]), p.get("name") or "")
            continue
        # Naming a personal project by id: the key owner's is PERSONAL, and another user's is
        # no place for a managed copy.
        if {str(p["id"]): p.get("type", "") for p in ps or []}.get(pid) == "personal":
            problems.append(f"{name} › {pname or pid} is a personal project: pick \"Personal project\" "
                            "to deploy into the API key owner's.")
            continue
        add(inst, pid, pname)
    return out, problems, notes


async def list_projects(inst: dict) -> tuple[Optional[list[dict]], str]:
    """The n8n projects on an instance, or (None, why not); see client.list_projects."""
    ok, msg = await _probe_instance(inst)
    if not ok:
        return None, f"Unreachable: {msg}"
    return await client.list_projects(inst)


def _owner_project(wf: Optional[dict], raw: bool = False) -> str:
    """The n8n project that owns a workflow, from the `shared` list n8n returns with it.

    A personal project reads as PERSONAL (see is_source) unless `raw` asks for its id.
    """
    shared = [x for x in (wf or {}).get("shared") or [] if isinstance(x, dict)]
    own = next((x for x in shared if x.get("role") == "workflow:owner"), shared[0] if shared else {})
    pid = str(own.get("projectId") or (own.get("project") or {}).get("id") or "")
    if pid and not raw and (own.get("project") or {}).get("type") == "personal":
        return PERSONAL
    return pid


async def _scope_project(target: dict, current: Optional[dict]) -> str:
    """The project a target's copy lives in, for the same-name check and Data Table reuse.

    A project target is its project. A target without one deploys into the API key owner's
    personal project: the copy's own project when it exists, else the one personal project the
    key sees. '' when that cannot be known (no projects API, or several personal projects).
    """
    if target.get("project_id"):
        return target["project_id"]
    own = _owner_project(current, raw=True) if current else ""
    if own:
        return own
    try:
        projects, _ = await client.list_projects(target)
    except Exception:  # noqa: BLE001 - not knowing the project only widens the lookup
        logger.warning("listing projects on %s failed", target.get("id"), exc_info=True)
        projects = None
    personal = [p["id"] for p in projects or [] if p.get("type") == "personal"]
    return personal[0] if len(personal) == 1 else ""


def _write_project(target: dict) -> str:
    """The project new workflows and Data Tables go into, '' for n8n's default (personal).

    A project target writes into its project. A target without one writes where its copy
    lives when that is a team project (someone moved it there), so new bundle members and
    tables stay next to the root that references them. Otherwise n8n's default applies.
    """
    return target.get("project_id") or target.get("copy_project") or ""


# ── Publishing ───────────────────────────────────────────────────────────────


async def _export_source(template: dict) -> dict:
    source = get_instance_by_id(template["source_instance_id"])
    if not source:
        raise TemplateError("The template's source instance is no longer registered.")
    ok, msg = await _probe_instance(source)
    if not ok:
        raise TemplateError(f"Source instance '{source.get('name', '')}' is unreachable: {msg}")
    with client_for(source):
        wf = await _fetch_workflow_or_none(template["source_workflow_id"])
    if not wf:
        raise TemplateError("The source workflow no longer exists on the source instance.")
    return wf


def client_for(inst: dict):
    from backend.config import use_instance
    return use_instance(inst)


async def create_template(org_id: str, name: str, description: str, source_instance_id: str,
                          source_workflow_id: str, note: str = "") -> dict:
    if not get_instance_by_id(source_instance_id):
        raise TemplateError("Source instance not found.")
    tid = await storage.create_template(org_id, name, description, source_instance_id, source_workflow_id)
    await storage.set_bundle_options(tid, bundle.default_options())
    try:
        await publish_version(tid, note or "Initial version")
    except Exception:
        # Any failure (an unreachable source, an HTTP error) leaves no template without a version.
        await storage.delete_template(tid)
        raise
    return await storage.get_template(tid)


async def publish_version(template_id: str, note: str = "", force: bool = False) -> dict:
    """Capture the source workflow as the next template version."""
    template = await storage.get_template(template_id)
    if not template:
        raise TemplateError("Template not found.")
    export = await _export_source(template)
    definition = definition_from_export(export)
    src_project = _owner_project(export)
    if src_project:
        await storage.set_source_project(template_id, src_project)
        template["source_project_id"] = src_project
    members, tables, notes = await _capture_bundle(template, definition)
    fp = bundle.version_fingerprint(fingerprint(definition), members, tables)
    if template["latest_version"] and not force:
        latest = await storage.get_version(template_id, template["latest_version"])
        # A credential switched on the source (same type) is a change to publish; the copies' fingerprint ignores it.
        if latest and _capture_sig(latest["definition"], latest.get("members"), latest.get("tables")) == \
                _capture_sig(definition, members, tables):
            raise TemplateError(f"The source workflow has not changed since v{template['latest_version']}.")
    version = await storage.add_version(template_id, definition, fp, note, members, tables)
    await refresh_template(template_id)
    return {"version": version, "fingerprint": fp,
            "members": [{"key": m["key"], "name": m["name"], "role": m["role"]} for m in members],
            "tables": [{"key": t["key"], "name": t["name"]} for t in tables],
            "bundle_notes": notes,
            "stale_parameters": tparams.stale(template.get("parameters") or [], definition, _member_defs(members))}


# ── Bundles: the workflows and Data Tables a template carries with its root ──


def _member_defs(members: Optional[list]) -> dict:
    return {m["key"]: m.get("definition") or {} for m in members or []}


def _capture_sig(definition: dict, members: Optional[list], tables: Optional[list]) -> tuple:
    """What makes a capture a new version: the root, each member (credential picks included), table schemas."""
    return (source_fingerprint(definition),
            sorted((m["key"], m.get("role", "sub"), source_fingerprint(m.get("definition") or {}))
                   for m in members or []),
            sorted((t["key"], repr(bundle.table_schema(t))) for t in tables or []))


def _ref_notes(definition: dict, who: str) -> list[str]:
    r = bundle.refs(definition)
    return [f"{who} › {e['node']}: the {e['kind']} is chosen by an expression, so it is not part of the "
            "template and not rewritten per copy." for e in r["expressions"]] + [
            f"{who} › {u['node']}: this n8n node names workflow {u['id']} on the source instance; copies keep "
            "that id, which means nothing on their instance." for u in r["unsupported"]]


async def _capture_bundle(template: dict, definition: dict) -> tuple[list[dict], list[dict], list[str]]:
    """The members (workflows the root calls, the error workflow under the 'bundle' policy) and the
    Data Table schemas a new version captures, read from the source instance."""
    opts = bundle.options_of(template)
    source = get_instance_by_id(template["source_instance_id"]) or {}
    root_id = str(template["source_workflow_id"])
    members: list[dict] = []
    notes: list[str] = []
    seen = {root_id}
    cap = bundle.max_members()

    async def take(wid: str, role: str, caller: str) -> dict:
        if len(members) >= cap:
            raise TemplateError(f"The template would carry more than {cap} workflows (AGD_TEMPLATE_BUNDLE_MAX). "
                                "Turn off 'Include called workflows' or raise the limit.")
        with client_for(source):
            wf = await _fetch_workflow_or_none(wid)
        if wf is None:
            what = "error workflow" if role == "error" else "workflow"
            raise TemplateError(f"{caller} names {what} {wid}, which is not on the source instance.")
        d = definition_from_export(wf)
        members.append({"key": wid, "role": role, "name": d.get("name", ""), "definition": d,
                        "fingerprint": fingerprint(d), "active": bool(wf.get("active"))})
        return d

    async def walk(start: dict, who: str) -> None:
        notes.extend(_ref_notes(start, who))
        if not opts["include_subworkflows"]:
            return
        queue = [(wid, who) for wid in bundle.called_ids(start)]
        while queue:
            wid, caller = queue.pop(0)
            if wid in seen:
                continue
            seen.add(wid)
            d = await take(wid, "sub", f"'{caller}'")
            notes.extend(_ref_notes(d, d.get("name", wid)))
            queue.extend((c, d.get("name", wid)) for c in bundle.called_ids(d))

    await walk(definition, definition.get("name", "") or "The root workflow")
    if opts["error_workflow"] == "bundle":
        eid = bundle.refs(definition)["error_workflow"]
        already = next((m for m in members if m["key"] == eid), None)
        if already:
            already["role"] = "error"      # also called as a sub-workflow: it is still the error workflow
        elif eid and eid not in seen:
            seen.add(eid)
            d = await take(eid, "error", f"'{definition.get('name', '')}'")
            await walk(d, d.get("name", eid))
    owners = await storage.member_owners(template["source_instance_id"], [m["key"] for m in members], template["id"])
    if owners:
        clash = "; ".join(f"'{next(m['name'] for m in members if m['key'] == k)}' is in template '{t}'"
                          for k, t in owners.items())
        raise TemplateError(f"A workflow belongs to one template only: {clash}. Make the shared workflow its own "
                            "template, or turn off 'Include called workflows' here.")
    tables: list[dict] = []
    if opts["data_tables"]:
        for tid in bundle.table_ids([definition] + [m["definition"] for m in members]):
            status, body = await client.api_request(source, "GET", f"/api/v1/data-tables/{tid}")
            if status != 200 or not isinstance(body, dict):
                raise TemplateError(f"Could not read Data Table {tid} on the source instance (HTTP {status}). "
                                    "Check that its API key may read Data Tables, or turn off 'Data Tables'.")
            tables.append({"key": tid, "name": str(body.get("name") or ""),
                           "columns": [{"name": c.get("name", ""), "type": c.get("type", "string"),
                                        "index": c.get("index", i)}
                                       for i, c in enumerate(body.get("columns") or []) if isinstance(c, dict)]})
    return members, tables, notes


async def save_bundle_options(template_id: str, options: dict) -> dict:
    template = await storage.get_template(template_id)
    if not template:
        raise TemplateError("Template not found.")
    merged = {**bundle.options_of(template), **{k: v for k, v in (options or {}).items()
                                                  if k in ("include_subworkflows", "data_tables", "error_workflow")}}
    merged = bundle.options_of({"bundle": merged})
    await storage.set_bundle_options(template_id, merged)
    return merged


async def _target_tables(target: dict) -> Optional[dict]:
    """{name lower: table} of an instance's Data Tables, or None when its API does not list them.

    A target in a project sees only that project's tables: a workflow cannot use another project's.
    `scope_project` (see _scope_project) is the project of a target that names none.
    """
    project_id = target.get("scope_project") or target.get("project_id") or ""
    out: dict[str, dict] = {}
    cursor = None
    for _ in range(50):
        status, body = await client.api_request(target, "GET", "/api/v1/data-tables",
                                                params={"limit": 250, **({"cursor": cursor} if cursor else {})})
        if status != 200 or not isinstance(body, dict):
            return None
        for t in body.get("data") or []:
            if not isinstance(t, dict) or not t.get("name"):
                continue
            if project_id and t.get("projectId") and str(t["projectId"]) != project_id:
                continue
            out.setdefault(str(t["name"]).strip().lower(), t)
        cursor = body.get("nextCursor")
        if not cursor:
            break
    return out


async def _plan_tables(target: dict, tables: list[dict]) -> tuple[dict, list[dict], list[str], str]:
    """(source id -> target id for tables found by name, tables to create, notes, blocking error)."""
    if not tables:
        return {}, [], [], ""
    found = await _target_tables(target)
    if found is None:
        return {}, [], [], "Could not list Data Tables on this instance (its API key may lack the Data Table scopes)."
    tmap: dict[str, str] = {}
    create: list[dict] = []
    notes: list[str] = []
    for t in tables:
        hit = found.get(t["name"].strip().lower())
        if not hit:
            create.append(t)
            continue
        tmap[t["key"]] = str(hit.get("id"))
        have = {str(c.get("name")) for c in hit.get("columns") or [] if isinstance(c, dict)}
        lacking = [c["name"] for c in t.get("columns") or [] if c["name"] not in have]
        if lacking:
            notes.append(f"Data Table '{t['name']}' here lacks column(s) {', '.join(lacking)}; it is not changed.")
    return tmap, create, notes, ""


async def _create_table(target: dict, t: dict) -> str:
    cols = [{"name": c["name"], "type": c.get("type", "string")}
            for c in sorted(t.get("columns") or [], key=lambda c: c.get("index", 0))]
    status, body = await client.api_request(target, "POST", "/api/v1/data-tables",
                                            json={"name": t["name"], "columns": cols,
                                                  **({"projectId": _write_project(target)}
                                                     if _write_project(target) else {})})
    if status not in (200, 201) or not isinstance(body, dict) or not body.get("id"):
        detail = body.get("message") if isinstance(body, dict) else body
        raise TemplateError(f"Could not create Data Table '{t['name']}' (HTTP {status}): {detail or 'no detail'}")
    return str(body["id"])


async def save_parameters(template_id: str, parameters: list[dict]) -> dict:
    """Declare the template's per-customer parameters, checked against the latest version."""
    template = await storage.get_template(template_id)
    if not template:
        raise TemplateError("Template not found.")
    latest = await storage.get_version(template_id, template["latest_version"])
    spec, errors = tparams.validate_spec(parameters, latest["definition"] if latest else {},
                                         _member_defs((latest or {}).get("members")))
    if errors:
        raise TemplateError(" ".join(errors))
    await storage.set_parameters(template_id, spec)
    return {"parameters": spec}


async def parameter_candidates(template: dict) -> dict:
    latest = await storage.get_version(template["id"], template["latest_version"])
    definition = latest["definition"] if latest else {}
    members = (latest or {}).get("members") or []
    fields = tparams.candidates(definition)
    for m in members:
        fields += tparams.candidates(m.get("definition") or {}, workflow=m["key"])
    return {"version": template["latest_version"], "fields": fields,
            "workflows": [{"key": m["key"], "name": m["name"], "role": m.get("role", "sub")} for m in members],
            "defaults": tparams.defaults(definition, template.get("parameters") or [], _member_defs(members))}


async def source_status(template: dict) -> dict:
    """Whether the live source workflow differs from the latest published version."""
    try:
        export = await _export_source(template)
    except TemplateError as e:
        return {"ok": False, "error": str(e)}
    latest = await storage.get_version(template["id"], template["latest_version"])
    if not latest:
        return {"ok": True, "unpublished_changes": True, "summary": "nothing published yet"}
    d = wfdiff.diff(latest["definition"], export, credentials=True)
    out = {
        "ok": True,
        "unpublished_changes": d["summary"]["total"] > 0,
        "summary": wfdiff.summarize(d),
        "diff": d,
    }
    # The workflows the template carries: one that changed (or went away) on the source is unpublished too.
    source = get_instance_by_id(template["source_instance_id"]) or {}
    changed: list[str] = []
    for m in latest.get("members") or []:
        with client_for(source):
            wf = await _fetch_workflow_or_none(m["key"])
        if wf is None or source_fingerprint(definition_from_export(wf)) != source_fingerprint(m["definition"]):
            changed.append(m.get("name") or m["key"])
    for t in latest.get("tables") or []:
        status, body = await client.api_request(source, "GET", f"/api/v1/data-tables/{t['key']}")
        now = {"name": str(body.get("name") or ""), "columns": [
            {"name": c.get("name", ""), "type": c.get("type", "string"), "index": c.get("index", i)}
            for i, c in enumerate(body.get("columns") or []) if isinstance(c, dict)]} \
            if status == 200 and isinstance(body, dict) else None
        if now is None or bundle.table_schema(now) != bundle.table_schema(t):
            changed.append(f"Data Table {t.get('name') or t['key']}")
    if changed:
        out["unpublished_changes"] = True
        out["members_changed"] = changed
        extra = f"changed in {', '.join(repr(n) for n in changed)}"
        out["summary"] = extra if out["summary"] == "no changes" else f"{out['summary']}; {extra}"
    return out


# ── Rendering a version for one instance ─────────────────────────────────────


def _marker_node(template: dict, version: int, near: Optional[list] = None) -> dict:
    content = (
        f"## Managed by n8n Agency\n"
        f"Template **{template['name']}**, version **v{version}**.\n\n"
        "Local edits are allowed. n8n Agency shows every change made here against the template."
    )
    return {
        "id": str(uuid.uuid4()),
        "name": MARKER_NODE_NAME,
        "type": "n8n-nodes-base.stickyNote",
        "typeVersion": 1,
        "position": near or [0, -260],
        "parameters": {"content": content, "height": 180, "width": 380, "color": 4},
    }


def _marker_position(nodes: list[dict]) -> list:
    pts = [n.get("position") for n in nodes if isinstance(n.get("position"), list) and len(n["position"]) == 2]
    if not pts:
        return [0, -260]
    return [min(p[0] for p in pts), min(p[1] for p in pts) - 260]


def _with_marker(body: dict, template: dict, version: int, add_marker: bool, keep_from: Optional[dict]) -> dict:
    nodes = [n for n in (body.get("nodes") or []) if not is_marker(n)]
    if add_marker:
        old = next((n for n in (keep_from or {}).get("nodes") or [] if is_marker(n)), None)
        pos = old.get("position") if old else _marker_position(nodes)
        nodes.append(_marker_node(template, version, pos))
    return {**body, "nodes": nodes}


def _writable(body: dict) -> dict:
    return {
        "name": body.get("name", ""),
        "nodes": body.get("nodes") or [],
        "connections": body.get("connections") or {},
        "settings": body.get("settings") or {},
    }


async def _cred_map_for(template: dict, definition: dict, target: dict, link: Optional[dict],
                        overrides: dict, auto_provision: bool) -> tuple[dict, list[dict]]:
    """source credential id -> target credential id for this instance, plus how each was found."""
    source_creds = [c for c in _extract_node_credentials(definition) if c.get("source_id")]
    cmap: dict[str, str] = {}
    notes: list[dict] = []
    if is_source(template, target):
        # The source's own credentials: usable in its project (another project gets its own).
        cmap = {c["source_id"]: c["source_id"] for c in source_creds}
    if link:
        for k, v in (link.get("cred_map") or {}).items():
            cmap.setdefault(k, v)
    missing = [c for c in source_creds if c["source_id"] not in cmap]
    if missing:
        for r in await resolve_target_credentials(target, missing, auto_provision=auto_provision):
            if r.get("target_id"):
                cmap[r["source_id"]] = r["target_id"]
            notes.append({"source_id": r["source_id"], "cred_type": r.get("cred_type"),
                          "method": r.get("method"), "note": r.get("note", "")})
    cmap.update({k: v for k, v in (overrides or {}).items() if v})
    return cmap, notes


# ── Error workflow ───────────────────────────────────────────────────────────
#
# `settings.errorWorkflow` is a workflow id on the workflow's own instance, so the
# source's id means nothing on a target. A copy never gets it: it keeps an error
# workflow someone set on its instance, else uses the instance's Global Error
# Handler (the one n8n Agency installs), else has none.

# (template id, version) -> the error workflow id that version's source named. Versions never change.
_SOURCE_ERROR_IDS: dict[tuple[str, int], str] = {}


def _error_wf_of(wf: Optional[dict]) -> str:
    return str(((wf or {}).get("settings") or {}).get("errorWorkflow") or "")


def _with_error_workflow(body: dict, wf_id: str) -> dict:
    settings = dict(body.get("settings") or {})
    if wf_id:
        settings["errorWorkflow"] = wf_id
    else:
        settings.pop("errorWorkflow", None)
    return {**body, "settings": settings}


async def _source_error_ids(template_id: str, versions: list) -> set[str]:
    """The error workflow ids the source named in these versions: ids from the source instance."""
    out: set[str] = set()
    for v in {int(x) for x in versions if x}:
        key = (template_id, v)
        if key not in _SOURCE_ERROR_IDS:
            row = await storage.get_version(template_id, v)
            _SOURCE_ERROR_IDS[key] = _error_wf_of(row["definition"]) if row else ""
        if _SOURCE_ERROR_IDS[key]:
            out.add(_SOURCE_ERROR_IDS[key])
    return out


async def _instance_error_handler(target: dict) -> str:
    from backend.modules.errors.router import _find_handler

    try:
        with client_for(target):
            found = await _find_handler()
    except Exception:  # noqa: BLE001 - no handler found is an answer, not a failure
        logger.exception("looking up the error handler on %s failed", target.get("id"))
        return ""
    return str((found or {}).get("id") or "")


async def _error_workflow_for(target: dict, current: Optional[dict], source_ids: set[str]) -> tuple[str, str]:
    """The error workflow a copy on `target` gets, and why: own | handler | none."""
    own = _error_wf_of(current)
    if own and own not in source_ids:
        return own, "own"
    handler = await _instance_error_handler(target)
    return (handler, "handler") if handler else ("", "none")


# ── Sync status ──────────────────────────────────────────────────────────────


def _status_of(local_changes: int, behind: bool) -> str:
    if local_changes and behind:
        return "diverged"
    if local_changes:
        return "modified"
    if behind:
        return "update_available"
    return "in_sync"


# Statuses where the copy differs from the template version it got.
DRIFTED = ("modified", "diverged")


async def _baseline(link: dict) -> dict:
    """What a copy is compared with to find local changes.

    The copy as n8n stored it right after the last deploy: n8n drops or fills in
    some settings on write, and that must not read as a manual edit. Links made
    before baselines were recorded fall back to the template version.
    """
    if link.get("baseline"):
        return link["baseline"]
    deployed = await storage.get_version(link["template_id"], int(link["version"]))
    if not deployed:
        return {}
    return tparams.apply(deployed["definition"], link.get("template_parameters") or [], link.get("params"))[0]


def _as_stored(definition: dict, sent: dict, stored: dict) -> dict:
    """The template version as this instance keeps it.

    n8n drops settings it does not support, fills in defaults and coerces values
    on write. Replay exactly what it did to the settings we sent onto the template
    definition, so the copy's baseline differs from the template only by n8n's own
    normalisation. Local edits a merge carried over are not absorbed: they stay
    visible as changes.
    """
    sent_s = sent.get("settings") or {}
    got = stored.get("settings") or {}
    settings = dict(definition.get("settings") or {})
    for k, v in sent_s.items():
        if k not in got:
            settings.pop(k, None)
        elif got[k] != v and settings.get(k) == v:
            settings[k] = got[k]
    for k, v in got.items():
        if k not in sent_s:
            settings.setdefault(k, v)
    return {**definition, "settings": settings}


def _cred_drift(baseline: dict, current: dict, cred_map: dict) -> tuple[list[dict], dict]:
    """Credentials switched on the copy by hand, and slots the copy filled in itself.

    The fingerprint leaves credential ids out (they differ per instance by design),
    so this compares each node's credential against the one the copy was deployed
    with: the template's, mapped through the link's credential map. A slot that had
    no match (the copy still pointed at the source's id) and now points at a
    credential on the instance is not drift: it was filled in on the instance, and
    is returned so the map can learn it.
    """
    base_nodes = {n.get("name"): n.get("credentials") or {} for n in baseline.get("nodes") or [] if not is_marker(n)}
    changes: list[dict] = []
    filled: dict[str, str] = {}
    for n in current.get("nodes") or []:
        expected_creds = base_nodes.get(n.get("name"))
        if not expected_creds or is_marker(n):
            continue
        for ctype, ref in (n.get("credentials") or {}).items():
            exp = expected_creds.get(ctype)
            if not isinstance(exp, dict) or not isinstance(ref, dict):
                continue
            source_id = str(exp.get("id") or "")
            want = cred_map.get(source_id) or source_id
            got = str(ref.get("id") or "")
            if not got or got == want:
                continue
            if source_id and source_id not in cred_map:
                filled[source_id] = got
                continue
            changes.append({"node": n.get("name"), "cred_type": ctype, "before_id": want, "after_id": got,
                            "before": exp.get("name") if want == source_id else want,
                            "after": ref.get("name") or got})
    return changes, filled


def _with_creds(d: dict, changes: list[dict], types: Optional[dict] = None) -> dict:
    d["credentials"] = changes
    d["summary"]["credentials_changed"] = len(changes)
    d["summary"]["total"] += len(changes)
    for c in changes:
        node = next((n for n in d["nodes"] if n["name"] == c["node"]), None)
        if node is None:
            node = {"name": c["node"], "change": "modified", "fields": [], "type": (types or {}).get(c["node"], "")}
            d["nodes"].append(node)
        node["fields"].append({"path": f"credentials.{c['cred_type']}", "before": c["before"], "after": c["after"],
                               "multiline": False})
    for m in (d.get("map") or {}).get("nodes") or []:
        if m["change"] == "unchanged" and any(c["node"] == m["name"] for c in changes):
            m["change"] = "modified"
    return d


async def _local_diff(link: dict, current: dict, cred_names: Optional[dict] = None) -> dict:
    """What a copy changed against what it was deployed as: nodes, settings and switched credentials.

    `cred_names` (credential id -> name on the instance) names the credential a copy was
    deployed with, where only its id is known.
    """
    baseline = await _baseline(link)
    cmap = dict(link.get("cred_map") or {})
    changes, filled = _cred_drift(baseline, current, cmap)
    for c in changes:
        if cred_names and c["before"] == c["before_id"] and cred_names.get(c["before_id"]):
            c["before"] = cred_names[c["before_id"]]
    if filled:
        # The drift check runs outside the one-rollout-per-template rule: add, never rewrite.
        await storage.learn_link_creds(link["id"], filled)
        cmap.update(filled)
        link["cred_map"] = cmap
    types = {n.get("name"): n.get("type", "") for n in current.get("nodes") or []}
    return _with_creds(wfdiff.diff(baseline, current), changes, types)


def _member_local(st: dict, current: dict, cmap: dict) -> tuple[dict, dict]:
    """A member copy's changes against its baseline, and credentials it filled in itself."""
    baseline = st.get("baseline") or {}
    changes, filled = _cred_drift(baseline, current, cmap)
    types = {n.get("name"): n.get("type", "") for n in current.get("nodes") or []}
    return _with_creds(wfdiff.diff(baseline, current), changes, types), filled


async def _member_status(link: dict, inst: dict, cred_names: Optional[dict] = None) -> list[dict]:
    """Each member copy of a bundle: {key, name, role, workflow_id, missing, total, summary, diff}."""
    out: list[dict] = []
    cmap = dict(link.get("cred_map") or {})
    learned: dict[str, str] = {}
    for key, st in ((link.get("bundle_state") or {}).get("members") or {}).items():
        row = {"key": key, "name": st.get("name", ""), "role": st.get("role", "sub"),
               "workflow_id": st.get("workflow_id", ""), "missing": False, "total": 0}
        with client_for(inst):
            cur = await _fetch_workflow_or_none(st.get("workflow_id") or "") if st.get("workflow_id") else None
        if cur is None:
            row["missing"] = True
            out.append(row)
            continue
        d, filled = _member_local(st, cur, cmap)
        learned.update(filled)
        for c in d.get("credentials") or []:
            if cred_names and c["before"] == c["before_id"] and cred_names.get(c["before_id"]):
                c["before"] = cred_names[c["before_id"]]
        row.update(total=d["summary"]["total"], summary=wfdiff.summarize(d), diff=d,
                   name=cur.get("name") or row["name"])
        out.append(row)
    if learned:
        await storage.learn_link_creds(link["id"], learned)
        link["cred_map"] = {**cmap, **learned}
    return out


def _bundle_summary(root_total: int, root_summary: str, members: list[dict]) -> str:
    parts = [root_summary] if root_total else []
    parts += [f"'{m['name']}': {m['summary']}" for m in members if m.get("total")]
    return "; ".join(parts) or root_summary


def _alert_keys(link_id: str) -> tuple[str, str]:
    return f"template|{link_id}|drift", f"template|{link_id}|missing"


async def _alert(link: dict, status: str, detail: dict) -> None:
    """Open an alert when a copy drifts from its template or disappears; close it when that ends.

    The alerts module announces once on the transition and sends "recovered" on close,
    so calling this on every check is safe. Pinned copies are allowed to differ.
    """
    from backend.modules.alerts import findings as alerts

    drift_key, missing_key = _alert_keys(link["id"])
    inst = get_instance_by_id(link["instance_id"]) or {}
    where = inst.get("name") or link["instance_id"]
    if link.get("project_id"):
        where += f" › {link.get('project_name') or link['project_id']}"
    wf = detail.get("workflow_name") or link["workflow_id"]
    tpl = link.get("template_name") or link["template_id"]
    try:
        if status in DRIFTED and not link.get("pinned"):
            what = f"'{wf}' drifted from its template" if wf == tpl else f"'{wf}' drifted from template '{tpl}'"
            await alerts.raise_system(
                "system", "medium", drift_key, f"{where}: {what}",
                f"{detail.get('summary', 'changed')} against v{link['version']}. Review it in Templates.",
                instance_id=link["instance_id"], workflow_id=link["workflow_id"])
        else:
            await alerts.resolve_system(drift_key)
        if status == "missing" and not link.get("pinned"):
            await alerts.raise_system(
                "system", "high", missing_key, f"{where}: managed copy of template '{tpl}' was deleted",
                "The workflow is gone from the instance. Roll the template out again or stop tracking it.",
                instance_id=link["instance_id"], workflow_id=link["workflow_id"])
        else:
            await alerts.resolve_system(missing_key)
    except Exception:  # noqa: BLE001 - alerting must never break the drift check
        logger.exception("template drift alert failed for link %s", link.get("id"))


async def clear_alerts(link_id: str) -> None:
    """Close a copy's alerts, when it stops being tracked."""
    from backend.modules.alerts import findings as alerts

    for key in _alert_keys(link_id):
        try:
            await alerts.resolve_system(key)
        except Exception:  # noqa: BLE001
            logger.exception("closing template alert %s failed", key)


async def check_link(link: dict) -> dict:
    """Compare a copy with the template version it got, store and return the status."""
    inst = get_instance_by_id(link["instance_id"])
    behind = int(link["version"]) < int(link.get("latest_version") or link["version"])
    if not inst:
        detail = {"message": "The instance is no longer registered."}
        await storage.set_link_status(link["id"], "error", 0, detail)
        return {"status": "error", **detail}
    try:
        with client_for(inst):
            current = await _fetch_workflow_or_none(link["workflow_id"])
    except Exception as e:  # noqa: BLE001 - an unreachable instance is a status, not a crash
        detail = {"message": f"Could not read the copy: {e}" if str(e) else "Could not read the copy."}
        await storage.set_link_status(link["id"], "error", 0, detail)
        return {"status": "error", **detail}
    if current is None:
        detail = {"message": "The workflow was deleted on the instance."}
        await storage.set_link_status(link["id"], "missing", 0, detail)
        await _alert(link, "missing", detail)
        return {"status": "missing", **detail}
    d = await _local_diff(link, current)
    members = await _member_status(link, inst) if (link.get("bundle_state") or {}).get("members") else []
    gone = next((m for m in members if m["missing"]), None)
    if gone:
        detail = {"message": f"'{gone['name']}', a workflow of this template, was deleted on the instance.",
                  "members": [{k: v for k, v in m.items() if k != "diff"} for m in members],
                  "workflow_name": current.get("name", "")}
        await storage.set_link_status(link["id"], "missing", 0, detail)
        await _alert(link, "missing", detail)
        return {"status": "missing", **detail}
    root_total = d["summary"]["total"]
    total = root_total + sum(m["total"] for m in members)
    status = _status_of(total, behind)
    detail = {
        "summary": _bundle_summary(root_total, wfdiff.summarize(d), members),
        "counts": d["summary"],
        "active": bool(current.get("active")),
        "workflow_name": current.get("name", ""),
    }
    if members:
        detail["members"] = [{k: v for k, v in m.items() if k != "diff"} for m in members]
    held = _error_wf_of(current)
    if held and held in await _source_error_ids(link["template_id"], [link["version"], link.get("latest_version")]):
        # Not a local change (the copy did not choose it): the rollout wrote the source's id. Reported, and
        # replaced by the instance's own error handler on the copy's next update.
        detail["error_workflow_from_source"] = held
    await storage.set_link_status(link["id"], status, total, detail)
    await _alert(link, status, detail)
    return {"status": status, **detail}


async def _check_links(links: list[dict]) -> list[dict]:
    """Check links at most DEFAULT_CONCURRENCY at a time; one failing check never stops the rest."""
    sem = asyncio.Semaphore(DEFAULT_CONCURRENCY)

    async def one(lk: dict) -> dict:
        async with sem:
            try:
                return await check_link(lk)
            except Exception as e:  # noqa: BLE001
                logger.exception("template link check failed for %s", lk.get("id"))
                return {"status": "error", "message": str(e) or type(e).__name__}

    return list(await asyncio.gather(*(one(lk) for lk in links)))


async def refresh_template(template_id: str) -> list[dict]:
    return await _check_links(await storage.list_links(template_id=template_id))


async def refresh_all() -> int:
    """Re-check every link (the periodic drift scan)."""
    links = await storage.list_links()
    await _check_links(links)
    return len(links)


async def link_detail(link: dict) -> dict:
    """Everything the diff view needs for one copy.

    local: what the copy changed against the version it got.
    update: what the latest version would change (when the copy is behind).
    overlap: nodes touched by both, which is where an update can conflict.
    """
    inst = get_instance_by_id(link["instance_id"])
    out: dict[str, Any] = {"link": link, "instance": _inst_ref(inst, link["instance_id"])}
    if not inst:
        out["error"] = "The instance is no longer registered."
        return out
    with client_for(inst):
        current = await _fetch_workflow_or_none(link["workflow_id"])
    if current is None:
        out["error"] = "The workflow was deleted on the instance."
        return out
    spec = link.get("template_parameters") or []
    values = link.get("params") or {}
    deployed = await storage.get_version(link["template_id"], int(link["version"]))
    base = tparams.apply(deployed["definition"], spec, values)[0] if deployed else {}
    baseline = await _baseline(link)
    latest_row = await storage.get_version(link["template_id"], int(link.get("latest_version") or link["version"]))
    # A parameter may set fields in member workflows: read those from the member copies.
    member_now: dict[str, dict] = {}
    if any(f.get("workflow") for p in spec for f in p.get("fields") or []):
        for key, st in ((link.get("bundle_state") or {}).get("members") or {}).items():
            if st.get("workflow_id"):
                with client_for(inst):
                    cur = await _fetch_workflow_or_none(st["workflow_id"])
                if cur is not None:
                    member_now[key] = cur
    out["parameters"] = {
        "spec": spec, "values": values,
        "defaults": tparams.defaults(latest_row["definition"] if latest_row else base, spec,
                                     _member_defs((latest_row or deployed or {}).get("members"))),
        "current": {p["key"]: tparams.default_in(current, p, member_now)[1] for p in spec},
    }
    names = None
    if (link.get("status") in DRIFTED) and link.get("cred_map"):
        names = {c["id"]: c["name"] for c in await list_instance_credentials(inst) or []}
    held = _error_wf_of(current)
    out["error_workflow"] = {
        "id": held,
        "from_source": bool(held) and held in await _source_error_ids(
            link["template_id"], [link["version"], link.get("latest_version")]),
    }
    out["local"] = await _local_diff(link, current, names)
    out["local"]["text"] = wfdiff.summarize(out["local"])
    if (link.get("bundle_state") or {}).get("members"):
        out["members"] = await _member_status(link, inst, names)
    if (link.get("bundle_state") or {}).get("tables"):
        out["tables"] = link["bundle_state"]["tables"]
    latest_v = int(link.get("latest_version") or link["version"])
    if latest_v > int(link["version"]):
        latest = await storage.get_version(link["template_id"], latest_v)
        latest_def = tparams.apply(latest["definition"], spec, values)[0] if latest else {}
        upd = wfdiff.diff(base, latest_def)
        upd["text"] = wfdiff.summarize(upd)
        out["update"] = upd
        out["latest_version"] = latest_v
        touched_local = {n["name"] for n in out["local"]["nodes"]}
        touched_update = {n["name"] for n in upd["nodes"]}
        out["overlap"] = sorted(touched_local & touched_update)
        # Would "update and keep local changes" go through? Answer it now, read-only.
        wf_map = _known_wf_map(link)
        theirs = _rewrite_node_credentials(latest_def, link.get("cred_map") or {})[0] if latest else {}
        theirs = bundle.rewrite(theirs, wf_map, (link.get("bundle_state") or {}).get("tables"))[0] if wf_map else theirs
        mine_base = _rewrite_node_credentials(baseline, link.get("cred_map") or {})[0]
        _merged, conflicts = wfdiff.merge(mine_base, theirs, current)
        out["merge_conflicts"] = conflicts
        if latest and (latest.get("members") or (deployed or {}).get("members")):
            out["member_updates"] = _member_updates(deployed or {}, latest, spec, values)
    return out


def _known_wf_map(link: Optional[dict]) -> dict:
    """source workflow id -> the copy's workflow id, for the root and every member the link knows."""
    if not link:
        return {}
    out = {str(k): str(v["workflow_id"]) for k, v in ((link.get("bundle_state") or {}).get("members") or {}).items()
           if v.get("workflow_id")}
    return out


def _member_updates(deployed: dict, latest: dict, spec: list, values: dict) -> list[dict]:
    """What the latest version changes in each member: modified, added or removed."""
    old = {m["key"]: m for m in deployed.get("members") or []}
    new = {m["key"]: m for m in latest.get("members") or []}
    out = []
    for key in list(new) + [k for k in old if k not in new]:
        if key not in old:
            out.append({"key": key, "name": new[key]["name"], "change": "added"})
        elif key not in new:
            out.append({"key": key, "name": old[key]["name"], "change": "removed"})
        else:
            a = tparams.apply(old[key]["definition"], spec, values, key)[0]
            b = tparams.apply(new[key]["definition"], spec, values, key)[0]
            d = wfdiff.diff(a, b)
            if d["summary"]["total"]:
                out.append({"key": key, "name": new[key]["name"], "change": "modified", "diff": d,
                            "text": wfdiff.summarize(d)})
    return out


# ── Deploying one version to one instance ────────────────────────────────────


def _options(opts: Optional[dict]) -> dict:
    o = dict(opts or {})
    mode = o.get("on_local_changes", "skip")
    o["on_local_changes"] = mode if mode in ON_LOCAL_CHANGES else "skip"
    o["activate"] = bool(o.get("activate"))
    o["replace_unmanaged"] = bool(o.get("replace_unmanaged"))
    o["auto_provision"] = bool(o.get("auto_provision"))
    o["add_marker"] = o.get("add_marker", True) is not False
    o["cred_overrides"] = o.get("cred_overrides") or {}
    # target key (tkey: instance id, or "<instance>:<project>") -> {parameter key: value}, merged over
    # the copy's saved values; a value given for the instance applies to its projects too.
    # cred_overrides is keyed the same way.
    o["params"] = o.get("params") if isinstance(o.get("params"), dict) else {}
    try:
        o["concurrency"] = max(1, min(int(o.get("concurrency") or DEFAULT_CONCURRENCY), MAX_CONCURRENCY))
    except (TypeError, ValueError):
        o["concurrency"] = DEFAULT_CONCURRENCY
    try:
        o["canary"] = max(0, int(o.get("canary") or 0))
    except (TypeError, ValueError):
        o["canary"] = 0
    return o


def _link_snapshot(link: Optional[dict]) -> Optional[dict]:
    if not link:
        return None
    keep = ("id", "template_id", "instance_id", "project_id", "project_name", "workflow_id", "version", "cred_map",
            "deployed_fingerprint", "baseline", "params", "bundle_state", "pinned", "deployed_at")
    return {k: link.get(k) for k in keep}


def _unmapped_in(body: dict, unmapped: list[dict]) -> list[dict]:
    """The unresolved credentials `body` still references (a merge may have kept the copy's own)."""
    refs = {(ctype, str(ref.get("id") or "")) for n in body.get("nodes") or []
            for ctype, ref in (n.get("credentials") or {}).items() if isinstance(ref, dict)}
    return [u for u in unmapped if (u.get("cred_type"), u.get("source_id")) in refs]


def _uses_creds(wf: Optional[dict], ids: dict) -> bool:
    if not ids:
        return False
    return any(isinstance(ref, dict) and str(ref.get("id") or "") in ids
               for n in (wf or {}).get("nodes") or [] for ref in (n.get("credentials") or {}).values())


def _names_tables(wf: dict, old: dict, new: dict) -> bool:
    """Whether `wf` points at a target table whose id this deploy changes."""
    moved = {old[k] for k in new if old.get(k) and old[k] != new[k]}
    return any(t["id"] in moved for t in bundle.refs(wf)["tables"])


def _dedupe_unmapped(rows: list[dict]) -> list[dict]:
    seen, out = set(), []
    for u in rows:
        k = (u.get("cred_type"), u.get("source_id"))
        if k not in seen:
            seen.add(k)
            out.append(u)
    return out


async def _plan_members(members: list[dict], member_defs: dict, target: dict, link: Optional[dict], cmap: dict,
                        cred_moves: dict, opts: dict, known: dict, keys: set, tmap: dict,
                        root_existing_id: str) -> tuple[list[dict], Optional[dict]]:
    """What a deploy does to each member of a bundle: create, update, merge, or leave it.

    Returns (items in callee-first order, a stop result when the target cannot be written at all).
    """
    items: list[dict] = []
    index: Optional[dict] = None
    mstate = ((link or {}).get("bundle_state") or {}).get("members") or {}
    for m in bundle.callees_first(members):
        key = m["key"]
        st = mstate.get(key) or {}
        d = member_defs[key]
        name = d.get("name") or m.get("name") or key
        rendered, unm = _rewrite_node_credentials(d, cmap)
        rendered = bundle.rewrite(rendered, known, tmap, keep=keys)[0]
        it = {"key": key, "name": name, "role": m.get("role", "sub"), "body": rendered, "unmapped": unm,
              "src_active": bool(m.get("active")),
              "current": None, "existing_id": "", "old_id": st.get("workflow_id", ""), "write": True,
              "action": "created", "local": 0, "tags": sorted(set((d.get("tags") or []) + [MANAGED_TAG]))}
        if st.get("workflow_id"):
            with client_for(target):
                cur = await _fetch_workflow_or_none(st["workflow_id"])
            if cur is not None:
                it.update(current=cur, existing_id=st["workflow_id"], action="updated")
        if not it["existing_id"]:
            if index is None:
                index, _active = await _target_workflow_index(target)
            clash = index.get(name.strip().lower(), "")
            if clash and clash != root_existing_id and clash not in known.values():
                if not opts["replace_unmanaged"]:
                    return items, {"existing_workflow_id": clash, "message": (
                        f"A workflow named '{name}' (part of this template) already exists here and is not linked "
                        "to it. Turn on 'Take over same-named workflows' to update it in place.")}
                with client_for(target):
                    cur = await _fetch_workflow_or_none(clash)
                if cur is not None:
                    it.update(current=cur, existing_id=clash, action="updated")
        elif st:
            local_d, _filled = _member_local(st, it["current"], cmap)
            n = it["local"] = local_d["summary"]["total"]
            changed = st.get("template_fp") != fingerprint(d) or _uses_creds(it["current"], cred_moves)
            mode = opts["on_local_changes"]
            if not n or (not changed and mode != "overwrite"):
                it["write"] = changed
                it["action"] = "updated" if changed else "none"
            elif mode == "skip":
                return items, {"status": "skipped", "workflow_id": root_existing_id, "message": (
                    f"'{name}', a workflow of this template, has {n} local change(s). "
                    "Choose 'merge' or 'overwrite' to update it.")}
            elif mode == "merge":
                base = _rewrite_node_credentials(st.get("baseline") or {}, cmap)[0]
                merged, conflicts = wfdiff.merge(base, rendered, it["current"])
                if conflicts:
                    return items, {"workflow_id": root_existing_id,
                                   "conflicts": [{**c, "workflow": name} for c in conflicts], "message": (
                                       f"{len(conflicts)} conflict(s) in '{name}' between the template's changes "
                                       "and the local changes.")}
                it["body"] = _rewrite_node_credentials(merged, cred_moves)[0] if cred_moves else merged
                it["action"] = "merged"
                it["unmapped"] = _unmapped_in(it["body"], unm)
        items.append(it)
    return items, None


def _member_error(body: dict, role: str, err_id: str) -> dict:
    """A member's error workflow: none for the error workflow itself, else what the root gets."""
    return _with_error_workflow(body, "" if role == "error" else err_id)


async def _write_member(run_id: str, target: dict, it: dict, body: dict) -> str:
    """Write one member and record it in the run (the snapshot before the write). Raises on refusal."""
    cur = it["current"]
    if it["existing_id"]:
        live = bool(cur and cur.get("active"))
        item_id = await promote_storage.add_item(run_id, it["key"], it["existing_id"], body.get("name", ""),
                                                 "replaced", cur, before_active=live, after_active=live)
        with client_for(target):
            w = await client.update_workflow(it["existing_id"], body, tags=it["tags"])
        if not w.get("success"):
            await promote_storage.mark_item_rolled_back(item_id)
            raise TemplateError(f"'{it['name']}': {w.get('error', 'n8n refused the write')}")
        return it["existing_id"]
    with client_for(target):
        w = await client.import_workflow(body, tags=it["tags"], project_id=_write_project(target))
    if not w.get("success") or not w.get("workflow_id"):
        raise TemplateError(f"'{it['name']}': {w.get('error', 'n8n refused the write')}")
    await promote_storage.add_item(run_id, it["key"], w["workflow_id"], body.get("name", ""), "created", body,
                                   before_active=False, after_active=False)
    return str(w["workflow_id"])


async def deploy_to_target(template: dict, version_row: dict, target: dict, opts: dict,
                           dry_run: bool = False,
                           on_run: Optional[Callable[[str], Awaitable[None]]] = None) -> dict[str, Any]:
    """Plan (dry_run) or carry out the deployment of one version to one instance.

    Result: status ready|blocked|skipped (dry run) or succeeded|failed|skipped,
    the action (created, updated, merged, none), a message for the operator,
    unresolved credentials, merge conflicts, and the promotion run id.

    A bundle (a version with member workflows or Data Tables) is written all or
    nothing: tables first, then the members callees-first, then the root, then a
    pass that fixes ids only known once everything exists. Any failure rolls the
    whole promotion run back (Data Tables it created stay).

    `on_run` is called with the promotion run id before anything is written, so a
    restart mid-write leaves the rollout holding a run it can roll back.
    """
    version = int(version_row["version"])
    res: dict[str, Any] = {"instance_id": target["id"], "instance_name": target.get("name", ""),
                           "project_id": target.get("project_id") or "",
                           "project_name": target.get("project_name") or "", "target_key": tkey(target),
                           "action": "none", "unmapped": [], "conflicts": [], "credential_notes": [],
                           "param_notes": []}
    fail = "blocked" if dry_run else "failed"

    if is_source(template, target):
        where = "project" if target.get("project_id") else "instance"
        return {**res, "status": "skipped", "message": f"This is the template's source {where}."}

    ok, msg = await _probe_instance(target)
    if not ok:
        return {**res, "status": fail, "message": f"Unreachable: {msg}"}

    link = await storage.get_link_for(template["id"], target["id"], target.get("project_id") or "")
    if link and link.get("pinned"):
        return {**res, "status": "skipped", "message": "Pinned: this copy is allowed to differ and is not updated."}

    # Read the copy first: a credential it filled in on the instance is learned before mapping.
    current: Optional[dict] = None
    existing_id = ""
    local_d: Optional[dict] = None
    if link:
        with client_for(target):
            current = await _fetch_workflow_or_none(link["workflow_id"])
        if current is not None:
            existing_id = link["workflow_id"]
            local_d = await _local_diff(link, current)
    # Name clashes and Data Tables are looked up in the project the copy lives in, and new
    # members and tables are written there when the copy sits in a team project.
    own = _owner_project(current) if current else ""
    target = {**target, "scope_project": await _scope_project(target, current),
              "copy_project": own if own != PERSONAL else ""}

    members = version_row.get("members") or []
    tables = version_row.get("tables") or []
    is_bundle = bool(members or tables)
    root_src = str(template["source_workflow_id"])

    # This customer's values: the copy's saved ones, with anything given for this rollout on top.
    spec = template.get("parameters") or []
    values = tparams.clean_values(spec, {**((link or {}).get("params") or {}),
                                         **_per_target(opts["params"], target)})
    missing = tparams.missing_required(spec, values)
    if missing:
        return {**res, "status": fail, "message": f"Needs a value for: {', '.join(missing)}."}
    bad = tparams.check_values(spec, values, version_row["definition"], _member_defs(members))
    if bad:
        return {**res, "status": fail, "message": " ".join(bad)}
    definition, res["param_notes"] = tparams.apply(version_row["definition"], spec, values)
    member_defs: dict[str, dict] = {}
    for m in members:
        member_defs[m["key"]], pn = tparams.apply(m["definition"], spec, values, m["key"])
        res["param_notes"] += [f"{m.get('name', m['key'])}: {x}" for x in pn]
    params_changed = bool(link) and values != tparams.clean_values(spec, link.get("params"))
    for d in [definition, *member_defs.values()]:
        res["param_notes"] += [f"'{d.get('name', '')}' › {u['node']}: names a workflow by its source id, kept as is"
                               for u in bundle.refs(d)["unsupported"]]

    cred_scope = definition if not members else {
        "nodes": (definition.get("nodes") or []) + [n for d in member_defs.values() for n in d.get("nodes") or []]}
    cmap, notes = await _cred_map_for(template, cred_scope, target, link, _per_target(opts["cred_overrides"], target),
                                      opts["auto_provision"] and not dry_run)
    res["credential_notes"] = notes
    # Credentials whose target changed since the last deploy: a copy picks or re-picks them here.
    old_map = (link or {}).get("cred_map") or {}
    cred_moves = {old_map.get(sid, sid): new for sid, new in cmap.items() if new and old_map.get(sid, sid) != new}
    creds_changed = bool(link) and bool(cred_moves)
    rendered, unmapped = _rewrite_node_credentials(definition, cmap)
    res["unmapped"] = unmapped

    if not existing_id:
        names, _active = await _target_workflow_index(target)
        clash = names.get((definition.get("name") or "").strip().lower(), "")
        if clash:
            if not opts["replace_unmanaged"]:
                return {**res, "status": fail, "existing_workflow_id": clash, "message": (
                    f"A workflow named '{definition.get('name', '')}' already exists here and is not linked to "
                    "this template. Turn on 'Take over same-named workflows' to update it in place."
                )}
            with client_for(target):
                current = await _fetch_workflow_or_none(clash)
            existing_id = clash if current is not None else ""

    if target["id"] == template["source_instance_id"] and existing_id == root_src:
        return {**res, "status": "skipped", "message": "This is the template's source workflow."}

    # Bundle: Data Tables by name, then what happens to each member.
    tmap: dict[str, str] = {}
    to_create: list[dict] = []
    items: list[dict] = []
    known: dict[str, str] = {}
    keys = {root_src} | set(member_defs)
    if is_bundle:
        tmap, to_create, tnotes, terr = await _plan_tables(target, tables)
        if terr:
            return {**res, "status": fail, "message": terr}
        res["param_notes"] += tnotes
        known = _known_wf_map(link)
        if existing_id:
            known[root_src] = existing_id
        items, stop = await _plan_members(members, member_defs, target, link, cmap, cred_moves, opts, known, keys,
                                          tmap, existing_id)
        if stop:
            return {**res, "status": stop.pop("status", fail), **stop}
        if target["id"] == template["source_instance_id"]:
            own = [i["name"] for i in items if i.get("existing_id") and i["existing_id"] == i["key"]]
            if own:
                return {**res, "status": "skipped", "message": (
                    f"'{own[0]}' here is the template's own source workflow; it is never written by a rollout.")}
        rendered = bundle.rewrite(rendered, known, tmap, keep=keys)[0]
    dropped = [k for k in (((link or {}).get("bundle_state") or {}).get("members") or {}) if k not in member_defs]
    # A table recreated on the instance under the same name has a new id: the copies must follow.
    old_tables = ((link or {}).get("bundle_state") or {}).get("tables") or {}
    tables_moved = any(old_tables.get(k) != v for k, v in tmap.items())
    bundle_writes = any(i["write"] for i in items) or bool(to_create) or bool(dropped) or tables_moved
    if tables_moved:
        for i in items:     # a member pointing at a moved table is rewritten too
            if not i["write"] and i["current"] is not None and _names_tables(i["current"], old_tables, tmap):
                # Only the table ids change: the copy's own edits are kept.
                moves = {old_tables[k]: v for k, v in tmap.items() if old_tables.get(k) and old_tables[k] != v}
                i["body"] = bundle.rewrite(_writable(i["current"]), {}, moves)[0]
                i["write"], i["action"] = True, "updated"

    # The copy's error workflow: by the template's policy. 'instance' (the default) never uses the
    # source's id: it keeps an error workflow set on the instance, else the instance's error handler.
    policy = bundle.options_of(template)["error_workflow"]
    err_member = next((m for m in members if m.get("role") == "error"), None)
    if err_member:
        err_id, err_how = err_member["key"], "bundle"      # a source id: mapped to its copy on write
        err_changed = current is not None and _error_wf_of(current) != known.get(err_member["key"], "")
    elif policy in ("bundle", "none"):       # 'bundle' with no error workflow on the source: none
        err_id, err_how = "", "none"
        err_changed = current is not None and bool(_error_wf_of(current))
    else:
        source_err = await _source_error_ids(template["id"], [version, (link or {}).get("version")])
        err_id, err_how = await _error_workflow_for(target, current, source_err)
        err_changed = current is not None and _error_wf_of(current) != err_id
    res["error_workflow"] = {"id": err_id, "how": err_how}

    body = rendered
    action = "updated" if existing_id else "created"
    # Asked to activate an inactive copy that has every credential: that alone is a reason to write.
    activate_now = opts["activate"] and current is not None and not current.get("active") and not unmapped
    if link and current is not None and local_d is not None:
        # The fingerprint leaves the workflow name out; the local diff does not, so a rename is a local change.
        local_changed = (fingerprint(current) != link["deployed_fingerprint"] or bool(local_d.get("credentials"))
                         or bool(local_d["summary"].get("renamed")))
        if (int(link["version"]) == version and not local_changed and not params_changed and not creds_changed
                and not err_changed and not activate_now and not bundle_writes):
            return {**res, "status": "skipped", "workflow_id": existing_id,
                    "message": f"Already in sync on v{version}."}
        if local_changed:
            mode = opts["on_local_changes"]
            local_n = local_d["summary"]["total"]
            if int(link["version"]) == version and mode != "overwrite" and not (
                    params_changed or creds_changed or err_changed or activate_now or bundle_writes):
                return {**res, "status": "skipped", "workflow_id": existing_id, "message": (
                    f"Already on v{version}, with {local_n} local change(s) kept."
                )}
            if mode == "skip":
                return {**res, "status": "skipped", "workflow_id": existing_id, "message": (
                    f"Has {local_n} local change(s). Choose 'merge' or 'overwrite' to update it."
                )}
            if mode == "merge":
                base = _rewrite_node_credentials(await _baseline(link), link.get("cred_map") or {})[0]
                merged, conflicts = wfdiff.merge(base, rendered, current)
                if conflicts:
                    return {**res, "status": fail, "workflow_id": existing_id, "conflicts": conflicts, "message": (
                        f"{len(conflicts)} conflict(s) between the template's changes and the local changes."
                    )}
                # A merge keeps the copy's own credential refs; move the ones re-picked for this copy.
                # A credential someone switched by hand on the instance is not in the map and stays.
                body = _rewrite_node_credentials(merged, cred_moves)[0] if cred_moves else merged
                action = "merged"
                # What the merged body still points at unresolved: the template's new nodes, typically.
                unmapped = res["unmapped"] = _unmapped_in(body, unmapped)
    elif current is not None:
        action = "updated"
    if items:
        unmapped = res["unmapped"] = _dedupe_unmapped(
            unmapped + [u for i in items if i["write"] for u in i["unmapped"]])
        res["members"] = [{"key": i["key"], "name": i["name"], "role": i["role"], "action": i["action"],
                           "workflow_id": i["existing_id"]} for i in items]
    if tables:
        res["tables"] = [{"key": t["key"], "name": t["name"],
                          "action": "create" if t in to_create else "use"} for t in tables]

    existing_live = bool(current and current.get("active"))
    if existing_live and unmapped:
        return {**res, "status": fail, "workflow_id": existing_id, "message": (
            f"Not written: the copy is live and {len(unmapped)} credential(s) have no match on this instance."
        )}
    live_member = next((i for i in items if i["write"] and i["unmapped"] and (i["current"] or {}).get("active")), None)
    if live_member:
        return {**res, "status": fail, "workflow_id": existing_id, "message": (
            f"Not written: '{live_member['name']}' is live here and {len(live_member['unmapped'])} of its "
            "credential(s) have no match on this instance."
        )}

    body = _with_marker(_writable(_with_error_workflow(body, err_id)), template, version, opts["add_marker"], current)
    tags = sorted(set((definition.get("tags") or []) + [MANAGED_TAG]))

    if dry_run:
        plan = {"created": "Create the workflow", "updated": "Update the copy in place",
                "merged": "Update and keep local changes"}[action]
        if values:
            plan += f", with {len(values)} customer value(s)"
        if items:
            new = sum(1 for i in items if i["action"] == "created")
            upd = sum(1 for i in items if i["write"] and i["action"] != "created")
            plan += f"; {len(items)} workflow(s) in the template ({new} to create, {upd} to update)"
        if to_create:
            plan += f"; creates Data Table(s) {', '.join(repr(t['name']) for t in to_create)}"
        if unmapped:
            plan += f"; {len(unmapped)} credential(s) unresolved, it stays inactive"
        if err_how == "handler" and _error_wf_of(current) != err_id:
            plan += "; errors go to this instance's error handler"
        elif err_how == "bundle":
            plan += "; errors go to the template's own error workflow"
        elif err_how == "none" and (_error_wf_of(current) or version_row["definition"].get("settings", {}).get(
                "errorWorkflow")):
            plan += "; no error workflow" + ("" if policy == "none" else ", as this instance has no error handler")
        return {**res, "status": "ready", "action": action, "workflow_id": existing_id, "message": plan}

    source = get_instance_by_id(template["source_instance_id"]) or {
        "id": template["source_instance_id"], "name": template["name"]}
    run_id = await promote_storage.create_run(source, target, bool(existing_id))
    if on_run is not None:
        await on_run(run_id)

    full = dict(known)
    stale: dict[str, str] = {}
    written: dict[str, tuple[str, dict]] = {}
    if is_bundle:
        try:
            for t in to_create:
                tmap[t["key"]] = await _create_table(target, t)
            for it in items:
                if not it["write"]:
                    continue
                mbody = _member_error(it["body"], it["role"], err_id)
                mbody = bundle.rewrite(mbody, full, tmap, keep=keys)[0]
                mbody = _with_marker(_writable(mbody), template, version, opts["add_marker"], it["current"])
                wid = await _write_member(run_id, target, it, mbody)
                full[it["key"]] = wid
                if it["old_id"] and it["old_id"] != wid:
                    stale[it["old_id"]] = wid
                written[it["key"]] = (wid, mbody)
        except Exception as e:  # noqa: BLE001 - all or nothing: undo what this run wrote
            logger.exception("bundle write to %s failed", target.get("id"))
            await promote_svc.rollback(run_id, dependent=True)
            return {**res, "status": "failed", "action": action, "promotion_run_id": run_id,
                    "message": f"Not written: {e}. Nothing of this template was left changed on the instance."}
        body = bundle.rewrite(body, full, tmap, keep=keys)[0]

    item_id = ""
    if existing_id:
        # The snapshot is recorded before the write, so a restart mid-write still rolls back.
        item_id = await promote_storage.add_item(
            run_id, template["source_workflow_id"], existing_id, body.get("name", ""), "replaced", current,
            before_active=existing_live, after_active=existing_live)
    try:
        with client_for(target):
            if existing_id:
                written_root = await client.update_workflow(existing_id, body, tags=tags)
            else:
                written_root = await client.import_workflow(body, tags=tags,
                                                            project_id=_write_project(target))
    except Exception as e:  # noqa: BLE001
        if not written and not to_create:
            raise
        written_root = {"success": False, "error": str(e) or type(e).__name__}
    if not written_root.get("success"):
        if item_id:
            await promote_storage.mark_item_rolled_back(item_id)     # nothing was written: nothing to undo
        if written:
            await promote_svc.rollback(run_id, dependent=True)
        await promote_storage.set_run_status(run_id, "failed")
        extra = ". The template's other workflows were rolled back" if written else ""
        return {**res, "status": "failed", "action": action, "promotion_run_id": run_id,
                "message": written_root.get("error", "n8n refused the write") + extra}

    wf_id = written_root.get("workflow_id") or existing_id
    if not item_id:
        item_id = await promote_storage.add_item(
            run_id, template["source_workflow_id"], wf_id, body.get("name", ""), "created", body,
            before_active=False, after_active=False)

    if is_bundle:
        # Ids known only now (the root's, members created in a cycle, members recreated): one more pass.
        full[root_src] = wf_id
        fix = {**full, **stale}
        try:
            for key, (mid, mbody) in list(written.items()):
                final = bundle.rewrite(mbody, fix, tmap)[0]
                if final != mbody:
                    tag = next(i["tags"] for i in items if i["key"] == key)
                    with client_for(target):
                        w = await client.update_workflow(mid, final, tags=tag)
                    if not w.get("success"):
                        raise TemplateError(w.get("error", "n8n refused the write"))
                    written[key] = (mid, final)
            for it in items:
                if it["write"] or not it["existing_id"] or not stale:
                    continue
                final = bundle.rewrite(_writable(it["current"]), stale, tmap)[0]
                if final != _writable(it["current"]):
                    live = bool(it["current"].get("active"))
                    await promote_storage.add_item(run_id, it["key"], it["existing_id"], it["name"], "replaced",
                                                   it["current"], before_active=live, after_active=live)
                    with client_for(target):
                        w = await client.update_workflow(it["existing_id"], final, tags=it["tags"])
                    if not w.get("success"):
                        raise TemplateError(w.get("error", "n8n refused the write"))
            final = bundle.rewrite(body, fix, tmap)[0]
            if final != body:
                with client_for(target):
                    w = await client.update_workflow(wf_id, final, tags=tags)
                if not w.get("success"):
                    raise TemplateError(w.get("error", "n8n refused the write"))
                body = final
        except Exception as e:  # noqa: BLE001
            logger.exception("bundle id pass on %s failed", target.get("id"))
            await promote_svc.rollback(run_id, dependent=True)
            return {**res, "status": "failed", "action": action, "promotion_run_id": run_id,
                    "message": f"Not written: {e}. The template's workflows were rolled back."}

    activated = existing_live
    activation_error = ""
    if opts["activate"] and not activated:
        if unmapped:
            activation_error = f"Not activated: {len(unmapped)} credential(s) unresolved."
        else:
            with client_for(target):
                act = await client.set_workflow_active(wf_id, True)
            activated = bool(act.get("success"))
            if not activated:
                activation_error = act.get("error", "activation failed")

    if activated != existing_live:
        await storage.set_run_item_active(item_id, activated)
    if items and (activated or opts["activate"]):
        # Members active on the source (their own trigger) are active on the copy too, once they can be.
        for it in items:
            mid = written[it["key"]][0] if it["key"] in written else it["existing_id"]
            if not mid or not it.get("src_active") or (it["current"] or {}).get("active") and it["key"] not in written:
                continue
            if it["unmapped"]:
                activation_error = (activation_error + " " if activation_error else "") + (
                    f"'{it['name']}' not activated: {len(it['unmapped'])} credential(s) unresolved.")
                continue
            if it["key"] not in written and it["current"] is not None:
                # Unchanged, so not yet in the run: record it inactive first, so a rollback deactivates it again.
                await promote_storage.add_item(run_id, it["key"], mid, it["name"], "replaced", it["current"],
                                               before_active=False, after_active=True)
            with client_for(target):
                act = await client.set_workflow_active(mid, True)
            if not act.get("success"):
                activation_error = (activation_error + " " if activation_error else "") + (
                    f"'{it['name']}' not activated: {act.get('error', 'activation failed')}")
    final_err = full.get(err_id, err_id) if err_how == "bundle" else err_id
    fix = {**full, **stale}
    base_def = bundle.rewrite(definition, fix, tmap)[0] if is_bundle else definition
    with client_for(target):
        stored = await _fetch_workflow_or_none(wf_id)
    baseline = _as_stored(_with_error_workflow(base_def, final_err), body, stored) if stored else None

    bundle_state = None
    if is_bundle or (link and link.get("bundle_state")):
        old_members = ((link or {}).get("bundle_state") or {}).get("members") or {}
        state_members: dict[str, dict] = {}
        for it in items:
            key = it["key"]
            if key in written:
                mid, mbody = written[key]
                with client_for(target):
                    stored_m = await _fetch_workflow_or_none(mid)
                mdef = _member_error(bundle.rewrite(member_defs[key], fix, tmap)[0], it["role"], final_err)
                mbase = _as_stored(mdef, mbody, stored_m) if stored_m else mdef
                state_members[key] = {"workflow_id": mid, "name": it["name"], "role": it["role"],
                                      "baseline": mbase, "deployed_fingerprint": fingerprint(mbase),
                                      "template_fp": fingerprint(member_defs[key])}
            elif key in old_members:
                st = dict(old_members[key])
                if stale and st.get("baseline"):
                    st["baseline"] = bundle.rewrite(st["baseline"], stale, tmap)[0]
                    st["deployed_fingerprint"] = fingerprint(st["baseline"])
                state_members[key] = st
        bundle_state = {"members": state_members, "tables": tmap}
    link_id = await storage.upsert_link(template["id"], target["id"], wf_id, version, cmap,
                                        fingerprint(baseline or base_def), baseline, values, bundle_state,
                                        project_id=target.get("project_id") or "",
                                        project_name=target.get("project_name") or "")
    fresh = await storage.get_link(link_id)
    status = await check_link(fresh) if fresh else {}

    message = {"created": "Created", "updated": "Updated", "merged": "Updated, local changes kept"}[action]
    if written:
        message += f", with {len(written)} of the template's other workflow(s)"
    if to_create:
        message += f"; created Data Table(s) {', '.join(repr(t['name']) for t in to_create)}"
    if dropped:
        message += f"; {len(dropped)} workflow(s) no longer in the template were left in place"
    if activation_error:
        message += f". {activation_error}"
    elif unmapped:
        message += f". {len(unmapped)} credential(s) unresolved."
    if written_root.get("warning"):
        message += f". {written_root['warning']}"
    if res["param_notes"]:
        message += ". " + "; ".join(res["param_notes"])
    if res.get("members"):
        for m in res["members"]:
            if m["key"] in written:
                m["workflow_id"] = written[m["key"]][0]
    return {**res, "status": "succeeded", "action": action, "workflow_id": wf_id, "promotion_run_id": run_id,
            "activated": activated, "message": message, "sync_status": status.get("status", "")}


# ── Preflight and rollouts ───────────────────────────────────────────────────


async def _version_or_latest(template: dict, version: Optional[int]) -> dict:
    v = int(version or template["latest_version"])
    row = await storage.get_version(template["id"], v)
    if not row:
        raise TemplateError(f"Version v{v} not found.")
    return row


async def _with_source_project(template: dict, targets: list[dict]) -> dict:
    """The template, its source project learned first when a target is on the source instance."""
    if any(t["id"] == template["source_instance_id"] for t in targets):
        return await ensure_source_project(template)
    return template


async def preflight(template_id: str, version: Optional[int], targets: list[dict], opts: dict) -> dict:
    template = await storage.get_template(template_id)
    if not template:
        raise TemplateError("Template not found.")
    template = await _with_source_project(template, targets)
    ver = await _version_or_latest(template, version)
    o = _options(opts)
    sem = asyncio.Semaphore(o["concurrency"])

    async def one(t: dict) -> dict:
        async with sem:
            try:
                return await deploy_to_target(template, ver, t, o, dry_run=True)
            except Exception as e:  # noqa: BLE001
                logger.exception("preflight for %s failed", t.get("id"))
                return {"instance_id": t["id"], "instance_name": t.get("name", ""),
                        "project_id": t.get("project_id") or "", "project_name": t.get("project_name") or "",
                        "target_key": tkey(t), "status": "blocked",
                        "action": "none", "message": str(e) or type(e).__name__}

    rows = list(await asyncio.gather(*(one(t) for t in targets)))
    return {
        "template": {"id": template["id"], "name": template["name"]},
        "version": int(ver["version"]),
        "targets": rows,
        "ready": sum(1 for r in rows if r["status"] == "ready"),
        "blocked": sum(1 for r in rows if r["status"] == "blocked"),
        "skipped": sum(1 for r in rows if r["status"] == "skipped"),
    }


def _busy_message(active: Optional[dict]) -> str:
    if active and active.get("status") == "rolling_back":
        return "A rollback of this template is in progress. Try again when it finishes."
    return "Another rollout of this template is running. Try again when it finishes."


@contextlib.asynccontextmanager
async def _heartbeat(rollout_id: str):
    """Stamp the rollout's heartbeat while the block runs, so a restart mid-run is recognised."""
    async def beat() -> None:
        while True:
            await asyncio.sleep(storage.HEARTBEAT_SEC)
            try:
                await storage.heartbeat(rollout_id)
            except Exception:  # noqa: BLE001 - a missed beat is retried; STALE allows several
                logger.warning("rollout %s heartbeat failed", rollout_id, exc_info=True)

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()


async def recover_interrupted(template_id: Optional[str] = None) -> list[str]:
    """Halt rollouts a restart interrupted (see storage.recover_stale); never raises."""
    try:
        ids = await storage.recover_stale(template_id)
    except Exception:  # noqa: BLE001
        logger.exception("recovering interrupted rollouts failed")
        return []
    if ids:
        logger.warning("halted %d rollout(s) interrupted by a restart: %s", len(ids), ", ".join(ids))
    return ids


async def start_rollout(org_id: str, template_id: str, version: Optional[int], targets: list[dict],
                        opts: dict, background: bool = True, expect_link: Optional[dict] = None) -> str:
    """Create a rollout and run it. One rollout per template is active at a time.

    `expect_link` (a copy-panel action on one copy) is the link as the caller read it: once
    this rollout holds the template, the copy must still be on that version, or nothing runs.
    """
    template = await storage.get_template(template_id)
    if not template:
        raise TemplateError("Template not found.")
    if not targets:
        raise TemplateError("No target instances selected.")
    await _with_source_project(template, targets)
    ver = await _version_or_latest(template, version)
    o = _options(opts)
    await recover_interrupted(template_id)
    try:
        rollout_id = await storage.create_rollout(org_id, template_id, int(ver["version"]), o, targets)
    except storage.Busy:
        raise TemplateError(_busy_message(await storage.active_rollout(template_id))) from None
    if expect_link is not None:
        # Read again now that no other rollout of this template can write the copy.
        fresh = await storage.get_link(expect_link["id"])
        if not fresh or int(fresh["version"]) != int(expect_link["version"]):
            await storage.delete_rollout(rollout_id)
            now = f"it is now on v{fresh['version']}" if fresh else "it is no longer tracked"
            raise TemplateError(f"The copy changed while you were editing ({now}). Reload and try again.")
    if background:
        task = asyncio.create_task(execute_rollout(rollout_id))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    else:
        await execute_rollout(rollout_id)
    return rollout_id


async def execute_rollout(rollout_id: str) -> None:
    async with _heartbeat(rollout_id):
        await _execute_rollout(rollout_id)


async def _execute_rollout(rollout_id: str) -> None:
    rollout = await storage.get_rollout(rollout_id)
    if not rollout:
        return
    try:
        template = await storage.get_template(rollout["template_id"])
        ver = await storage.get_version(rollout["template_id"], int(rollout["version"]))
        o = _options(rollout["options"])
        rows = rollout["targets"]
        sem = asyncio.Semaphore(o["concurrency"])

        async def one(row: dict) -> str:
            async with sem:
                inst = get_instance_by_id(row["instance_id"])
                if not inst:
                    await storage.update_target(row["id"], status="failed", message="Instance no longer registered.",
                                                finished_at="now")
                    return "failed"
                target = make_target(inst, row.get("project_id", ""), row.get("project_name", ""))
                prev = _link_snapshot(await storage.get_link_for(template["id"], target["id"], target["project_id"]))
                await storage.update_target(row["id"], status="running", started_at="now", prev_link=prev)
                async def on_run(run_id: str, row_id: str = row["id"]) -> None:
                    await storage.update_target(row_id, promotion_run_id=run_id)

                try:
                    res = await deploy_to_target(template, ver, target, o, on_run=on_run)
                except Exception as e:  # noqa: BLE001 - one target never stops the others
                    logger.exception("rollout %s target %s failed", rollout_id, target["id"])
                    res = {"status": "failed", "action": "none", "message": str(e) or type(e).__name__}
                msg = res.get("message", "")
                if res.get("conflicts"):
                    msg += " " + "; ".join(c.get("note") or f"{c['where']} {c['field']}".strip()
                                           for c in res["conflicts"][:5])
                # A run id on_run already stored is kept when the deploy raised after it began.
                run = {"promotion_run_id": res["promotion_run_id"]} if res.get("promotion_run_id") else {}
                await storage.update_target(
                    row["id"], status=res["status"], action=res.get("action", "none"),
                    workflow_id=res.get("workflow_id", ""), **run,
                    activated=bool(res.get("activated")), unmapped=res.get("unmapped") or [], message=msg[:2000],
                    finished_at="now",
                )
                return res["status"]

        canary = rows[: o["canary"]] if o["canary"] else []
        rest = rows[len(canary):]
        if canary:
            results = await asyncio.gather(*(one(r) for r in canary))
            if any(s == "failed" for s in results):
                for r in rest:
                    await storage.update_target(r["id"], status="skipped",
                                                message="Not run: a canary target failed.", finished_at="now")
                await storage.finish_rollout(rollout_id, "halted")
                return
        await asyncio.gather(*(one(r) for r in rest))
        await storage.finish_rollout(rollout_id, "completed")
    except Exception:  # noqa: BLE001
        logger.exception("rollout %s crashed", rollout_id)
        await storage.finish_rollout(rollout_id, "halted")


async def rollback_rollout(rollout_id: str) -> dict:
    """Undo every written target of a rollout and put each link back as it was."""
    rollout = await storage.get_rollout(rollout_id)
    if not rollout:
        raise TemplateError("Rollout not found.")
    await recover_interrupted(rollout["template_id"])
    try:
        claimed = await storage.claim_for_rollback(rollout_id)
    except storage.Busy:
        raise TemplateError(_busy_message(await storage.active_rollout(rollout["template_id"]))) from None
    if not claimed:
        raise TemplateError("The rollout is still running." if rollout["status"] == "running"
                            else "This rollout is already being rolled back.")
    try:
        async with _heartbeat(rollout_id):
            return await _rollback_targets(await storage.get_rollout(rollout_id))
    except BaseException:
        # Whatever was undone stays undone (those targets read rolled_back); the rest can be retried.
        await storage.set_rollout_status(rollout_id, "halted")
        raise


def undoable(row: dict) -> bool:
    """A target a rollback undoes: one that wrote, or one a restart interrupted after its run began."""
    if not row.get("promotion_run_id"):
        return False
    return row["status"] == "succeeded" or (
        row["status"] == "failed" and (row.get("message") or "").startswith(storage.INTERRUPTED))


async def _rollback_targets(rollout: dict) -> dict:
    rollout_id = rollout["id"]
    done = failed = 0
    for row in rollout["targets"]:
        if not undoable(row):
            continue
        r = await promote_svc.rollback(row["promotion_run_id"], dependent=True)
        if not r.get("ok") or r.get("failed") or r.get("not_attempted"):
            failed += 1
            err = r.get("error") or "; ".join(x.get("error", "") for x in r.get("results", []) if not x["success"])
            await storage.update_target(row["id"], message=f"Rollback failed: {err}"[:2000])
            continue
        if row.get("prev_link"):
            await storage.restore_link(row["prev_link"])
        else:
            pid = row.get("project_id") or ""
            gone = await storage.get_link_for(rollout["template_id"], row["instance_id"], pid)
            await storage.delete_link_for(rollout["template_id"], row["instance_id"], pid)
            if gone:
                await clear_alerts(gone["id"])
        await storage.update_target(row["id"], status="rolled_back", message="Rolled back.")
        done += 1
    status = "partially_rolled_back" if failed else "rolled_back"
    await storage.set_rollout_status(rollout_id, status)
    await refresh_template(rollout["template_id"])
    return {"rolled_back": done, "failed": failed, "status": status}


# ── Single copy actions ──────────────────────────────────────────────────────


async def update_copy(org_id: str, link: dict, mode: str) -> str:
    """Bring one copy to the latest version (skip / merge / overwrite), as a one-target rollout."""
    target = target_of(link)
    if not target:
        raise TemplateError("The instance is no longer registered.")
    if mode not in ("merge", "overwrite"):
        raise TemplateError("Mode must be 'merge' or 'overwrite'.")
    return await start_rollout(org_id, link["template_id"], None, [target],
                               {"on_local_changes": mode, "concurrency": 1}, background=False)


async def set_copy_values(org_id: str, link: dict, values: dict) -> str:
    """Change one copy's customer values and write them to it now.

    The copy stays on its version. Local edits are kept (a merge); a hand edit to
    the very field being set is a conflict, reported and not overwritten. The
    values are saved only when the write succeeds, so a copy's saved values are
    always the ones it runs with.
    """
    template = await storage.get_template(link["template_id"])
    if not template:
        raise TemplateError("Template not found.")
    spec = template.get("parameters") or []
    if not spec:
        raise TemplateError("This template has no customer parameters.")
    target = target_of(link)
    if not target:
        raise TemplateError("The instance is no longer registered.")
    deployed = await storage.get_version(template["id"], int(link["version"]))
    bad = tparams.check_values(spec, values, deployed["definition"] if deployed else {},
                               _member_defs((deployed or {}).get("members")))
    if bad:
        raise TemplateError(" ".join(bad))
    # Replace, not merge: a key left empty goes back to the template's value.
    full = {p["key"]: (values or {}).get(p["key"], "") for p in spec}
    return await start_rollout(org_id, template["id"], int(link["version"]), [target], {
        "on_local_changes": "merge", "concurrency": 1, "add_marker": True,
        "params": {tkey(target): full},
    }, background=False, expect_link=link)


async def list_instance_credentials(inst: dict) -> Optional[list[dict]]:
    """Credentials on an instance (id, name, type), or None when its API does not list them."""
    out: list[dict] = []
    cursor = None
    for _ in range(20):
        params = {"limit": 250, **({"cursor": cursor} if cursor else {})}
        status, body = await client.api_request(inst, "GET", "/api/v1/credentials", params=params)
        if status != 200 or not isinstance(body, dict):
            return None if not out else out
        out.extend({"id": str(c.get("id", "")), "name": c.get("name", ""), "type": c.get("type", "")}
                   for c in body.get("data") or [] if isinstance(c, dict))
        cursor = body.get("nextCursor")
        if not cursor:
            break
    return out


async def copy_credentials(link: dict) -> dict:
    """The credentials one copy needs, what each points at on its instance, and what it could point at."""
    inst = get_instance_by_id(link["instance_id"])
    if not inst:
        raise TemplateError("The instance is no longer registered.")
    deployed = await storage.get_version(link["template_id"], int(link["version"]))
    definition = deployed["definition"] if deployed else {}
    used_by: dict[str, list[str]] = {}
    for n in definition.get("nodes") or []:
        for ref in (n.get("credentials") or {}).values():
            if isinstance(ref, dict) and ref.get("id"):
                used_by.setdefault(str(ref["id"]), []).append(n.get("name", ""))
    available = await list_instance_credentials(inst)
    names = {c["id"]: c["name"] for c in available or []}
    cmap = link.get("cred_map") or {}
    slots = []
    for c in _extract_node_credentials(definition):
        sid = c.get("source_id")
        if not sid:
            continue
        current = cmap.get(sid, "")
        slots.append({
            "source_id": sid, "cred_type": c["cred_type"], "source_name": c.get("name", ""),
            "nodes": used_by.get(sid, []), "target_id": current,
            "target_name": names.get(current, "") if current else "",
            "missing": bool(current) and available is not None and current not in names,
            "options": None if available is None else [x for x in available if x["type"] == c["cred_type"]],
        })
    return {"instance": _inst_ref(inst), "listing": available is not None, "slots": slots}


async def credential_plan(template_id: str, version: Optional[int], targets: list[dict]) -> dict:
    """For the rollout wizard: the credentials a version needs, and per target what each maps to and could map to.

    Read-only: nothing is created (the "create from Secrets" option still runs only on rollout).
    """
    template = await storage.get_template(template_id)
    if not template:
        raise TemplateError("Template not found.")
    template = await _with_source_project(template, targets)
    ver = await _version_or_latest(template, version)
    definition = ver["definition"]
    slots = [{"source_id": c["source_id"], "cred_type": c["cred_type"], "source_name": c.get("name", "")}
             for c in _extract_node_credentials(definition) if c.get("source_id")]
    sem = asyncio.Semaphore(DEFAULT_CONCURRENCY)

    async def one(t: dict) -> dict:
        row: dict[str, Any] = {"instance_id": t["id"], "instance_name": t.get("name", ""),
                               "project_id": t.get("project_id") or "", "project_name": t.get("project_name") or "",
                               "target_key": tkey(t)}
        if is_source(template, t):
            return {**row, "skipped": True}
        async with sem:
            try:
                link = await storage.get_link_for(template_id, t["id"], t.get("project_id") or "")
                available = await list_instance_credentials(t)
                cmap, _notes = await _cred_map_for(template, definition, t, link, {}, False)
            except Exception as e:  # noqa: BLE001 - an unreachable target is shown, not a 500
                return {**row, "error": str(e) or type(e).__name__}
        picks = {sl["source_id"]: cmap.get(sl["source_id"], "") for sl in slots}
        options = None if available is None else {
            sl["source_id"]: [x for x in available if x["type"] == sl["cred_type"]] for sl in slots}
        # An unresolved slot with exactly one credential of its type on the instance:
        # offer that one. Only a suggestion; it is written only if the operator keeps it.
        suggest = {sid: opts[0]["id"] for sid, opts in (options or {}).items()
                   if not picks.get(sid) and len(opts) == 1}
        return {**row, "listing": available is not None, "picks": picks, "options": options, "suggest": suggest}

    return {"version": int(ver["version"]), "slots": slots,
            "targets": list(await asyncio.gather(*(one(t) for t in targets)))}


async def set_copy_credentials(org_id: str, link: dict, picks: dict, activate: bool = False) -> str:
    """Point one copy's credentials at the ones picked on its instance, and write that to the copy now.

    The copy stays on its version and keeps its local edits. The pick goes into the
    copy's credential map, so it never reads as a local change.
    """
    info = await copy_credentials(link)
    slots = {s["source_id"]: s for s in info["slots"]}
    chosen = {k: str(v) for k, v in (picks or {}).items() if v}
    if not chosen and not activate:
        raise TemplateError("Pick at least one credential.")
    if not chosen:
        open_slots = [s for s in info["slots"] if not s["target_id"] or s["missing"]]
        if open_slots:
            raise TemplateError(f"Not activated: {len(open_slots)} credential(s) unresolved. Pick them first.")
    for sid, tid in chosen.items():
        slot = slots.get(sid)
        if not slot:
            raise TemplateError("That credential is not used by this copy's version.")
        if slot["options"] is not None and tid not in {o["id"] for o in slot["options"]}:
            raise TemplateError(f"'{tid}' is not a {slot['cred_type']} credential on {info['instance']['name']}.")
    target = target_of(link)
    if not target:
        raise TemplateError("The instance is no longer registered.")
    return await start_rollout(org_id, link["template_id"], int(link["version"]), [target], {
        "on_local_changes": "merge", "concurrency": 1, "cred_overrides": {tkey(target): chosen},
        "activate": bool(activate),
    }, background=False, expect_link=link)


async def adopt_copy(link: dict, note: str = "") -> dict:
    """Publish a copy's current state, local edits included, as the next template version.

    Credentials are mapped back to the source's ids through the link's credential
    map; any the copy added that the map does not know are reported.
    """
    inst = get_instance_by_id(link["instance_id"])
    if not inst:
        raise TemplateError("The instance is no longer registered.")
    await recover_interrupted(link["template_id"])
    # Hold the template the way a rollout does (one active row per template), so no rollout
    # can write the copy or the link between reading the copy and recording the new version.
    try:
        lock_id = await storage.create_rollout(link.get("org_id") or "default", link["template_id"],
                                               int(link.get("version") or 1), {"adopt": link["id"]}, [])
    except storage.Busy:
        raise TemplateError(_busy_message(await storage.active_rollout(link["template_id"]))) from None
    try:
        async with _heartbeat(lock_id):
            fresh = await storage.get_link(link["id"])
            if not fresh or int(fresh["version"]) != int(link.get("version") or 0):
                now = f"it is now on v{fresh['version']}" if fresh else "it is no longer tracked"
                raise TemplateError(f"The copy changed meanwhile ({now}). Reload and try again.")
            result = await _adopt(fresh, inst, note)
    finally:
        await storage.delete_rollout(lock_id)
    await refresh_template(link["template_id"])
    return result


async def _adopt(link: dict, inst: dict, note: str) -> dict:
    with client_for(inst):
        current = await _fetch_workflow_or_none(link["workflow_id"])
    if current is None:
        raise TemplateError("The workflow was deleted on the instance.")
    inverse = {v: k for k, v in (link.get("cred_map") or {}).items()}
    rewritten, unknown = _rewrite_node_credentials(current, inverse)
    # This customer's values go back to the template's, or they would become everyone's default.
    template = await storage.get_template(link["template_id"]) or {}
    spec = template.get("parameters") or []
    latest = await storage.get_version(link["template_id"], int(template.get("latest_version") or link["version"]))
    state = link.get("bundle_state") or {}
    mstate = state.get("members") or {}
    # A bundle's ids go back to the source's: the copy's workflow and table ids mean nothing there.
    inv_wf = {str(v["workflow_id"]): k for k, v in mstate.items() if v.get("workflow_id")}
    inv_wf[str(link["workflow_id"])] = str(template.get("source_workflow_id") or "")
    inv_tables = bundle.invert(state.get("tables") or {})
    if mstate or inv_tables:
        rewritten = bundle.rewrite(rewritten, inv_wf, inv_tables)[0]
    definition = tparams.unapply(definition_from_export(rewritten), spec, latest["definition"] if latest else {})
    latest_members = {m["key"]: m for m in (latest or {}).get("members") or []}
    members: list[dict] = []
    new_state: dict[str, dict] = {}
    for key, st in mstate.items():
        if key not in latest_members:
            continue
        with client_for(inst):
            cur = await _fetch_workflow_or_none(st.get("workflow_id") or "")
        if cur is None:
            raise TemplateError(f"'{st.get('name', key)}', a workflow of this template, was deleted on the instance. "
                                "Roll the template out to it again first.")
        rw, unk = _rewrite_node_credentials(cur, inverse)
        unknown += unk
        rw = bundle.rewrite(rw, inv_wf, inv_tables)[0]
        mdef = tparams.unapply(definition_from_export(rw), spec, latest_members[key]["definition"], key)
        members.append({"key": key, "role": latest_members[key].get("role", "sub"), "name": mdef.get("name", ""),
                        "definition": mdef, "fingerprint": fingerprint(mdef)})
        mbase = definition_from_export(cur)
        new_state[key] = {**st, "baseline": mbase, "deployed_fingerprint": fingerprint(mbase),
                          "template_fp": fingerprint(tparams.apply(mdef, spec, link.get("params"), key)[0])}
    tables = (latest or {}).get("tables") or []
    fp = bundle.version_fingerprint(fingerprint(definition), members, tables)
    version = await storage.add_version(link["template_id"], definition, fp,
                                        note or f"Adopted from {inst.get('name', inst['id'])}", members, tables)
    baseline = definition_from_export(current)
    await storage.upsert_link(link["template_id"], link["instance_id"], link["workflow_id"], version,
                              link.get("cred_map") or {}, fingerprint(baseline), baseline,
                              bundle_state={"members": new_state, "tables": state.get("tables") or {}}
                              if state else None,
                              project_id=link.get("project_id") or "", project_name=link.get("project_name") or "")
    return {"version": version, "unmapped_credentials": _dedupe_unmapped(unknown),
            "members": [{"key": m["key"], "name": m["name"]} for m in members]}


async def instance_badges(instance_ids: Optional[list[str]]) -> list[dict]:
    """Managed copies per instance, for the workflow list badge."""
    links = await storage.list_links(instance_ids=instance_ids)
    return [{
        "link_id": lk["id"], "instance_id": lk["instance_id"], "project_id": lk.get("project_id") or "",
        "project_name": lk.get("project_name") or "", "workflow_id": lk["workflow_id"],
        "template_id": lk["template_id"],
        "template_name": lk.get("template_name", ""), "version": lk["version"],
        "latest_version": lk.get("latest_version"), "status": lk["status"], "change_count": lk["change_count"],
        "summary": (lk.get("status_detail") or {}).get("summary", ""), "pinned": lk["pinned"],
        "values": len(lk.get("params") or {}),
    } for lk in links]


def known_instances() -> list[dict]:
    return [_inst_ref(i) for i in get_instances()]
