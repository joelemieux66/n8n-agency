"""Enterprise stack bootstrap: n8n owner, Infisical org/project/identities, AGD registration.

Idempotent: every step records its result in STATE_FILE and is skipped on re-run.
Stdlib only (runs in python:3.12-slim). Never prints a secret.
"""

import base64
import json
import os
import ssl
import sys
import tempfile
import time
import urllib.error
import urllib.request

ENV = os.environ
N8N = ENV.get("N8N_URL", "http://n8n-main:5678").rstrip("/")
N8N_PUBLIC = ENV.get("N8N_PUBLIC_URL", "").rstrip("/")
AGD = ENV.get("AGD_URL", "http://agd:3000").rstrip("/")
INF = ENV.get("INFISICAL_URL", "http://infisical:8080").rstrip("/")
STATE_FILE = ENV.get("STATE_FILE", "/state/bootstrap.json")
DOMAIN = ENV.get("STACK_DOMAIN", "")
INSTANCE_NAME = ENV.get("STACK_INSTANCE_NAME", "ent-stack")
WORKSPACE_NAME = ENV.get("STACK_WORKSPACE_NAME", "Platform")

_opener = urllib.request.build_opener()
_n8n_cookie = ""  # sent explicitly: n8n's cookie is Secure and the stack talks http internally


