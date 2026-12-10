"""Kubernetes deploy engine: secrets, values, helm upgrade --install, streamed over
the same SSE queue protocol as the Docker bundle deployer, so the Containers
deploy dialog reads `/api/containers/deploy/{id}/progress` for both runtimes."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Optional

from backend import audit
from backend import n8n_topology as nt
from backend.modules.docker_mgr import bundle as bundle_mod
from backend.modules.docker_mgr import deployer as docker_deployer

from . import helm, k8s_secrets, kubeconfig, sandbox_tls, sandbox_values, values
from .clusters import Cluster, namespace_for

logger = logging.getLogger(__name__)

RELEASES_DIR = Path("data/k8s")
AUTO_SECRET_KEYS = ["runners_auth_token", "encryption_key"]
PSA_PRIVILEGED = {"pod-security.kubernetes.io/enforce": "privileged"}


def auto_secret_keys(fields: dict) -> list[str]:
    """The release's minted secrets: n8n's two, plus the sandbox service's three and
    SearXNG's one when the Assistant form asks for them (same names as the Docker tile)."""
    keys = list(AUTO_SECRET_KEYS)
    if str(fields.get("ai_assistant") or "off").strip().lower() == "n8n-sandbox":
        keys += list(k8s_secrets.SANDBOX_REF_KEYS)
    if str(fields.get("web_search") or "off").strip().lower() == "searxng":
        keys.append("searxng_secret")
    return keys


def sidecars(topology: nt.Topology, spec: values.ReleaseSpec, cluster: Cluster, namespace: str) -> dict:
    """Secret-free plan of the Assistant sidecars: the sandbox sibling release and the
    SearXNG manifests. Empty dict when the Assistant needs neither."""
    a = topology.assistant
    out: dict[str, Any] = {}
    if a.kind == "n8n-sandbox":
        names = sandbox_values.sandbox_names(spec.release, spec.sandbox_isolation)
        out["sandbox"] = {
            "n8n_release": spec.release,
            "release": sandbox_values.sandbox_release(spec.release),
            "chart": sandbox_values.SANDBOX_CHART_REPO,
            "chart_version": sandbox_values.SANDBOX_CHART_VERSION,
            "isolation": spec.sandbox_isolation,
            "service_url": sandbox_values.sandbox_service_url(spec.release),
            "names": names,
            "values": sandbox_values.render_sandbox(a, spec.release, cluster, isolation=spec.sandbox_isolation),
            "namespace_labels": PSA_PRIVILEGED if spec.sandbox_isolation == "privileged" else {},
        }
    if a.web_search == "searxng":
        out["searxng"] = {
            "n8n_release": spec.release,
            "name": sandbox_values.searxng_name(spec.release),
            "url": sandbox_values.searxng_url(spec.release),
            "secret": sandbox_values.searxng_secret_name(spec.release),
            "manifests": sandbox_values.searxng_manifests(spec.release, namespace, version=a.searxng_version),
        }
    return out

new_deploy_id = docker_deployer.new_deploy_id
register = docker_deployer.register
get_queue = docker_deployer.get_queue


def _values_dir(cluster_id: str, release: str) -> Path:
    return RELEASES_DIR / cluster_id / release


def save_release_record(cluster: Cluster, release: str, namespace: str, topology: nt.Topology,
                        spec: values.ReleaseSpec, rendered: dict, fields: dict,
                        extra: Optional[dict] = None) -> None:
    """Persist the secret-free values and the inputs for diffing, upgrade, and adopt."""
    d = _values_dir(cluster.id, release)
    d.mkdir(parents=True, exist_ok=True)
    (d / "values.yaml").write_text(values.to_yaml(rendered), encoding="utf-8")
    safe_fields = {k: v for k, v in fields.items() if k not in ("password",)}
    (d / "release.json").write_text(json.dumps({
        "cluster_id": cluster.id, "release": release, "namespace": namespace,
        "chart": values.CHART_REPO, "chart_version": values.CHART_VERSION,
        "topology": nt.to_dict(topology), "spec": spec.__dict__, "fields": safe_fields,
        "source": "deployed", **(extra or {}),
    }, indent=2, default=str), encoding="utf-8")


