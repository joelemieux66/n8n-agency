"""helm and kubectl subprocess driver. Every call runs inside a kubeconfig session
with a scrubbed environment; stdout lines stream to an optional callback."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
from collections.abc import Awaitable, Callable
from typing import Any, Optional

from .kubeconfig import Session

StepFn = Callable[[str], Awaitable[None]]

HELM_TIMEOUT_S = 15 * 60

# Kubernetes' own name rules: a namespace is a DNS-1123 label, a helm release a DNS-1123 subdomain of at most
# 53 characters. Checked before any argv is built, so a value can never read as a flag or a path.
_NAMESPACE_RE = re.compile(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?")
_RELEASE_RE = re.compile(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*")


def check_namespace(name: str) -> str:
    if not isinstance(name, str) or len(name) > 63 or not _NAMESPACE_RE.fullmatch(name):
        raise ValueError(f"'{str(name)[:80]}' is not a valid namespace name (lowercase letters, digits and '-', "
                         "at most 63 characters)")
    return name


def check_release(name: str) -> str:
    if not isinstance(name, str) or len(name) > 53 or not _RELEASE_RE.fullmatch(name):
        raise ValueError(f"'{str(name)[:80]}' is not a valid release name (lowercase letters, digits, '-' and '.', "
                         "at most 53 characters)")
    return name


class ToolError(RuntimeError):
    def __init__(self, tool: str, code: int, output: str):
        super().__init__(f"{tool} exited {code}: {output.strip()[-800:]}")
        self.tool, self.code, self.output = tool, code, output


async def run(
    argv: list[str],
    sess: Session,
    *,
    stdin: Optional[str] = None,
    step: Optional[StepFn] = None,
    timeout_s: int = HELM_TIMEOUT_S,
) -> str:
    """Run one tool. Streams each stdout and stderr line to `step`; returns stdout only,
    so `-o json` output stays parseable when the tool warns on stderr (kubectl's
    version-skew notice, helm's deprecation notes)."""
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=sess.env,
    )
    chunks: list[str] = []
    errs: list[str] = []

    async def pump_stream(stream: Any, into: list[str]) -> None:
        while True:
            line = await stream.readline()
            if not line:
                break
            text = line.decode("utf-8", "replace").rstrip()
            into.append(text)
            if step and text:
                await step(text)

    async def pump() -> None:
        assert proc.stdout is not None and proc.stderr is not None
        await asyncio.gather(pump_stream(proc.stdout, chunks), pump_stream(proc.stderr, errs))

    async def feed() -> None:
        if stdin is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin.encode("utf-8"))
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, ValueError):
                pass  # the tool exited before reading; its exit code tells the story
            finally:
                with contextlib.suppress(Exception):
                    proc.stdin.close()

    try:
        await asyncio.wait_for(asyncio.gather(feed(), pump(), proc.wait()), timeout=timeout_s)
    except asyncio.TimeoutError:
        proc.kill()
        raise ToolError(argv[0], -1, f"timed out after {timeout_s}s\n" + "\n".join(chunks + errs))
    out = "\n".join(chunks)
    if proc.returncode != 0:
        raise ToolError(os.path.basename(argv[0]), proc.returncode or 1, "\n".join(chunks + errs))
    return out


# ── kubectl ──────────────────────────────────────────────────────────────────


async def kubectl(sess: Session, *args: str, stdin: Optional[str] = None, step: Optional[StepFn] = None) -> str:
    return await run(["kubectl", *sess.kube_args(), *args], sess, stdin=stdin, step=step, timeout_s=120)


async def kubectl_json(sess: Session, *args: str) -> Any:
    out = await kubectl(sess, *args, "-o", "json")
    return json.loads(out) if out.strip() else {}


