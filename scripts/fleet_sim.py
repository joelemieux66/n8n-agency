"""Fleet simulator driver: register hundreds of simulated n8n instances and give them a life.

Runs inside the dashboard container (use scripts/fleet-sim.sh). The instances answer from
the fleet-sim container (docker-compose.fleet-sim.yml); the dashboard treats them like any
n8n instance, so rollouts, drift and rollback run through the real code. Every simulated
instance is marked `simulated: true`, named "SIM ...", and lives in the workspace
"Simulated fleet" (switch the sidebar scope to see only them, or only the real ones).

    up N          register sim-0001..sim-N (keeps existing ones), each with a CRM credential
    seed          roll the demo template "Customer onboarding" out to every sim, with values
    drift P       hand-edit P percent of the simulated copies (default 3)
    chaos D S     make D sims unreachable and S slow (0 0 heals them all)
    status        counts: instances, copies by sync status, unreachable
    down          remove every simulated instance, its links, group and workspace

Guide: docs/fleet-simulator.md.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import random
import sys
from typing import Any

import httpx

SIM = "http://fleet-sim:5678"
DASH = os.environ.get("AGD_FLEET_SIM_DASH", "http://127.0.0.1:3000")
PREFIX = "sim-"
WORKSPACE = "Simulated fleet"
GROUP = "Simulated fleet"
GROUP_DESC = "Simulated instances (fleet simulator)"  # ownership marker: only a group carrying it is touched
TEMPLATE_NAME = "Customer onboarding"
REGIONS = ["us", "eu", "apac"]
CONCURRENCY = 20

_A = ["Blue", "North", "Silver", "Cedar", "Harbor", "Summit", "Bright", "Clear", "Red", "Iron", "Maple", "Coral",
      "Granite", "Willow", "Aspen", "Falcon", "Orbit", "Prairie", "Quartz", "River", "Sterling", "Tidal", "Upland",
      "Vista", "Wild", "Amber", "Beacon", "Copper", "Delta", "Ember", "Fjord", "Golden", "Highland", "Indigo",
      "Juniper", "Kestrel", "Lumen", "Meadow", "Nimbus", "Oak"]
_B = ["peak", "ridge", "field", "stone", "brook", "gate", "wood", "line", "point", "crest", "haven", "port", "vale",
      "works", "light", "path", "bridge", "spring", "shore", "mark", "rock", "wind", "lake", "star", "bay"]
_C = ["Learning", "Academy", "Health", "Retail", "Logistics", "Labs", "Finance", "Energy", "Media", "Foods",
      "Insurance", "Travel", "Software", "Education", "Analytics", "Partners", "Systems", "Group"]


def customer(n: int) -> tuple[str, str, str]:
    """Deterministic made-up customer for sim number n: (name, slug, region)."""
    h = int(hashlib.sha256(f"sim-customer-{n}".encode()).hexdigest(), 16)
    a, b, c = _A[h % len(_A)], _B[(h // 97) % len(_B)], _C[(h // 9973) % len(_C)]
    name = f"{a}{b} {c}"
    slug = f"{a}{b}".lower() + f"-{n:04d}"
    return name, slug, REGIONS[(h // 7) % len(REGIONS)]


def sim_id(n: int) -> str:
    return f"{PREFIX}{n:04d}"


def api_key(n: int) -> str:
    # Not a secret: the simulator accepts whatever key it was given for the instance.
    return "sim-key-" + hashlib.sha256(f"fleet-sim-{n}".encode()).hexdigest()[:24]


# ── helpers ──────────────────────────────────────────────────────────────────


async def sim_admin(method: str, path: str, **kw: Any) -> Any:

    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.request(method, SIM + path, **kw)
        r.raise_for_status()
        return r.json()


def simulated() -> list[dict]:
    from backend.config import get_instances

    return [i for i in get_instances() if i.get("simulated")]


async def gather_limited(coros: list, limit: int = CONCURRENCY) -> list:
    sem = asyncio.Semaphore(limit)

    async def one(c):
        async with sem:
            return await c

    return await asyncio.gather(*(one(c) for c in coros), return_exceptions=True)


async def dash(method: str, path: str, **kw) -> dict:
    """The running dashboard's own API (inside its container). Workspace changes go through it so the
    dashboard's in-process workspace list stays current; a write from this process would not reach it."""
    token = os.environ.get("AGD_ADMIN_TOKEN", "")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx.AsyncClient(base_url=DASH, headers=headers, timeout=30) as c:
        r = await c.request(method, path, **kw)
    if r.status_code >= 400:
        raise SystemExit(f"Dashboard {method} {path}: {r.status_code} {r.text[:200]}")
    return r.json() if r.content else {}


