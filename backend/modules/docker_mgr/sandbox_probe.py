"""Sandbox round trip through the n8n sandbox service API: create, execute, delete.
Also the SearXNG probe: one JSON search, the request n8n's web search makes.

Runs as a one-shot curl container on the Docker host that serves the bundle, on
the bundle's own network, so AGD needs no route of its own to the sandbox API
and the same code works against a remote Docker host.
Spec: docs/specs/2026-10-03-n8n-ai-assistant-sandbox.md, section 4.5.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Optional

from backend import n8n_topology as nt

from . import bundle as bundle_mod
from . import client as docker_client

logger = logging.getLogger(__name__)

PROBE_IMAGE = "curlimages/curl:8.22.0"
PROBE_COMMAND = "echo agd-probe-ok && python3 --version && node --version"
PROBE_TIMEOUT_S = 50

# Markers on their own lines; everything else on stdout is the API's NDJSON.
_SCRIPT = r'''set -u
ID=$(cat /proc/sys/kernel/random/uuid)
H="X-Api-Key: $SANDBOX_API_KEY"
U="${SANDBOX_SERVICE_URL%/}"
curl -sS -m 30 -o /dev/null -w "AGD_CREATE http=%{http_code} s=%{time_total}\n" -X POST -H "$H" \
  -H "Content-Type: application/json" -d "{\"id\":\"$ID\",\"ephemeral\":true}" "$U/sandboxes"
curl -sS -m 40 -w "\nAGD_EXEC http=%{http_code} s=%{time_total}\n" -X POST -H "$H" \
  -H "Content-Type: application/json" -d "$AGD_EXEC_BODY" "$U/sandboxes/$ID/executions"
curl -sS -m 30 -o /dev/null -w "AGD_DELETE http=%{http_code}\n" -X DELETE -H "$H" "$U/sandboxes/$ID"
'''

_MARK = re.compile(r"^AGD_(CREATE|EXEC|DELETE) http=(\d+)(?: s=([\d.]+))?$")
SCRIPT = _SCRIPT   # shared with the Kubernetes probe pod


def exec_body() -> str:
    return json.dumps({"command": PROBE_COMMAND, "timeout_ms": 30000})


def parse_output(text: str) -> dict:
    """Turn the probe container's stdout into one result dict."""
    out: dict[str, Any] = {"ok": False, "create_status": 0, "exec_status": 0, "delete_status": 0,
                           "create_ms": None, "exec_ms": None, "exit_code": None, "execution_time_ms": None,
                           "success": None, "stdout": "", "stderr": ""}
    stdout: list[str] = []
    stderr: list[str] = []
    noise: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _MARK.match(line)
        if m:
            which, status, secs = m.groups()
            out[f"{which.lower()}_status"] = int(status)
            if secs is not None:
                out[f"{which.lower()}_ms"] = round(float(secs) * 1000)
            continue
        if line.startswith("{"):
            try:
                ev = json.loads(line)
            except ValueError:
                noise.append(line)
                continue
            kind = ev.get("type")
            if kind == "stdout":
                stdout.append(str(ev.get("data", "")))
            elif kind == "stderr":
                stderr.append(str(ev.get("data", "")))
            elif kind == "exit":
                out["exit_code"] = ev.get("exit_code")
                out["execution_time_ms"] = ev.get("execution_time_ms")
                out["success"] = bool(ev.get("success"))
            elif "error" in ev:
                noise.append(f"{ev.get('code', '')} {ev['error']}".strip())
            continue
        noise.append(line)
    out["stdout"] = "".join(stdout)
    out["stderr"] = "".join(stderr)
    out["ok"] = out["create_status"] in (200, 201) and out["success"] is True and "agd-probe-ok" in out["stdout"]
    if not out["ok"]:
        out["error"] = " | ".join(noise) if noise else _why(out)
    versions = [ln for ln in out["stdout"].splitlines() if ln and ln != "agd-probe-ok"]
    out["versions"] = versions
    return out


def _why(out: dict) -> str:
    if out["create_status"] not in (200, 201):
        return f"sandbox create returned HTTP {out['create_status'] or 'nothing'}"
    if out["success"] is None:
        return f"execution stream ended without an exit event (HTTP {out['exec_status'] or 'nothing'})"
    if not out["success"]:
        return f"command exited {out['exit_code']}"
    return "probe marker missing from the command output"


async def run_probe(docker: Any, *, service_url: str, api_key: str, network: Optional[str] = None,
                    timeout_s: int = PROBE_TIMEOUT_S) -> dict:
    """Run the round trip from a one-shot container and parse what it printed."""
    try:
        await docker.images.pull(PROBE_IMAGE)
    except Exception:  # noqa: BLE001
        pass  # cached or offline; create() reports a missing image
    body = exec_body()
    config: dict[str, Any] = {
        "Image": PROBE_IMAGE,
        "Entrypoint": ["/bin/sh", "-c"],
        "Cmd": [_SCRIPT],
        "Env": [f"SANDBOX_SERVICE_URL={service_url}", f"SANDBOX_API_KEY={api_key}", f"AGD_EXEC_BODY={body}"],
        "Labels": {"ageniusdesk.managed": "true", "ageniusdesk.probe": "sandbox"},
        "HostConfig": {"NetworkMode": network} if network else {},
    }
    container = await docker.containers.create(config)
    try:
        await container.start()
        try:
            waited = await asyncio.wait_for(container.wait(), timeout=timeout_s)
        except asyncio.TimeoutError:
            return {"ok": False, "error": f"probe did not finish within {timeout_s}s", "service_url": service_url}
        lines = await container.log(stdout=True, stderr=True)
        out = parse_output("".join(lines))
        out["container_exit"] = (waited or {}).get("StatusCode")
        out["service_url"] = service_url
        return out
    finally:
        try:
            await container.delete(force=True)
        except Exception:  # noqa: BLE001
            pass


