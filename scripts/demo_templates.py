"""Templates demo: put a fleet in a known state and play the off-screen parts.

Runs inside the dashboard container, so it uses the dashboard's own instances,
database and n8n client. Use the wrapper:

    scripts/demo-templates.sh reset --staged   # four customers live, a fifth to onboard
    scripts/demo-templates.sh reset            # nothing published: start from the source workflow
    scripts/demo-templates.sh customer-edit    # a customer admin edits their copy in n8n
    scripts/demo-templates.sh switch-cred      # another one switches the copy's credential
    scripts/demo-templates.sh dev-change       # the builder improves the source workflow on Dev
    scripts/demo-templates.sh status           # every copy's state

Instances are found by name: DEMO_SOURCE (default "Dev") and DEMO_TENANTS
(default "tenant-1,...,tenant-5"; the first four are the live customers,
the fifth is onboarded during the demo). The walkthrough is docs/demo-templates.md.

Everything it creates is named "... (demo)" or carries a demo customer name. The
credentials hold a placeholder value, never a real key. Reset only removes what
it created: the demo template, workflows named WORKFLOW_NAME that carry the demo's
node ids, and the "Shared admin key" credentials whose ids it recorded in
data/demo-templates.json when it made them. It also keeps a "Tenants" group of
the tenant instances (only a group it created, marked by its description).
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any

WORKFLOW_NAME = "Customer onboarding (demo)"
TEMPLATE_NAME = "Customer onboarding"
TEMPLATE_DESCRIPTION = "New signup -> welcome message -> customer's CRM. One copy per customer instance."
SOURCE_CRED = "Template CRM key (demo)"
SHARED_CRED = "Shared admin key (demo)"
PLACEHOLDER = {"name": "X-Api-Key", "value": "demo-placeholder-not-a-secret"}
WEBHOOK_ID = "5d6c1f8e-3a0b-4c1e-9d55-0de7e5a1b001"
MARK_NODE_ID = "b1c2d3e4-0003-4000-8000-000000000003"  # a workflow holding this node id is the demo's
GROUP = "Tenants"
GROUP_DESC = "Demo tenants (scripts/demo_templates.py)"  # ownership marker: only a group carrying it is touched
STATE_FILE = os.path.join("data", "demo-templates.json")  # ids of the credentials the demo created

# (customer, slug, region) in tenant order.
CUSTOMERS = [
    ("Bluepeak Learning", "bluepeak", "us"),
    ("Harbor Academy", "harbor", "eu"),
    ("Lumen Labs", "lumen", "us"),
    ("Orchard Health", "orchard", "apac"),
    ("Vantage Retail", "vantage", "eu"),
]
LIVE = 4  # customers already on the template after `reset --staged`

PARAMETERS = [
    {"key": "crm_url", "label": "CRM webhook URL", "description": "Where this customer's CRM receives new signups.",
     "fields": [{"node": "Notify CRM", "path": "url"}], "required": True},
    {"key": "region", "label": "Data region", "description": "us, eu or apac.",
     "fields": [{"node": "Build welcome message", "path": "assignments.assignments.1.value"}], "required": False},
]


def crm_url(slug: str) -> str:
    return f"https://crm.{slug}.example/hooks/onboarding"


def definition(cred: dict) -> dict:
    return {
        "name": WORKFLOW_NAME,
        "nodes": [
            {"id": "b1c2d3e4-0001-4000-8000-000000000001", "name": "New customer signup",
             "type": "n8n-nodes-base.webhook", "typeVersion": 2, "position": [0, 0], "webhookId": WEBHOOK_ID,
             "parameters": {"httpMethod": "POST", "path": "onboarding/new-customer", "options": {}}},
            {"id": "b1c2d3e4-0002-4000-8000-000000000002", "name": "Build welcome message",
             "type": "n8n-nodes-base.set", "typeVersion": 3.4, "position": [240, 0],
             "parameters": {"assignments": {"assignments": [
                 {"id": "msg", "name": "message", "type": "string",
                  "value": "=Welcome aboard, {{ $json.body.company }}! Your learning portal is ready."},
                 {"id": "region", "name": "region", "type": "string", "value": "us"},
             ]}, "options": {}}},
            {"id": MARK_NODE_ID, "name": "Notify CRM",
             "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.2, "position": [480, 0],
             "parameters": {"method": "POST", "url": "https://crm.example.com/hooks/onboarding",
                            "authentication": "genericCredentialType", "genericAuthType": "httpHeaderAuth",
                            "sendBody": True,
                            "bodyParameters": {"parameters": [
                                {"name": "message", "value": "={{ $json.message }}"},
                                {"name": "region", "value": "={{ $json.region }}"},
                            ]},
                            "options": {}},
             "credentials": {"httpHeaderAuth": {"id": cred["id"], "name": cred["name"]}}},
        ],
        "connections": {
            "New customer signup": {"main": [[{"node": "Build welcome message", "type": "main", "index": 0}]]},
            "Build welcome message": {"main": [[{"node": "Notify CRM", "type": "main", "index": 0}]]},
        },
        "settings": {"executionOrder": "v1"},
    }


# ── n8n helpers ──────────────────────────────────────────────────────────────


async def api(inst: dict, method: str, path: str, **kw: Any) -> Any:
    from backend.modules.n8n_proxy import client

    status, body = await client.api_request(inst, method, path, **kw)
    if status is None or status >= 400:
        raise SystemExit(f"{inst['name']}: {method} {path} -> {status} {body}")
    return body


async def workflows_named(inst: dict, name: str) -> list[dict]:
    out, cursor = [], None
    for _ in range(40):
        params = {"limit": 250, **({"cursor": cursor} if cursor else {})}
        body = await api(inst, "GET", "/api/v1/workflows", params=params)
        out += [w for w in body.get("data") or [] if w.get("name") == name
                and any(n.get("id") == MARK_NODE_ID for n in w.get("nodes") or [])]
        cursor = body.get("nextCursor")
        if not cursor:
            break
    return out


async def delete_workflow(inst: dict, wf: dict) -> None:
    """Unpublish (n8n refuses to delete a published workflow; unpublishing finishes a moment later), then delete."""
    from backend.modules.n8n_proxy import client

    if wf.get("active"):
        await api(inst, "POST", f"/api/v1/workflows/{wf['id']}/deactivate")
    for _ in range(15):
        status, body = await client.api_request(inst, "DELETE", f"/api/v1/workflows/{wf['id']}")
        if status is not None and status < 400:
            return
        if status != 409:
            break
        await asyncio.sleep(1)
    raise SystemExit(f"{inst['name']}: could not delete workflow {wf['id']}: {status} {body}")


async def credential(inst: dict, name: str, create: bool = True) -> dict | None:
    from backend.modules.n8n_templates.service import list_instance_credentials

    for c in await list_instance_credentials(inst) or []:
        if c["name"] == name and c["type"] == "httpHeaderAuth":
            return c
    if not create:
        return None
    body = await api(inst, "POST", "/api/v1/credentials",
                     json={"name": name, "type": "httpHeaderAuth", "data": PLACEHOLDER})
    return {"id": str(body["id"]), "name": name, "type": "httpHeaderAuth"}


def load_state() -> dict:
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


async def put_workflow(inst: dict, wid: str, wf: dict) -> None:
    from backend.modules.n8n_templates.service import _writable

    await api(inst, "PUT", f"/api/v1/workflows/{wid}", json=_writable(wf))


# ── Fleet ────────────────────────────────────────────────────────────────────


def fleet() -> tuple[dict, list[dict]]:
    from backend.config import get_instances

    by_name = {i.get("name"): i for i in get_instances()}
    src_name = os.environ.get("DEMO_SOURCE", "Dev")
    names = os.environ.get("DEMO_TENANTS", ",".join(f"tenant-{n}" for n in range(1, 6))).split(",")
    missing = [n for n in [src_name, *names] if n not in by_name]
    if missing:
        raise SystemExit(f"Instances not registered: {', '.join(missing)} (set DEMO_SOURCE / DEMO_TENANTS)")
    if len(names) > len(CUSTOMERS):
        raise SystemExit(f"At most {len(CUSTOMERS)} tenants.")
    return by_name[src_name], [by_name[n] for n in names]


async def demo_template() -> dict | None:
    from backend.modules.n8n_templates import storage

    return next((t for t in await storage.list_templates("default") if t["name"] == TEMPLATE_NAME), None)


async def link_on(inst: dict) -> dict:
    from backend.modules.n8n_templates import storage

    t = await demo_template()
    link = t and await storage.get_link_for(t["id"], inst["id"])
    if not link:
        raise SystemExit(f"No demo copy on {inst['name']}. Run `reset --staged` first.")
    return link


async def show(link: dict) -> None:
    from backend.config import get_instance_by_id
    from backend.modules.n8n_templates import service, storage

    s = await service.check_link(await storage.get_link(link["id"]))
    name = (get_instance_by_id(link["instance_id"]) or {}).get("name", link["instance_id"])
    extra = f": {s['summary']}" if s.get("summary") else ""
    print(f"  {name}: {s['status']} on v{link['version']}{' (active)' if s.get('active') else ''}{extra}")


# ── Commands ─────────────────────────────────────────────────────────────────


async def reset(staged: bool) -> None:
    from backend.modules.n8n_templates import service, storage

    src, tenants = fleet()
    old = await demo_template()
    if old:
        for lk in await storage.list_links(template_id=old["id"]):
            await service.clear_alerts(lk["id"])
        await storage.delete_template(old["id"])
        print(f"Removed template '{TEMPLATE_NAME}'.")

    for inst in [src, *tenants]:
        for w in await workflows_named(inst, WORKFLOW_NAME):
            await delete_workflow(inst, w)
            print(f"Removed old copy on {inst['name']}.")
    state = load_state()
    owned = state.get("shared_creds") or {}
    for inst in tenants:
        shared = await credential(inst, SHARED_CRED, create=False)
        if shared and owned.get(inst["id"]) == shared["id"]:
            await api(inst, "DELETE", f"/api/v1/credentials/{shared['id']}")
    # Ids for instances no longer in the demo stay recorded, so a later reset can still find them.
    done = {inst["id"] for inst in tenants}
    save_state({**state, "shared_creds": {k: v for k, v in owned.items() if k not in done}})

    src_cred = await credential(src, SOURCE_CRED)
    wf = await api(src, "POST", "/api/v1/workflows", json=definition(src_cred))
    print(f"Source workflow '{WORKFLOW_NAME}' on {src['name']}: {wf['id']}")

    creds = {}
    for inst, (customer, _slug, _region) in zip(tenants, CUSTOMERS):
        creds[inst["id"]] = await credential(inst, f"{customer} CRM key")
        print(f"  {inst['name']} = {customer}: credential '{creds[inst['id']]['name']}'")
    if len(tenants) > LIVE:
        from backend.modules.n8n_templates.service import list_instance_credentials

        nxt = tenants[LIVE]
        others = [c for c in await list_instance_credentials(nxt) or []
                  if c["type"] == "httpHeaderAuth" and c["id"] != creds[nxt["id"]]["id"]]
        if others:
            print(f"  Note: {nxt['name']} has {len(others)} other Header Auth credential(s); the wizard will not "
                  f"preselect '{creds[nxt['id']]['name']}', pick it by hand.")
    await tenants_group(tenants)

    if not staged:
        print("\nReady. Publish the template from Templates > New template.")
        return

    t = await service.create_template("default", TEMPLATE_NAME, TEMPLATE_DESCRIPTION, src["id"], str(wf["id"]),
                                      "Initial version")
    await service.save_parameters(t["id"], PARAMETERS)
    live = list(zip(tenants, CUSTOMERS))[:LIVE]
    rid = await service.start_rollout("default", t["id"], None, [i for i, _ in live], {
        "activate": True,
        "params": {i["id"]: {"crm_url": crm_url(slug), "region": region} for i, (_c, slug, region) in live},
        "cred_overrides": {i["id"]: {src_cred["id"]: creds[i["id"]]["id"]} for i, _ in live},
    }, background=False)
    print(f"\nTemplate '{TEMPLATE_NAME}' v1 rolled out to {len(live)} customers:")
    for row in (await storage.get_rollout(rid))["targets"]:
        print(f"  {row['instance_name'] or row['instance_id']}: {row['status']} {row['action']}"
              f"{' (active)' if row.get('activated') else ''}")
    if len(tenants) > LIVE:
        nxt = tenants[LIVE]
        customer, slug, region = CUSTOMERS[LIVE]
        print(f"\nTo onboard live: {nxt['name']} = {customer}, crm_url {crm_url(slug)}, region {region}.")


async def tenants_group(tenants: list[dict]) -> None:
    """The "Tenants" group the rollout steps pick. Left alone if someone else made a group of that name."""
    from backend.modules.n8n_templates import storage

    g = next((g for g in await storage.list_groups("default") if g["name"] == GROUP), None)
    if g and g.get("description") != GROUP_DESC:
        print(f"Group '{GROUP}' exists and is not the demo's; left as it is.")
        return
    await storage.save_group("default", GROUP, GROUP_DESC, "", [i["id"] for i in tenants],
                             group_id=g["id"] if g else None)
    print(f"Group '{GROUP}': {', '.join(i['name'] for i in tenants)}.")


async def customer_edit() -> None:
    _src, tenants = fleet()
    inst = tenants[1]
    link = await link_on(inst)
    wf = await api(inst, "GET", f"/api/v1/workflows/{link['workflow_id']}")
    node = next(n for n in wf["nodes"] if n["name"] == "Build welcome message")
    msg = node["parameters"]["assignments"]["assignments"][0]
    msg["value"] = msg["value"].rstrip() + f" Questions? Just reply, the {CUSTOMERS[1][0]} team reads every one."
    await put_workflow(inst, link["workflow_id"], wf)
    print(f"{CUSTOMERS[1][0]}'s admin edited the welcome message on {inst['name']}.")
    await show(link)


async def switch_cred() -> None:
    _src, tenants = fleet()
    inst = tenants[2]
    link = await link_on(inst)
    shared = await credential(inst, SHARED_CRED, create=False)
    if not shared:
        shared = await credential(inst, SHARED_CRED)
        state = load_state()
        save_state({**state, "shared_creds": {**(state.get("shared_creds") or {}), inst["id"]: shared["id"]}})
    wf = await api(inst, "GET", f"/api/v1/workflows/{link['workflow_id']}")
    node = next(n for n in wf["nodes"] if n["name"] == "Notify CRM")
    node["credentials"] = {"httpHeaderAuth": {"id": shared["id"], "name": shared["name"]}}
    await put_workflow(inst, link["workflow_id"], wf)
    print(f"Someone on {inst['name']} ({CUSTOMERS[2][0]}) switched Notify CRM to '{SHARED_CRED}'.")
    await show(link)


async def dev_change() -> None:
    src, _tenants = fleet()
    t = await demo_template()
    if not t:
        raise SystemExit("No demo template. Run `reset --staged` first.")
    wid = t["source_workflow_id"]
    wf = await api(src, "GET", f"/api/v1/workflows/{wid}")
    node = next(n for n in wf["nodes"] if n["name"] == "Notify CRM")
    node["parameters"].setdefault("options", {})["timeout"] = 10000
    node.update({"retryOnFail": True, "maxTries": 3, "waitBetweenTries": 2000})
    await put_workflow(src, wid, wf)
    print(f"On {src['name']}: Notify CRM now times out after 10 s and retries 3 times.")
    print("Publish it as v2 from the template page.")


async def status() -> None:
    from backend.modules.n8n_templates import storage

    t = await demo_template()
    if not t:
        raise SystemExit("No demo template.")
    print(f"{TEMPLATE_NAME}: latest v{t['latest_version']}")
    for lk in await storage.list_links(template_id=t["id"]):
        await show(lk)


async def main(argv: list[str]) -> None:
    from backend import db, state_store

    await db.get_db()
    state_store.bind(sync_interval=0)
    state_store.load_all()
    cmd = argv[0] if argv else "help"
    if cmd == "reset":
        await reset("--staged" in argv[1:])
    elif cmd == "customer-edit":
        await customer_edit()
    elif cmd == "switch-cred":
        await switch_cred()
    elif cmd == "dev-change":
        await dev_change()
    elif cmd == "status":
        await status()
    else:
        print(__doc__)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