async def retire_workspace(ws_id: str) -> None:
    """Archive a workspace once the dashboard has seen its instances leave. It reloads the instance
    list from Postgres every 2 s (state_store), so a delete straight after the move can be refused."""
    for _ in range(20):
        try:
            await dash("DELETE", f"/api/workspaces/{ws_id}")
            return
        except SystemExit as e:
            if "still holds" not in str(e):
                raise
            await asyncio.sleep(0.5)
    raise SystemExit(f"The dashboard still counts instances in {ws_id}; run the command again.")


async def sim_workspaces() -> list[str]:
    """Ids of every live workspace named WORKSPACE."""
    return [ws["id"] for ws in (await dash("GET", "/api/workspaces"))["workspaces"] if ws["name"] == WORKSPACE]


async def ensure_workspace() -> str:
    """The one simulated-fleet workspace. Sims in a duplicate move into it and the duplicate is archived."""
    from backend import state_store
    from backend.config import instances_store

    ids = await sim_workspaces()
    if not ids:
        return (await dash("POST", "/api/workspaces", json={"name": WORKSPACE, "color": "#8b5cf6"}))["workspace"]["id"]
    keep, extra = ids[0], ids[1:]
    raw = [instances_store.get(i["id"]) for i in simulated()]
    moves = {r["id"]: {**r, "workspace_id": keep} for r in raw if r and r.get("workspace_id") != keep}
    if moves:
        with state_store.LOCK:
            state_store.apply([state_store.Change(instances_store, puts=moves)])
    for ws_id in extra:
        await retire_workspace(ws_id)
    if moves or extra:
        print(f"Moved {len(moves)} simulated instances into one '{WORKSPACE}' workspace, "
              f"archived {len(extra)} duplicate(s).")
    return keep


async def ensure_group(ids: list[str]) -> str:
    from backend.modules.n8n_templates import storage

    g = next((g for g in await storage.list_groups("default") if g["name"] == GROUP), None)
    if g and g.get("description") != GROUP_DESC:
        raise SystemExit(f"A group named '{GROUP}' exists that the simulator did not create; rename it first.")
    return await storage.save_group("default", GROUP, GROUP_DESC, "#8b5cf6", ids, group_id=g["id"] if g else None)


# ── commands ─────────────────────────────────────────────────────────────────


async def up(n: int) -> None:
    from backend import state_store
    from backend.config import encrypt_value, instances_store
    from backend.modules.n8n_proxy import client

    if not 1 <= n <= 2000:
        raise SystemExit("N is 1 to 2000.")
    health = await sim_admin("GET", "/_sim/health")
    print(f"Simulator up ({health['instances']} instances there).")
    ws_id = await ensure_workspace()

    nums = list(range(1, n + 1))
    await sim_admin("POST", "/_sim/instances", json={"instances": [
        {"id": sim_id(k), "api_key": api_key(k), "customer": customer(k)[0]} for k in nums]})

    have = {i["id"] for i in simulated()}
    puts = {}
    for k in nums:
        if sim_id(k) in have:
            continue
        name, _slug, _region = customer(k)
        puts[sim_id(k)] = {
            "id": sim_id(k), "name": f"SIM {k:04d} · {name}", "url": f"{SIM}/i/{sim_id(k)}",
            "api_key": encrypt_value(api_key(k)), "color": "#8b5cf6", "runtime": "external",
            "workspace_id": ws_id, "simulated": True, "owner_email": "", "login_url": "",
        }
    if puts:
        # One transaction for all of them: no connection test, error handler or capability probe per instance.
        with state_store.LOCK:
            state_store.apply([state_store.Change(instances_store, puts=puts)])
    print(f"Registered {len(puts)} new simulated instances ({len(have) + len(puts)} in all), workspace '{WORKSPACE}'.")

    # One CRM credential per new instance, through the n8n API like a real admin would.
    async def cred(k: int):
        inst = {"name": sim_id(k), "url": f"{SIM}/i/{sim_id(k)}", "api_key": encrypt_value(api_key(k))}
        st, body = await client.api_request(inst, "GET", "/api/v1/credentials")
        if st == 200 and any(c.get("type") == "httpHeaderAuth" for c in body.get("data") or []):
            return
        st, body = await client.api_request(inst, "POST", "/api/v1/credentials", json={
            "name": f"{customer(k)[0]} CRM key", "type": "httpHeaderAuth",
            "data": {"name": "X-Api-Key", "value": "sim-placeholder"}})
        if st is None or not 200 <= st < 300:
            raise RuntimeError(f"{sim_id(k)}: credential create returned {st}")

    errs = [e for e in await gather_limited([cred(k) for k in nums]) if isinstance(e, Exception)]
    await ensure_group([sim_id(k) for k in nums] + [i for i in have if int(i[len(PREFIX):]) > n])
    print(f"Credentials ready{f' ({len(errs)} failed)' if errs else ''}. Template group '{GROUP}' updated.")


