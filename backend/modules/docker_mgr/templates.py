"""Deployment templates for one-click container provisioning.

Built-in templates are defined in Python with typed builders. Community
templates are JSON files dropped into /app/data/templates/ — they are
loaded fresh on every GET /templates request so new files appear without
a restart.

Community template JSON schema: see /app/data/templates/example.json
(or docs/community-template-schema.md in the source repo).
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import secrets
import string
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend import config as cfg
from backend import n8n_topology as nt
from backend.modules.observability import export as otel_export

from . import bundle as bundle_mod
from . import template_state

logger = logging.getLogger(__name__)

COMMUNITY_TEMPLATE_DIR = Path("/app/data/templates")


@dataclass
class TemplateField:
    id: str
    label: str
    type: str                  # one of FIELD_TYPES
    default: Any = ""
    placeholder: str = ""
    required: bool = True
    options: list[str] = field(default_factory=list)
    hint: str = ""
    group: str = ""            # "" = main form, "advanced" = collapsed section
    # Only shown when every listed field has that value, e.g. {"database": "external"}.
    show_when: dict = field(default_factory=dict)
    k8s_only: bool = False     # shown only when the deploy target is a Kubernetes cluster


@dataclass
class Template:
    id: str
    name: str
    description: str
    image: str
    icon: str
    category: str
    fields: list[TemplateField]
    # callable(fields_dict) -> bundle.BuildResult
    # Legacy single-container builders may still return (config, volumes); the
    # deployer normalises both shapes via bundle.normalise_build_result().
    build: Any
    documentation_url: str = ""
    post_deploy_hooks: list[str] = field(default_factory=list)
    # Set when this template is bundle-shaped (build() returns multiple
    # ContainerSpecs). None for single-container templates. The router uses
    # this to route to deployer.deploy_bundle() vs the legacy deploy() path.
    # See docs/specs/multi-container-templates-2026-05-21.md §1.
    bundle_id: str | None = None
    # Optional callable(fields) -> the auto_secrets keys that apply to this deploy.
    auto_secrets_for: Any = None
    # Auto-generated secret field names (e.g. ["db_password", "encryption_key"]).
    # Each is minted by bundle.mint_shared_secrets() if the user did not supply
    # a value, persisted under template_state namespace "bundle:<template_id>",
    # and threaded into spec configs via string substitution.
    auto_secrets: list[str] = field(default_factory=list)


def _rand_key(n: int = 32) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(n))


def _managed_labels(template_id: str, instance_name: str) -> dict:
    return {
        "ageniusdesk.managed": "true",
        "ageniusdesk.template": template_id,
        "ageniusdesk.instance": instance_name,
    }


# ── n8n ───────────────────────────────────────────────────────────────────────

def _health(test: list[str], *, interval_s: int = 5, timeout_s: int = 5, retries: int = 12,
            start_period_s: int = 0, wait_timeout_s: int = 90) -> dict:
    """ContainerSpec.healthcheck: the Docker probe plus how long the deployer waits for healthy."""
    return {"test": test, "interval_s": interval_s, "timeout_s": timeout_s, "retries": retries,
            "start_period_s": start_period_s, "wait_timeout_s": wait_timeout_s}


WEBHOOK_PATHS = ("/webhook/*", "/webhook-waiting/*", "/form/*", "/form-waiting/*", "/mcp/*")


def caddyfile(webhooks: int) -> str:
    """The chart's ingress split for a Docker bundle: production webhook paths to the
    processors, everything else (incl. /webhook-test/) to main. Streaming kept open."""
    upstreams = " ".join(f"webhook-{i}:5678" for i in range(1, webhooks + 1))
    return (
        ":80 {\n"
        f"\t@webhooks path {' '.join(WEBHOOK_PATHS)}\n"
        f"\treverse_proxy @webhooks {upstreams} {{\n\t\tflush_interval -1\n\t}}\n"
        "\treverse_proxy n8n:5678 {\n\t\tflush_interval -1\n\t}\n"
        "}\n"
    )


def _truthy(v: Any) -> bool:
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


def _falsy(v: Any) -> bool:
    return str(v or "").strip().lower() in ("0", "false", "no", "off")


def _n8n_auto_secrets(f: dict) -> list[str]:
    """The private-Postgres password is only minted when there is a private Postgres;
    the sandbox service's three secrets only when the bundle carries the sandbox."""
    keys = ["runners_auth_token", "encryption_key"]
    if str(f.get("database") or "postgres").strip().lower() == "postgres":
        keys.append("db_password")
    if str(f.get("ai_assistant") or "off").strip().lower() == "n8n-sandbox":
        keys += ["sandbox_api_key", "sandbox_runner_registration_token", "sandbox_runner_api_key"]
    if str(f.get("web_search") or "off").strip().lower() == "searxng":
        keys.append("searxng_secret")
    return keys


PUBLISH_IP_DEFAULT = "127.0.0.1"
PUBLISH_IP_ALL = "0.0.0.0"


def publish_ip_of(f: dict) -> str:
    """The host address a template publishes its ports on: the `bind` field, loopback when unset or invalid."""
    raw = str(f.get("bind") or "").strip()
    try:
        return str(ipaddress.ip_address(raw))
    except ValueError:
        return PUBLISH_IP_DEFAULT


def _port_binding(f: dict, port: int) -> list[dict]:
    return [{"HostIp": publish_ip_of(f), "HostPort": str(int(port))}]


def _bind_field() -> TemplateField:
    return TemplateField(
        id="bind", label="Bind address", type="select", default=PUBLISH_IP_DEFAULT,
        options=[PUBLISH_IP_DEFAULT, PUBLISH_IP_ALL], required=False,
        hint="127.0.0.1 publishes the port on this host only. 0.0.0.0 publishes it on every interface: "
             "needed to reach it from another machine or on a remote Docker host.")


def apply_publish_ip(config: dict, ip: str) -> None:
    """Set HostIp on every port binding of a container config that names none."""
    bindings = ((config.get("HostConfig") or {}).get("PortBindings") or {})
    for entries in bindings.values():
        for entry in entries or []:
            if isinstance(entry, dict) and not entry.get("HostIp"):
                entry["HostIp"] = ip


def _int_field(f: dict, key: str, default: int) -> int:
    try:
        v = f.get(key)
        return int(v) if v not in (None, "") else default
    except (TypeError, ValueError):
        return default


# ── n8n sandbox service (AI Assistant) ───────────────────────────────────────

SANDBOX_IMAGES = {
    "api": "n8nio/n8n-sandbox-service-api",
    "runner": "n8nio/n8n-sandbox-service-runner-dind",
    "sandbox": "n8nio/n8n-sandbox-service-sandbox",
}
SANDBOX_RUNNER_PREFIX = "sandbox-runner"
SANDBOX_POSTURE = ("Runners run privileged (Docker-in-Docker). Development and single-tenant use; "
                   "production runners need Sysbox or Firecracker on a Linux host.")


