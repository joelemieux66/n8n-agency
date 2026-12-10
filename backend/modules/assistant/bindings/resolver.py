"""Bindings resolver — converts an agent's declarative bindings into the
concrete handles the runner injects.

Spec: docs/specs/d1-agent-resource-bindings.md §4

Three phases per spawn:

  Phase 1  validate + resolve             (this module)
  Phase 2  mint a Vault grant for secrets (bindings.grant.mint_grant)
  Phase 3  build Pydantic AI Deps         (agents.pydantic_runner)

The resolver returns a `ResolvedBindings` dict. Secret VALUES never appear
in the returned dict — only `$NAME` refs and "secret_resolves" booleans.
The grant minted in Phase 2 is the sole mechanism by which plaintext
reaches the agent process. See spec §7.1 for the F-spec invariant.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)


async def resolve_bindings(
    agent_slug: str,
    *,
    tenant_id: str = "default",
    flow_id: str | None = None,
    node_id: str | None = None,
    contract: Any | None = None,
) -> dict[str, Any]:
    """Resolve `data/agents/<slug>.bindings.yaml` (+ optional flow override
    diff) into a category-keyed dict of handles the runner can hand to the
    Pydantic Deps builder.

    Returns the `ResolvedBindings` shape from spec §4.1.

    Raises `BindingResolveError` if any binding is unsatisfiable at spawn
    time (container missing, knowledge source disabled, MCP unreachable,
    secret unresolvable, …). The runner records the failure as
    `agent_runs.status='failed'` and never spawns the subprocess.
    """
    from backend.modules.assistant.bindings.io import BindingsLoadError, load_bindings

    # Phase 1: load
    try:
        bindings = load_bindings(agent_slug)
    except BindingsLoadError as exc:
        raise BindingResolveError(f"bindings load failed: {exc}") from exc

    # M4 hook: flow-node override (deferred — no flow storage yet)
    if flow_id is not None and node_id is not None:
        logger.debug(
            "resolve_bindings: flow_id=%s node_id=%s — M4 override not yet implemented, using base bindings",
            flow_id, node_id,
        )

    # Phase 2: resolve per category
    resolved: dict[str, Any] = {
        "databases": await _resolve_databases(bindings.databases, tenant_id=tenant_id),
        "containers": await _resolve_containers(bindings.containers, tenant_id=tenant_id),
        "secrets": await _resolve_secrets(bindings.secrets, tenant_id=tenant_id),
        "mcps": await _resolve_mcps(bindings.mcps, tenant_id=tenant_id),
        "knowledge": await _resolve_knowledge(bindings.knowledge, tenant_id=tenant_id),
    }

    # Phase 3: contract narrowing
    if contract is not None:
        resolved = _narrow_bindings(resolved, contract)

    return resolved


def _narrow_bindings(resolved: dict[str, Any], contract: Any) -> dict[str, Any]:
    """Narrow *resolved* to the contract's allow-lists (§4 narrowing step).

    Drops any entry whose alias is absent from the corresponding
    contract.allowed_* list. Records dropped aliases for D6 observability.
    Called after Phase 1; contract=None path never reaches here.
    """
    dropped: list[str] = []
    category_map = {
        "mcps": contract.allowed_mcps,
        "containers": contract.allowed_containers,
        "knowledge": contract.allowed_knowledge_sources,
        "databases": [],  # databases narrowed via allowed_secrets (Vault path)
    }
    for category, allowed in category_map.items():
        if category not in resolved:
            continue
        original = resolved[category]
        narrowed = [b for b in original if b.get("alias") in allowed]
        removed = [b["alias"] for b in original if b.get("alias") not in allowed]
        if removed:
            dropped.extend(f"{category}.{a}" for a in removed)
        resolved[category] = narrowed

    # TODO D6: record dropped aliases on agent_runs.contract_filtered_aliases
    if dropped:
        resolved.setdefault("_contract_filtered_aliases", []).extend(dropped)

    return resolved


# ── Per-category resolvers ───────────────────────────────────────────────────


async def _resolve_databases(
    bindings: list[Any], *, tenant_id: str
) -> list[dict[str, Any]]:
    """For each DatabaseBinding:
      1. Look up the container via docker_mgr (assert it exists + running).
      2. Determine image_family from the image tag (postgres / mysql / …).
      3. Pull host + port from the container's NetworkSettings.
      4. Validate `secret_ref` resolves (boolean) — do NOT fetch the value.
      5. Return a dict per spec §4.1; secret_ref is passed through, value
         is fetched at agent-call time via the grant.
    """
    from backend.modules.docker_mgr.client import inspect_container

    results: list[dict[str, Any]] = []
    for b in bindings:
        # Verify container exists and is running
        try:
            container = await inspect_container(b.container_id)
        except Exception as exc:
            raise BindingResolveError(
                f"database '{b.alias}': container '{b.container_id}' not found: {exc}"
            ) from exc

        state = container.get("State", {}).get("Status", "")
        if state != "running":
            raise BindingResolveError(
                f"database '{b.alias}': container '{b.container_id}' is not running (state={state!r})"
            )

        image = container.get("Config", {}).get("Image", "")
        image_family = _image_family(image)
        host, port = _db_host_port(image_family, container.get("NetworkSettings", {}).get("Ports", {}))

        # Validate secret_ref resolves without capturing its value
        if not _secret_resolves(b.secret_ref):
            raise BindingResolveError(
                f"database '{b.alias}': secret_ref '{b.secret_ref}' does not resolve"
            )

        results.append({
            "alias": b.alias,
            "container_id": b.container_id,
            "image_family": image_family,
            "host": host,
            "port": port,
            "database": b.database,
            "read_only": b.read_only,
            "secret_ref": b.secret_ref,
        })
    return results


async def _resolve_containers(
    bindings: list[Any], *, tenant_id: str
) -> list[dict[str, Any]]:
    """For each ContainerBinding:
      1. Look up the container; assert it exists.
      2. Pass through `allow` verb list.
      3. Log a warning if `destroy` is in the allow list.
    """
    from backend.modules.docker_mgr.client import inspect_container

    results: list[dict[str, Any]] = []
    for b in bindings:
        try:
            container = await inspect_container(b.container_id)
        except Exception as exc:
            raise BindingResolveError(
                f"container '{b.alias}': container '{b.container_id}' not found: {exc}"
            ) from exc

        if "destroy" in b.allow:
            logger.warning(
                "resolve_bindings: agent binding '%s' includes 'destroy' verb for container '%s'",
                b.alias, b.container_id,
            )

        name = container.get("Name", b.container_id).lstrip("/")
        results.append({
            "alias": b.alias,
            "container_id": b.container_id,
            "name": name,
            "allow": list(b.allow),
        })
    return results


async def _resolve_secrets(
    bindings: list[Any], *, tenant_id: str
) -> list[dict[str, Any]]:
    """For each SecretBinding:
      1. Validate `ref` resolves via F-spec _resolve_secret_ref (boolean —
         value is discarded immediately, only `resolves: True` is recorded).
      2. Pass `scope` through unchanged.
      3. The list is consumed by Phase 2 (mint_grant); this function does
         NOT mint the grant itself.
    """
    results: list[dict[str, Any]] = []
    for b in bindings:
        if not _secret_resolves(b.ref):
            raise BindingResolveError(
                f"secret '{b.alias}': ref '{b.ref}' does not resolve"
            )
        results.append({"alias": b.alias, "ref": b.ref, "scope": b.scope, "resolves": True})
    return results


async def _resolve_mcps(
    bindings: list[Any], *, tenant_id: str
) -> list[dict[str, Any]]:
    """For each MCPBinding:
      1. Look up the MCP server by slug (matched against server id then name).
      2. Assert the server is enabled.
      3. Discover advertised tools; filter to binding.tools if non-null.
      4. Return handle dict with url + tool list.
    """
    from backend.modules.assistant.mcp_client import discover_tools, get_mcp_servers

    servers = get_mcp_servers()
    results: list[dict[str, Any]] = []

    for b in bindings:
        server = _find_mcp_server(servers, b.slug)
        if server is None:
            raise BindingResolveError(
                f"mcp '{b.alias}': server slug '{b.slug}' not found in config"
            )
        if not server.get("enabled", True):
            raise BindingResolveError(
                f"mcp '{b.alias}': server '{b.slug}' is disabled"
            )

        try:
            all_tools: list[dict[str, Any]] = await discover_tools(server)
        except Exception as exc:
            raise BindingResolveError(
                f"mcp '{b.alias}': server '{b.slug}' unreachable: {exc}"
            ) from exc

        # Filter tools if binding specifies an explicit allow-list
        if b.tools is not None:
            allowed = set(b.tools)
            tools = [t for t in all_tools if t.get("name") in allowed]
        else:
            tools = all_tools

        results.append({
            "alias": b.alias,
            "slug": b.slug,
            "server_url": server.get("url", ""),
            "tools": tools,
            "advertised_at": datetime.now(timezone.utc).isoformat(),
        })
    return results


async def _resolve_knowledge(
    bindings: list[Any], *, tenant_id: str
) -> list[dict[str, Any]]:
    """For each KnowledgeBinding:
      1. Look up the source row in knowledge_sources by source_id.
      2. Assert it is enabled.
      3. Return handle dict (kind + config).
    """
    from backend.modules.knowledge import storage as ks

    results: list[dict[str, Any]] = []
    for b in bindings:
        source = await ks.get_source(b.source_id)
        if source is None:
            raise BindingResolveError(
                f"knowledge '{b.alias}': source_id {b.source_id} not found"
            )
        if not source.get("enabled", True):
            raise BindingResolveError(
                f"knowledge '{b.alias}': source_id {b.source_id} is disabled"
            )
        results.append({
            "alias": b.alias,
            "source_id": b.source_id,
            "kind": source.get("kind"),
            "config": source.get("config", {}),
            "mode": b.mode,
        })
    return results


# ── Helpers ──────────────────────────────────────────────────────────────────


def _secret_resolves(ref: str) -> bool:
    """Return True if `$NAME` ref resolves to an actual stored value.

    Uses the same lookup order as `_resolve_secret_ref`: env var first,
    secrets.json second. Does not capture or return the plaintext value.
    """
    from backend.config import _resolve_secret_ref

    if not ref.startswith("$"):
        return False
    bare = ref[1:]  # "$ANTHROPIC_API_KEY" → "ANTHROPIC_API_KEY"
    try:
        value = _resolve_secret_ref(bare)
        # _resolve_secret_ref returns the bare name unchanged when not found
        return bool(value) and value != bare
    except Exception:
        return False


def _find_mcp_server(servers: list[dict], slug: str) -> dict | None:
    """Find an MCP server by matching slug against server id then name."""
    for s in servers:
        if s.get("id") == slug or s.get("name") == slug:
            return s
    return None


def _image_family(image: str) -> str:
    """Infer database family from Docker image tag."""
    img = image.lower()
    for family in ("postgres", "mysql", "mariadb", "mongo", "redis"):
        if family in img:
            return family
    return "unknown"


def _db_host_port(family: str, ports: dict) -> tuple[str, int]:
    """Extract host + port from a container's NetworkSettings.Ports dict."""
    _defaults = {"postgres": 5432, "mysql": 3306, "mariadb": 3306, "mongo": 27017, "redis": 6379}
    default_port = _defaults.get(family, 5432)
    for port_key, bindings in ports.items():
        if not bindings:
            continue
        try:
            host_ip = bindings[0].get("HostIp") or "127.0.0.1"
            if host_ip == "0.0.0.0":
                host_ip = "127.0.0.1"
            return host_ip, int(bindings[0]["HostPort"])
        except (KeyError, ValueError, TypeError):
            continue
    return "127.0.0.1", default_port


# ── Exception hierarchy ──────────────────────────────────────────────────────


class BindingResolveError(Exception):
    """Raised at Phase 1 when a binding is unsatisfiable.

    The runner catches and records as `agent_runs.error="binding_resolve:
    <details>"`, status='failed'. Subprocess never spawns.
    """


class BindingDenied(Exception):
    """Raised at agent-call time when a verb is invoked outside the
    binding's allow-list. Recorded as a failed step in the run record.
    """


class BindingStale(Exception):
    """Raised mid-run when an underlying resource disappears between
    Phase 1 resolution and the agent's actual call. Caught by the harness;
    failed step.
    """