def key_name_for(template_id: str, instance_name: str) -> str:
    """Store name of the admin key the deployer minted for this bundle."""
    key = "api_key" if template_id == "n8n-sandbox" else "sandbox_api_key"
    return bundle_mod.secret_ref_name(template_id, instance_name, key)


async def probe_bundle(template_id: str, instance_name: str, *, api_key_ref: str = "") -> dict:
    """Probe the sandbox API inside a deployed bundle on the current Docker host."""
    from backend import config as cfg

    ref = api_key_ref or f"${key_name_for(template_id, instance_name)}"
    key = cfg.resolve_ref(ref)
    if not key or key.startswith("$"):
        return {"ok": False, "error": f"sandbox API key {ref} is not in the secrets store"}
    network = bundle_mod.bundle_network_name(template_id, instance_name)
    return await run_probe(docker_client._get_client(), service_url=nt.SANDBOX_SERVICE_URL, api_key=key,
                           network=network)


# ── SearXNG (Assistant web search) ───────────────────────────────────────────

SEARXNG_PROBE_QUERY = "n8n workflow automation"
_SEARXNG_SCRIPT = r'''set -u
U="${SEARXNG_URL%/}"
curl -sS -m 25 -w "\nAGD_SEARCH http=%{http_code} s=%{time_total}\n" -H "Accept: application/json" \
  --get --data-urlencode "q=$AGD_QUERY" --data-urlencode "format=json" --data-urlencode "pageno=1" "$U/search"
'''
_SEARCH_MARK = re.compile(r"^AGD_SEARCH http=(\d+)(?: s=([\d.]+))?$")
SEARXNG_SCRIPT = _SEARXNG_SCRIPT


def parse_searxng_output(text: str) -> dict:
    """The probe prints the JSON body, then one marker line with the status and time."""
    out: dict[str, Any] = {"ok": False, "search_status": 0, "search_ms": None, "results": None, "engines": []}
    body: list[str] = []
    for raw in text.splitlines():
        m = _SEARCH_MARK.match(raw.strip())
        if m:
            out["search_status"] = int(m.group(1))
            if m.group(2) is not None:
                out["search_ms"] = round(float(m.group(2)) * 1000)
        else:
            body.append(raw)
    if out["search_status"] == 0:
        out["error"] = "no response from SearXNG (unreachable or not started)"
        return out
    if out["search_status"] != 200:
        out["error"] = f"search returned HTTP {out['search_status']}"
        if out["search_status"] == 403:
            out["error"] += " (json format not enabled in settings.yml)"
        return out
    try:
        data = json.loads("\n".join(body))
    except ValueError:
        out["error"] = "search returned no JSON"
        return out
    results = data.get("results") or []
    out["results"] = len(results)
    out["engines"] = sorted({e for r in results for e in (r.get("engines") or [])})
    out["unresponsive"] = [u[0] for u in (data.get("unresponsive_engines") or []) if u]
    if not results:
        out["error"] = "search returned 0 results" + (f" (unresponsive: {', '.join(out['unresponsive'])})"
                                                      if out["unresponsive"] else "")
        return out
    out["ok"] = True
    return out


async def run_searxng_probe(docker: Any, *, url: str, network: Optional[str] = None,
                            timeout_s: int = PROBE_TIMEOUT_S) -> dict:
    """One JSON search against SearXNG from a one-shot container, as n8n would make it."""
    try:
        await docker.images.pull(PROBE_IMAGE)
    except Exception:  # noqa: BLE001
        pass
    config: dict[str, Any] = {
        "Image": PROBE_IMAGE,
        "Entrypoint": ["/bin/sh", "-c"],
        "Cmd": [_SEARXNG_SCRIPT],
        "Env": [f"SEARXNG_URL={url}", f"AGD_QUERY={SEARXNG_PROBE_QUERY}"],
        "Labels": {"ageniusdesk.managed": "true", "ageniusdesk.probe": "searxng"},
        "HostConfig": {"NetworkMode": network} if network else {},
    }
    container = await docker.containers.create(config)
    try:
        await container.start()
        try:
            waited = await asyncio.wait_for(container.wait(), timeout=timeout_s)
        except asyncio.TimeoutError:
            return {"ok": False, "error": f"probe did not finish within {timeout_s}s", "url": url}
        lines = await container.log(stdout=True, stderr=True)
        out = parse_searxng_output("".join(lines))
        out["container_exit"] = (waited or {}).get("StatusCode")
        out["url"] = url
        return out
    finally:
        try:
            await container.delete(force=True)
        except Exception:  # noqa: BLE001
            pass


async def searxng_probe_bundle(template_id: str, instance_name: str) -> dict:
    """Probe the searxng member inside a deployed bundle on the current Docker host."""
    network = bundle_mod.bundle_network_name(template_id, instance_name)
    return await run_searxng_probe(docker_client._get_client(), url=nt.SEARXNG_URL, network=network)