async def apply_manifests(sess: Session, manifests: list[dict], step: Optional[StepFn] = None) -> None:
    """`kubectl apply -f -` over stdin; idempotent, never touches disk."""
    if not manifests:
        return
    import yaml

    doc = yaml.safe_dump_all(manifests, sort_keys=False)
    await kubectl(sess, "apply", "-f", "-", stdin=doc, step=step)


async def ensure_namespace(sess: Session, namespace: str, step: Optional[StepFn] = None) -> None:
    check_namespace(namespace)
    manifest = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": namespace}}
    await apply_manifests(sess, [manifest], step=step)


async def can_i(sess: Session, verb: str, resource: str, namespace: str = "") -> bool:
    args = ["auth", "can-i", verb, resource]
    if namespace:
        args += ["-n", namespace]
    try:
        out = await kubectl(sess, *args)
    except ToolError as exc:
        out = exc.output
    return out.strip().splitlines()[-1].strip().lower().startswith("yes") if out.strip() else False


async def cluster_info(sess: Session) -> dict:
    """Server version and node count; the cheapest 'is this kubeconfig alive' probe."""
    ver = await kubectl_json(sess, "version")
    nodes = await kubectl_json(sess, "get", "nodes")
    return {
        "server_version": (ver.get("serverVersion") or {}).get("gitVersion", ""),
        "nodes": len(nodes.get("items") or []),
    }


def _instance_of(obj: dict) -> str:
    """The Helm release an object belongs to, from its standard label."""
    return str(((obj.get("metadata") or {}).get("labels") or {}).get("app.kubernetes.io/instance") or "")


async def workloads(sess: Session, namespace: str) -> dict:
    """Deployments, StatefulSets, pods, and ingresses of a release namespace, reduced
    to what the tile shows. StatefulSets (the sandbox runners) are listed with the
    Deployments, each row carrying its `kind`."""
    check_namespace(namespace)
    deploys = await kubectl_json(sess, "get", "deploy", "-n", namespace)
    try:
        sets = await kubectl_json(sess, "get", "statefulset", "-n", namespace)
    except ToolError:
        sets = {}
    pods = await kubectl_json(sess, "get", "pods", "-n", namespace)
    try:
        ings = await kubectl_json(sess, "get", "ingress", "-n", namespace)
    except ToolError:
        ings = {}
    out_deploys = []
    for kind, doc in (("Deployment", deploys), ("StatefulSet", sets)):
        for d in doc.get("items") or []:
            st = d.get("status") or {}
            containers = ((d.get("spec") or {}).get("template") or {}).get("spec", {}).get("containers") or []
            out_deploys.append({
                "name": (d.get("metadata") or {}).get("name"),
                "kind": kind,
                "ready": st.get("readyReplicas", 0) or 0,
                "desired": (d.get("spec") or {}).get("replicas", 0) or 0,
                "role": _role_of(d),
                "instance": _instance_of(d),
                "image": str((containers[0] or {}).get("image") or "") if containers else "",
            })
    out_pods = []
    for p in pods.get("items") or []:
        st = p.get("status") or {}
        conds = {c.get("type"): c.get("status") for c in (st.get("conditions") or [])}
        statuses = st.get("containerStatuses") or []
        out_pods.append({
            "name": (p.get("metadata") or {}).get("name"),
            "phase": st.get("phase"),
            "ready": conds.get("Ready") == "True",
            "restarts": sum((c.get("restartCount") or 0) for c in statuses),
            "started": st.get("startTime") or "",
            "role": _role_of(p),
            "instance": _instance_of(p),
            # Sidecars the health view reports as their own role (the n8n task runner).
            "containers": [{"name": str(c.get("name") or ""), "ready": bool(c.get("ready")),
                            "restarts": int(c.get("restartCount") or 0)} for c in statuses],
        })
    hosts = []
    for i in ings.get("items") or []:
        for rule in ((i.get("spec") or {}).get("rules") or []):
            if rule.get("host"):
                hosts.append(rule["host"])
    return {"deployments": out_deploys, "pods": out_pods, "hosts": hosts}


