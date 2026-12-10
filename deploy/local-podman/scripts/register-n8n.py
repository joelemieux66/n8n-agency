"""Register the workflow-lab n8n instance in local AGD and turn on push events (log streaming).

Runs on the host. Reads N8N_OWNER_EMAIL / N8N_OWNER_PASSWORD (or N8N_LAB_OWNER_*) from the environment and
AGD_ADMIN_TOKEN from ../.env. Idempotent: done steps are recorded in ../.state.json (ids only).
Stdlib only. Never prints a secret.
"""

import json
import os
import pathlib
import sys
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent.parent
STATE_FILE = HERE / ".state.json"


def load_dotenv(path):
    out = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


ENV = {**load_dotenv(HERE / ".env"), **os.environ}
# Infisical n8n-FDE (dev) names the lab owner password N8N_LAB_OWNER_PASSWORD.
for _k in ("EMAIL", "PASSWORD"):
    ENV.setdefault(f"N8N_OWNER_{_k}", ENV.get(f"N8N_LAB_OWNER_{_k}", ""))
N8N_HOST = ENV.get("N8N_HOST_URL", "http://localhost:5678").rstrip("/")  # host -> n8n
N8N_NET = ENV.get("N8N_NET_URL", "http://n8n-lab:5678").rstrip("/")  # AGD container -> n8n
AGD_HOST = f"http://localhost:{ENV.get('AGD_PORT', '3100')}"  # host -> AGD
AGD_NET = ENV.get("AGD_NET_URL", "http://agd:3000")  # n8n container -> AGD
INSTANCE_NAME = ENV.get("AGD_INSTANCE_NAME", "n8n-lab")
_cookie = ""


def call(method, url, body=None, headers=None):
    global _cookie
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json", "Accept": "application/json"}
    h.update(headers or {})
    if _cookie and url.startswith(N8N_HOST):
        h["Cookie"] = _cookie
    req = urllib.request.Request(url, method=method, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode()
            if url.endswith("/rest/login"):
                _cookie = "; ".join(c.split(";", 1)[0] for c in resp.headers.get_all("Set-Cookie") or [])
            return resp.status, (json.loads(raw) if raw.strip().startswith(("{", "[")) else raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode()[:400]
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw


def unwrap(body):
    return body.get("data", body) if isinstance(body, dict) else body


def fail(msg):
    print(f"FAIL: {msg}", file=sys.stderr)
    sys.exit(1)


def agd(method, path, body=None):
    return call(method, f"{AGD_HOST}{path}", body, {"Authorization": f"Bearer {ENV['AGD_ADMIN_TOKEN']}"})


def save(state):
    STATE_FILE.write_text(json.dumps(state, indent=2))


def main():
    for k in ("N8N_OWNER_EMAIL", "N8N_OWNER_PASSWORD", "AGD_ADMIN_TOKEN"):
        if not ENV.get(k):
            fail(f"{k} not set")
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}

    st, _ = call("GET", f"{AGD_HOST}/api/status")
    if st != 200:
        fail(f"AGD not ready at {AGD_HOST} ({st})")
    st, _ = call(
        "POST",
        f"{N8N_HOST}/rest/login",
        {"emailOrLdapLoginId": ENV["N8N_OWNER_EMAIL"], "password": ENV["N8N_OWNER_PASSWORD"]},
    )
    if st != 200:
        fail(f"n8n login {st}")
    print("ok  : n8n login")

    iid = (state.get("instance") or {}).get("id")
    if not iid:
        st, body = call("GET", f"{N8N_HOST}/rest/api-keys/scopes")
        offered = unwrap(body) if st == 200 else []
        want = ["workflow:list", "workflow:read", "execution:list", "execution:read", "tag:list"]
        scopes = [s for s in want if s in offered] or offered[:5]
        key_req = {"label": "agd-local-bootstrap", "expiresAt": None, "scopes": scopes}
        st, body = call("POST", f"{N8N_HOST}/rest/api-keys", key_req)
        temp = unwrap(body) if st in (200, 201) else {}
        if not temp.get("rawApiKey"):
            fail(f"temp api key {st} {str(body)[:160]}")
        try:
            st, body = agd(
                "POST",
                "/api/n8n/instances",
                {
                    "name": INSTANCE_NAME,
                    "url": N8N_NET,
                    "api_key": temp["rawApiKey"],
                    "color": "#ff6d5a",
                    "owner_email": ENV["N8N_OWNER_EMAIL"],
                    "owner_password": ENV["N8N_OWNER_PASSWORD"],
                    "login_url": N8N_HOST,
                },
            )
            if st != 200:
                fail(f"AGD add instance {st} {str(body)[:200]}")
            iid = body["instance"]["id"]
            state["instance"] = {"id": iid}
            save(state)
            print(f"ok  : AGD instance {iid}")

            st, body = agd("POST", f"/api/n8n/instances/{iid}/capabilities/refresh")
            caps = (body or {}).get("capabilities") or {} if st == 200 else {}
            st, body = agd("POST", f"/api/n8n/instances/{iid}/api-key/mint", {"label": "n8n Agency (local)"})
            if st != 200:
                fail(f"AGD mint {st} {str(body)[:200]}")
            n = body["scopes"] if isinstance(body["scopes"], int) else len(body["scopes"])
            state["mint"] = {"key_id": body["key_id"], "scopes": n, "plan": caps.get("plan")}
            save(state)
            print(f"ok  : AGD minted key, {n} scopes, plan {caps.get('plan')}")
        finally:
            call("DELETE", f"{N8N_HOST}/rest/api-keys/{temp['id']}")
            print("ok  : temp key deleted")
    else:
        print(f"skip: instance {iid}")

    st, body = agd("GET", f"/api/n8n/instances/{iid}/capabilities")
    caps = (body or {}).get("capabilities") or {} if st == 200 else {}
    feats = caps.get("features") or {}
    print(f"info: plan {caps.get('plan')}, log_streaming {bool(feats.get('log_streaming'))}")
    if not feats.get("log_streaming"):
        fail("log streaming not licensed on n8n-lab per AGD capability record")

    if not state.get("push"):
        st, body = agd(
            "PUT",
            f"/api/n8n/events/instances/{iid}/source",
            {"event_source": "push", "callback_url": AGD_NET, "groups": ["n8n.workflow", "n8n.audit"]},
        )
        if st != 200:
            fail(f"AGD push {st} {str(body)[:200]}")
        state["push"] = {"destination_id": body.get("destination_id"), "ingest_url": body.get("ingest_url")}
        save(state)
        print(f"ok  : log streaming destination {body.get('destination_id')} -> {body.get('ingest_url')}")
    else:
        print(f"skip: push {state['push'].get('destination_id')}")
    print("done")


if __name__ == "__main__":
    main()