def _build_sandbox(volume_prefix: str, *, version: str, runners: int, api_key: str, reg_token: str,
                   runner_key: str, labels: dict, publish_port: int | None = None, publish_ip: str = "127.0.0.1",
                   networks: list[str] | None = None, ignore_br_netfilter: bool = True, storage_driver: str = "",
                   memory_mb: int = 512, cpu_percent: int = 100, idle_stop_after: str = "1h",
                   idle_delete_after: str = "24h") -> list[bundle_mod.ContainerSpec]:
    """The sandbox service as bundle members: `sandbox-api`, seeded by a one-shot
    mTLS bootstrap into two volumes (one per side), and `sandbox-runner-N`. Member
    names are the DNS aliases and the certificate SANs, so they are fixed strings.
    Spec: docs/specs/2026-10-03-n8n-ai-assistant-sandbox.md, section 4.3."""
    api = nt.SANDBOX_API_ALIAS
    tls_api, tls_runner = f"{volume_prefix}-tls-api", f"{volume_prefix}-tls-runner"
    api_data = f"{volume_prefix}-api-data"
    api_image = f"{SANDBOX_IMAGES['api']}:{version}"
    runners = max(1, int(runners))
    api_spec = bundle_mod.ContainerSpec(
        name=api,
        role="service",
        volumes=[tls_api, tls_runner, api_data],
        networks=list(networks or []),
        healthcheck=_health(["CMD", "wget", "-q", "-O", "/dev/null", "http://localhost:8080/healthz"],
                            start_period_s=5, wait_timeout_s=60),
        init={
            "image": api_image,
            "binds": [f"{tls_api}:/tls/api", f"{tls_runner}:/tls/runner"],
            # The init container carries no env, so the runner count rides in the command.
            "cmd": [f"NUM_RUNNERS={runners} bootstrap-mtls.sh --out-dir /tls --api-san {api} "
                    f"--control-san-prefix {SANDBOX_RUNNER_PREFIX} && chown -R sandbox-api:sandbox-api /tls/api"],
            "user": "0",
        },
        config={
            "Image": api_image,
            "Env": [
                f"SANDBOX_API_KEYS={api_key}",
                f"SANDBOX_API_RUNNER_REGISTRATION_TOKEN={reg_token}",
                f"SANDBOX_API_RUNNER_API_KEY={runner_key}",
                "SANDBOX_API_GRPC_TLS_CERT_FILE=/tls/grpc-server.crt",
                "SANDBOX_API_GRPC_TLS_KEY_FILE=/tls/grpc-server.key",
                "SANDBOX_API_GRPC_TLS_CLIENT_CA_FILE=/tls/ca.crt",
                "SANDBOX_API_RUNNER_CONTROL_GRPC_TLS_CA_FILE=/tls/ca.crt",
                "SANDBOX_API_RUNNER_CONTROL_GRPC_TLS_CERT_FILE=/tls/control-grpc-api-client.crt",
                "SANDBOX_API_RUNNER_CONTROL_GRPC_TLS_KEY_FILE=/tls/control-grpc-api-client.key",
                f"SANDBOX_API_IDLE_STOP_AFTER={idle_stop_after}",
                f"SANDBOX_API_IDLE_DELETE_AFTER={idle_delete_after}",
            ],
            "Labels": labels,
            "HostConfig": {
                "Binds": [f"{tls_api}:/tls:ro", f"{api_data}:/var/lib/n8n-sandbox-api"],
                "RestartPolicy": {"Name": "unless-stopped"},
            },
        },
    )
    if publish_port:
        api_spec.role = "primary"
        api_spec.expose_port = int(publish_port)
        api_spec.config["HostConfig"]["PortBindings"] = {
            "8080/tcp": [{"HostIp": publish_ip, "HostPort": str(int(publish_port))}],
        }
    specs = [api_spec]
    for i in range(1, runners + 1):
        name = f"{SANDBOX_RUNNER_PREFIX}-{i}"
        env = [
            f"SANDBOX_RUNNER_API_KEYS={runner_key}",
            f"SANDBOX_RUNNER_REGISTRATION_TOKEN={reg_token}",
            f"SANDBOX_RUNNER_DOCKER_SANDBOX_IMAGE={SANDBOX_IMAGES['sandbox']}:{version}",
            f"SANDBOX_RUNNER_API_GRPC_ADDR={api}:9090",
            f"SANDBOX_RUNNER_REGISTRATION_GRPC_SERVER_NAME={api}",
            f"SANDBOX_RUNNER_HTTP_BASE_URL=https://{name}:8080",
            "SANDBOX_RUNNER_CONTROL_GRPC_LISTEN_ADDR=:9091",
            f"SANDBOX_RUNNER_CONTROL_GRPC_ADVERTISE_ADDR={name}:9091",
            f"SANDBOX_RUNNER_ID={name}",
            "SANDBOX_RUNNER_REGISTRATION_GRPC_CA_FILE=/tls/ca.crt",
            "SANDBOX_RUNNER_REGISTRATION_GRPC_CERT_FILE=/tls/grpc-client.crt",
            "SANDBOX_RUNNER_REGISTRATION_GRPC_KEY_FILE=/tls/grpc-client.key",
            "SANDBOX_RUNNER_CONTROL_GRPC_TLS_CERT_FILE=/tls/control-grpc-server.crt",
            "SANDBOX_RUNNER_CONTROL_GRPC_TLS_KEY_FILE=/tls/control-grpc-server.key",
            "SANDBOX_RUNNER_CONTROL_GRPC_TLS_CLIENT_CA_FILE=/tls/ca.crt",
            f"SANDBOX_RUNNER_DEFAULT_MEMORY_MB={int(memory_mb)}",
            f"SANDBOX_RUNNER_DEFAULT_CPU_PERCENT={int(cpu_percent)}",
        ]
        if ignore_br_netfilter:
            env.append("DOCKER_IGNORE_BR_NETFILTER_ERROR=1")
        if storage_driver:
            env.append(f"SANDBOX_RUNNER_DOCKER_STORAGE_DRIVER={storage_driver}")
        data = f"{volume_prefix}-{name}"
        specs.append(bundle_mod.ContainerSpec(
            name=name,
            role="service",
            depends_on=[api],
            volumes=[data],
            # The first start pulls the sandbox image inside the inner dockerd.
            healthcheck=_health(["CMD", "wget", "-q", "-O", "/dev/null", "--no-check-certificate",
                                 "https://localhost:8080/readyz"], start_period_s=20, wait_timeout_s=180),
            config={
                "Image": f"{SANDBOX_IMAGES['runner']}:{version}",
                "Env": env,
                "Labels": labels,
                "HostConfig": {
                    "Privileged": True,
                    "ExtraHosts": ["host.docker.internal:host-gateway"],
                    "Binds": [f"{tls_runner}:/tls:ro", f"{data}:/var/sandboxes"],
                    "RestartPolicy": {"Name": "unless-stopped"},
                },
            },
        ))
    return specs


def _sandbox_knob_fields(show_when: dict | None = None) -> list[TemplateField]:
    """Runner and API tuning shared by the standalone tile and the n8n template."""
    sw = dict(show_when or {})
    return [
        TemplateField(id="sandbox_ignore_br_netfilter", label="Ignore missing br_netfilter", type="select",
                      default="true", options=["true", "false"], required=False, group="advanced", show_when=sw,
                      hint="Lets the runner's inner dockerd start on hosts without the br_netfilter module "
                           "(rootless Podman). Harmless where it is loaded; set false on production Linux hosts."),
        TemplateField(id="sandbox_storage_driver", label="Inner Docker storage driver", type="text", default="",
                      placeholder="vfs", required=False, group="advanced", show_when=sw,
                      hint="Empty for dockerd's default; vfs where nested overlayfs fails."),
        TemplateField(id="sandbox_memory_mb", label="Sandbox memory (MB)", type="number", default=512,
                      placeholder="512", required=False, group="advanced", show_when=sw),
        TemplateField(id="sandbox_cpu_percent", label="Sandbox CPU (% of one core)", type="number", default=100,
                      placeholder="100", required=False, group="advanced", show_when=sw),
        TemplateField(id="sandbox_idle_stop_after", label="Stop idle sandboxes after", type="text", default="1h",
                      placeholder="1h", required=False, group="advanced", show_when=sw),
        TemplateField(id="sandbox_idle_delete_after", label="Delete idle sandboxes after", type="text",
                      default="24h", placeholder="24h", required=False, group="advanced", show_when=sw),
    ]


def _sandbox_knobs(f: dict) -> dict:
    return {
        "ignore_br_netfilter": not _falsy(f.get("sandbox_ignore_br_netfilter", "true")),
        "storage_driver": str(f.get("sandbox_storage_driver") or "").strip(),
        "memory_mb": _int_field(f, "sandbox_memory_mb", 512),
        "cpu_percent": _int_field(f, "sandbox_cpu_percent", 100),
        "idle_stop_after": str(f.get("sandbox_idle_stop_after") or "1h").strip() or "1h",
        "idle_delete_after": str(f.get("sandbox_idle_delete_after") or "24h").strip() or "24h",
    }


SEARXNG_IMAGE = "searxng/searxng"
# SearXNG answers n8n's /search?format=json only when the json format is enabled;
# the image has no env switch for it, so a one-shot init writes the settings file.
SEARXNG_SETTINGS = """use_default_settings: true
server:
  limiter: false
  image_proxy: false
search:
  formats: [html, json]
"""


def _build_searxng(volume_prefix: str, *, version: str, secret: str, labels: dict,
                   networks: list[str] | None = None) -> bundle_mod.ContainerSpec:
    """Assistant web search as a bundle member named `searxng` (the DNS alias n8n uses).
    Spec: docs/specs/2026-10-03-n8n-ai-assistant-sandbox.md, section 4.9."""
    image = f"{SEARXNG_IMAGE}:{version}"
    config_vol, cache_vol = f"{volume_prefix}-searxng-config", f"{volume_prefix}-searxng-cache"
    return bundle_mod.ContainerSpec(
        name=nt.SEARXNG_ALIAS,
        role="service",
        volumes=[config_vol, cache_vol],
        networks=list(networks or []),
        healthcheck=_health(["CMD", "wget", "-q", "-O", "/dev/null", "http://localhost:8080/healthz"],
                            start_period_s=5, wait_timeout_s=60),
        init={
            "image": image,
            "binds": [f"{config_vol}:/etc/searxng"],
            "cmd": [f"[ -f /etc/searxng/settings.yml ] || "
                    f"printf '%s' '{SEARXNG_SETTINGS}' > /etc/searxng/settings.yml"],
            "user": "0",
        },
        config={
            "Image": image,
            "Env": [
                f"SEARXNG_SECRET={secret}",
                f"SEARXNG_BASE_URL={nt.SEARXNG_URL}/",
            ],
            "Labels": labels,
            "HostConfig": {
                "Binds": [f"{config_vol}:/etc/searxng", f"{cache_vol}:/var/cache/searxng"],
                "RestartPolicy": {"Name": "unless-stopped"},
            },
        },
    )