# Sandbox chart components to the role names the health view and the tiles use.
SIDECAR_ROLES = {"api": "sandbox-api", "privileged-runner": "sandbox-runner", "sysbox-runner": "sandbox-runner"}


def _role_of(obj: dict) -> str:
    labels = ((obj.get("metadata") or {}).get("labels") or {})
    comp = labels.get("app.kubernetes.io/component", "")
    name = ((obj.get("metadata") or {}).get("name") or "")
    if comp:
        return SIDECAR_ROLES.get(comp, comp)
    # No component label (a chart other than n8n's own): read the role from the name. The data
    # stores get their own role, and a tunnel or metrics exporter is not an n8n process.
    # Checked first: `redis-exporter` or `postgres-exporter` is a sidecar, not the data store.
    if any(part in name for part in ("cloudflared", "tunnel", "exporter")):
        return "other"
    for role in ("worker", "webhook", "runner", "postgres", "redis"):
        if role in name:
            return role
    return "main"


async def label_namespace(sess: Session, namespace: str, labels: dict[str, str],
                          step: Optional[StepFn] = None) -> None:
    """`kubectl label ns --overwrite`; used for the Pod Security Admission level the
    privileged sandbox runners need."""
    pairs = [f"{k}={v}" for k, v in labels.items()]
    await kubectl(sess, "label", "namespace", namespace, *pairs, "--overwrite", step=step)


async def secret_exists(sess: Session, name: str, namespace: str) -> bool:
    try:
        await kubectl(sess, "get", "secret", name, "-n", namespace, "-o", "name")
        return True
    except ToolError:
        return False


async def rollout_status(sess: Session, kind: str, name: str, namespace: str, step: Optional[StepFn] = None,
                         timeout: str = "5m") -> str:
    return await run(["kubectl", *sess.kube_args(), "rollout", "status", f"{kind}/{name}", "-n", namespace,
                      f"--timeout={timeout}"], sess, step=step, timeout_s=360)


async def delete_by_label(sess: Session, kinds: str, selector: str, namespace: str,
                          step: Optional[StepFn] = None) -> str:
    """`kubectl delete <kinds> -l <selector>`; Secrets are never in `kinds` (archive posture)."""
    return await run(["kubectl", *sess.kube_args(), "delete", kinds, "-l", selector, "-n", namespace,
                      "--ignore-not-found"], sess, step=step, timeout_s=180)


async def run_pod(sess: Session, name: str, namespace: str, overrides: dict, step: Optional[StepFn] = None,
                  timeout_s: int = 180) -> str:
    """One-shot pod via `kubectl run --rm -i --restart=Never --overrides`; returns its
    stdout. The pod spec (image, command, env with secretKeyRef) lives in `overrides`,
    so no secret value crosses the command line."""
    image = str(((overrides.get("spec") or {}).get("containers") or [{}])[0].get("image") or "")
    argv = ["kubectl", *sess.kube_args(), "run", name, "-n", namespace, "--rm", "-i", "--quiet",
            "--restart=Never", f"--image={image}", f"--overrides={json.dumps(overrides)}",
            f"--pod-running-timeout={max(30, timeout_s - 30)}s"]
    return await run(argv, sess, step=step, timeout_s=timeout_s)


# ── helm ─────────────────────────────────────────────────────────────────────


async def upgrade_install(
    sess: Session,
    release: str,
    namespace: str,
    chart: str,
    version: str,
    values_path: str,
    step: Optional[StepFn] = None,
    wait: bool = True,
) -> str:
    check_release(release)
    check_namespace(namespace)
    args = ["helm", *sess.helm_args(), "upgrade", "--install", release, chart, "--version", version,
            "-n", namespace, "--create-namespace", "-f", values_path]
    if wait:
        args += ["--wait", "--timeout", "10m"]
    return await run(args, sess, step=step)


