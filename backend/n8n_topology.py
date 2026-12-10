"""n8n instance topology: the runtime-independent shape of a managed instance.

Spec: docs/specs/2026-09-07-n8n-topology-and-kubernetes.md, section 4.1.

`Topology` describes what an n8n looks like inside (mode, roles, counts, storage,
execution policy). `env_for` turns it into the n8n environment for one role and is
the single source of the env-var mapping shared by the Docker builder and the
Kubernetes values generator. `from_members` recovers a topology from a running
Docker bundle so pre-existing instances get a record without a redeploy.

No Docker or Kubernetes imports here, by design.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, fields, replace
from typing import Any, Optional
from urllib.parse import quote

RUNTIMES = ("external", "docker", "kubernetes")
MODES = ("standalone", "queue")
ROLES = ("main", "worker", "webhook", "runners", "postgres", "redis", "proxy", "sandbox-api", "sandbox-runner",
         "searxng")
DB_KINDS = ("private", "external", "sqlite")
REDIS_KINDS = ("private", "external", "none")
BINARY_MODES = ("filesystem", "s3")
ASSISTANT_KINDS = ("none", "n8n-sandbox", "external", "daytona")

# n8n-sandbox-service (github.com/n8n-io/n8n-sandbox-service), service release pinned here.
SANDBOX_SERVICE_VERSION = "1.6.0"
# Bundle alias of the sandbox API member; doubles as its certificate SAN.
SANDBOX_API_ALIAS = "sandbox-api"
SANDBOX_SERVICE_URL = f"http://{SANDBOX_API_ALIAS}:8080"
# Assistant web search: none, a SearXNG member in the bundle, a SearXNG you run, or Brave.
WEB_SEARCH_KINDS = ("none", "searxng", "searxng-external", "brave")
SEARXNG_VERSION = "2026.10.2-19ffbcd30"   # searxng/searxng image tag (multi-arch)
SEARXNG_ALIAS = "searxng"
SEARXNG_URL = f"http://{SEARXNG_ALIAS}:8080"


# ── Model ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class DatabaseRef:
    kind: str = "private"          # private | external | sqlite
    host: str = ""
    port: int = 5432
    name: str = "n8n"
    user: str = "n8n"
    password_ref: str = ""         # $SECRET reference, never a value
    schema: str = "public"
    ssl: bool = False
    ssl_reject_unauthorized: bool = True


@dataclass(frozen=True)
class RedisRef:
    kind: str = "none"             # private | external | none
    host: str = ""
    port: int = 6379
    password_ref: str = ""
    db: int = 0
    prefix: str = ""
    tls: bool = False


@dataclass(frozen=True)
class ExecutionPolicy:
    timeout: int = -1
    timeout_max: int = 3600
    save_on_error: str = "all"
    save_on_success: str = "all"
    save_on_progress: bool = False
    save_manual: bool = True
    prune: bool = True
    prune_max_age_hours: int = 336
    prune_max_count: int = 10000
    prune_hard_delete_buffer: int = 1
    prune_hard_delete_interval: int = 15
    prune_soft_delete_interval: int = 60
    concurrency_limit: int = -1


@dataclass(frozen=True)
class AssistantRef:
    """The n8n Assistant (instance-ai module) and the sandbox it runs code in.

    Spec: docs/specs/2026-10-03-n8n-ai-assistant-sandbox.md, section 4.1.
    """

    kind: str = "none"             # none | n8n-sandbox | external | daytona
    runners: int = 1               # n8n-sandbox: runner members in the bundle
    version: str = SANDBOX_SERVICE_VERSION   # n8n-sandbox: sandbox service image tag
    service_url: str = ""          # external: the sandbox API as n8n reaches it
    api_key_ref: str = ""          # $SECRET reference, never a value
    daytona_api_url: str = ""
    daytona_api_key_ref: str = ""
    daytona_image: str = ""        # empty = n8n's default sandbox image
    model: str = ""                # N8N_INSTANCE_AI_MODEL; empty = connect in the UI
    model_api_key_ref: str = ""
    agents_module: bool = False    # adds "agents" to N8N_ENABLED_MODULES
    web_search: str = "none"       # none | searxng | searxng-external | brave
    searxng_url: str = ""          # searxng-external: as n8n reaches it
    searxng_version: str = SEARXNG_VERSION   # searxng: image tag of the bundled member
    brave_api_key_ref: str = ""    # brave: $SECRET reference


@dataclass(frozen=True)
class Topology:
    mode: str = "standalone"
    workers: int = 0
    worker_concurrency: int = 10
    webhook_processors: int = 0
    runners: bool = True
    database: DatabaseRef = field(default_factory=DatabaseRef)
    redis: RedisRef = field(default_factory=RedisRef)
    binary_data: str = "filesystem"
    executions: ExecutionPolicy = field(default_factory=ExecutionPolicy)
    version: str = "latest"
    assistant: AssistantRef = field(default_factory=AssistantRef)

    def validate(self) -> list[str]:
        """Return the list of problems; empty means consistent."""
        errs: list[str] = []
        if self.mode not in MODES:
            errs.append(f"mode must be one of {MODES}")
        a = self.assistant
        if a.kind not in ASSISTANT_KINDS:
            errs.append(f"assistant.kind must be one of {ASSISTANT_KINDS}")
        elif a.kind == "n8n-sandbox" and a.runners < 1:
            errs.append("a bundled sandbox needs at least one runner")
        elif a.kind == "external" and not a.service_url:
            errs.append("an external sandbox needs a service URL")
        if a.web_search not in WEB_SEARCH_KINDS:
            errs.append(f"assistant.web_search must be one of {WEB_SEARCH_KINDS}")
        elif a.web_search == "searxng-external" and not a.searxng_url:
            errs.append("an external SearXNG needs a URL")
        if self.database.kind not in DB_KINDS:
            errs.append(f"database.kind must be one of {DB_KINDS}")
        if self.redis.kind not in REDIS_KINDS:
            errs.append(f"redis.kind must be one of {REDIS_KINDS}")
        if self.binary_data not in BINARY_MODES:
            errs.append(f"binary_data must be one of {BINARY_MODES}")
        if self.workers < 0 or self.webhook_processors < 0 or self.worker_concurrency < 1:
            errs.append("workers and webhook_processors must be >= 0, worker_concurrency >= 1")
        if self.mode == "queue":
            if self.database.kind == "sqlite":
                errs.append("queue mode needs Postgres; sqlite cannot run it")
            if self.redis.kind == "none":
                errs.append("queue mode needs Redis")
        else:
            if self.workers or self.webhook_processors:
                errs.append("workers and webhook processors need queue mode")
        if self.database.kind == "external" and not self.database.host:
            errs.append("external database needs a host")
        if self.redis.kind == "external" and not self.redis.host:
            errs.append("external redis needs a host")
        return errs

    def summary(self) -> str:
        """One line for tiles and tables: 'queue · 2 workers · 1 webhook · runners · postgres (private)'."""
        parts = [self.mode]
        if self.workers:
            parts.append(f"{self.workers} worker{'s' if self.workers != 1 else ''}")
        if self.webhook_processors:
            parts.append(f"{self.webhook_processors} webhook")
        if self.runners:
            parts.append("runners")
        db = "sqlite" if self.database.kind == "sqlite" else f"postgres ({self.database.kind})"
        parts.append(db)
        if self.redis.kind != "none":
            parts.append(f"redis ({self.redis.kind})")
        if self.binary_data != "filesystem":
            parts.append(self.binary_data)
        a = self.assistant
        if a.kind == "n8n-sandbox":
            parts.append(f"assistant (n8n-sandbox, {a.runners} runner{'s' if a.runners != 1 else ''})")
        elif a.kind != "none":
            parts.append(f"assistant ({a.kind})")
        if a.agents_module:
            parts.append("agents" if a.kind == "daytona" else "agents (no knowledge base)")
        if a.web_search != "none":
            parts.append(f"web search ({a.web_search})")
        return " · ".join(parts)


def to_dict(t: Topology) -> dict:
    return asdict(t)


def from_dict(d: Optional[dict]) -> Topology:
    """Tolerant decode: unknown keys ignored, missing keys default."""
    d = d or {}

    def _sub(cls, raw):
        raw = raw if isinstance(raw, dict) else {}
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in raw.items() if k in known})

    known = {f.name for f in fields(Topology)}
    kw = {k: v for k, v in d.items() if k in known and k not in ("database", "redis", "executions", "assistant")}
    return Topology(
        database=_sub(DatabaseRef, d.get("database")),
        redis=_sub(RedisRef, d.get("redis")),
        executions=_sub(ExecutionPolicy, d.get("executions")),
        assistant=_sub(AssistantRef, d.get("assistant")),
        **kw,
    )


def unknown() -> Topology:
    """The topology of an external instance we know nothing about."""
    return Topology(runners=False, database=DatabaseRef(kind="external"), version="")


# ── Environment mapping (section 4.2) ────────────────────────────────────────


@dataclass(frozen=True)
class EnvContext:
    """Runtime-resolved values the env needs. Secrets are already resolved here
    (the caller resolves refs at deploy time); nothing in this object is persisted."""

    host: str = "0.0.0.0"
    port: int = 5678
    protocol: str = "http"
    webhook_url: str = ""
    timezone: str = "UTC"
    secure_cookie: bool = False
    encryption_key: str = ""
    basic_auth_user: str = ""
    basic_auth_password: str = ""
    # Database (host/port default to the private sibling names)
    db_host: str = "postgres"
    db_port: int = 5432
    db_name: str = "n8n"
    db_user: str = "n8n"
    db_password: str = ""
    db_schema: str = "public"
    db_ssl_ca: str = ""
    # Redis
    redis_host: str = "redis"
    redis_port: int = 6379
    redis_password: str = ""
    # Task runners
    runners_token: str = ""
    broker_uri: str = "http://n8n:5679"
    runners_config_path: str = ""
    # S3 binary data (kubernetes)
    s3_bucket: str = ""
    s3_region: str = ""
    s3_host: str = ""
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    # True leaves n8n diagnostics and version notifications at n8n's defaults
    n8n_telemetry: bool = False
    # OTLP export to AGD's Observe receiver ("" endpoint = off)
    otel_endpoint: str = ""
    otel_token: str = ""
    otel_instance_name: str = ""
    # AI Assistant (instance-ai): resolved values, "" = not set
    sandbox_service_url: str = ""
    sandbox_api_key: str = ""
    daytona_api_url: str = ""
    daytona_api_key: str = ""
    ai_model: str = ""
    ai_model_api_key: str = ""
    searxng_url: str = ""
    brave_api_key: str = ""


def _b(v: bool) -> str:
    return "true" if v else "false"


def assistant_env(a: AssistantRef, ctx: EnvContext) -> list[str]:
    """instance-ai env for the main process. The module is default-on in n8n; only
    the sandbox provider, the model, and the agents module need variables. Secret
    values come from ctx; a caller that mounts them another way passes an empty ctx."""
    env: list[str] = []
    if a.agents_module:
        env.append("N8N_ENABLED_MODULES=instance-ai,agents")
    env += web_search_env(a, ctx)
    if a.kind == "none":
        return env
    env.append("N8N_INSTANCE_AI_SANDBOX_ENABLED=true")
    if a.kind in ("n8n-sandbox", "external"):
        # Bundled: the Docker alias unless the runtime names its own address (a Kubernetes Service).
        url = (ctx.sandbox_service_url or SANDBOX_SERVICE_URL) if a.kind == "n8n-sandbox" \
            else (ctx.sandbox_service_url or a.service_url)
        env += ["N8N_INSTANCE_AI_SANDBOX_PROVIDER=n8n-sandbox", f"N8N_SANDBOX_SERVICE_URL={url.rstrip('/')}"]
        if ctx.sandbox_api_key:
            env.append(f"N8N_SANDBOX_SERVICE_API_KEY={ctx.sandbox_api_key}")
    else:
        env.append("N8N_INSTANCE_AI_SANDBOX_PROVIDER=daytona")
        if ctx.daytona_api_url or a.daytona_api_url:
            env.append(f"DAYTONA_API_URL={ctx.daytona_api_url or a.daytona_api_url}")
        if ctx.daytona_api_key:
            env.append(f"DAYTONA_API_KEY={ctx.daytona_api_key}")
        if a.daytona_image:
            env.append(f"N8N_INSTANCE_AI_SANDBOX_IMAGE={a.daytona_image}")
    if ctx.ai_model or a.model:
        env.append(f"N8N_INSTANCE_AI_MODEL={ctx.ai_model or a.model}")
    if ctx.ai_model_api_key:
        env.append(f"N8N_INSTANCE_AI_MODEL_API_KEY={ctx.ai_model_api_key}")
    return env


def web_search_env(a: AssistantRef, ctx: EnvContext) -> list[str]:
    """Assistant web search. n8n reads SearXNG's URL from N8N_INSTANCE_AI_SEARXNG_URL and
    the Brave key from INSTANCE_AI_BRAVE_SEARCH_API_KEY (no N8N_ prefix in 2.35)."""
    if a.web_search == "searxng":
        return [f"N8N_INSTANCE_AI_SEARXNG_URL={(ctx.searxng_url or SEARXNG_URL).rstrip('/')}"]
    if a.web_search == "searxng-external":
        url = (ctx.searxng_url or a.searxng_url).rstrip("/")
        return [f"N8N_INSTANCE_AI_SEARXNG_URL={url}"] if url else []
    if a.web_search == "brave" and ctx.brave_api_key:
        return [f"INSTANCE_AI_BRAVE_SEARCH_API_KEY={ctx.brave_api_key}"]
    return []


def telemetry_env(allow: bool = False) -> list[str]:
    """Switch off n8n diagnostics (telemetry.n8n.io) and version notifications. Empty when allowed."""
    if allow:
        return []
    return ["N8N_DIAGNOSTICS_ENABLED=false", "N8N_VERSION_NOTIFICATIONS_ENABLED=false"]


def otel_env(endpoint: str, token: str = "", instance_name: str = "") -> list[str]:
    """n8n native OTLP export env. Empty when no endpoint.

    n8n appends /v1/traces to the endpoint. Manual runs are traced too. The instance name is stamped as the
    `agd.instance.name` resource attribute (percent-encoded: the variable is
    comma/equals-delimited) so the receiver attributes traces without probing.
    """
    if not endpoint:
        return []
    env = ["N8N_OTEL_ENABLED=true", f"N8N_OTEL_EXPORTER_OTLP_ENDPOINT={endpoint}",
           "N8N_OTEL_TRACES_PRODUCTION_ONLY=false"]
    if token:
        env.append(f"N8N_OTEL_EXPORTER_OTLP_HEADERS=authorization=Bearer {token}")
    if instance_name:
        env.append(f"OTEL_RESOURCE_ATTRIBUTES=agd.instance.name={quote(instance_name, safe='')}")
    return env


def env_for(t: Topology, role: str, ctx: EnvContext) -> list[str]:
    """The n8n environment for one role, as KEY=VALUE strings.

    Order is stable so builders and tests can compare lists directly. Roles the
    topology does not use return an empty list.
    """
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}")
    if role in ("postgres", "redis", "proxy"):
        return []
    if role == "runners":
        if not t.runners:
            return []
        env = [
            f"N8N_RUNNERS_TASK_BROKER_URI={ctx.broker_uri}",
            f"N8N_RUNNERS_AUTH_TOKEN={ctx.runners_token}",
        ]
        if ctx.runners_config_path:
            env.append(f"N8N_RUNNERS_CONFIG_PATH={ctx.runners_config_path}")
        return env

    env: list[str] = []
    if role == "main" and ctx.basic_auth_user:
        env += [
            "N8N_BASIC_AUTH_ACTIVE=true",
            f"N8N_BASIC_AUTH_USER={ctx.basic_auth_user}",
            f"N8N_BASIC_AUTH_PASSWORD={ctx.basic_auth_password}",
        ]
    env += [
        f"N8N_ENCRYPTION_KEY={ctx.encryption_key}",
        f"GENERIC_TIMEZONE={ctx.timezone}",
        f"N8N_PROTOCOL={ctx.protocol}",
        f"N8N_HOST={ctx.host}",
        f"N8N_PORT={ctx.port}",
        "N8N_PUBLIC_API_DISABLED=false",
        f"N8N_SECURE_COOKIE={_b(ctx.secure_cookie)}",
    ]
    if t.runners:
        env += [
            "N8N_RUNNERS_ENABLED=true",
            "N8N_RUNNERS_MODE=external",
            "N8N_RUNNERS_BROKER_LISTEN_ADDRESS=0.0.0.0",
            f"N8N_RUNNERS_AUTH_TOKEN={ctx.runners_token}",
            "N8N_NATIVE_PYTHON_RUNNER=true",
        ]
    if t.database.kind != "sqlite":
        env += [
            "DB_TYPE=postgresdb",
            f"DB_POSTGRESDB_DATABASE={ctx.db_name}",
            f"DB_POSTGRESDB_HOST={ctx.db_host}",
            f"DB_POSTGRESDB_PORT={ctx.db_port}",
            f"DB_POSTGRESDB_USER={ctx.db_user}",
            f"DB_POSTGRESDB_PASSWORD={ctx.db_password}",
        ]
        if t.database.schema and t.database.schema != "public":
            env.append(f"DB_POSTGRESDB_SCHEMA={t.database.schema}")
        if t.database.ssl:
            env += [
                "DB_POSTGRESDB_SSL_ENABLED=true",
                f"DB_POSTGRESDB_SSL_REJECT_UNAUTHORIZED={_b(t.database.ssl_reject_unauthorized)}",
            ]
            if ctx.db_ssl_ca:
                env.append(f"DB_POSTGRESDB_SSL_CA_FILE={ctx.db_ssl_ca}")
    if t.mode == "queue":
        env += [
            "EXECUTIONS_MODE=queue",
            f"QUEUE_BULL_REDIS_HOST={ctx.redis_host}",
            f"QUEUE_BULL_REDIS_PORT={ctx.redis_port}",
        ]
        if t.redis.db:
            env.append(f"QUEUE_BULL_REDIS_DB={t.redis.db}")
        if t.redis.prefix:
            env.append(f"QUEUE_BULL_REDIS_PREFIX={t.redis.prefix}")
        if ctx.redis_password:
            env.append(f"QUEUE_BULL_REDIS_PASSWORD={ctx.redis_password}")
        if t.redis.tls:
            env.append("QUEUE_BULL_REDIS_TLS=true")
        env.append("OFFLOAD_MANUAL_EXECUTIONS_TO_WORKERS=true")
        env += ["QUEUE_HEALTH_CHECK_ACTIVE=true", "QUEUE_HEALTH_CHECK_PORT=5678"]
        if role == "main":
            env += ["N8N_METRICS=true", "N8N_METRICS_INCLUDE_QUEUE_METRICS=true"]
    if role == "main" and t.webhook_processors > 0:
        env.append("N8N_DISABLE_PRODUCTION_MAIN_PROCESS=true")
    if ctx.webhook_url:
        env.append(f"WEBHOOK_URL={ctx.webhook_url.rstrip('/')}/")

    env += _executions_env(t.executions, role)

    env += telemetry_env(ctx.n8n_telemetry)

    env += otel_env(ctx.otel_endpoint, ctx.otel_token, ctx.otel_instance_name)

    if t.binary_data == "s3":
        env += [
            "N8N_DEFAULT_BINARY_DATA_MODE=s3",
            "N8N_AVAILABLE_BINARY_DATA_MODES=filesystem,s3",
            f"N8N_EXTERNAL_STORAGE_S3_BUCKET_NAME={ctx.s3_bucket}",
            f"N8N_EXTERNAL_STORAGE_S3_BUCKET_REGION={ctx.s3_region}",
        ]
        if ctx.s3_host:
            env.append(f"N8N_EXTERNAL_STORAGE_S3_HOST={ctx.s3_host}")
        if ctx.s3_access_key_id:
            env += [
                f"N8N_EXTERNAL_STORAGE_S3_ACCESS_KEY={ctx.s3_access_key_id}",
                f"N8N_EXTERNAL_STORAGE_S3_ACCESS_SECRET={ctx.s3_secret_access_key}",
            ]
    if role == "main":
        env += assistant_env(t.assistant, ctx)
    return env


def _executions_env(p: ExecutionPolicy, role: str) -> list[str]:
    """Only the non-default execution settings, so a default topology adds nothing."""
    d = ExecutionPolicy()
    env: list[str] = []
    if role in ("main", "worker"):
        if p.timeout != d.timeout:
            env.append(f"EXECUTIONS_TIMEOUT={p.timeout}")
        if p.timeout_max != d.timeout_max:
            env.append(f"EXECUTIONS_TIMEOUT_MAX={p.timeout_max}")
        if p.save_on_error != d.save_on_error:
            env.append(f"EXECUTIONS_DATA_SAVE_ON_ERROR={p.save_on_error}")
        if p.save_on_success != d.save_on_success:
            env.append(f"EXECUTIONS_DATA_SAVE_ON_SUCCESS={p.save_on_success}")
        if p.save_on_progress != d.save_on_progress:
            env.append(f"EXECUTIONS_DATA_SAVE_ON_PROGRESS={_b(p.save_on_progress)}")
        if p.save_manual != d.save_manual:
            env.append(f"EXECUTIONS_DATA_SAVE_MANUAL_EXECUTIONS={_b(p.save_manual)}")
        if p.concurrency_limit != d.concurrency_limit:
            env.append(f"N8N_CONCURRENCY_PRODUCTION_LIMIT={p.concurrency_limit}")
    if role == "main":
        if p.prune != d.prune:
            env.append(f"EXECUTIONS_DATA_PRUNE={_b(p.prune)}")
        if p.prune_max_age_hours != d.prune_max_age_hours:
            env.append(f"EXECUTIONS_DATA_MAX_AGE={p.prune_max_age_hours}")
        if p.prune_max_count != d.prune_max_count:
            env.append(f"EXECUTIONS_DATA_PRUNE_MAX_COUNT={p.prune_max_count}")
        if p.prune_hard_delete_buffer != d.prune_hard_delete_buffer:
            env.append(f"EXECUTIONS_DATA_HARD_DELETE_BUFFER={p.prune_hard_delete_buffer}")
        if p.prune_hard_delete_interval != d.prune_hard_delete_interval:
            env.append(f"EXECUTIONS_DATA_PRUNE_HARD_DELETE_INTERVAL={p.prune_hard_delete_interval}")
        if p.prune_soft_delete_interval != d.prune_soft_delete_interval:
            env.append(f"EXECUTIONS_DATA_PRUNE_SOFT_DELETE_INTERVAL={p.prune_soft_delete_interval}")
    return env


def worker_command(t: Topology) -> list[str]:
    """The worker container command; concurrency rides on the flag n8n reads."""
    cmd = ["worker"]
    if t.worker_concurrency != 10:
        cmd.append(f"--concurrency={t.worker_concurrency}")
    return cmd


# ── Derivation from a running Docker bundle ──────────────────────────────────


@dataclass(frozen=True)
class Member:
    """One bundle container as the prober sees it (from `docker inspect`)."""

    name: str                       # ageniusdesk.bundle.member label, e.g. "worker-2"
    image: str = ""
    env: tuple[str, ...] = ()
    cmd: tuple[str, ...] = ()


def member_from_inspect(info: dict) -> Member:
    cfg = info.get("Config") or {}
    labels = cfg.get("Labels") or {}
    name = labels.get("ageniusdesk.bundle.member") or (info.get("Name") or "").lstrip("/")
    return Member(
        name=name,
        image=cfg.get("Image", ""),
        env=tuple(cfg.get("Env") or []),
        cmd=tuple(cfg.get("Cmd") or []),
    )


def _env_map(env) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in env or ():
        k, _, v = str(item).partition("=")
        out[k] = v
    return out


_PRIVATE_DB_HOSTS = {"postgres", "db", "n8n-postgres"}
_PRIVATE_REDIS_HOSTS = {"redis", "n8n-redis"}


def _int(v: Optional[str], default: int) -> int:
    try:
        return int(v) if v not in (None, "") else default
    except ValueError:
        return default


def _bool(v: Optional[str], default: bool) -> bool:
    if v is None:
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def from_members(members: list[Member]) -> Topology:
    """Recover the topology of a running bundle from its members.

    Reads the main container's env for mode, storage, runners, and execution
    policy; counts `worker-*` and `webhook-*` members; takes the version from
    the main image tag. Anything unreadable falls back to the model default.
    """
    by_name = {m.name: m for m in members}
    main = by_name.get("n8n") or by_name.get("main")
    if main is None:
        raise ValueError("bundle has no main member (n8n)")
    env = _env_map(main.env)

    workers = sorted(m for m in by_name if re.fullmatch(r"worker-\d+", m))
    webhooks = [m for m in by_name if re.fullmatch(r"webhook-\d+", m)]
    concurrency = 10
    if workers:
        for part in by_name[workers[0]].cmd:
            mt = re.fullmatch(r"--concurrency=(\d+)", str(part))
            if mt:
                concurrency = int(mt.group(1))

    queue = env.get("EXECUTIONS_MODE", "").lower() == "queue"
    db_type = env.get("DB_TYPE", "sqlite")
    if db_type == "postgresdb":
        host = env.get("DB_POSTGRESDB_HOST", "")
        db = DatabaseRef(
            kind="private" if (host in _PRIVATE_DB_HOSTS or "postgres" in by_name) else "external",
            host="" if host in _PRIVATE_DB_HOSTS else host,
            port=_int(env.get("DB_POSTGRESDB_PORT"), 5432),
            name=env.get("DB_POSTGRESDB_DATABASE", "n8n"),
            user=env.get("DB_POSTGRESDB_USER", "n8n"),
            schema=env.get("DB_POSTGRESDB_SCHEMA", "public"),
            ssl=_bool(env.get("DB_POSTGRESDB_SSL_ENABLED"), False),
            ssl_reject_unauthorized=_bool(env.get("DB_POSTGRESDB_SSL_REJECT_UNAUTHORIZED"), True),
        )
    else:
        db = DatabaseRef(kind="sqlite")

    if queue:
        rhost = env.get("QUEUE_BULL_REDIS_HOST", "")
        redis = RedisRef(
            kind="private" if (rhost in _PRIVATE_REDIS_HOSTS or "redis" in by_name) else "external",
            host="" if rhost in _PRIVATE_REDIS_HOSTS else rhost,
            port=_int(env.get("QUEUE_BULL_REDIS_PORT"), 6379),
            db=_int(env.get("QUEUE_BULL_REDIS_DB"), 0),
            prefix=env.get("QUEUE_BULL_REDIS_PREFIX", ""),
            tls=_bool(env.get("QUEUE_BULL_REDIS_TLS"), False),
        )
    else:
        redis = RedisRef(kind="none")

    d = ExecutionPolicy()
    policy = ExecutionPolicy(
        timeout=_int(env.get("EXECUTIONS_TIMEOUT"), d.timeout),
        timeout_max=_int(env.get("EXECUTIONS_TIMEOUT_MAX"), d.timeout_max),
        save_on_error=env.get("EXECUTIONS_DATA_SAVE_ON_ERROR", d.save_on_error),
        save_on_success=env.get("EXECUTIONS_DATA_SAVE_ON_SUCCESS", d.save_on_success),
        save_on_progress=_bool(env.get("EXECUTIONS_DATA_SAVE_ON_PROGRESS"), d.save_on_progress),
        save_manual=_bool(env.get("EXECUTIONS_DATA_SAVE_MANUAL_EXECUTIONS"), d.save_manual),
        prune=_bool(env.get("EXECUTIONS_DATA_PRUNE"), d.prune),
        prune_max_age_hours=_int(env.get("EXECUTIONS_DATA_MAX_AGE"), d.prune_max_age_hours),
        prune_max_count=_int(env.get("EXECUTIONS_DATA_PRUNE_MAX_COUNT"), d.prune_max_count),
        prune_hard_delete_buffer=_int(env.get("EXECUTIONS_DATA_HARD_DELETE_BUFFER"), d.prune_hard_delete_buffer),
        prune_hard_delete_interval=_int(
            env.get("EXECUTIONS_DATA_PRUNE_HARD_DELETE_INTERVAL"), d.prune_hard_delete_interval
        ),
        prune_soft_delete_interval=_int(
            env.get("EXECUTIONS_DATA_PRUNE_SOFT_DELETE_INTERVAL"), d.prune_soft_delete_interval
        ),
        concurrency_limit=_int(env.get("N8N_CONCURRENCY_PRODUCTION_LIMIT"), d.concurrency_limit),
    )

    return Topology(
        mode="queue" if queue else "standalone",
        workers=len(workers),
        worker_concurrency=concurrency,
        webhook_processors=len(webhooks),
        runners=_bool(env.get("N8N_RUNNERS_ENABLED"), False) or "runners" in by_name,
        database=db,
        redis=redis,
        binary_data="s3" if env.get("N8N_DEFAULT_BINARY_DATA_MODE", "").lower() == "s3" else "filesystem",
        executions=policy,
        version=_image_tag(main.image),
        assistant=_assistant_from_members(env, by_name),
    )


def _image_tag(image: str, default: str = "latest") -> str:
    last = image.rsplit("/", 1)[-1]
    return last.rsplit(":", 1)[1] if ":" in last else default


def _assistant_from_members(env: dict[str, str], by_name: dict[str, Member]) -> AssistantRef:
    api = by_name.get(SANDBOX_API_ALIAS)
    runners = [m for m in by_name if re.fullmatch(r"sandbox-runner-\d+", m)]
    searxng = by_name.get(SEARXNG_ALIAS)
    return assistant_from_env(
        env,
        sandbox_runners=len(runners) if api is not None else 0,
        sandbox_version=_image_tag(api.image, SANDBOX_SERVICE_VERSION) if api is not None else "",
        searxng_version=_image_tag(searxng.image, SEARXNG_VERSION) if searxng is not None else "",
    )


def assistant_from_env(env: dict[str, str], *, sandbox_runners: int = 0, sandbox_version: str = "",
                       searxng_version: str = "") -> AssistantRef:
    """The Assistant as the main process's env describes it. A bundled sandbox or
    SearXNG is known by its sibling (a Docker member, a Kubernetes release), passed
    in as a version; `sandbox_version` empty means no sibling. Key references cannot
    be recovered from a running container and stay empty."""
    modules = [x.strip() for x in env.get("N8N_ENABLED_MODULES", "").split(",")]
    agents = "agents" in modules
    model = env.get("N8N_INSTANCE_AI_MODEL", "")
    ws = _web_search_from_env(env, searxng_version)
    if not _bool(env.get("N8N_INSTANCE_AI_SANDBOX_ENABLED"), False):
        return AssistantRef(agents_module=agents, model=model if agents else "", **ws)
    provider = env.get("N8N_INSTANCE_AI_SANDBOX_PROVIDER", "n8n-sandbox").strip().lower()
    if provider == "daytona":
        return AssistantRef(kind="daytona", daytona_api_url=env.get("DAYTONA_API_URL", ""),
                            daytona_image=env.get("N8N_INSTANCE_AI_SANDBOX_IMAGE", ""),
                            model=model, agents_module=agents, **ws)
    if sandbox_version:
        return AssistantRef(kind="n8n-sandbox", runners=max(1, sandbox_runners), version=sandbox_version,
                            model=model, agents_module=agents, **ws)
    return AssistantRef(kind="external", service_url=env.get("N8N_SANDBOX_SERVICE_URL", ""),
                        model=model, agents_module=agents, **ws)


def _web_search_from_env(env: dict[str, str], searxng_version: str) -> dict[str, Any]:
    """A SearXNG sibling means the bundled kind; otherwise the env decides. The Brave
    key itself is never recovered, only that one is set."""
    if searxng_version:
        return {"web_search": "searxng", "searxng_version": searxng_version}
    url = env.get("N8N_INSTANCE_AI_SEARXNG_URL", "").strip()
    if url:
        return {"web_search": "searxng-external", "searxng_url": url}
    if env.get("INSTANCE_AI_BRAVE_SEARCH_API_KEY", "").strip():
        return {"web_search": "brave"}
    return {}


def with_defaults(t: Topology, **over: Any) -> Topology:
    """Small helper for callers building variants."""
    return replace(t, **over)


# ── Deploy form -> Topology (shared by the Docker builder and the chart values) ──


def _form_int(f: dict, key: str, default: int) -> int:
    try:
        v = f.get(key)
        return int(v) if v not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _form_bool(v: Any, default: bool) -> bool:
    s = str(v if v is not None else "").strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return default


def topology_from_form(f: dict, *, version: Optional[str] = None) -> Topology:
    """Parse the n8n deploy form (Docker template fields or the Kubernetes deploy
    request) into a Topology. Password fields stay $refs; nothing is resolved here.
    Raises ValueError on an unknown database/redis mode or an inconsistent shape."""
    workers = max(0, _form_int(f, "workers", 0))
    database_mode = str(f.get("database") or "postgres").strip().lower()
    if database_mode not in ("postgres", "sqlite", "external"):
        raise ValueError("database must be postgres, sqlite, or external")
    if workers and database_mode == "sqlite":
        raise ValueError("queue mode needs Postgres; set database=postgres or workers=0")
    if database_mode == "external":
        ref = str(f.get("db_password_ref") or "")
        database = DatabaseRef(
            kind="external",
            host=str(f.get("db_host") or "").strip(),
            port=_form_int(f, "db_port", 5432),
            name=str(f.get("db_name") or "n8n").strip() or "n8n",
            user=str(f.get("db_user") or "n8n").strip() or "n8n",
            password_ref=ref if ref.startswith("$") else "",
            schema=str(f.get("db_schema") or "public").strip() or "public",
            ssl=_form_bool(f.get("db_ssl"), False),
            ssl_reject_unauthorized=_form_bool(f.get("db_ssl_reject_unauthorized"), True),
        )
    else:
        database = DatabaseRef(kind="private" if database_mode == "postgres" else "sqlite")

    redis_mode = str(f.get("redis") or "private").strip().lower()
    if redis_mode not in ("private", "external"):
        raise ValueError("redis must be private or external")
    if workers > 0 and redis_mode == "external":
        ref = str(f.get("redis_password_ref") or "")
        redis = RedisRef(
            kind="external",
            host=str(f.get("redis_host") or "").strip(),
            port=_form_int(f, "redis_port", 6379),
            password_ref=ref if ref.startswith("$") else "",
            db=_form_int(f, "redis_db", 0),
            prefix=str(f.get("redis_prefix") or "").strip(),
            tls=_form_bool(f.get("redis_tls"), False),
        )
    else:
        redis = RedisRef(kind="private" if workers > 0 else "none")

    d = ExecutionPolicy()
    policy = ExecutionPolicy(
        timeout=_form_int(f, "execution_timeout", d.timeout),
        save_on_success=str(f.get("save_on_success") or d.save_on_success),
        save_on_error=str(f.get("save_on_error") or d.save_on_error),
        save_on_progress=_form_bool(f.get("save_on_progress"), d.save_on_progress),
        prune_max_age_hours=_form_int(f, "prune_max_age_hours", d.prune_max_age_hours),
        prune_max_count=_form_int(f, "prune_max_count", d.prune_max_count),
        concurrency_limit=_form_int(f, "concurrency_limit", d.concurrency_limit),
    )
    ver = version if version is not None else (str(f.get("n8n_version") or "latest").strip() or "latest")
    topo = Topology(
        mode="queue" if workers > 0 else "standalone",
        workers=workers,
        worker_concurrency=max(1, _form_int(f, "worker_concurrency", 10)),
        webhook_processors=max(0, _form_int(f, "webhook_processors", 0)) if workers > 0 else 0,
        runners=True,
        database=database,
        redis=redis,
        binary_data="s3" if str(f.get("binary_data") or "").lower() == "s3" else "filesystem",
        executions=policy,
        version=ver,
        assistant=assistant_from_form(f),
    )
    problems = topo.validate()
    if problems:
        raise ValueError("; ".join(problems))
    return topo


def assistant_from_form(f: dict) -> AssistantRef:
    """The AI Assistant section of the n8n deploy form. `off` on the form is `none`
    in the model. Key fields stay $refs; a raw value is dropped, never stored."""
    kind = str(f.get("ai_assistant") or "none").strip().lower()
    kind = {"off": "none", "": "none"}.get(kind, kind)
    if kind not in ASSISTANT_KINDS:
        raise ValueError(f"ai_assistant must be one of off, {', '.join(ASSISTANT_KINDS[1:])}")

    def ref(key: str) -> str:
        r = str(f.get(key) or "").strip()
        return r if r.startswith("$") else ""

    def text(key: str, default: str = "") -> str:
        return str(f.get(key) or "").strip() or default

    web = str(f.get("web_search") or "none").strip().lower()
    web = {"off": "none", "": "none"}.get(web, web)
    if web not in WEB_SEARCH_KINDS:
        raise ValueError(f"web_search must be one of off, {', '.join(WEB_SEARCH_KINDS[1:])}")
    search = dict(
        web_search=web,
        searxng_url=text("searxng_url") if web == "searxng-external" else "",
        searxng_version=text("searxng_version", SEARXNG_VERSION),
        brave_api_key_ref=ref("brave_api_key_ref") if web == "brave" else "",
    )
    if kind == "none":
        return AssistantRef(agents_module=_form_bool(f.get("agents_module"), False), **search)
    # external: the operator picks a store secret; n8n-sandbox: the deployer minted one.
    key_field = {"external": "sandbox_api_key_ref", "n8n-sandbox": "sandbox_api_key"}.get(kind, "")
    return AssistantRef(
        kind=kind,
        runners=max(1, _form_int(f, "sandbox_runners", 1)),
        version=text("sandbox_version", SANDBOX_SERVICE_VERSION),
        service_url=text("sandbox_service_url") if kind == "external" else "",
        api_key_ref=ref(key_field) if key_field else "",
        daytona_api_url=text("daytona_api_url", "https://app.daytona.io/api") if kind == "daytona" else "",
        daytona_api_key_ref=ref("daytona_api_key_ref") if kind == "daytona" else "",
        daytona_image=text("daytona_sandbox_image") if kind == "daytona" else "",
        model=text("ai_model"),
        model_api_key_ref=ref("ai_model_api_key_ref"),
        agents_module=_form_bool(f.get("agents_module"), False),
        **search,
    )