def call(method, url, body=None, headers=None, timeout=60):
    global _n8n_cookie
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "entstack-bootstrap"}
    h.update(headers or {})
    if _n8n_cookie and url.startswith(N8N):
        h["Cookie"] = _n8n_cookie
    req = urllib.request.Request(url, method=method, data=data, headers=h)
    try:
        with _opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode()
            if url.endswith("/rest/login"):
                jar = [c.split(";", 1)[0] for c in resp.headers.get_all("Set-Cookie") or []]
                _n8n_cookie = "; ".join(jar)
            return resp.status, (json.loads(raw) if raw.strip().startswith(("{", "[")) else raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode()[:400]
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        return None, str(e)


def wait(name, url, ok=(200,), tries=90):
    for _ in range(tries):
        st, _ = call("GET", url, timeout=10)
        if st in ok:
            print(f"ready: {name}")
            return
        time.sleep(3)
    sys.exit(f"timeout waiting for {name} at {url}")


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    os.chmod(STATE_FILE, 0o600)


def step(state, key):
    """True when the step still has to run."""
    done = key in state
    print(f"{'skip' if done else 'run '}: {key}")
    return not done


def fail(msg):
    sys.exit(f"bootstrap failed: {msg}")


def unwrap(body):
    return body.get("data", body) if isinstance(body, dict) else body


# ── n8n ───────────────────────────────────────────────────────────────────────


def n8n_owner(state):
    st, body = call("GET", f"{N8N}/rest/settings")
    if st != 200:
        fail(f"n8n settings {st}")
    um = unwrap(body).get("userManagement") or {}
    if step(state, "n8n_owner"):
        if um.get("showSetupOnFirstLoad"):
            st, body = call(
                "POST",
                f"{N8N}/rest/owner/setup",
                {
                    "email": ENV["N8N_OWNER_EMAIL"],
                    "firstName": ENV.get("N8N_OWNER_FIRST_NAME", "Platform"),
                    "lastName": ENV.get("N8N_OWNER_LAST_NAME", "Owner"),
                    "password": ENV["N8N_OWNER_PASSWORD"],
                },
            )
            if st != 200:
                fail(f"owner setup {st} {str(body)[:120]}")
        state["n8n_owner"] = {"email": ENV["N8N_OWNER_EMAIL"], "created": bool(um.get("showSetupOnFirstLoad"))}
        save_state(state)


def n8n_login():
    st, body = call(
        "POST",
        f"{N8N}/rest/login",
        {"emailOrLdapLoginId": ENV["N8N_OWNER_EMAIL"], "password": ENV["N8N_OWNER_PASSWORD"]},
    )
    if st != 200:
        fail(f"n8n login {st}")


def n8n_temp_key(state):
    """A minimal key so AGD can register the instance; AGD mints the real one and this one is deleted."""
    if not step(state, "n8n_temp_key"):
        return state["n8n_temp_key"]["raw"]
    st, body = call("GET", f"{N8N}/rest/api-keys/scopes")
    offered = unwrap(body) if st == 200 else []
    want = ["workflow:list", "workflow:read", "execution:list", "execution:read", "tag:list"]
    scopes = [s for s in want if s in offered] or offered[:5]
    st, body = call(
        "POST", f"{N8N}/rest/api-keys", {"label": "entstack-bootstrap", "expiresAt": None, "scopes": scopes}
    )
    data = unwrap(body) if st in (200, 201) else {}
    if not data.get("rawApiKey"):
        fail(f"temp api key {st} {str(body)[:120]}")
    state["n8n_temp_key"] = {"id": data.get("id"), "raw": data["rawApiKey"]}
    save_state(state)
    return data["rawApiKey"]


def n8n_delete_temp_key(state):
    key_id = (state.get("n8n_temp_key") or {}).get("id")
    if key_id and step(state, "n8n_temp_key_deleted"):
        st, _ = call("DELETE", f"{N8N}/rest/api-keys/{key_id}")
        state["n8n_temp_key_deleted"] = {"status": st}
        state["n8n_temp_key"]["raw"] = ""
        save_state(state)


def n8n_otel(state):
    """Point n8n's OTel exporter at the stack collector with a short-lived otel:manage key."""
    if not step(state, "n8n_otel"):
        return
    st, body = call("GET", f"{N8N}/rest/api-keys/scopes")
    offered = unwrap(body) if st == 200 else []
    if "otel:manage" not in offered:
        print("skip: n8n_otel (otel:manage scope not offered; needs a licence that includes OTel)")
        return
    st, body = call(
        "POST", f"{N8N}/rest/api-keys", {"label": "entstack-otel", "expiresAt": None, "scopes": ["otel:manage"]}
    )
    data = unwrap(body) if st in (200, 201) else {}
    if not data.get("rawApiKey"):
        fail(f"otel key {st} {str(body)[:120]}")
    hdr = {"X-N8N-API-KEY": data["rawApiKey"]}
    try:
        st, cur = call("GET", f"{N8N}/api/v1/settings/otel", headers=hdr)
        cfg = dict(cur) if st == 200 and isinstance(cur, dict) else {}
        cfg.update(
            {
                "enabled": True,
                "exporterEndpoint": ENV.get("OTEL_N8N_ENDPOINT", "http://otel-collector:4318"),
                "exporterTracingPath": "/v1/traces",
                "exporterServiceName": ENV.get("OTEL_N8N_SERVICE_NAME") or f"n8n-{DOMAIN}",
                "tracesSampleRate": 1,
                "includeNodeSpans": True,
                "productionExecutionsOnly": False,
            }
        )
        st, body = call("PUT", f"{N8N}/api/v1/settings/otel", cfg, headers=hdr)
        if st in (402, 403):
            print(f"skip: n8n_otel ({st}: not licensed yet; re-run bootstrap after activation)")
            return
        if st != 200:
            fail(f"otel settings {st} {str(body)[:160]}")
        state["n8n_otel"] = {"endpoint": cfg["exporterEndpoint"], "service": cfg["exporterServiceName"]}
        save_state(state)
    finally:
        if data.get("id"):
            call("DELETE", f"{N8N}/rest/api-keys/{data['id']}")


def n8n_license_state(iid=None):
    """Licensed features as AGD's capability record sees them (falls back to the anonymous settings flags)."""
    if iid:
        st, body = agd("GET", f"/api/n8n/instances/{iid}/capabilities")
        caps = (body or {}).get("capabilities") if st == 200 else None
        if caps:
            feats, ent = caps.get("features") or {}, caps.get("enterprise") or {}
            return {
                "projects": bool(feats.get("projects")),
                "logStreaming": bool(feats.get("log_streaming")),
                "externalSecrets": bool(ent.get("externalSecrets")),
                "plan": caps.get("plan"),
            }
    st, body = call("GET", f"{N8N}/rest/settings")
    ent = (unwrap(body).get("enterprise") or {}) if st == 200 else {}
    return {k: bool(v) for k, v in ent.items() if k in ("projects", "externalSecrets", "logStreaming")}


# ── Infisical ─────────────────────────────────────────────────────────────────


def inf_headers(token):
    return {"Authorization": f"Bearer {token}"}


def infisical_bootstrap(state):
    """Admin bootstrap, org, project, folders, two machine identities. Returns the admin token for this run."""
    st, body = call("GET", f"{INF}/api/v1/admin/config")
    initialized = bool((body.get("config") or {}).get("initialized")) if st == 200 else True
    if step(state, "infisical_admin"):
        if initialized:
            fail("Infisical is already initialised but bootstrap state is empty; complete the identity setup by hand")
        st, body = call(
            "POST",
            f"{INF}/api/v1/admin/bootstrap",
            {
                "email": ENV["INFISICAL_ADMIN_EMAIL"],
                "password": ENV["INFISICAL_ADMIN_PASSWORD"],
                "organization": ENV.get("INFISICAL_ORG_NAME", "Platform"),
            },
        )
        if st not in (200, 201):
            fail(f"infisical bootstrap {st} {str(body)[:160]}")
        identity = body.get("identity") or {}
        token = ((identity.get("credentials") or {}).get("token")) or body.get("token")
        org = body.get("organization") or {}
        if not token or not org.get("id"):
            fail("infisical bootstrap answered without an identity token or organisation id")
        state["infisical_admin"] = {"org_id": org["id"], "admin_token": token, "identity_id": identity.get("id")}
        save_state(state)
    admin = state["infisical_admin"]
    token, org_id = admin["admin_token"], admin["org_id"]

    if step(state, "infisical_project"):
        st, body = call(
            "POST", f"{INF}/api/v2/workspace", {"projectName": "platform", "type": "secret-manager"}, inf_headers(token)
        )
        proj = (body.get("project") or body.get("workspace") or body) if st in (200, 201) else {}
        if not proj.get("id"):
            fail(f"infisical project {st} {str(body)[:160]}")
        for folder in ("n8n", "agd", "ai"):
            call(
                "POST",
                f"{INF}/api/v1/folders",
                {"workspaceId": proj["id"], "environment": "prod", "name": folder, "path": "/"},
                inf_headers(token),
            )
        state["infisical_project"] = {"id": proj["id"]}
        save_state(state)
    project_id = state["infisical_project"]["id"]

    for ident, path in (("n8n-ent", "/n8n"), ("agd-ent", "/agd")):
        key = f"infisical_identity_{ident}"
        if not step(state, key):
            continue
        st, body = call(
            "POST",
            f"{INF}/api/v1/identities",
            {"name": ident, "organizationId": org_id, "role": "no-access"},
            inf_headers(token),
        )
        iid = ((body.get("identity") or {}).get("id")) if st in (200, 201) else None
        if not iid:
            fail(f"identity {ident} {st} {str(body)[:160]}")
        st, body = call(
            "POST",
            f"{INF}/api/v1/auth/universal-auth/identities/{iid}",
            {
                "clientSecretTrustedIps": [{"ipAddress": "0.0.0.0/0"}, {"ipAddress": "::/0"}],
                "accessTokenTrustedIps": [{"ipAddress": "0.0.0.0/0"}, {"ipAddress": "::/0"}],
                "accessTokenTTL": 2592000,
                "accessTokenMaxTTL": 2592000,
                "accessTokenNumUsesLimit": 0,
            },
            inf_headers(token),
        )
        client_id = ((body.get("identityUniversalAuth") or {}).get("clientId")) if st in (200, 201) else None
        if not client_id:
            fail(f"universal auth {ident} {st} {str(body)[:160]}")
        st, body = call(
            "POST",
            f"{INF}/api/v1/auth/universal-auth/identities/{iid}/client-secrets",
            {"description": "entstack bootstrap", "numUsesLimit": 0, "ttl": 0},
            inf_headers(token),
        )
        secret = body.get("clientSecret") if st in (200, 201) else None
        if not secret:
            fail(f"client secret {ident} {st} {str(body)[:160]}")
        st, body = call(
            "POST",
            f"{INF}/api/v2/workspace/{project_id}/identity-memberships/{iid}",
            {"role": "viewer"},
            inf_headers(token),
        )
        if st not in (200, 201):
            fail(f"project membership {ident} {st} {str(body)[:160]}")
        state[key] = {"id": iid, "client_id": client_id, "client_secret": secret, "path": path}
        save_state(state)

    if step(state, "infisical_seed"):
        agd = state["infisical_identity_agd-ent"]
        n8n_id = state["infisical_identity_n8n-ent"]
        for name, value, path in (
            ("N8N_ENT_INFISICAL_CLIENT_ID", n8n_id["client_id"], "/agd"),
            ("N8N_ENT_INFISICAL_CLIENT_SECRET", n8n_id["client_secret"], "/agd"),
            ("STACK_DOMAIN", DOMAIN, "/agd"),
        ):
            call(
                "POST",
                f"{INF}/api/v3/secrets/raw/{name}",
                {"workspaceId": project_id, "environment": "prod", "secretPath": path, "secretValue": value},
                inf_headers(token),
            )
        state["infisical_seed"] = {"agd_client_id": agd["client_id"]}
        save_state(state)
    return token


# ── AGD ───────────────────────────────────────────────────────────────────────


def agd_headers():
    return {"Authorization": f"Bearer {ENV['AGD_ADMIN_TOKEN']}"}


def agd(method, path, body=None):
    return call(method, f"{AGD}{path}", body, agd_headers())


def agd_instance(state, temp_key):
    if step(state, "agd_instance"):
        st, body = agd(
            "POST",
            "/api/n8n/instances",
            {
                "name": INSTANCE_NAME,
                "url": N8N,
                "api_key": temp_key,
                "color": "#34d399",
                "owner_email": ENV["N8N_OWNER_EMAIL"],
                "owner_password": ENV["N8N_OWNER_PASSWORD"],
                "login_url": N8N_PUBLIC,
            },
        )
        if st != 200:
            fail(f"AGD add instance {st} {str(body)[:160]}")
        state["agd_instance"] = {"id": body["instance"]["id"]}
        save_state(state)
    return state["agd_instance"]["id"]


def agd_refresh(iid):
    """Re-probe the instance so the record reflects the current licence."""
    st, body = agd("POST", f"/api/n8n/instances/{iid}/capabilities/refresh")
    caps = (body or {}).get("capabilities") if st == 200 else None
    return (caps or {}).get("plan")


def agd_mint(state, iid, plan=None):
    """Mint the scoped key; mint again when the plan changed since the last mint (scopes freeze at mint)."""
    done = state.get("agd_mint") or {}
    if done and done.get("plan") == plan:
        print("skip: agd_mint")
        return
    print("run : agd_mint" + (f" (plan {done.get('plan')} -> {plan})" if done else ""))
    st, body = agd("POST", f"/api/n8n/instances/{iid}/api-key/mint", {"label": "n8n Agency (entstack)"})
    if st != 200:
        fail(f"AGD mint {st} {str(body)[:160]}")
    state["agd_mint"] = {
        "key_id": body["key_id"],
        "scopes": body["scopes"],
        "skipped": len(body["skipped"]),
        "plan": plan,
    }
    save_state(state)


def agd_push(state, iid, licensed):
    if not licensed.get("logStreaming"):
        print("skip: agd_push (log streaming not licensed yet; re-run bootstrap after activation)")
        return
    if step(state, "agd_push"):
        st, body = agd(
            "PUT",
            f"/api/n8n/events/instances/{iid}/source",
            {"event_source": "push", "callback_url": AGD, "groups": ["n8n.workflow", "n8n.audit"]},
        )
        if st != 200:
            fail(f"AGD push {st} {str(body)[:160]}")
        state["agd_push"] = {"destination_id": body.get("destination_id")}
        save_state(state)


def agd_vault(state, iid, licensed):
    if not licensed.get("externalSecrets"):
        print("skip: agd_vault (external secrets not licensed yet; re-run bootstrap after activation)")
        return
    if step(state, "agd_vault"):
        n8n_id = state["infisical_identity_n8n-ent"]
        st, body = agd(
            "POST",
            f"/api/n8n/secret-providers/instances/{iid}",
            {
                "name": "infisical",
                "type": "infisical",
                "settings": {
                    "siteURL": INF,
                    "projectId": state["infisical_project"]["id"],
                    "environment": "prod",
                    "secretPath": "/n8n",
                    "authMethod": "universalAuth",
                    "clientId": n8n_id["client_id"],
                    "clientSecret": n8n_id["client_secret"],
                },
            },
        )
        if st != 201:
            fail(f"AGD vault {st} {str(body)[:160]}")
        state["agd_vault"] = {"test": (body.get("test") or {}).get("success")}
        save_state(state)


def agd_workspace(state, iid, licensed):
    if step(state, "agd_workspace"):
        st, body = agd("GET", "/api/workspaces")
        ws = next((w for w in (body.get("workspaces") or []) if w["name"] == WORKSPACE_NAME), None)
        if not ws:
            st, body = agd("POST", "/api/workspaces", {"name": WORKSPACE_NAME, "color": "#60a5fa"})
            if st != 200:
                fail(f"AGD workspace {st} {str(body)[:160]}")
            ws = body["workspace"]
        st, _ = agd("PUT", f"/api/n8n/instances/{iid}/workspace", {"workspace_id": ws["id"]})
        state["agd_workspace"] = {"id": ws["id"]}
        save_state(state)
    wsid = state["agd_workspace"]["id"]
    if not licensed.get("projects"):
        print("skip: agd_project (projects not licensed yet; re-run bootstrap after activation)")
        return
    if step(state, "agd_project"):
        st, body = agd("PUT", f"/api/workspaces/{wsid}/projects/{iid}", {"create": True})
        if st == 409:
            print(f"skip: agd_project ({(body or {}).get('detail', 'refused')})")
            return
        if st != 200:
            fail(f"AGD project {st} {str(body)[:160]}")
        state["agd_project"] = body["project"]
        save_state(state)


# ── Kubernetes (only when the Job mounts a kubeconfig) ────────────────────────

K8S_KUBECONFIG = ENV.get("K8S_KUBECONFIG_FILE", "")
K8S_RELEASE = ENV.get("K8S_RELEASE", "")
K8S_NS = ENV.get("K8S_NAMESPACE", "")


def _kubeconfig():
    """(server, ssl context, bearer) from the mounted kubeconfig. Client certs or a token, no PyYAML."""
    raw = open(K8S_KUBECONFIG, encoding="utf-8").read()

    def val(key):
        for line in raw.splitlines():
            line = line.strip()
            if line.startswith(key + ":"):
                return line.split(":", 1)[1].strip().strip("\"'")
        return ""

    ctx = ssl.create_default_context()
    ca = val("certificate-authority-data")
    if ca:
        ctx.load_verify_locations(cadata=base64.b64decode(ca).decode())
    else:
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    cert, key = val("client-certificate-data"), val("client-key-data")
    if cert and key:
        d = tempfile.mkdtemp()
        cp, kp = os.path.join(d, "c.pem"), os.path.join(d, "k.pem")
        open(cp, "wb").write(base64.b64decode(cert))
        open(kp, "wb").write(base64.b64decode(key))
        os.chmod(kp, 0o600)
        ctx.load_cert_chain(cp, kp)
    return val("server"), ctx, val("token")


def k8s(method, path, body=None, content_type="application/json"):
    server, ctx, token = _kubeconfig()
    hdr = {"Content-Type": content_type, "Accept": "application/json"}
    if token:
        hdr["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(server + path, method=method, data=data, headers=hdr)
    try:
        with urllib.request.urlopen(req, timeout=30, context=ctx) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:300]


def k8s_agd_identity(state):
    """Put the agd-ent vault identity into the platform Secret and restart AGD so it hydrates from the vault."""
    if not step(state, "k8s_agd_identity"):
        return
    ident = state.get("infisical_identity_agd-ent") or {}
    proj = (state.get("infisical_project") or {}).get("id", "")
    if not (ident.get("client_id") and ident.get("client_secret") and proj):
        print("skip: k8s_agd_identity (no vault identity in state)")
        return
    enc = lambda v: base64.b64encode(v.encode()).decode()  # noqa: E731
    patch = {
        "data": {
            "INFISICAL_PROJECT_ID": enc(proj),
            "INFISICAL_AGD_CLIENT_ID": enc(ident["client_id"]),
            "INFISICAL_AGD_CLIENT_SECRET": enc(ident["client_secret"]),
        }
    }
    st, body = k8s(
        "PATCH", f"/api/v1/namespaces/{K8S_NS}/secrets/entstack-platform", patch, "application/merge-patch+json"
    )
    if st != 200:
        fail(f"k8s secret patch {st} {str(body)[:160]}")
    stamp = {"spec": {"template": {"metadata": {"annotations": {"entstack/restarted-at": str(int(time.time()))}}}}}
    st, body = k8s(
        "PATCH", f"/apis/apps/v1/namespaces/{K8S_NS}/deployments/entstack-agd", stamp, "application/merge-patch+json"
    )
    if st != 200:
        fail(f"k8s agd restart {st} {str(body)[:160]}")
    state["k8s_agd_identity"] = {"secret": "entstack-platform", "restarted": True}
    save_state(state)
    k8s_wait_rollout("entstack-agd")
    wait("AGD (after restart)", f"{AGD}/api/status", tries=120)


def k8s_wait_rollout(deployment, tries=120):
    """Block until the Deployment's new pod is the one serving (HTTP alone can hit the pod being replaced)."""
    for _ in range(tries):
        st, body = k8s("GET", f"/apis/apps/v1/namespaces/{K8S_NS}/deployments/{deployment}")
        if st == 200:
            gen, status = body["metadata"].get("generation", 0), body.get("status", {})
            if (
                status.get("observedGeneration", 0) >= gen
                and status.get("updatedReplicas", 0) == body["spec"].get("replicas", 1)
                and status.get("readyReplicas", 0) == body["spec"].get("replicas", 1)
                and status.get("replicas", 0) == body["spec"].get("replicas", 1)
            ):
                print(f"rollout: {deployment} ready")
                return
        time.sleep(5)
    fail(f"rollout of {deployment} did not settle")


def agd_cluster_adopt(state, iid):
    """Register this cluster in AGD (kubeconfig as an AGD secret) and adopt the n8n Helm release."""
    if step(state, "agd_cluster"):
        text = open(K8S_KUBECONFIG, encoding="utf-8").read()
        st, body = agd("POST", "/api/admin/secrets", {"name": "ENT_K8S_KUBECONFIG", "value": text})
        if st not in (200, 201, 409):
            fail(f"AGD kubeconfig secret {st} {str(body)[:160]}")
        st, body = agd(
            "POST",
            "/api/k8s/clusters",
            {
                "name": ENV.get("K8S_CLUSTER_NAME", "ent-k8s"),
                "kubeconfig_ref": "$ENT_K8S_KUBECONFIG",
                "namespace_prefix": "",
                "ingress_class": "traefik",
            },
        )
        if st != 200:
            fail(f"AGD cluster {st} {str(body)[:160]}")
        state["agd_cluster"] = {"id": body["cluster"]["id"]}
        save_state(state)
    cid = state["agd_cluster"]["id"]
    if step(state, "agd_cluster_test"):
        st, body = agd("POST", f"/api/k8s/clusters/{cid}/test")
        print("cluster test:", st, str(body)[:120])
        state["agd_cluster_test"] = {"status": st}
        save_state(state)
    if step(state, "agd_adopt"):
        st, body = agd("POST", f"/api/k8s/clusters/{cid}/releases/{K8S_RELEASE}/adopt", {"namespace": K8S_NS})
        if st != 200:
            print(f"skip: agd_adopt ({st} {str(body)[:160]})")
            return
        state["agd_adopt"] = {"release": K8S_RELEASE, "namespace": K8S_NS, "instance": iid}
        save_state(state)


def main():
    state = load_state()
    wait("n8n", f"{N8N}/healthz/readiness")
    wait("AGD", f"{AGD}/api/status")
    wait("Infisical", f"{INF}/api/status")
    n8n_owner(state)
    n8n_login()
    infisical_bootstrap(state)
    temp_key = n8n_temp_key(state)
    iid = agd_instance(state, temp_key)
    plan = agd_refresh(iid)
    agd_mint(state, iid, plan)
    n8n_delete_temp_key(state)
    licensed = n8n_license_state(iid)
    print("n8n licensed (per AGD record):", licensed)
    agd_push(state, iid, licensed)
    agd_vault(state, iid, licensed)
    agd_workspace(state, iid, licensed)
    n8n_otel(state)
    if K8S_KUBECONFIG and os.path.exists(K8S_KUBECONFIG):
        k8s_agd_identity(state)
        agd_cluster_adopt(state, iid)
    print("\nbootstrap complete")
    print(f"  n8n      {N8N_PUBLIC or N8N}")
    print(f"  AGD      https://agd.{DOMAIN}  instance {iid}")
    print(f"  Infisical https://vault.{DOMAIN}  project {state['infisical_project']['id']}")
    agd_id = state.get("infisical_identity_agd-ent") or {}
    if K8S_KUBECONFIG:
        return
    print("  add to .env for AGD's vault hydrate, then `docker compose up -d agd`:")
    print(f"    INFISICAL_PROJECT_ID={state['infisical_project']['id']}")
    print(f"    INFISICAL_AGD_CLIENT_ID={agd_id.get('client_id', '')}")
    print("    INFISICAL_AGD_CLIENT_SECRET=<from /state/bootstrap.json, key infisical_identity_agd-ent.client_secret>")


if __name__ == "__main__":
    main()