def _web_search_fields(show_when_bundled: dict | None = None) -> list[TemplateField]:
    """SearXNG version field shared by both tiles."""
    return [
        TemplateField(id="searxng_version", label="SearXNG version", type="text", default=nt.SEARXNG_VERSION,
                      placeholder=nt.SEARXNG_VERSION, required=False, group="advanced",
                      show_when=dict(show_when_bundled or {"web_search": "searxng"}),
                      hint="searxng/searxng image tag."),
    ]


def _sandbox_auto_secrets(f: dict) -> list[str]:
    keys = ["api_key", "runner_registration_token", "runner_api_key"]
    if str(f.get("web_search") or "off").strip().lower() == "searxng":
        keys.append("searxng_secret")
    return keys


def _build_n8n_sandbox(f: dict) -> list[bundle_mod.ContainerSpec]:
    """Standalone sandbox service: the API is the primary and publishes a host port."""
    instance_name = f["instance_name"].strip().replace(" ", "-").lower()
    version = str(f.get("sandbox_version") or nt.SANDBOX_SERVICE_VERSION).strip() or nt.SANDBOX_SERVICE_VERSION
    networks = [n.strip() for n in str(f.get("join_networks") or "").split(",") if n.strip()]
    labels = _managed_labels("n8n-sandbox", instance_name)
    specs = _build_sandbox(
        f"agd-n8n-sandbox-{instance_name}",
        version=version,
        runners=_int_field(f, "sandbox_runners", 1),
        # Minted into the store by the bundle deployer (auto_secrets) before build().
        api_key=cfg.resolve_ref(f.get("api_key") or _rand_key()),
        reg_token=cfg.resolve_ref(f.get("runner_registration_token") or _rand_key()),
        runner_key=cfg.resolve_ref(f.get("runner_api_key") or _rand_key()),
        labels=labels,
        publish_port=int(f["port"]),
        publish_ip=publish_ip_of(f),
        networks=networks,
        **_sandbox_knobs(f),
    )
    if str(f.get("web_search") or "off").strip().lower() == "searxng":
        specs.append(_build_searxng(
            f"agd-n8n-sandbox-{instance_name}",
            version=str(f.get("searxng_version") or nt.SEARXNG_VERSION).strip() or nt.SEARXNG_VERSION,
            secret=cfg.resolve_ref(f.get("searxng_secret") or _rand_key()),
            labels=labels,
            networks=networks,
        ))
    return specs


N8N_SANDBOX = Template(
    id="n8n-sandbox",
    name="n8n Sandbox Service",
    description="Code sandbox for the n8n AI Assistant (n8n-sandbox-service): an API plus Docker-in-Docker "
                "runners. " + SANDBOX_POSTURE,
    image=f"{SANDBOX_IMAGES['api']}:{nt.SANDBOX_SERVICE_VERSION}",
    icon="🧪",
    category="ai",
    documentation_url="https://github.com/n8n-io/n8n-sandbox-service",
    fields=[
        TemplateField(id="instance_name", label="Instance name", type="text",
                      default="sandbox-1", placeholder="sandbox-1",
                      hint="Used for the container names and data volumes."),
        TemplateField(id="port", label="Host port", type="number", default=8088, placeholder="8088",
                      hint="Port for the sandbox API on this host. 8080 is often taken."),
        TemplateField(id="bind", label="Bind address", type="select", default="127.0.0.1",
                      options=["127.0.0.1", "0.0.0.0"], required=False,
                      hint="Loopback keeps the admin API off the LAN; containers on this host reach it "
                           "through 'Join networks' instead."),
        TemplateField(id="sandbox_runners", label="Runners", type="number", default=1, placeholder="1",
                      required=False, hint="Each runner is a privileged Docker-in-Docker container."),
        TemplateField(id="sandbox_version", label="Sandbox service version", type="text",
                      default=nt.SANDBOX_SERVICE_VERSION, placeholder=nt.SANDBOX_SERVICE_VERSION, required=False,
                      hint="One tag for the API, the runners and the sandbox image."),
        TemplateField(id="web_search", label="Assistant web search", type="select", default="off",
                      options=["off", "searxng"], required=False,
                      hint="searxng adds a SearXNG member (open source metasearch, no API key) that the "
                           "instance reaches as http://searxng:8080 on the joined networks."),
        TemplateField(id="join_networks", label="Join networks", type="text", default="",
                      placeholder="workflow-lab_default", required=False, group="advanced",
                      hint="Comma-separated existing Docker networks the API (and SearXNG) also join; "
                           "containers there reach them as http://sandbox-api:8080 and http://searxng:8080."),
        *_web_search_fields(),
        *_sandbox_knob_fields(),
    ],
    build=_build_n8n_sandbox,
    bundle_id="n8n-sandbox",
    auto_secrets=["api_key", "runner_registration_token", "runner_api_key"],
    auto_secrets_for=_sandbox_auto_secrets,
    post_deploy_hooks=["agd:sandbox_probe"],
)


