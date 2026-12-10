"""Fleet simulator: one process that answers as many n8n instances.

Each virtual instance lives under its own path prefix and API key:

    http://fleet-sim:5678/i/<instance>/api/v1/workflows    (X-N8N-API-KEY: <its key>)

so the dashboard registers it like any n8n instance (URL http://fleet-sim:5678/i/<instance>)
and every rollout, drift check and rollback goes through the real product code. Only n8n
is simulated: workflows, credentials, tags and activation are kept in SQLite (survives a
restart); executions are synthesised per active workflow, deterministic per instance.
Each instance has a personal project and two to four team projects, fixed per instance;
a workflow lives in one of them (projectId on create, transfer, ?projectId= on list), and so
does a Data Table (list, create, get; no rows).

Admin API (internal network only, never published): /_sim/...  See docs/fleet-simulator.md.

Not n8n. It implements the slice of the Public API the dashboard uses, with n8n's
shapes and its common refusals (read-only fields, deleting a published workflow).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import secrets
import sqlite3
import string
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

DB_PATH = os.environ.get("SIM_DB", "/app/data/fleet.db")
LATENCY = os.environ.get("SIM_LATENCY_MS", "15-60")
WRITABLE = {"name", "nodes", "connections", "settings", "staticData", "pinData"}
VERSIONS = ["1.97.1", "1.98.2", "1.99.0", "1.100.1"]
TEAMS = ["Sales", "Operations", "Finance", "Marketing", "Support", "People", "Engineering"]

app = FastAPI(title="fleet-sim", docs_url=None, redoc_url=None, openapi_url=None)


# ── Storage ──────────────────────────────────────────────────────────────────


def _connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    c = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    c.executescript("""
        CREATE TABLE IF NOT EXISTS instances (
            id TEXT PRIMARY KEY, api_key TEXT NOT NULL, customer TEXT NOT NULL DEFAULT '',
            version TEXT NOT NULL DEFAULT '', mode TEXT NOT NULL DEFAULT 'ok', created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS workflows (
            inst TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 0,
            created TEXT NOT NULL, updated TEXT NOT NULL, PRIMARY KEY (inst, id));
        CREATE TABLE IF NOT EXISTS credentials (
            inst TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, type TEXT NOT NULL,
            created TEXT NOT NULL, PRIMARY KEY (inst, id));
        CREATE TABLE IF NOT EXISTS tags (
            inst TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, PRIMARY KEY (inst, id));
        CREATE TABLE IF NOT EXISTS wf_tags (
            inst TEXT NOT NULL, wf TEXT NOT NULL, tag TEXT NOT NULL, PRIMARY KEY (inst, wf, tag));
        CREATE TABLE IF NOT EXISTS data_tables (
            inst TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, project TEXT NOT NULL,
            columns TEXT NOT NULL, created TEXT NOT NULL, PRIMARY KEY (inst, id));
        CREATE TABLE IF NOT EXISTS deleted_execs (
            inst TEXT NOT NULL, id TEXT NOT NULL, PRIMARY KEY (inst, id));
    """)
    return c


db = _connect()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _new_id(n: int = 16) -> str:
    return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(n))


def _err(status: int, message: str) -> JSONResponse:
    return JSONResponse({"message": message}, status_code=status)


# ── Request plumbing ─────────────────────────────────────────────────────────


async def _latency(mode: str) -> None:
    lo, _, hi = LATENCY.partition("-")
    try:
        ms = random.uniform(float(lo), float(hi or lo))
    except ValueError:
        ms = 0
    if mode == "slow":
        ms += random.uniform(1500, 3500)
    if ms:
        await asyncio.sleep(ms / 1000)


async def _instance(request: Request, inst: str) -> tuple[Optional[sqlite3.Row], Optional[Response]]:
    row = db.execute("SELECT * FROM instances WHERE id=?", (inst,)).fetchone()
    if row is None:
        return None, _err(404, "Not Found")
    await _latency(row["mode"])
    if row["mode"] == "down":
        return None, _err(503, "Service Unavailable")
    if request.url.path.endswith(("/healthz", "/healthz/readiness", "/metrics")):
        return row, None
    if request.headers.get("x-n8n-api-key") != row["api_key"]:
        return None, _err(401, "unauthorized")
    return row, None


def _page(rows: list, request: Request, default: int = 100) -> tuple[list, Optional[str]]:
    try:
        limit = max(1, min(int(request.query_params.get("limit") or default), 250))
    except ValueError:
        limit = default
    try:
        start = int(request.query_params.get("cursor") or 0)
    except ValueError:
        start = 0
    chunk = rows[start:start + limit]
    return chunk, (str(start + limit) if start + limit < len(rows) else None)


# ── Workflows ────────────────────────────────────────────────────────────────


def _wf_out(inst: str, r: sqlite3.Row) -> dict:
    d = json.loads(r["data"])
    tags = db.execute("SELECT t.id, t.name FROM wf_tags w JOIN tags t ON t.inst=w.inst AND t.id=w.tag "
                      "WHERE w.inst=? AND w.wf=?", (inst, r["id"])).fetchall()
    return {"id": r["id"], "name": d.get("name", ""), "active": bool(r["active"]), "isArchived": False,
            "createdAt": r["created"], "updatedAt": r["updated"], "versionId": d.get("_version", ""),
            "nodes": d.get("nodes") or [], "connections": d.get("connections") or {},
            "settings": d.get("settings") or {}, "staticData": d.get("staticData"), "meta": None,
            "pinData": d.get("pinData") or {}, "tags": [{"id": t["id"], "name": t["name"]} for t in tags],
            "shared": [_shared(inst, r["id"], _project_of(inst, d))]}


def _shared(inst: str, wid: str, pid: str) -> dict:
    p = next((x for x in _projects(inst) if x["id"] == pid), {"id": pid, "name": "", "type": "team"})
    return {"role": "workflow:owner", "workflowId": wid, "projectId": pid, "project": p}


def _projects(inst: str) -> list[dict]:
    """The instance's projects: a personal one plus two to four team projects, the same on every call."""
    rng = random.Random(f"{inst}|projects")
    teams = rng.sample(TEAMS, rng.randint(2, 4))
    personal = {"id": f"{inst[:12]}-personal", "name": "Instance Owner <admin>", "type": "personal"}
    return [personal] + [{"id": f"{inst[:12]}-{t.lower()}", "name": t, "type": "team"} for t in teams]


def _project_of(inst: str, data: dict) -> str:
    return data.get("_project") or _projects(inst)[0]["id"]


def _clean_settings(s: Any) -> dict:
    # n8n keeps the settings it knows and fills one default, like a real instance does on write.
    s = dict(s or {}) if isinstance(s, dict) else {}
    s.setdefault("executionOrder", "v1")
    return s


def _check_body(body: Any) -> Optional[str]:
    if not isinstance(body, dict):
        return "request/body must be object"
    extra = sorted(set(body) - WRITABLE)
    if extra:
        return f"request/body/{extra[0]} is read-only"
    for k in ("name", "nodes", "connections"):
        if k not in body:
            return f"request/body must have required property '{k}'"
    return None


def _store(inst: str, wid: str, body: dict, created: Optional[str] = None, project: str = "") -> None:
    if not project:     # an update keeps the workflow where it is
        r = db.execute("SELECT data FROM workflows WHERE inst=? AND id=?", (inst, wid)).fetchone()
        project = json.loads(r["data"]).get("_project", "") if r else ""
    data = {"name": body["name"], "nodes": body.get("nodes") or [], "connections": body.get("connections") or {},
            "settings": _clean_settings(body.get("settings")), "staticData": body.get("staticData"),
            "pinData": body.get("pinData") or {}, "_version": _new_id(8) + "-" + _new_id(4),
            "_project": project}
    for n in data["nodes"]:
        if isinstance(n, dict) and not n.get("id"):
            n["id"] = f"{_new_id(8)}-{_new_id(4)}-{_new_id(4)}"
    now = _now()
    db.execute("INSERT INTO workflows (inst, id, data, active, created, updated) VALUES (?,?,?,0,?,?) "
               "ON CONFLICT(inst, id) DO UPDATE SET data=excluded.data, updated=excluded.updated",
               (inst, wid, json.dumps(data), created or now, now))


@app.get("/i/{inst}/api/v1/workflows")
async def wf_list(inst: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    rows = db.execute("SELECT * FROM workflows WHERE inst=? ORDER BY created, id", (inst,)).fetchall()
    q = request.query_params
    if q.get("active") in ("true", "false"):
        rows = [r for r in rows if bool(r["active"]) == (q["active"] == "true")]
    if q.get("name"):
        rows = [r for r in rows if json.loads(r["data"]).get("name") == q["name"]]
    if q.get("projectId"):
        rows = [r for r in rows if _project_of(inst, json.loads(r["data"])) == q["projectId"]]
    chunk, nxt = _page(rows, request)
    data = [_wf_out(inst, r) for r in chunk]
    if q.get("excludePinnedData") == "true":
        for d in data:
            d.pop("pinData", None)
    return {"data": data, "nextCursor": nxt}


@app.post("/i/{inst}/api/v1/workflows")
async def wf_create(inst: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    body = await request.json()
    project = body.pop("projectId", "") if isinstance(body, dict) else ""
    msg = _check_body(body)
    if msg:
        return _err(400, msg)
    if project and project not in {p["id"] for p in _projects(inst)}:
        return _err(404, "Could not find project")
    wid = _new_id()
    _store(inst, wid, body, project=project)
    r = db.execute("SELECT * FROM workflows WHERE inst=? AND id=?", (inst, wid)).fetchone()
    return _wf_out(inst, r)


@app.get("/i/{inst}/api/v1/workflows/{wid}")
async def wf_get(inst: str, wid: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    r = db.execute("SELECT * FROM workflows WHERE inst=? AND id=?", (inst, wid)).fetchone()
    return _wf_out(inst, r) if r else _err(404, "Not Found")


@app.put("/i/{inst}/api/v1/workflows/{wid}")
async def wf_update(inst: str, wid: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    r = db.execute("SELECT * FROM workflows WHERE inst=? AND id=?", (inst, wid)).fetchone()
    if not r:
        return _err(404, "Not Found")
    body = await request.json()
    msg = _check_body(body)
    if msg:
        return _err(400, msg)
    _store(inst, wid, body, created=r["created"])
    return _wf_out(inst, db.execute("SELECT * FROM workflows WHERE inst=? AND id=?", (inst, wid)).fetchone())


@app.put("/i/{inst}/api/v1/workflows/{wid}/transfer")
async def wf_transfer(inst: str, wid: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    r = db.execute("SELECT * FROM workflows WHERE inst=? AND id=?", (inst, wid)).fetchone()
    if not r:
        return _err(404, "Not Found")
    body = await request.json()
    if not isinstance(body, dict):
        return _err(400, "request/body must be object")
    dest = body.get("destinationProjectId", "")
    if dest not in {p["id"] for p in _projects(inst)}:
        return _err(404, "Could not find project")
    data = json.loads(r["data"])
    data["_project"] = dest
    db.execute("UPDATE workflows SET data=?, updated=? WHERE inst=? AND id=?", (json.dumps(data), _now(), inst, wid))
    return Response(status_code=204)


@app.delete("/i/{inst}/api/v1/workflows/{wid}")
async def wf_delete(inst: str, wid: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    r = db.execute("SELECT * FROM workflows WHERE inst=? AND id=?", (inst, wid)).fetchone()
    if not r:
        return _err(404, "Not Found")
    if r["active"]:
        return _err(409, "Cannot delete a published workflow. Unpublish it before deleting.")
    out = _wf_out(inst, r)
    db.execute("DELETE FROM workflows WHERE inst=? AND id=?", (inst, wid))
    db.execute("DELETE FROM wf_tags WHERE inst=? AND wf=?", (inst, wid))
    return out


async def _set_active(inst: str, wid: str, request: Request, active: bool):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    r = db.execute("SELECT * FROM workflows WHERE inst=? AND id=?", (inst, wid)).fetchone()
    if not r:
        return _err(404, "Not Found")
    if active:
        # Like n8n: a node pointing at a credential the instance does not have cannot be published.
        have = {c["id"] for c in db.execute("SELECT id FROM credentials WHERE inst=?", (inst,))}
        for n in json.loads(r["data"]).get("nodes") or []:
            for ref in (n.get("credentials") or {}).values():
                if isinstance(ref, dict) and ref.get("id") and ref["id"] not in have:
                    return _err(400, f"Node \"{n.get('name', '')}\" uses a credential that does not exist.")
    db.execute("UPDATE workflows SET active=?, updated=? WHERE inst=? AND id=?", (int(active), _now(), inst, wid))
    return _wf_out(inst, db.execute("SELECT * FROM workflows WHERE inst=? AND id=?", (inst, wid)).fetchone())


@app.post("/i/{inst}/api/v1/workflows/{wid}/activate")
async def wf_activate(inst: str, wid: str, request: Request):
    return await _set_active(inst, wid, request, True)


@app.post("/i/{inst}/api/v1/workflows/{wid}/deactivate")
async def wf_deactivate(inst: str, wid: str, request: Request):
    return await _set_active(inst, wid, request, False)


@app.get("/i/{inst}/api/v1/workflows/{wid}/tags")
async def wf_tags_get(inst: str, wid: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    rows = db.execute("SELECT t.id, t.name FROM wf_tags w JOIN tags t ON t.inst=w.inst AND t.id=w.tag "
                      "WHERE w.inst=? AND w.wf=?", (inst, wid)).fetchall()
    return [{"id": t["id"], "name": t["name"]} for t in rows]


@app.put("/i/{inst}/api/v1/workflows/{wid}/tags")
async def wf_tags_put(inst: str, wid: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    if not db.execute("SELECT 1 FROM workflows WHERE inst=? AND id=?", (inst, wid)).fetchone():
        return _err(404, "Not Found")
    body = await request.json()
    db.execute("DELETE FROM wf_tags WHERE inst=? AND wf=?", (inst, wid))
    for t in body if isinstance(body, list) else []:
        if isinstance(t, dict) and t.get("id"):
            db.execute("INSERT OR IGNORE INTO wf_tags VALUES (?,?,?)", (inst, wid, str(t["id"])))
    return await wf_tags_get(inst, wid, request)


# ── Tags ─────────────────────────────────────────────────────────────────────


@app.get("/i/{inst}/api/v1/tags")
async def tag_list(inst: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    rows = db.execute("SELECT id, name FROM tags WHERE inst=? ORDER BY name", (inst,)).fetchall()
    chunk, nxt = _page(rows, request)
    return {"data": [{"id": r["id"], "name": r["name"]} for r in chunk], "nextCursor": nxt}


@app.post("/i/{inst}/api/v1/tags")
async def tag_create(inst: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    name = str((await request.json()).get("name", "")).strip()
    if not name:
        return _err(400, "request/body must have required property 'name'")
    if db.execute("SELECT 1 FROM tags WHERE inst=? AND name=?", (inst, name)).fetchone():
        return _err(409, "Tag already exists")
    tid = _new_id()
    db.execute("INSERT INTO tags VALUES (?,?,?)", (inst, tid, name))
    return {"id": tid, "name": name}


# ── Credentials ──────────────────────────────────────────────────────────────


@app.get("/i/{inst}/api/v1/credentials")
async def cred_list(inst: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    rows = db.execute("SELECT * FROM credentials WHERE inst=? ORDER BY created, id", (inst,)).fetchall()
    chunk, nxt = _page(rows, request)
    return {"data": [{"id": r["id"], "name": r["name"], "type": r["type"], "createdAt": r["created"],
                      "updatedAt": r["created"]} for r in chunk], "nextCursor": nxt}


@app.post("/i/{inst}/api/v1/credentials")
async def cred_create(inst: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    body = await request.json()
    if not isinstance(body, dict):
        return _err(400, "request/body must be object")
    if not body.get("name") or not body.get("type"):
        return _err(400, "request/body must have required property 'name' and 'type'")
    cid, now = _new_id(), _now()
    db.execute("INSERT INTO credentials VALUES (?,?,?,?,?)", (inst, cid, body["name"], body["type"], now))
    return {"id": cid, "name": body["name"], "type": body["type"], "createdAt": now, "updatedAt": now}


@app.delete("/i/{inst}/api/v1/credentials/{cid}")
async def cred_delete(inst: str, cid: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    r = db.execute("SELECT * FROM credentials WHERE inst=? AND id=?", (inst, cid)).fetchone()
    if not r:
        return _err(404, "Not Found")
    db.execute("DELETE FROM credentials WHERE inst=? AND id=?", (inst, cid))
    return {"id": r["id"], "name": r["name"], "type": r["type"]}


@app.get("/i/{inst}/api/v1/credentials/schema/{ctype}")
async def cred_schema(inst: str, ctype: str, request: Request):
    row, bad = await _instance(request, inst)
    return bad or _err(404, "Not Found")


# ── Executions (synthesised) ─────────────────────────────────────────────────


def _rng(*parts: Any) -> random.Random:
    return random.Random(int(hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:12], 16))


def _executions(inst: str) -> list[dict]:
    """The last 24 h of runs for the instance's active workflows: same answer for the same hour."""
    hour = int(time.time() // 3600)
    out: list[dict] = []
    now = datetime.now(timezone.utc)
    wfs = db.execute("SELECT id FROM workflows WHERE inst=? AND active=1 ORDER BY id", (inst,)).fetchall()
    gone = {r["id"] for r in db.execute("SELECT id FROM deleted_execs WHERE inst=?", (inst,))}
    for wi, w in enumerate(wfs):
        rng = _rng(inst, w["id"], hour)
        per_day = rng.randint(8, 60)
        fail = rng.choice([0.0, 0.0, 0.01, 0.02, 0.05])
        for n in range(per_day):
            started = now - timedelta(minutes=rng.uniform(0, 1440))
            dur = rng.uniform(0.2, 4.0)
            status = "error" if rng.random() < fail else "success"
            if str((wi + 1) * 100000 + n) in gone:
                continue
            out.append({"id": str((wi + 1) * 100000 + n), "finished": status == "success", "mode": "webhook",
                        "retryOf": None, "retrySuccessId": None, "status": status,
                        "startedAt": started.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                        "stoppedAt": (started + timedelta(seconds=dur)).isoformat(timespec="milliseconds")
                        .replace("+00:00", "Z"), "workflowId": w["id"], "waitTill": None})
    out.sort(key=lambda e: e["startedAt"], reverse=True)
    return out


@app.get("/i/{inst}/api/v1/executions")
async def exec_list(inst: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    rows = _executions(inst)
    q = request.query_params
    if q.get("workflowId"):
        rows = [e for e in rows if e["workflowId"] == q["workflowId"]]
    if q.get("status"):
        rows = [e for e in rows if e["status"] == q["status"]]
    chunk, nxt = _page(rows, request)
    return {"data": chunk, "nextCursor": nxt}


@app.get("/i/{inst}/api/v1/executions/{eid}")
async def exec_get(inst: str, eid: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    e = next((x for x in _executions(inst) if x["id"] == eid), None)
    if not e:
        return _err(404, "Not Found")
    w = db.execute("SELECT data FROM workflows WHERE inst=? AND id=?", (inst, e["workflowId"])).fetchone()
    e = {**e, "workflowData": {"id": e["workflowId"], "name": json.loads(w["data"]).get("name", "") if w else ""}}
    if e["status"] == "error":
        e = {**e, "data": {"resultData": {"error": {"message": "Request failed with status code 502",
                                                    "node": {"name": "Notify CRM"},
                                                    "extra": {"sourceNodeName": "Notify CRM"}},
                                          "lastNodeExecuted": "Notify CRM", "runData": {}}}}
    return e


@app.delete("/i/{inst}/api/v1/executions/{eid}")
async def exec_delete(inst: str, eid: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    if not any(x["id"] == eid for x in _executions(inst)):
        return _err(404, "Not Found")
    db.execute("INSERT OR IGNORE INTO deleted_execs (inst, id) VALUES (?,?)", (inst, eid))
    return {"id": eid}


# ── Misc read endpoints an operator tool touches ─────────────────────────────


def _table_out(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "name": r["name"], "projectId": r["project"], "columns": json.loads(r["columns"]),
            "createdAt": r["created"], "updatedAt": r["created"], "sizeBytes": 0}


@app.get("/i/{inst}/api/v1/data-tables")
async def dt_list(inst: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    rows = db.execute("SELECT * FROM data_tables WHERE inst=? ORDER BY created, id", (inst,)).fetchall()
    chunk, nxt = _page(rows, request)
    return {"data": [_table_out(r) for r in chunk], "nextCursor": nxt}


@app.post("/i/{inst}/api/v1/data-tables")
async def dt_create(inst: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    body = await request.json()
    if not isinstance(body, dict):
        return _err(400, "request/body must be object")
    if not body.get("name"):
        return _err(400, "request/body must have required property 'name'")
    project = body.get("projectId") or _projects(inst)[0]["id"]
    if project not in {p["id"] for p in _projects(inst)}:
        return _err(404, "Could not find project")
    if db.execute("SELECT 1 FROM data_tables WHERE inst=? AND project=? AND name=?",
                  (inst, project, body["name"])).fetchone():
        return _err(409, f"Data table with name '{body['name']}' already exists in this project")
    cols = [{"id": _new_id(8), "name": c.get("name"), "type": c.get("type", "string"), "index": i}
            for i, c in enumerate(body.get("columns") or [])]
    tid = _new_id()
    db.execute("INSERT INTO data_tables VALUES (?,?,?,?,?,?)", (inst, tid, body["name"], project, json.dumps(cols),
                                                                 _now()))
    return JSONResponse(_table_out(db.execute("SELECT * FROM data_tables WHERE inst=? AND id=?",
                                              (inst, tid)).fetchone()), status_code=201)


@app.get("/i/{inst}/api/v1/data-tables/{tid}")
async def dt_get(inst: str, tid: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    r = db.execute("SELECT * FROM data_tables WHERE inst=? AND id=?", (inst, tid)).fetchone()
    return _table_out(r) if r else _err(404, "Not Found")


@app.get("/i/{inst}/api/v1/users")
async def users(inst: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    slug = inst.replace("_", "-")
    return {"data": [{"id": _rng(inst, "owner").getrandbits(64).__format__("x"), "email": f"admin@{slug}.example",
                      "firstName": "Instance", "lastName": "Owner", "isPending": False, "role": "global:owner",
                      "createdAt": row["created"], "updatedAt": row["created"]}], "nextCursor": None}


@app.get("/i/{inst}/api/v1/projects")
async def projects(inst: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    now = row["created"]
    return {"data": [{**p, "icon": None, "description": "", "customTelemetryTags": [], "creatorId": "owner",
                      "createdAt": now, "updatedAt": now} for p in _projects(inst)], "nextCursor": None}


@app.get("/i/{inst}/api/v1/variables")
async def variables(inst: str, request: Request):
    row, bad = await _instance(request, inst)
    return bad or {"data": [], "nextCursor": None}


@app.post("/i/{inst}/api/v1/audit")
async def audit(inst: str, request: Request):
    row, bad = await _instance(request, inst)
    return bad or {}


@app.get("/i/{inst}/healthz")
async def healthz(inst: str, request: Request):
    row, bad = await _instance(request, inst)
    return bad or {"status": "ok"}


@app.get("/i/{inst}/healthz/readiness")
async def readiness(inst: str, request: Request):
    row, bad = await _instance(request, inst)
    return bad or {"status": "ok"}


@app.get("/i/{inst}/metrics")
async def metrics(inst: str, request: Request):
    row, bad = await _instance(request, inst)
    if bad:
        return bad
    active = db.execute("SELECT COUNT(*) FROM workflows WHERE inst=? AND active=1", (inst,)).fetchone()[0]
    rng = _rng(inst, int(time.time() // 60))
    lines = [
        "# TYPE n8n_version_info gauge",
        f'n8n_version_info{{version="v{row["version"]}",major="1",minor="{row["version"].split(".")[1]}",'
        f'patch="{row["version"].split(".")[2]}"}} 1',
        "# TYPE n8n_active_workflow_count gauge",
        f"n8n_active_workflow_count {active}",
        "# TYPE process_cpu_seconds_total counter",
        f"process_cpu_seconds_total {rng.uniform(100, 5000):.2f}",
        "# TYPE process_resident_memory_bytes gauge",
        f"process_resident_memory_bytes {rng.randint(180, 420) * 1024 * 1024}",
        "# TYPE nodejs_eventloop_lag_seconds gauge",
        f"nodejs_eventloop_lag_seconds {rng.uniform(0.001, 0.02):.4f}",
    ]
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")


@app.api_route("/i/{inst}/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def fallback(inst: str, rest: str, request: Request):
    row, bad = await _instance(request, inst)
    return bad or _err(404, "Not Found")


# ── Admin ────────────────────────────────────────────────────────────────────


@app.get("/_sim/health")
async def sim_health():
    n = db.execute("SELECT COUNT(*) FROM instances").fetchone()[0]
    return {"ok": True, "instances": n}


@app.post("/_sim/instances")
async def sim_add(request: Request):
    """Bulk upsert: {"instances": [{"id", "api_key", "customer"?, "version"?}]}."""
    body = await request.json()
    rows = body.get("instances") or []
    now = _now()
    db.execute("BEGIN")
    try:
        for r in rows:
            ver = r.get("version") or _rng(r["id"], "version").choice(VERSIONS)
            db.execute("INSERT INTO instances (id, api_key, customer, version, mode, created) VALUES (?,?,?,?,'ok',?) "
                       "ON CONFLICT(id) DO UPDATE SET api_key=excluded.api_key, customer=excluded.customer",
                       (r["id"], r["api_key"], r.get("customer", ""), ver, now))
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    return {"ok": True, "count": len(rows)}


@app.get("/_sim/instances")
async def sim_list():
    rows = db.execute("SELECT i.id, i.customer, i.version, i.mode, "
                      "(SELECT COUNT(*) FROM workflows w WHERE w.inst=i.id) AS workflows "
                      "FROM instances i ORDER BY i.id").fetchall()
    return {"instances": [dict(r) for r in rows]}


@app.post("/_sim/instances/{inst}/mode")
async def sim_mode(inst: str, request: Request):
    mode = (await request.json()).get("mode", "ok")
    if mode not in ("ok", "down", "slow"):
        return _err(400, "mode is ok, down or slow")
    n = db.execute("UPDATE instances SET mode=? WHERE id=?", (mode, inst)).rowcount
    return {"ok": bool(n), "mode": mode}


@app.delete("/_sim/instances")
async def sim_clear(request: Request):
    """Remove every virtual instance whose id starts with ?prefix= (all when empty), with its data."""
    prefix = request.query_params.get("prefix", "")
    ids = [r["id"] for r in db.execute("SELECT id FROM instances WHERE id LIKE ?", (prefix + "%",))]
    db.execute("BEGIN")
    for t in ("workflows", "credentials", "tags", "wf_tags", "deleted_execs", "data_tables"):
        db.executemany(f"DELETE FROM {t} WHERE inst=?", [(i,) for i in ids])  # noqa: S608 - fixed table names
    db.executemany("DELETE FROM instances WHERE id=?", [(i,) for i in ids])
    db.execute("COMMIT")
    return {"ok": True, "removed": len(ids)}