def load_release_record(cluster_id: str, release: str) -> Optional[dict]:
    p = _values_dir(cluster_id, release) / "release.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def spec_from_fields(cluster: Cluster, fields: dict) -> values.ReleaseSpec:
    release = str(fields.get("instance_name") or "n8n").strip().replace(" ", "-").lower()
    host = str(fields.get("host") or "").strip() or (f"{release}{cluster.host_suffix}" if cluster.host_suffix else "")
    extra = fields.get("values_extra")
    if isinstance(extra, str) and extra.strip():
        import yaml

        extra = yaml.safe_load(extra)
    if extra is not None and not isinstance(extra, dict):
        raise ValueError("values_extra must be a YAML mapping")
    return values.ReleaseSpec(
        release=release,
        host=host,
        timezone=str(fields.get("timezone") or "UTC"),
        ingress=bool(host),
        s3_bucket=str(fields.get("s3_bucket") or ""),
        s3_region=str(fields.get("s3_region") or ""),
        s3_host=str(fields.get("s3_host") or ""),
        s3_role_arn=str(fields.get("s3_role_arn") or ""),
        s3_access_key_id=str(fields.get("s3_access_key_id") or ""),
        db_ssl_ca_secret=str(fields.get("db_ssl_ca_secret") or ""),
        persistence_size=str(fields.get("persistence_size") or "10Gi"),
        sandbox_isolation=str(fields.get("sandbox_isolation") or "privileged").strip().lower() or "privileged",
        values_extra=extra,
        n8n_telemetry=_n8n_telemetry(),
        **_otel_fields(release),
    )


def _n8n_telemetry() -> bool:
    """AGD_N8N_TELEMETRY: leave n8n diagnostics and version notifications on in deployed releases."""
    from backend.config import settings

    return bool(settings.agd_n8n_telemetry)


def _otel_fields(release: str) -> dict:
    """ReleaseSpec OTLP export fields (empty when Observe is off or unreachable from pods)."""
    from backend.modules.observability import export as otel_export

    endpoint = otel_export.export_endpoint(docker=False)
    if not endpoint:
        return {}
    return {"otel_endpoint": endpoint, "otel_instance_name": release, "otel_token": bool(otel_export.export_token())}


def plan(cluster: Cluster, fields: dict) -> dict:
    """Everything the deploy will do, without touching the cluster. Secret-free."""
    topology = nt.topology_from_form(fields, version=str(fields.get("n8n_version") or "stable").strip() or "stable")
    spec = spec_from_fields(cluster, fields)
    rendered = values.render(topology, spec, cluster)
    helm.check_release(spec.release)
    namespace = helm.check_namespace(namespace_for(cluster, spec.release))
    side = sidecars(topology, spec, cluster, namespace)
    return {
        "release": spec.release,
        "namespace": namespace,
        "host": spec.host,
        "url": f"{values.protocol_for(cluster, spec)}://{spec.host}" if spec.host else "",
        "chart": values.CHART_REPO,
        "chart_version": values.CHART_VERSION,
        "topology": nt.to_dict(topology),
        "summary": topology.summary(),
        "values": rendered,
        "values_yaml": values.to_yaml(rendered),
        "secrets": [m["metadata"]["name"] for m in _secret_shapes(topology, spec)],
        "sidecars": {
            k: {kk: vv for kk, vv in v.items() if kk != "manifests"} | (
                {"manifests": [f"{m['kind']}/{m['metadata']['name']}" for m in v["manifests"]]}
                if "manifests" in v else {})
            for k, v in side.items()
        },
    }


def _secret_shapes(topology: nt.Topology, spec: values.ReleaseSpec) -> list[dict]:
    names = values.secret_names(spec.release)
    out = [{"metadata": {"name": names["core"]}}]
    if topology.assistant.kind == "n8n-sandbox":
        sb = sandbox_values.sandbox_names(spec.release, spec.sandbox_isolation)
        out += [{"metadata": {"name": sb[k]}} for k in ("auth_secret", "tls_api_registration", "tls_api_control_client",
                                                        "tls_runner_registration", "tls_runner_control")]
    if topology.assistant.web_search == "searxng":
        out.append({"metadata": {"name": sandbox_values.searxng_secret_name(spec.release)}})
    if topology.runners:
        out.append({"metadata": {"name": names["runners"]}})
    if topology.database.kind == "external":
        out.append({"metadata": {"name": names["db"]}})
    if topology.redis.kind == "external" and topology.redis.password_ref:
        out.append({"metadata": {"name": names["redis"]}})
    if topology.binary_data == "s3" and not spec.s3_role_arn:
        out.append({"metadata": {"name": names["s3"]}})
    if spec.otel_endpoint and spec.otel_token:
        out.append({"metadata": {"name": names["otel"]}})
    return out