def _build_n8n(f: dict) -> list[bundle_mod.ContainerSpec]:
    """Build n8n as a two-container bundle: the n8n main container running task
    runners in EXTERNAL mode, plus the `n8nio/runners` sidecar that ships the JS
    and Python runners.

    Why a bundle and not a single container: the stock `n8nio/n8n` image has no
    Python 3, so the in-process Python runner can't start and Python Code nodes
    fail. External mode moves all Code-node execution (JS + Python) into the
    runners sidecar, which is n8n's recommended production posture AND gives
    Python Code nodes a real interpreter. The two share a per-bundle network
    (the sidecar reaches the broker at http://n8n:5679 via the "n8n" alias) and
    a minted auth token.
    """
    instance_name = f["instance_name"].strip().replace(" ", "-").lower()
    port = int(f["port"])
    volume_name = f"agd-n8n-{instance_name}"
    cfg_volume = f"agd-n8n-{instance_name}-runnercfg"
    # One tag drives BOTH images. n8n requires the runners image version to
    # match the n8n version; using the same string guarantees it (they are
    # published in lockstep on Docker Hub).
    version = str(f.get("n8n_version") or "latest").strip() or "latest"

    # Encryption-key durability:
    # n8n stores credentials encrypted on the data volume with N8N_ENCRYPTION_KEY.
    # If a fresh key is generated on every redeploy, the existing volume's
    # encrypted credentials become unreadable and the container crash-loops with
    # "Mismatching encryption keys". Persist the key per instance outside the
    # volume so redeploys reuse it.
    # Since 2026-09-07 the deployer hands these in as $refs into the secrets
    # store (bundle.mint_shared_secrets); the template_state fallback is the
    # pre-store path for direct calls and is never written for a $ref.
    persisted = template_state.load("n8n", instance_name)
    encryption_ref = f.get("encryption_key") or persisted.get("encryption_key") or _rand_key()
    encryption_key = cfg.resolve_ref(encryption_ref)
    if not encryption_ref.startswith("$") and persisted.get("encryption_key") != encryption_ref:
        template_state.update_field("n8n", instance_name, "encryption_key", encryption_ref)

    # Storage backend. Postgres is the default: SQLite cannot run queue mode and
    # serialises writes. "sqlite" stays selectable for throwaway instances.
    # The form is parsed once, into the same Topology the Kubernetes path uses.
    topology = nt.topology_from_form(f, version=version)
    workers = topology.workers
    database, redis = topology.database, topology.redis
    database_mode = {"private": "postgres", "sqlite": "sqlite", "external": "external"}[database.kind]
    private_pg = database.kind == "private"
    private_redis = redis.kind == "private"

    if database_mode == "external":
        db_host, db_port, db_name, db_user = database.host, database.port, database.name, database.user
        db_password = cfg.resolve_ref(str(f.get("db_password_ref") or ""))
    else:
        db_host, db_port, db_name, db_user = "postgres", 5432, "n8n", "n8n"
        # Same durability rule as the encryption key: a fresh password on redeploy
        # would leave the existing pgdata volume unreadable.
        db_password_ref = f.get("db_password") or persisted.get("db_password") or _rand_key()
        db_password = cfg.resolve_ref(db_password_ref)
        if private_pg and not db_password_ref.startswith("$") and persisted.get("db_password") != db_password_ref:
            template_state.update_field("n8n", instance_name, "db_password", db_password_ref)

    if redis.kind == "external":
        redis_host, redis_port = redis.host, redis.port
        redis_password = cfg.resolve_ref(str(f.get("redis_password_ref") or ""))
    else:
        redis_host, redis_port, redis_password = "redis", 6379, ""

    # Shared secret the runners sidecar uses to authenticate to the n8n broker.
    # Minted + persisted by the bundle deployer via the template's auto_secrets
    # (namespace "bundle:n8n") before build() runs; _rand_key() is only a
    # belt-and-suspenders fallback for a direct unit-test call.
    auth_token = cfg.resolve_ref(f.get("runners_auth_token") or _rand_key())

    # Postgres major: new instances get 18; an instance that already has a
    # data volume keeps the major it was created with (16 before 2026-09-07).
    pg_image = persisted.get("pg_image")
    if private_pg and not pg_image:
        pg_image = "postgres:16" if persisted.get("db_password") else "postgres:18"
        template_state.update_field("n8n", instance_name, "pg_image", pg_image)

    # AI Assistant sandbox. The bundled kind's three secrets are minted by the
    # deployer (auto_secrets) before build(); external and daytona keys are the
    # operator's $refs. Spec 2026-10-03, section 4.2.
    assistant = topology.assistant
    sandbox_key = sandbox_reg_token = sandbox_runner_key = ""
    if assistant.kind == "n8n-sandbox":
        sandbox_key = cfg.resolve_ref(f.get("sandbox_api_key") or _rand_key())
        sandbox_reg_token = cfg.resolve_ref(f.get("sandbox_runner_registration_token") or _rand_key())
        sandbox_runner_key = cfg.resolve_ref(f.get("sandbox_runner_api_key") or _rand_key())
    elif assistant.kind == "external" and assistant.api_key_ref:
        sandbox_key = cfg.resolve_ref(assistant.api_key_ref)
    daytona_key = cfg.resolve_ref(assistant.daytona_api_key_ref) if assistant.daytona_api_key_ref else ""
    model_key = cfg.resolve_ref(assistant.model_api_key_ref) if assistant.model_api_key_ref else ""
    brave_key = cfg.resolve_ref(assistant.brave_api_key_ref) if assistant.brave_api_key_ref else ""

    ctx = nt.EnvContext(
        encryption_key=encryption_key,
        basic_auth_user=f["username"],
        basic_auth_password=f["password"],
        timezone=f["timezone"],
        webhook_url=f.get("webhook_url") or "",
        db_host=db_host,
        db_port=db_port,
        db_name=db_name,
        db_user=db_user,
        db_password=db_password,
        redis_host=redis_host,
        redis_port=redis_port,
        redis_password=redis_password,
        runners_token=auth_token,
        runners_config_path="/config/n8n-task-runners.json",
        n8n_telemetry=cfg.settings.agd_n8n_telemetry,
        # Auto-instrument: export OTLP to Observe (no-op when off or AGD_PUBLIC_URL unset).
        otel_endpoint=otel_export.export_endpoint(docker=True),
        otel_token=otel_export.export_token(),
        otel_instance_name=instance_name,
        sandbox_api_key=sandbox_key,
        daytona_api_key=daytona_key,
        ai_model_api_key=model_key,
        brave_api_key=brave_key,
    )
    labels = _managed_labels("n8n", instance_name)

    n8n_spec = bundle_mod.ContainerSpec(
        name="n8n",
        role="primary",
        expose_port=port,
        volumes=[volume_name],
        healthcheck=_health(["CMD-SHELL", "wget --spider -q http://localhost:5678/healthz || exit 1"],
                            start_period_s=20, wait_timeout_s=300),
        config={
            "Image": f"n8nio/n8n:{version}",
            "Env": nt.env_for(topology, "main", ctx),
            "Labels": labels,
            "HostConfig": {
                "PortBindings": {"5678/tcp": _port_binding(f, port)},
                "Binds": [f"{volume_name}:/home/node/.n8n"],
                "RestartPolicy": {"Name": "unless-stopped"},
            },
        },
    )

    # The runners launcher hard-pins Python stdlib access to "" in its stock
    # /etc/n8n-task-runners.json (an env-override that beats any container env
    # var), so a plain env var can't open the standard library. We seed a
    # PATCHED copy into a small config volume — derived from the image's OWN
    # stock config at deploy time (sed, with a cp fallback) so it stays correct
    # across runner versions — and point the launcher at it via
    # N8N_RUNNERS_CONFIG_PATH. Result: `import json/datetime/re/hashlib/...`
    # works in Python Code nodes. Third-party (pip) modules still require baking
    # into a custom image, so N8N_RUNNERS_EXTERNAL_ALLOW stays locked.
    seed_cmd = (
        "sed 's/\"N8N_RUNNERS_STDLIB_ALLOW\"[[:space:]]*:[[:space:]]*\"\"/"
        "\"N8N_RUNNERS_STDLIB_ALLOW\": \"*\"/' /etc/n8n-task-runners.json "
        "> /config/n8n-task-runners.json "
        "|| cp /etc/n8n-task-runners.json /config/n8n-task-runners.json"
    )

    def runners_for(broker: str, name: str, depends: list[str], seed: bool) -> bundle_mod.ContainerSpec:
        """One n8nio/runners sidecar per n8n process, bound to that process's broker."""
        return bundle_mod.ContainerSpec(
            name=name,
            role="service",
            depends_on=depends,
            volumes=[cfg_volume] if seed else [],
            init={
                "image": f"n8nio/runners:{version}",
                "binds": [f"{cfg_volume}:/config"],
                "cmd": [seed_cmd],
                # Write as root: the fresh -runnercfg volume is root-owned and the
                # runners image runs as a non-root user (would hit Permission denied).
                "user": "0",
            } if seed else None,
            config={
                "Image": f"n8nio/runners:{version}",
                "Env": nt.env_for(topology, "runners", nt.EnvContext(
                    runners_token=auth_token, broker_uri=broker,
                    runners_config_path="/config/n8n-task-runners.json",
                )),
                "Labels": labels,
                "HostConfig": {
                    "Binds": [f"{cfg_volume}:/config"],
                    "RestartPolicy": {"Name": "unless-stopped"},
                },
            },
        )

    # "n8n" resolves to the main container over the bundle network.
    specs = [n8n_spec, runners_for("http://n8n:5679", "runners", ["n8n"], seed=True)]

    # ── Postgres ─────────────────────────────────────────────────────────────
    # n8n on SQLite cannot run queue mode and serialises every write, which is
    # the wall self-hosted instances hit first. Postgres is the default here.
    if private_pg:
        pg_volume = f"agd-n8n-{instance_name}-pgdata"
        specs.append(bundle_mod.ContainerSpec(
            name="postgres",
            role="service",
            volumes=[pg_volume],
            healthcheck=_health(["CMD-SHELL", f"pg_isready -U {db_user} -d {db_name} -h localhost"]),
            config={
                "Image": pg_image,
                "Env": [
                    f"POSTGRES_DB={db_name}",
                    f"POSTGRES_USER={db_user}",
                    f"POSTGRES_PASSWORD={db_password}",
                    # Pinned so the bind path stays valid across Postgres majors.
                    "PGDATA=/var/lib/postgresql/data",
                ],
                "Labels": labels,
                "HostConfig": {
                    # Never published. n8n reaches it by bundle alias.
                    "Binds": [f"{pg_volume}:/var/lib/postgresql/data"],
                    "RestartPolicy": {"Name": "unless-stopped"},
                },
            },
        ))
        n8n_spec.depends_on = ["postgres"]

    # ── Queue mode ───────────────────────────────────────────────────────────
    # workers > 0 turns on queue mode, which needs Redis for the job queue and
    # Postgres for shared state. Each worker runs the same image with `worker`
    # and gets its own runners sidecar (a Code node that lands on a worker
    # needs a runner attached to THAT worker's broker).
    if private_redis:
        redis_volume = f"agd-n8n-{instance_name}-redis"
        specs.append(bundle_mod.ContainerSpec(
            name="redis",
            role="service",
            volumes=[redis_volume],
            healthcheck=_health(["CMD", "redis-cli", "ping"]),
            config={
                "Image": "redis:7-alpine",
                "Labels": labels,
                "HostConfig": {
                    "Binds": [f"{redis_volume}:/data"],
                    "RestartPolicy": {"Name": "unless-stopped"},
                },
            },
        ))
        n8n_spec.depends_on = (["postgres"] if private_pg else []) + ["redis"]
    if workers > 0:
        worker_env = nt.env_for(topology, "worker", ctx)
        for i in range(1, workers + 1):
            worker = f"worker-{i}"
            specs.append(bundle_mod.ContainerSpec(
                name=worker,
                role="service",
                depends_on=["n8n"] + (["redis"] if private_redis else []),
                healthcheck=_health(["CMD-SHELL", "wget --spider -q http://localhost:5678/healthz || exit 1"],
                                    start_period_s=20, wait_timeout_s=120),
                config={
                    "Image": f"n8nio/n8n:{version}",
                    "Cmd": nt.worker_command(topology),
                    # Same DB, encryption key, and queue config as main; a
                    # mismatched encryption key silently fails to decrypt
                    # credentials at execution time.
                    "Env": list(worker_env),
                    "Labels": labels,
                    "HostConfig": {"RestartPolicy": {"Name": "unless-stopped"}},
                },
            ))
            specs.append(runners_for(f"http://{worker}:5679", f"runners-{worker}", [worker, "runners"], seed=False))

    # ── Webhook processors + proxy ───────────────────────────────────────────
    # A bundle publishes one host port, so the split the chart does at the
    # ingress needs a proxy role: Caddy takes the port, main and webhook-N stay
    # on the bundle network. webhook_processors = 0 leaves today's bundle as is.
    if topology.webhook_processors > 0:
        webhook_env = nt.env_for(topology, "webhook", ctx)
        webhooks = [f"webhook-{i}" for i in range(1, topology.webhook_processors + 1)]
        for name in webhooks:
            specs.append(bundle_mod.ContainerSpec(
                name=name,
                role="service",
                depends_on=["n8n"] + (["redis"] if private_redis else []),
                healthcheck=_health(["CMD-SHELL", "wget --spider -q http://localhost:5678/healthz || exit 1"],
                                    start_period_s=20, wait_timeout_s=120),
                config={
                    "Image": f"n8nio/n8n:{version}",
                    "Cmd": ["webhook"],
                    "Env": list(webhook_env),
                    "Labels": labels,
                    "HostConfig": {"RestartPolicy": {"Name": "unless-stopped"}},
                },
            ))
        caddy_volume = f"agd-n8n-{instance_name}-caddy"
        specs.append(bundle_mod.ContainerSpec(
            name="proxy",
            role="primary",
            expose_port=port,
            volumes=[caddy_volume],
            depends_on=["n8n"] + webhooks,
            healthcheck=_health(["CMD-SHELL", "wget --spider -q http://localhost:80/healthz || exit 1"],
                                start_period_s=5, wait_timeout_s=120),
            init={
                "image": "caddy:2-alpine",
                "binds": [f"{caddy_volume}:/config"],
                "cmd": [f"printf '%s' '{caddyfile(len(webhooks))}' > /config/Caddyfile"],
            },
            config={
                "Image": "caddy:2-alpine",
                "Cmd": ["caddy", "run", "--config", "/config/Caddyfile", "--adapter", "caddyfile"],
                "Labels": labels,
                "HostConfig": {
                    "PortBindings": {"80/tcp": _port_binding(f, port)},
                    "Binds": [f"{caddy_volume}:/config"],
                    "RestartPolicy": {"Name": "unless-stopped"},
                },
            },
        ))
        n8n_spec.role = "service"
        n8n_spec.expose_port = None
        n8n_spec.config["HostConfig"].pop("PortBindings", None)

    # ── AI Assistant sandbox ─────────────────────────────────────────────────
    # n8n does not depend on the sandbox: the Assistant uses it lazily, and a
    # slow first runner start must not hold the instance. Health shows it.
    if assistant.kind == "n8n-sandbox":
        specs += _build_sandbox(
            f"agd-n8n-{instance_name}-sandbox",
            version=assistant.version,
            runners=assistant.runners,
            api_key=sandbox_key,
            reg_token=sandbox_reg_token,
            runner_key=sandbox_runner_key,
            labels=labels,
            **_sandbox_knobs(f),
        )
    if assistant.web_search == "searxng":
        specs.append(_build_searxng(
            f"agd-n8n-{instance_name}",
            version=assistant.searxng_version,
            secret=cfg.resolve_ref(f.get("searxng_secret") or _rand_key()),
            labels=labels,
        ))

    return specs