async def seed() -> None:
    from backend.modules.n8n_templates import service, storage

    t = next((t for t in await storage.list_templates("default") if t["name"] == TEMPLATE_NAME), None)
    if not t:
        raise SystemExit(f"No template '{TEMPLATE_NAME}'. Run scripts/demo-templates.sh reset --staged first.")
    sims = simulated()
    linked = {lk["instance_id"] for lk in await storage.list_links(template_id=t["id"])}
    todo = [i for i in sims if i["id"] not in linked]
    if not todo:
        print("Every simulated instance already has the template.")
        return
    params = {}
    for i in todo:
        k = int(i["id"][len(PREFIX):])
        _name, slug, region = customer(k)
        params[i["id"]] = {"crm_url": f"https://crm.{slug}.example/hooks/onboarding", "region": region}
    # Each sim holds one credential of the template's type (its own "CRM key"). The wizard preselects
    # that lone match; here it is taken as the operator would, so the copies can be activated.
    plan = await service.credential_plan(t["id"], None, todo)
    creds = {r["instance_id"]: {**r.get("suggest", {}), **{k: v for k, v in r.get("picks", {}).items() if v}}
             for r in plan["targets"] if not r.get("skipped") and not r.get("error")}
    print(f"Rolling '{TEMPLATE_NAME}' v{t['latest_version']} out to {len(todo)} simulated instances...")
    rid = await service.start_rollout("default", t["id"], None, todo, {
        "activate": True, "concurrency": 10, "params": params,
        "cred_overrides": {k: v for k, v in creds.items() if v}}, background=False)
    rows = (await storage.get_rollout(rid))["targets"]
    by: dict[str, int] = {}
    for r in rows:
        by[r["status"]] = by.get(r["status"], 0) + 1
    print("Done:", ", ".join(f"{v} {k}" for k, v in sorted(by.items())))


async def drift(pct: float) -> None:
    from backend.config import get_instance_by_id
    from backend.modules.n8n_proxy import client
    from backend.modules.n8n_templates import service, storage
    from backend.modules.n8n_templates.service import _writable

    t = next((t for t in await storage.list_templates("default") if t["name"] == TEMPLATE_NAME), None)
    if not t:
        raise SystemExit("No demo template.")
    sims = {i["id"] for i in simulated()}
    links = [lk for lk in await storage.list_links(template_id=t["id"]) if lk["instance_id"] in sims]
    if not 0 <= pct <= 100:
        raise SystemExit("P is a percentage, 0 to 100.")
    count = round(len(links) * pct / 100)
    if pct > 0 and links:
        count = max(1, count)
    picked = random.Random(len(links)).sample(links, count)
    edits = [
        ("Build welcome message", lambda n: n["parameters"]["assignments"]["assignments"][0].update(
            value=n["parameters"]["assignments"]["assignments"][0]["value"] + " Reply any time, we read it all.")),
        ("Notify CRM", lambda n: n["parameters"].setdefault("options", {}).update(timeout=30000)),
        ("New customer signup", lambda n: n["parameters"].update(path=n["parameters"]["path"] + "-v2")),
    ]

    async def one(idx: int, lk: dict):
        inst = get_instance_by_id(lk["instance_id"])
        st, wf = await client.api_request(inst, "GET", f"/api/v1/workflows/{lk['workflow_id']}")
        if st != 200:
            raise RuntimeError(f"{lk['instance_id']}: read returned {st}")
        node_name, fn = edits[idx % len(edits)]
        node = next((n for n in wf["nodes"] if n["name"] == node_name), None)
        if not node:
            raise RuntimeError(f"{lk['instance_id']}: no node '{node_name}'")
        fn(node)
        st, _ = await client.api_request(inst, "PUT", f"/api/v1/workflows/{lk['workflow_id']}", json=_writable(wf))
        if st != 200:
            raise RuntimeError(f"{lk['instance_id']}: write returned {st}")
        await service.check_link(await storage.get_link(lk["id"]))

    res = await gather_limited([one(i, lk) for i, lk in enumerate(picked)])
    failed = [r for r in res if isinstance(r, Exception)]
    print(f"Hand-edited {len(picked) - len(failed)} of {len(links)} simulated copies ({pct:g}% asked)"
          + (f"; {len(failed)} failed, first: {failed[0]}" if failed else "."))