async def deploy(deploy_id: str, cluster: Cluster, fields: dict) -> None:
    """Full deploy: mint refs, secrets to the cluster, values file, helm upgrade --install."""
    q = get_queue(deploy_id)
    if q is None:
        logger.error("k8s deploy called without a registered queue: %s", deploy_id)
        return
    push = docker_deployer._push

    async def step(msg: str, **kw: Any) -> None:
        await push(q, "step", message=msg, **kw)

    try:
        spec = spec_from_fields(cluster, fields)
        release = spec.release
        namespace = namespace_for(cluster, release)
        side_plan = sidecars(nt.topology_from_form(fields), spec, cluster, namespace)
        total = 4 + len(side_plan) + len(side_plan)   # one deploy step and one probe step per sidecar
        n = 0

        async def stage(name: str) -> None:
            nonlocal n
            n += 1
            await push(q, "bundle_step", current=n, total=total, container_name=f"{release} ({name})")

        await stage("secrets")

        # 1. Refs: the same auto secrets as the Docker bundle, keyed by release.
        keys = auto_secret_keys(fields)
        minted = bundle_mod.mint_shared_secrets("n8n-k8s", f"{cluster.id}-{release}", fields, keys)
        refs = {
            "encryption_key": minted["encryption_key"],
            "runners_token": minted["runners_auth_token"],
            "db_password": str(fields.get("db_password_ref") or ""),
            "redis_password": str(fields.get("redis_password_ref") or ""),
            "s3_secret_access_key": str(fields.get("s3_secret_access_key_ref") or ""),
        }
        topology = nt.topology_from_form(minted, version=str(fields.get("n8n_version") or "stable").strip() or "stable")
        rendered = values.render(topology, spec, cluster)

        with kubeconfig.session(cluster) as sess:
            await step(f"Namespace {namespace}")
            await helm.ensure_namespace(sess, namespace)
            if cluster.secrets == "managed":
                manifests = k8s_secrets.manifests(topology, spec, cluster, namespace, refs)
                await helm.apply_manifests(sess, manifests)
                await step("Secrets applied: " + ", ".join(m["metadata"]["name"] for m in manifests))
            else:
                await step("Secrets are external (ESO); skipping secret writes.")

            side = sidecars(topology, spec, cluster, namespace)
            record_extra: dict[str, Any] = {}
            if "sandbox" in side:
                await stage("sandbox")
                record_extra["sandbox"] = await _deploy_sandbox(sess, side["sandbox"], cluster, namespace, minted,
                                                                 step)
            if "searxng" in side:
                await stage("searxng")
                record_extra["searxng"] = await _deploy_searxng(sess, side["searxng"], cluster, namespace,
                                                                 str(minted.get("searxng_secret") or ""), step)

            await stage("values")
            save_release_record(cluster, release, namespace, topology, spec, rendered, fields, extra=record_extra)
            await step(f"Values written to data/k8s/{cluster.id}/{release}/values.yaml")

            await stage("helm")
            await _helm_release(sess, release, namespace, values.CHART_REPO, values.CHART_VERSION, rendered, step)

            await stage("status")
            status = await helm.workloads(sess, namespace)
            for d in status["deployments"]:
                await step(f"{d['name']}: {d['ready']}/{d['desired']} ready")

            probes: dict[str, Any] = {}
            if "sandbox" in side:
                await stage("sandbox probe")
                probes["sandbox"] = await probe_sandbox(sess, release, namespace, spec.sandbox_isolation, step=step)
            if "searxng" in side:
                await stage("web search probe")
                probes["searxng"] = await probe_searxng(sess, release, namespace, step=step)

        url = f"{values.protocol_for(cluster, spec)}://{spec.host}" if spec.host else ""
        audit.record("k8s.release.deployed", cluster=cluster.id, namespace=namespace, release=release,
                     chart_version=values.CHART_VERSION, summary=topology.summary())
        await push(q, "done", bundle=True, runtime="kubernetes", cluster_id=cluster.id, namespace=namespace,
                   release=release, primary_url=url, url=url, container_id="", container_name=release,
                   template_id="n8n", topology=nt.to_dict(topology), containers=[],
                   sidecars={k: {kk: vv for kk, vv in v.items() if kk not in ("values", "manifests")}
                             for k, v in side.items()},
                   probes=probes)
    except Exception as exc:  # noqa: BLE001
        logger.exception("k8s deploy failed for %s", deploy_id)
        audit.record("k8s.release.deploy_failed", outcome="error", cluster=cluster.id, error=str(exc)[:300])
        await push(q, "error", message=f"{exc}")
    finally:
        await q.put(None)
        await asyncio.sleep(5)
        docker_deployer.release(deploy_id)