N8N = Template(
    id="n8n",
    name="n8n",
    description="Self-hosted workflow automation with basic auth and persistent storage.",
    image="n8nio/n8n:latest",
    icon="⚡",
    category="automation",
    fields=[
        TemplateField(id="instance_name", label="Instance name", type="text",
                      default="n8n-1", placeholder="n8n-1",
                      hint="Used for the container name and data volume."),
        TemplateField(id="port", label="Host port", type="number",
                      default=5678, placeholder="5678",
                      hint="Port on the host machine. Must not be in use."),
        _bind_field(),
        TemplateField(id="username", label="Admin username", type="text",
                      default="admin", placeholder="admin"),
        TemplateField(id="password", label="Admin password", type="password",
                      default="", placeholder="••••••••",
                      hint="Min 8 characters."),
        TemplateField(id="timezone", label="Timezone", type="text",
                      default="America/New_York", placeholder="America/New_York"),
        TemplateField(id="webhook_url", label="Webhook URL (optional)", type="text",
                      default="", placeholder="https://n8n.example.com", required=False,
                      hint="Public-facing URL for incoming webhooks."),
        TemplateField(id="n8n_version", label="n8n version", type="text",
                      default="latest", placeholder="latest", required=False,
                      hint="Image tag for BOTH n8n and its runners sidecar "
                           "(pinned together so their versions match). "
                           "e.g. 'latest' or '2.25.6'."),
        TemplateField(id="database", label="Database", type="select",
                      default="postgres", options=["postgres", "sqlite", "external"],
                      required=False,
                      hint="postgres adds a private postgres:18 container; external "
                           "points n8n at a Postgres you run (RDS, a shared server). "
                           "SQLite serialises writes and cannot run queue mode."),
        TemplateField(id="db_host", label="Postgres host", type="text", default="",
                      placeholder="db.internal", required=False, group="database",
                      show_when={"database": "external"}),
        TemplateField(id="db_port", label="Postgres port", type="number", default=5432,
                      placeholder="5432", required=False, group="database", show_when={"database": "external"}),
        TemplateField(id="db_name", label="Database name", type="text", default="n8n",
                      placeholder="n8n", required=False, group="database", show_when={"database": "external"}),
        TemplateField(id="db_user", label="Database user", type="text", default="n8n",
                      placeholder="n8n", required=False, group="database", show_when={"database": "external"}),
        TemplateField(id="db_password_ref", label="Database password", type="secret", default="",
                      required=False, group="database", show_when={"database": "external"},
                      hint="Stored in the secrets store; the container only ever sees the $ref."),
        TemplateField(id="db_schema", label="Schema", type="text", default="public",
                      placeholder="public", required=False, group="database", show_when={"database": "external"},
                      hint="One Postgres can serve several instances, one schema each."),
        TemplateField(id="db_ssl", label="SSL", type="select", default="false", options=["false", "true"],
                      required=False, group="database", show_when={"database": "external"}),
        TemplateField(id="db_ssl_reject_unauthorized", label="Verify server certificate", type="select",
                      default="true", options=["true", "false"], required=False, group="database",
                      show_when={"database": "external"}),
        TemplateField(id="workers", label="Queue workers", type="number",
                      default=0, placeholder="0", required=False,
                      hint="0 runs n8n single-process. 1 or more turns on "
                           "queue mode, adding Redis and that many worker "
                           "containers, each with its own runners sidecar. "
                           "Requires Postgres."),
        TemplateField(id="redis", label="Redis (queue mode)", type="select", default="private",
                      options=["private", "external"], required=False,
                      hint="Only used when workers > 0. external points at a Redis you run (ElastiCache, shared)."),
        TemplateField(id="redis_host", label="Redis host", type="text", default="", placeholder="cache.internal",
                      required=False, group="redis", show_when={"redis": "external"}),
        TemplateField(id="redis_port", label="Redis port", type="number", default=6379, placeholder="6379",
                      required=False, group="redis", show_when={"redis": "external"}),
        TemplateField(id="redis_password_ref", label="Redis password", type="secret", default="",
                      required=False, group="redis", show_when={"redis": "external"}),
        TemplateField(id="redis_prefix", label="Key prefix", type="text", default="", placeholder="client-a",
                      required=False, group="redis", show_when={"redis": "external"},
                      hint="Lets several instances share one Redis."),
        TemplateField(id="redis_tls", label="TLS", type="select", default="false", options=["false", "true"],
                      required=False, group="redis", show_when={"redis": "external"}),
        TemplateField(id="webhook_processors", label="Webhook processors", type="number",
                      default=0, placeholder="0", required=False, group="advanced",
                      hint="Queue mode only. Dedicated n8n processes for production webhooks behind a "
                           "Caddy proxy on the host port (/webhook, /form, /mcp); main keeps the UI and "
                           "test webhooks."),
        TemplateField(id="worker_concurrency", label="Worker concurrency", type="number",
                      default=10, placeholder="10", required=False, group="advanced",
                      hint="Executions each worker runs at once (n8n default 10)."),
        TemplateField(id="execution_timeout", label="Execution timeout (s)", type="number",
                      default=-1, placeholder="-1", required=False, group="advanced",
                      hint="-1 disables the timeout. Workflows may lower it, never raise it above 3600."),
        TemplateField(id="save_on_success", label="Save successful executions", type="select",
                      default="all", options=["all", "none"], required=False, group="advanced"),
        TemplateField(id="save_on_error", label="Save failed executions", type="select",
                      default="all", options=["all", "none"], required=False, group="advanced"),
        TemplateField(id="save_on_progress", label="Save execution progress", type="select",
                      default="false", options=["false", "true"], required=False, group="advanced",
                      hint="Writes every node's output as it runs. Costs database throughput."),
        TemplateField(id="prune_max_age_hours", label="Prune executions older than (hours)", type="number",
                      default=336, placeholder="336", required=False, group="advanced"),
        TemplateField(id="prune_max_count", label="Keep at most (executions)", type="number",
                      default=10000, placeholder="10000", required=False, group="advanced"),
        TemplateField(id="concurrency_limit", label="Production concurrency limit", type="number",
                      default=-1, placeholder="-1", required=False, group="advanced",
                      hint="Max concurrent production executions per n8n process. -1 = unlimited."),
        TemplateField(id="ai_assistant", label="AI Assistant sandbox", type="select", default="off",
                      options=["off", "n8n-sandbox", "external", "daytona"], required=False, group="assistant",
                      hint="Where the n8n Assistant runs code. n8n-sandbox adds the sandbox service to this "
                           "bundle (privileged Docker-in-Docker runners); external points at a sandbox service "
                           "you run; daytona uses Daytona Cloud. The model is connected in the n8n UI unless "
                           "set under Advanced."),
        TemplateField(id="sandbox_runners", label="Sandbox runners", type="number", default=1, placeholder="1",
                      required=False, group="assistant", show_when={"ai_assistant": "n8n-sandbox"}),
        TemplateField(id="sandbox_version", label="Sandbox service version", type="text",
                      default=nt.SANDBOX_SERVICE_VERSION, placeholder=nt.SANDBOX_SERVICE_VERSION, required=False,
                      group="assistant", show_when={"ai_assistant": "n8n-sandbox"},
                      hint="One tag for the API, the runners and the sandbox image."),
        TemplateField(id="sandbox_isolation", label="Sandbox runner isolation", type="select", default="privileged",
                      options=["privileged", "sysbox"], required=False, group="assistant",
                      show_when={"ai_assistant": "n8n-sandbox"}, k8s_only=True,
                      hint="Kubernetes only. privileged runs Docker-in-Docker in privileged pods and labels the "
                           "namespace pod-security enforce=privileged; sysbox needs the Sysbox runtime on the nodes."),
        TemplateField(id="sandbox_service_url", label="Sandbox service URL", type="text", default="",
                      placeholder="http://sandbox-api:8080", required=False, group="assistant",
                      show_when={"ai_assistant": "external"}, hint="As n8n reaches it from inside its container."),
        TemplateField(id="sandbox_api_key_ref", label="Sandbox API key", type="secret", default="",
                      required=False, group="assistant", show_when={"ai_assistant": "external"},
                      hint="One of the sandbox API's admin keys, from the secrets store."),
        TemplateField(id="daytona_api_url", label="Daytona API URL", type="text",
                      default="https://app.daytona.io/api", placeholder="https://app.daytona.io/api",
                      required=False, group="assistant", show_when={"ai_assistant": "daytona"}),
        TemplateField(id="daytona_api_key_ref", label="Daytona API key", type="secret", default="",
                      required=False, group="assistant", show_when={"ai_assistant": "daytona"}),
        TemplateField(id="daytona_sandbox_image", label="Daytona sandbox image", type="text", default="",
                      placeholder="daytonaio/sandbox:0.5.3-slim", required=False, group="assistant",
                      show_when={"ai_assistant": "daytona"}, hint="Empty uses n8n's default."),
        TemplateField(id="web_search", label="Assistant web search", type="select", default="off",
                      options=["off", "searxng", "searxng-external", "brave"], required=False, group="assistant",
                      hint="Lets the Assistant read docs and API changes. searxng adds a SearXNG member to this "
                           "bundle (open source metasearch, no API key); searxng-external points at one you "
                           "run; brave uses the Brave Search API with a key from the secrets store."),
        TemplateField(id="searxng_url", label="SearXNG URL", type="text", default="",
                      placeholder="http://searxng:8080", required=False, group="assistant",
                      show_when={"web_search": "searxng-external"},
                      hint="As n8n reaches it from inside its container; JSON output must be enabled there."),
        TemplateField(id="brave_api_key_ref", label="Brave Search API key", type="secret", default="",
                      required=False, group="assistant", show_when={"web_search": "brave"}),
        *_web_search_fields(),
        TemplateField(id="ai_model", label="Assistant model", type="text", default="",
                      placeholder="anthropic/claude-opus-5-5", required=False, group="advanced",
                      hint="provider/model. Empty: connect the model in the n8n UI."),
        TemplateField(id="ai_model_api_key_ref", label="Assistant model API key", type="secret", default="",
                      required=False, group="advanced"),
        TemplateField(id="agents_module", label="Enable Agents module (preview)", type="select",
                      default="false", options=["false", "true"], required=False, group="advanced",
                      hint="Adds the agents module. Its knowledge base needs the Daytona sandbox in n8n 2.35."),
        *_sandbox_knob_fields({"ai_assistant": "n8n-sandbox"}),
    ],
    build=_build_n8n,
    # Multi-container bundle: n8n + runners sidecar, plus postgres by default,
    # plus redis and N workers (each with a runners sidecar) when queue mode is on. bundle_id being set routes
    # deploys through deploy_bundle(). auto_secrets mints + persists the shared
    # broker auth token and the database password before build() runs.
    bundle_id="n8n",
    auto_secrets=["runners_auth_token", "encryption_key", "db_password"],
    auto_secrets_for=_n8n_auto_secrets,
)