def _forbidden(exc: Exception) -> bool:
    return "forbidden" in str(exc).lower()


async def list_releases(sess: Session, namespace: str = "") -> list[dict]:
    """Releases in one namespace, or in every namespace the credentials can read.

    helm stores releases as Secrets. Credentials that may read Secrets only in some namespaces (a Role per
    namespace, not a ClusterRole) are refused `helm list -A`; then each namespace is listed on its own and the
    ones that refuse are skipped."""
    args = ["helm", *sess.helm_args(), "list", "-o", "json"]
    if namespace:
        out = await run([*args, "-n", check_namespace(namespace)], sess, timeout_s=120)
        return json.loads(out) if out.strip() else []
    try:
        out = await run([*args, "-A"], sess, timeout_s=120)
        return json.loads(out) if out.strip() else []
    except ToolError as exc:
        if not _forbidden(exc):
            raise
    names = await run(["kubectl", *sess.kube_args(), "get", "namespaces", "-o", "name"], sess, timeout_s=60)
    sem = asyncio.Semaphore(8)

    async def one(ns: str) -> list[dict]:
        async with sem:
            try:
                out = await run([*args, "-n", ns], sess, timeout_s=120)
            except ToolError as exc:
                if _forbidden(exc):
                    return []
                raise
            return json.loads(out) if out.strip() else []

    found = await asyncio.gather(*(one(line.split("/", 1)[-1]) for line in names.split() if line.strip()))
    return [r for rows in found for r in rows]


async def get_values(sess: Session, release: str, namespace: str, all: bool = True) -> dict:
    """The release's values; `all` includes the chart defaults so every key is present."""
    args = ["helm", *sess.helm_args(), "get", "values", check_release(release), "-n", check_namespace(namespace),
            "-o", "json"]
    if all:
        args.append("--all")
    out = await run(args, sess, timeout_s=120)
    doc = json.loads(out) if out.strip() else None
    return doc if isinstance(doc, dict) else {}


async def history(sess: Session, release: str, namespace: str) -> list[dict]:
    out = await run(["helm", *sess.helm_args(), "history", check_release(release), "-n", check_namespace(namespace),
                     "-o", "json"], sess, timeout_s=120)
    return json.loads(out) if out.strip() else []


async def rollback(sess: Session, release: str, namespace: str, revision: int, step: Optional[StepFn] = None) -> str:
    return await run(["helm", *sess.helm_args(), "rollback", check_release(release), str(int(revision)), "-n",
                      check_namespace(namespace), "--wait"],
                     sess, step=step)


async def uninstall(sess: Session, release: str, namespace: str, step: Optional[StepFn] = None) -> str:
    """Archive posture: history kept, PVCs untouched."""
    return await run(["helm", *sess.helm_args(), "uninstall", check_release(release), "-n", check_namespace(namespace),
                      "--keep-history"],
                     sess, step=step)


async def tool_versions() -> dict:
    """helm/kubectl/aws availability and versions; used by the status route and the Targets tab."""
    import shutil

    out: dict[str, Any] = {}
    probes = (("helm", ["helm", "version", "--short"]), ("kubectl", ["kubectl", "version", "--client", "-o", "json"]),
              ("aws", ["aws", "--version"]))
    for tool, argv in probes:
        path = shutil.which(tool)
        if not path:
            out[tool] = {"available": False}
            continue
        try:
            proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.STDOUT)
            raw, _ = await asyncio.wait_for(proc.communicate(), timeout=20)
            text = raw.decode("utf-8", "replace").strip()
            if tool == "kubectl":
                try:
                    text = (json.loads(text).get("clientVersion") or {}).get("gitVersion", text)
                except Exception:
                    pass
            out[tool] = {"available": True, "version": text.splitlines()[0][:80] if text else ""}
        except Exception as exc:  # noqa: BLE001
            out[tool] = {"available": True, "version": "", "error": str(exc)[:200]}
    return out