async def chaos(down_n: int, slow_n: int) -> None:
    ids = sorted(i["id"] for i in simulated())
    if down_n < 0 or slow_n < 0 or down_n + slow_n > len(ids):
        raise SystemExit(f"D and S are 0 or more and together at most {len(ids)} (the simulated instances).")
    rng = random.Random(7)
    picks = rng.sample(ids, down_n + slow_n)
    modes = {i: "ok" for i in ids}
    modes.update({i: "down" for i in picks[:down_n]})
    modes.update({i: "slow" for i in picks[down_n:]})
    res = await gather_limited([sim_admin("POST", f"/_sim/instances/{i}/mode", json={"mode": m})
                                for i, m in modes.items()])
    done: dict[str, int] = {}
    failed = []
    for (i, m), r in zip(modes.items(), res):
        if isinstance(r, Exception) or not r.get("ok"):
            failed.append(i)
        else:
            done[m] = done.get(m, 0) + 1
    print(f"{done.get('down', 0)} unreachable, {done.get('slow', 0)} slow, {done.get('ok', 0)} healthy."
          + (f" {len(failed)} not updated: {', '.join(failed[:10])}" if failed else ""))


async def status() -> None:
    from backend.modules.n8n_templates import storage

    sims = {i["id"] for i in simulated()}
    print(f"Simulated instances registered: {len(sims)}")
    sim_side = await sim_admin("GET", "/_sim/instances")
    modes: dict[str, int] = {}
    for r in sim_side["instances"]:
        modes[r["mode"]] = modes.get(r["mode"], 0) + 1
    print("Simulator:", ", ".join(f"{v} {k}" for k, v in sorted(modes.items())) or "empty")
    for t in await storage.list_templates("default"):
        links = [lk for lk in await storage.list_links(template_id=t["id"]) if lk["instance_id"] in sims]
        if not links:
            continue
        by: dict[str, int] = {}
        for lk in links:
            by[lk.get("status") or "unknown"] = by.get(lk.get("status") or "unknown", 0) + 1
        print(f"  {t['name']}: {len(links)} copies: " + ", ".join(f"{v} {k}" for k, v in sorted(by.items())))


async def down() -> None:
    from backend import state_store
    from backend.config import instances_store, settings_store
    from backend.modules.n8n_templates import service, storage

    sims = [i["id"] for i in simulated()]
    for lk in await storage.list_links():
        if lk["instance_id"] in sims:
            await storage.delete_link(lk["id"])
            await service.clear_alerts(lk["id"])
    for g in await storage.list_groups("default"):
        if g["name"] == GROUP and g.get("description") == GROUP_DESC:
            await storage.delete_group(g["id"])
    if sims:
        changes = [state_store.Change(instances_store, deletes=sims)]
        if settings_store.get("active_instance") in sims:
            rest = [k for k in instances_store.keys() if k not in sims]
            changes.append(state_store.Change(settings_store, puts={"active_instance": rest[0] if rest else ""}))
        with state_store.LOCK:
            state_store.apply(changes)
    for ws_id in await sim_workspaces():
        await retire_workspace(ws_id)
    removed = (await sim_admin("DELETE", "/_sim/instances", params={"prefix": PREFIX}))["removed"]
    print(f"Removed {len(sims)} simulated instances from the dashboard and {removed} from the simulator.")


async def main(argv: list[str]) -> None:
    from backend import db, state_store

    await db.get_db()
    state_store.bind(sync_interval=0)
    state_store.load_all()
    cmd = argv[0] if argv else "help"
    if cmd == "up":
        await up(int(argv[1]) if len(argv) > 1 else 100)
    elif cmd == "seed":
        await seed()
    elif cmd == "drift":
        await drift(float(argv[1]) if len(argv) > 1 else 3)
    elif cmd == "chaos":
        await chaos(int(argv[1]) if len(argv) > 1 else 5, int(argv[2]) if len(argv) > 2 else 5)
    elif cmd == "status":
        await status()
    elif cmd == "down":
        await down()
    else:
        print(__doc__)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