# ── Postgres ──────────────────────────────────────────────────────────────────

def _build_postgres(f: dict) -> tuple[dict, list[str]]:
    instance_name = f["instance_name"].strip().replace(" ", "-").lower()
    port = int(f["port"])
    volume_name = f"agd-postgres-{instance_name}"

    config = {
        "Image": "postgres:16",
        "Env": [
            f"POSTGRES_DB={f['db_name']}",
            f"POSTGRES_USER={f['username']}",
            f"POSTGRES_PASSWORD={f['password']}",
        ],
        "Labels": _managed_labels("postgres", instance_name),
        "HostConfig": {
            "PortBindings": {"5432/tcp": _port_binding(f, port)},
            "Binds": [f"{volume_name}:/var/lib/postgresql/data"],
            "RestartPolicy": {"Name": "unless-stopped"},
        },
    }
    return config, [volume_name]


POSTGRES = Template(
    id="postgres",
    name="PostgreSQL",
    description="Production-grade relational database. Persistent volume for data durability.",
    image="postgres:16",
    icon="🐘",
    category="database",
    fields=[
        TemplateField(id="instance_name", label="Instance name", type="text",
                      default="pg-1", placeholder="pg-1",
                      hint="Used for the container name and data volume."),
        TemplateField(id="port", label="Host port", type="number",
                      default=5432, placeholder="5432"),
        _bind_field(),
        TemplateField(id="db_name", label="Database name", type="text",
                      default="app", placeholder="app"),
        TemplateField(id="username", label="Username", type="text",
                      default="postgres", placeholder="postgres"),
        TemplateField(id="password", label="Password", type="password",
                      default="", placeholder="••••••••"),
    ],
    build=_build_postgres,
)


# ── Redis ─────────────────────────────────────────────────────────────────────

def _build_redis(f: dict) -> tuple[dict, list[str]]:
    instance_name = f["instance_name"].strip().replace(" ", "-").lower()
    port = int(f["port"])
    volume_name = f"agd-redis-{instance_name}"

    cmd = ["redis-server", "--appendonly", "yes", "--save", "60", "1"]
    if f.get("password"):
        cmd += ["--requirepass", f["password"]]

    config = {
        "Image": "redis:7-alpine",
        "Cmd": cmd,
        "Labels": _managed_labels("redis", instance_name),
        "HostConfig": {
            "PortBindings": {"6379/tcp": _port_binding(f, port)},
            "Binds": [f"{volume_name}:/data"],
            "RestartPolicy": {"Name": "unless-stopped"},
        },
    }
    return config, [volume_name]


REDIS = Template(
    id="redis",
    name="Redis",
    description="In-memory key-value store. Append-only persistence enabled by default.",
    image="redis:7-alpine",
    icon="🔴",
    category="database",
    fields=[
        TemplateField(id="instance_name", label="Instance name", type="text",
                      default="redis-1", placeholder="redis-1"),
        TemplateField(id="port", label="Host port", type="number",
                      default=6379, placeholder="6379"),
        _bind_field(),
        TemplateField(id="password", label="Password (optional)", type="password",
                      default="", placeholder="leave blank for no auth", required=False,
                      hint="Recommended for any non-localhost deployment."),
    ],
    build=_build_redis,
)


# ── Qdrant ────────────────────────────────────────────────────────────────────