async def _helm_release(sess: kubeconfig.Session, release: str, namespace: str, chart: str, version: str,
                        rendered: dict, step: Any) -> None:
    fd, vpath = tempfile.mkstemp(prefix="agd-values-", suffix=".yaml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(values.to_yaml(rendered))
        await helm.upgrade_install(sess, release, namespace, chart, version, vpath, step=step)
    finally:
        try:
            os.unlink(vpath)
        except OSError:
            pass


async def _deploy_sandbox(sess: kubeconfig.Session, sb: dict, cluster: Cluster, namespace: str, minted: dict,
                          step: Any) -> dict:
    """The sandbox service as its own Helm release in the n8n namespace: PSA label,
    auth Secret from the minted refs, mTLS Secrets created once, then the chart."""
    names = sb["names"]
    if sb["namespace_labels"]:
        await helm.label_namespace(sess, namespace, sb["namespace_labels"])
        await step(f"Namespace {namespace} labelled pod-security enforce=privileged (DinD runners)")
    if cluster.secrets == "managed":
        refs = {k: str(minted.get(k) or "") for k in k8s_secrets.SANDBOX_REF_KEYS}
        await helm.apply_manifests(sess, [k8s_secrets.sandbox_auth_secret(sb["n8n_release"], namespace, refs)])
        await step(f"Secret {names['auth_secret']} applied")
        tls_names = [names[k] for k in ("tls_api_registration", "tls_api_control_client",
                                        "tls_runner_registration", "tls_runner_control")]
        present = [await helm.secret_exists(sess, n, namespace) for n in tls_names]
        if all(present):
            await step("mTLS Secrets present; keeping the existing CA and certificates")
        else:
            await helm.apply_manifests(sess, sandbox_tls.tls_secrets(sb["n8n_release"], namespace,
                                                                     isolation=sb["isolation"]))
            await step("mTLS Secrets created: " + ", ".join(tls_names))
    else:
        await step("Secrets are external (ESO); the sandbox auth and mTLS Secrets must already exist.")
    await step(f"helm upgrade --install {sb['release']} ({sb['chart']} {sb['chart_version']})")
    await _helm_release(sess, sb["release"], namespace, sb["chart"], sb["chart_version"], sb["values"], step)
    return {k: v for k, v in sb.items() if k not in ("values", "names", "namespace_labels")}


async def _deploy_searxng(sess: kubeconfig.Session, sx: dict, cluster: Cluster, namespace: str, secret_ref: str,
                          step: Any) -> dict:
    if cluster.secrets == "managed":
        await helm.apply_manifests(sess, [k8s_secrets.searxng_secret(sx["n8n_release"], namespace, secret_ref)])
        await step(f"Secret {sx['secret']} applied")
    await helm.apply_manifests(sess, sx["manifests"])
    await step("SearXNG applied: " + ", ".join(f"{m['kind']}/{m['metadata']['name']}" for m in sx["manifests"]))
    await helm.rollout_status(sess, "deployment", sx["name"], namespace, step=step)
    return {k: v for k, v in sx.items() if k != "manifests"}


async def probe_sandbox(sess: kubeconfig.Session, release: str, namespace: str, isolation: str = "privileged",
                        step: Any = None) -> dict:
    """Create, execute, delete one sandbox from a one-shot curl pod inside the
    namespace; the API key arrives by secretKeyRef from the auth Secret."""
    from backend.modules.docker_mgr import sandbox_probe

    names = sandbox_values.sandbox_names(release, isolation)
    env = [
        {"name": "SANDBOX_SERVICE_URL", "value": sandbox_values.sandbox_service_url(release)},
        {"name": "SANDBOX_API_KEY", "valueFrom": {"secretKeyRef": {"name": names["auth_secret"], "key": "api-keys"}}},
        {"name": "AGD_EXEC_BODY", "value": sandbox_probe.exec_body()},
    ]
    spec = sandbox_values.probe_pod_spec("probe", script=sandbox_probe.SCRIPT, env=env)
    try:
        out = await helm.run_pod(sess, f"agd-sandbox-probe-{os.urandom(3).hex()}", namespace, spec)
    except helm.ToolError as exc:
        result = {"ok": False, "error": f"probe pod failed: {str(exc)[:300]}"}
    else:
        result = sandbox_probe.parse_output(out)
    if step:
        await step("Sandbox probe: " + ("ok" if result.get("ok") else result.get("error", "failed")))
    return result


async def probe_searxng(sess: kubeconfig.Session, release: str, namespace: str, step: Any = None) -> dict:
    from backend.modules.docker_mgr import sandbox_probe

    env = [{"name": "SEARXNG_URL", "value": sandbox_values.searxng_url(release)},
           {"name": "AGD_QUERY", "value": sandbox_probe.SEARXNG_PROBE_QUERY}]
    spec = sandbox_values.probe_pod_spec("probe", script=sandbox_probe.SEARXNG_SCRIPT, env=env)
    try:
        out = await helm.run_pod(sess, f"agd-searxng-probe-{os.urandom(3).hex()}", namespace, spec)
    except helm.ToolError as exc:
        result = {"ok": False, "error": f"probe pod failed: {str(exc)[:300]}"}
    else:
        result = sandbox_probe.parse_searxng_output(out)
    if step:
        await step("Web search probe: " + ("ok" if result.get("ok") else result.get("error", "failed")))
    return result


async def run_action(deploy_id: str, cluster: Cluster, release: str, action: str, revision: int = 0) -> None:
    """rollback | uninstall, streamed like a deploy."""
    q = get_queue(deploy_id)
    if q is None:
        return
    push = docker_deployer._push

    async def step(msg: str) -> None:
        await push(q, "step", message=msg)

    namespace = namespace_for(cluster, release)
    rec = load_release_record(cluster.id, release)
    if rec and rec.get("namespace"):
        namespace = rec["namespace"]
    try:
        with kubeconfig.session(cluster) as sess:
            if action == "rollback":
                await step(f"helm rollback {release} {revision}")
                await helm.rollback(sess, release, namespace, revision, step=step)
            elif action == "uninstall":
                await step(f"helm uninstall {release} --keep-history (Secrets stay; the chart's PVCs go with the "
                           "release, the SQLite database with them)")
                await helm.uninstall(sess, release, namespace, step=step)
                await _uninstall_sidecars(sess, release, namespace, rec or {}, step)
            else:
                raise ValueError(f"unknown action {action}")
        audit.record(f"k8s.release.{action}", cluster=cluster.id, namespace=namespace, release=release,
                     revision=revision)
        await push(q, "done", bundle=True, runtime="kubernetes", cluster_id=cluster.id, namespace=namespace,
                   release=release, action=action, url="", container_id="", container_name=release, template_id="n8n")
    except Exception as exc:  # noqa: BLE001
        logger.exception("k8s %s failed for %s", action, release)
        audit.record(f"k8s.release.{action}", outcome="error", cluster=cluster.id, release=release,
                     error=str(exc)[:300])
        await push(q, "error", message=f"{exc}")
    finally:
        await q.put(None)
        await asyncio.sleep(5)
        docker_deployer.release(deploy_id)


async def _uninstall_sidecars(sess: kubeconfig.Session, release: str, namespace: str, rec: dict, step: Any) -> None:
    """The sibling sandbox release and the SearXNG workloads go with the n8n release.
    Secrets (auth, mTLS, SearXNG) stay, like the n8n ones."""
    sbx = sandbox_values.sandbox_release(release)
    known = {r.get("name") for r in await helm.list_releases(sess, namespace)}
    if rec.get("sandbox") or sbx in known:
        if sbx in known:
            await step(f"helm uninstall {sbx} --keep-history")
            await helm.uninstall(sess, sbx, namespace, step=step)
        else:
            await step(f"sandbox release {sbx} already gone")
    if rec.get("searxng"):
        selector = f"ageniusdesk.io/release={release},app.kubernetes.io/component=searxng"
        await step(f"kubectl delete deployment,service,configmap -l {selector}")
        await helm.delete_by_label(sess, "deployment,service,configmap", selector, namespace, step=step)