def _build_qdrant(f: dict) -> tuple[dict, list[str]]:
    instance_name = f["instance_name"].strip().replace(" ", "-").lower()
    port = int(f["port"])
    volume_name = f"agd-qdrant-{instance_name}"

    config = {
        "Image": "qdrant/qdrant",
        "Labels": _managed_labels("qdrant", instance_name),
        "HostConfig": {
            "PortBindings": {
                "6333/tcp": _port_binding(f, port),
                "6334/tcp": _port_binding(f, port + 1),
            },
            "Binds": [f"{volume_name}:/qdrant/storage"],
            "RestartPolicy": {"Name": "unless-stopped"},
        },
    }
    return config, [volume_name]


QDRANT = Template(
    id="qdrant",
    name="Qdrant",
    description="Vector database for AI/ML workloads. REST on the base port, gRPC on +1.",
    image="qdrant/qdrant",
    icon="🔮",
    category="ai",
    fields=[
        TemplateField(id="instance_name", label="Instance name", type="text",
                      default="qdrant-1", placeholder="qdrant-1"),
        TemplateField(id="port", label="REST port", type="number",
                      default=6333, placeholder="6333",
                      hint="gRPC will be bound to port+1 (e.g. 6334)."),
        _bind_field(),
    ],
    build=_build_qdrant,
)


# ── Ollama ────────────────────────────────────────────────────────────────────

def _build_ollama(f: dict) -> tuple[dict, list[str]]:
    instance_name = f["instance_name"].strip().replace(" ", "-").lower()
    port = int(f["port"])
    volume_name = f"agd-ollama-{instance_name}"

    config = {
        "Image": "ollama/ollama",
        "Labels": _managed_labels("ollama", instance_name),
        "HostConfig": {
            "PortBindings": {"11434/tcp": _port_binding(f, port)},
            "Binds": [f"{volume_name}:/root/.ollama"],
            "RestartPolicy": {"Name": "unless-stopped"},
        },
    }
    return config, [volume_name]


OLLAMA = Template(
    id="ollama",
    name="Ollama",
    description="Run large language models locally. Pull models via the API after deploy.",
    image="ollama/ollama",
    icon="🦙",
    category="ai",
    fields=[
        TemplateField(id="instance_name", label="Instance name", type="text",
                      default="ollama-1", placeholder="ollama-1"),
        TemplateField(id="port", label="Host port", type="number",
                      default=11434, placeholder="11434",
                      hint="After deploy, run: docker exec <name> ollama pull llama3.2"),
        _bind_field(),
    ],
    build=_build_ollama,
)


# ── Flowise ───────────────────────────────────────────────────────────────────

def _build_flowise(f: dict) -> tuple[dict, list[str]]:
    instance_name = f["instance_name"].strip().replace(" ", "-").lower()
    port = int(f["port"])
    volume_name = f"agd-flowise-{instance_name}"

    config = {
        "Image": "flowiseai/flowise",
        "Env": [
            f"FLOWISE_USERNAME={f['username']}",
            f"FLOWISE_PASSWORD={f['password']}",
            "PORT=3000",
        ],
        "Labels": _managed_labels("flowise", instance_name),
        "HostConfig": {
            "PortBindings": {"3000/tcp": _port_binding(f, port)},
            "Binds": [f"{volume_name}:/root/.flowise"],
            "RestartPolicy": {"Name": "unless-stopped"},
        },
    }
    return config, [volume_name]


FLOWISE = Template(
    id="flowise",
    name="Flowise",
    description="No-code AI workflow builder. Build LLM chains and agents visually.",
    image="flowiseai/flowise",
    icon="🌊",
    category="automation",
    fields=[
        TemplateField(id="instance_name", label="Instance name", type="text",
                      default="flowise-1", placeholder="flowise-1"),
        TemplateField(id="port", label="Host port", type="number",
                      default=3001, placeholder="3001"),
        _bind_field(),
        TemplateField(id="username", label="Username", type="text",
                      default="admin", placeholder="admin"),
        TemplateField(id="password", label="Password", type="password",
                      default="", placeholder="••••••••"),
    ],
    build=_build_flowise,
)


# ── MongoDB ───────────────────────────────────────────────────────────────────

def _build_mongodb(f: dict) -> tuple[dict, list[str]]:
    instance_name = f["instance_name"].strip().replace(" ", "-").lower()
    port = int(f["port"])
    volume_name = f"agd-mongodb-{instance_name}"

    config = {
        "Image": "mongo:7",
        "Env": [
            f"MONGO_INITDB_ROOT_USERNAME={f['username']}",
            f"MONGO_INITDB_ROOT_PASSWORD={f['password']}",
            f"MONGO_INITDB_DATABASE={f['db_name']}",
        ],
        "Labels": _managed_labels("mongodb", instance_name),
        "HostConfig": {
            "PortBindings": {"27017/tcp": _port_binding(f, port)},
            "Binds": [f"{volume_name}:/data/db"],
            "RestartPolicy": {"Name": "unless-stopped"},
        },
    }
    return config, [volume_name]


MONGODB = Template(
    id="mongodb",
    name="MongoDB",
    description="Document database. Persistent volume, root user auto-provisioned on first boot.",
    image="mongo:7",
    icon="🍃",
    category="database",
    fields=[
        TemplateField(id="instance_name", label="Instance name", type="text",
                      default="mongo-1", placeholder="mongo-1",
                      hint="Used for the container name and data volume."),
        TemplateField(id="port", label="Host port", type="number",
                      default=27017, placeholder="27017"),
        _bind_field(),
        TemplateField(id="db_name", label="Initial database", type="text",
                      default="app", placeholder="app",
                      hint="Created on first boot. Additional DBs can be added later."),
        TemplateField(id="username", label="Root username", type="text",
                      default="root", placeholder="root"),
        TemplateField(id="password", label="Root password", type="password",
                      default="", placeholder="••••••••",
                      hint="Used for the root admin connection string."),
    ],
    build=_build_mongodb,
)


# ── MinIO ─────────────────────────────────────────────────────────────────────

def _build_minio(f: dict) -> tuple[dict, list[str]]:
    instance_name = f["instance_name"].strip().replace(" ", "-").lower()
    port = int(f["port"])
    console_port = int(f["console_port"])
    volume_name = f"agd-minio-{instance_name}"

    config = {
        "Image": "minio/minio",
        "Cmd": ["server", "/data", "--console-address", ":9001"],
        "Env": [
            f"MINIO_ROOT_USER={f['root_user']}",
            f"MINIO_ROOT_PASSWORD={f['root_password']}",
        ],
        "Labels": _managed_labels("minio", instance_name),
        "HostConfig": {
            "PortBindings": {
                "9000/tcp": _port_binding(f, port),
                "9001/tcp": _port_binding(f, console_port),
            },
            "Binds": [f"{volume_name}:/data"],
            "RestartPolicy": {"Name": "unless-stopped"},
        },
    }
    return config, [volume_name]


MINIO = Template(
    id="minio",
    name="MinIO",
    description="S3-compatible object storage. API on the base port, web console on +1.",
    image="minio/minio",
    icon="🪣",
    category="storage",
    fields=[
        TemplateField(id="instance_name", label="Instance name", type="text",
                      default="minio-1", placeholder="minio-1"),
        TemplateField(id="port", label="API port", type="number",
                      default=9000, placeholder="9000"),
        TemplateField(id="console_port", label="Console port", type="number",
                      default=9001, placeholder="9001"),
        _bind_field(),
        TemplateField(id="root_user", label="Root user", type="text",
                      default="minioadmin", placeholder="minioadmin"),
        TemplateField(id="root_password", label="Root password", type="password",
                      default="", placeholder="••••••••",
                      hint="Min 8 characters."),
    ],
    build=_build_minio,
)


# ── Built-in registry ─────────────────────────────────────────────────────────

TEMPLATES: list[Template] = [N8N, N8N_SANDBOX, POSTGRES, MONGODB, REDIS, QDRANT, OLLAMA, FLOWISE, MINIO]
TEMPLATES_BY_ID: dict[str, Template] = {t.id: t for t in TEMPLATES}


# ── Community template loader ─────────────────────────────────────────────────

def _build_community(template_def: dict):
    """Return a build function for a JSON-defined community template.

    Two shapes are supported:

    1. Single-container (legacy): top-level `container_config` + `volumes`.
       Returns (config, volume_list) — the original signature.

    2. Bundle (new): top-level `containers: [...]` array. Each entry has
       `name`, `config`, `volumes` (map of key -> volume name template),
       `depends_on`, `role`, `expose_port`. Returns a list[ContainerSpec].

    Field values fill {field_id} placeholders in the strings of the parsed
    config (`_substitute`). A `number` field must be a whole number and every
    published host port must be 1 to 65535. The bundle shape adds two new substitutions:
      - `{volume:<key>}`  resolves to the named volume defined on that spec.
      - `{bundle_host:<name>}` resolves to the sibling spec.name (DNS-resolvable
        within the bundle network).
    """
    is_bundle = "containers" in template_def

    if is_bundle:
        return _build_community_bundle(template_def)

    def builder(f: dict) -> tuple[dict, list[str]]:
        instance_name = f.get("instance_name", "instance").strip().replace(" ", "-").lower()
        prefix = template_def.get("volume_prefix", f"agd-{template_def['id']}")
        volume_name = f"{prefix}-{instance_name}"

        subs: dict[str, str] = {
            **_community_field_values(template_def, f),
            "instance_name": instance_name,
            "volume_name": volume_name,
        }

        config = _substitute(template_def.get("container_config", {}), subs)
        _check_port_bindings(config)
        apply_publish_ip(config, publish_ip_of(f))
        volumes = [_substitute(v, subs) for v in template_def.get("volumes", [])]

        return config, volumes

    return builder


def _substitute(node: Any, subs: dict[str, str]) -> Any:
    """Fill `{key}` placeholders in every string of a parsed JSON value, object keys included.

    A value lands inside one string, so it cannot add keys or change the structure.
    """
    if isinstance(node, str):
        for key, val in subs.items():
            node = node.replace(f"{{{key}}}", val)
        return node
    if isinstance(node, list):
        return [_substitute(item, subs) for item in node]
    if isinstance(node, dict):
        return {_substitute(key, subs): _substitute(val, subs) for key, val in node.items()}
    return node


def _community_field_values(template_def: dict, f: dict) -> dict[str, str]:
    """Field values as strings. A field declared `number` must be an integer."""
    numeric = {fd.get("id") for fd in template_def.get("fields", []) if fd.get("type") == "number"}
    out: dict[str, str] = {}
    for key, val in f.items():
        if key in numeric and val not in (None, ""):
            try:
                val = int(str(val).strip())
            except ValueError:
                raise ValueError(f"Field '{key}' must be a whole number") from None
        out[key] = str(val)
    return out


def _check_port_bindings(config: dict) -> None:
    """Every published host port of a built config is an integer from 1 to 65535."""
    bindings = ((config.get("HostConfig") or {}).get("PortBindings") or {})
    for container_port, entries in bindings.items():
        for entry in entries or []:
            raw = str((entry or {}).get("HostPort", "")).strip()
            if not raw.isdigit() or not 1 <= int(raw) <= 65535:
                raise ValueError(f"Host port for {container_port} must be a number from 1 to 65535")


def _build_community_bundle(template_def: dict):
    """Return a build function for a bundle-shaped community template.

    The returned builder yields a list[bundle_mod.ContainerSpec] suitable for
    deployer.deploy_bundle().
    """
    def builder(f: dict) -> list[bundle_mod.ContainerSpec]:
        instance_name = f.get("instance_name", "instance").strip().replace(" ", "-").lower()

        subs: dict[str, str] = {
            **_community_field_values(template_def, f),
            "instance_name": instance_name,
        }

        specs: list[bundle_mod.ContainerSpec] = []
        for entry in template_def["containers"]:
            spec_name = entry["name"]
            # Resolve {volume:<key>} → fully-qualified volume name.
            volumes_map: dict[str, str] = {
                vkey: _substitute(vtmpl, subs) for vkey, vtmpl in (entry.get("volumes") or {}).items()
            }

            # Merge subs for this spec: fields + volume:* + bundle_host:* are
            # all resolvable in this spec's config text.
            spec_subs = {**subs}
            for vkey, vname in volumes_map.items():
                spec_subs[f"volume:{vkey}"] = vname
            # Sibling resolution via DNS alias = sibling spec.name on the
            # bundle network.
            for other in template_def["containers"]:
                spec_subs[f"bundle_host:{other['name']}"] = other["name"]

            config = _substitute(entry.get("config", {}), spec_subs)
            _check_port_bindings(config)
            apply_publish_ip(config, publish_ip_of(f))

            # expose_port may be a string template like "{port}"; coerce.
            expose_port: int | None = None
            raw_expose = entry.get("expose_port")
            if raw_expose is not None:
                try:
                    expose_port = int(_substitute(str(raw_expose), subs))
                except (TypeError, ValueError):
                    expose_port = None

            specs.append(bundle_mod.ContainerSpec(
                name=spec_name,
                config=config,
                volumes=list(volumes_map.values()),
                depends_on=list(entry.get("depends_on", [])),
                role=entry.get("role", "service"),
                expose_port=expose_port,
            ))

        return specs

    return builder


FIELD_TYPES = ("text", "password", "number", "select", "secret")
_FIELD_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")


def _community_field(fd: dict) -> TemplateField:
    """One field of a community template. ValueError on an id or type the deploy form cannot render."""
    fid, ftype = fd["id"], fd.get("type", "text")
    if not isinstance(fid, str) or not _FIELD_ID.fullmatch(fid):
        raise ValueError(f"field id {fid!r} is not a letter followed by letters, digits, _ or -")
    if ftype not in FIELD_TYPES:
        raise ValueError(f"field {fid}: type {ftype!r} is not one of {', '.join(FIELD_TYPES)}")
    return TemplateField(
        id=fid,
        label=fd.get("label", fid),
        type=ftype,
        default=fd.get("default", ""),
        placeholder=fd.get("placeholder", ""),
        required=fd.get("required", True),
        options=fd.get("options", []),
        hint=fd.get("hint", ""),
        group=fd.get("group", ""),
        show_when=dict(fd.get("show_when") or {}),
    )


def load_community_templates() -> list[Template]:
    """Scan COMMUNITY_TEMPLATE_DIR for *.json files and return Template objects."""
    if not COMMUNITY_TEMPLATE_DIR.exists():
        return []

    # Import here to avoid a circular import at module-level.
    # post_deploy_hooks imports templates transitively via deployer; keeping the
    # import local breaks the cycle.
    from backend.modules.docker_mgr.post_deploy_hooks import (  # noqa: PLC0415
        UnknownHookError,
        validate_hook_names,
    )

    result: list[Template] = []
    for path in sorted(COMMUNITY_TEMPLATE_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            fields = [_community_field(fd) for fd in data.get("fields", [])]
            hooks: list[str] = data.get("post_deploy_hooks", [])
            try:
                validate_hook_names(hooks)
            except UnknownHookError as exc:
                logger.warning("Skipping community template %s: %s", path.name, exc)
                continue
            is_bundle = "containers" in data
            bundle_id_marker = data["id"] if is_bundle else None
            auto_secrets = list(data.get("auto_secrets", []) or [])

            # Validate bundle shape at load time so a malformed template never
            # reaches the UI. We call the builder with empty fields to materialise
            # the specs and run validate_bundle on them.
            if is_bundle:
                try:
                    probe_fields = {fd.id: fd.default or "x" for fd in fields}
                    probe_specs = _build_community_bundle(data)(probe_fields)
                    bundle_mod.validate_bundle(probe_specs)
                except bundle_mod.BundleError as exc:
                    logger.warning("Skipping bundle template %s: %s", path.name, exc)
                    continue

            result.append(Template(
                id=data["id"],
                name=data["name"],
                description=data.get("description", ""),
                image=data.get("image", ""),
                icon=data.get("icon", "📦"),
                category=data.get("category", "community"),
                fields=fields,
                build=_build_community(data),
                documentation_url=data.get("documentation_url", ""),
                post_deploy_hooks=hooks,
                bundle_id=bundle_id_marker,
                auto_secrets=auto_secrets,
            ))
        except Exception as exc:
            logger.warning("Skipping community template %s: %s", path.name, exc)

    return result


# ── Public API ────────────────────────────────────────────────────────────────

def get(template_id: str) -> Template | None:
    if template_id in TEMPLATES_BY_ID:
        return TEMPLATES_BY_ID[template_id]
    for t in load_community_templates():
        if t.id == template_id:
            return t
    return None


def as_json() -> list[dict]:
    community = load_community_templates()
    community_ids = {t.id for t in community}
    all_templates = TEMPLATES + community
    return [
        {
            "id": t.id,
            "name": t.name,
            "description": t.description,
            "image": t.image,
            "icon": t.icon,
            "category": t.category,
            "community": t.id in community_ids,
            "documentation_url": t.documentation_url,
            "post_deploy_hooks": t.post_deploy_hooks,
            "bundle": t.bundle_id is not None,
            "auto_secrets": t.auto_secrets,
            "fields": [
                {
                    "id": f.id,
                    "label": f.label,
                    "type": f.type,
                    "default": f.default,
                    "placeholder": f.placeholder,
                    "required": f.required,
                    "options": f.options,
                    "hint": f.hint,
                    "group": f.group,
                    "show_when": f.show_when,
                    "k8s_only": f.k8s_only,
                }
                for f in t.fields
            ],
        }
        for t in all_templates
    ]
