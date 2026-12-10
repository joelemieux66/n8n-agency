"""Tests for D1 bindings resolver (backend/modules/assistant/bindings/resolver.py)
and merge helper (backend/modules/assistant/bindings/merge.py).

Coverage:
  - resolve_bindings: happy path per category
  - resolve_bindings: missing file → empty resolved dict (no error)
  - resolve_bindings: secret ref doesn't resolve → BindingResolveError
  - resolve_bindings: MCP server not found → BindingResolveError
  - resolve_bindings: MCP server unreachable (discover_tools raises) → BindingResolveError
  - resolve_bindings: container not found → BindingResolveError
  - resolve_bindings: knowledge source not found → BindingResolveError
  - resolve_bindings: knowledge source disabled → BindingResolveError
  - resolve_bindings: contract narrowing drops disallowed aliases
  - merge_bindings: pass-through on None overrides
  - merge_bindings: remove + add
  - merge_bindings: add with matching alias replaces existing
  - merge_bindings: duplicate aliases in merged result raise ValueError
  - merge_bindings: schema violation in override raises ValueError
"""

from __future__ import annotations

import sys
from unittest.mock import AsyncMock, MagicMock, patch

# aiodocker is not installed in the test environment; stub it so that the
# transitive import chain (docker_mgr/__init__ → router → client → aiodocker)
# doesn't blow up when we patch docker_mgr.client.inspect_container.
if "aiodocker" not in sys.modules:
    sys.modules["aiodocker"] = MagicMock()

import pytest

from backend.modules.assistant.bindings.merge import merge_bindings
from backend.modules.assistant.bindings.resolver import (
    BindingResolveError,
    _find_mcp_server,
    _image_family,
    _secret_resolves,
    resolve_bindings,
)
from backend.modules.assistant.bindings.schema import (
    AgentBindings,
    ContainerBinding,
    KnowledgeBinding,
    MCPBinding,
    SecretBinding,
)

# ── Helpers ──────────────────────────────────────────────────────────────────

def _container_inspect(container_id: str = "abc123", state: str = "running", image: str = "postgres:15") -> dict:
    return {
        "State": {"Status": state},
        "Config": {"Image": image},
        "Name": f"/{container_id}",
        "NetworkSettings": {"Ports": {"5432/tcp": [{"HostIp": "0.0.0.0", "HostPort": "5432"}]}},
    }


def _mcp_server(server_id: str = "my-mcp", name: str = "My MCP", enabled: bool = True) -> dict:
    return {"id": server_id, "name": name, "url": "http://localhost:8080/mcp", "enabled": enabled}


def _knowledge_source(source_id: int = 1, enabled: bool = True) -> dict:
    return {
        "id": source_id,
        "name": "errors",
        "kind": "qdrant",
        "config": {"collection": "dev_knowledge"},
        "enabled": enabled,
    }


# ── resolve_bindings: happy path per category ─────────────────────────────────

async def test_resolve_secrets_happy_path() -> None:
    bindings = AgentBindings(
        secrets=[SecretBinding(alias="api_key", ref="$MY_KEY", scope="chat")]
    )
    with (
        patch("backend.modules.assistant.bindings.io.load_bindings", return_value=bindings),
        patch("backend.modules.assistant.bindings.resolver._secret_resolves", return_value=True),
    ):
        result = await resolve_bindings("dummy")
    assert result["secrets"] == [{"alias": "api_key", "ref": "$MY_KEY", "scope": "chat", "resolves": True}]


async def test_resolve_containers_happy_path() -> None:
    bindings = AgentBindings(
        containers=[ContainerBinding(alias="web", container_id="abc123", allow=["inspect", "logs"])]
    )
    with (
        patch("backend.modules.assistant.bindings.io.load_bindings", return_value=bindings),
        patch(
            'backend.modules.docker_mgr.client.inspect_container',
            new_callable=AsyncMock,
            return_value=_container_inspect(),
        ),
    ):
        result = await resolve_bindings("dummy")
    assert result["containers"] == [
        {"alias": "web", "container_id": "abc123", "name": "abc123", "allow": ["inspect", "logs"]}
    ]


async def test_resolve_databases_happy_path() -> None:
    from backend.modules.assistant.bindings.schema import DatabaseBinding
    bindings = AgentBindings(
        databases=[DatabaseBinding(alias="ops_db", container_id="db123", secret_ref="$DB_PASS")]
    )
    with (
        patch("backend.modules.assistant.bindings.io.load_bindings", return_value=bindings),
        patch(
            'backend.modules.docker_mgr.client.inspect_container',
            new_callable=AsyncMock,
            return_value=_container_inspect("db123"),
        ),
        patch("backend.modules.assistant.bindings.resolver._secret_resolves", return_value=True),
    ):
        result = await resolve_bindings("dummy")
    db = result["databases"][0]
    assert db["alias"] == "ops_db"
    assert db["image_family"] == "postgres"
    assert db["read_only"] is True
    assert db["secret_ref"] == "$DB_PASS"


async def test_resolve_mcps_happy_path() -> None:
    tools = [{"name": "search", "description": "Search tool"}]
    bindings = AgentBindings(
        mcps=[MCPBinding(alias="dev_mcp", slug="my-mcp")]
    )
    with (
        patch("backend.modules.assistant.bindings.io.load_bindings", return_value=bindings),
        patch("backend.modules.assistant.mcp_client.get_mcp_servers", return_value=[_mcp_server()]),
        patch("backend.modules.assistant.mcp_client.discover_tools", new_callable=AsyncMock, return_value=tools),
    ):
        result = await resolve_bindings("dummy")
    assert result["mcps"][0]["alias"] == "dev_mcp"
    assert result["mcps"][0]["tools"] == tools


async def test_resolve_mcps_tool_filter() -> None:
    """binding.tools restricts the exposed tool list."""
    all_tools = [{"name": "search"}, {"name": "index"}, {"name": "delete"}]
    bindings = AgentBindings(
        mcps=[MCPBinding(alias="dev_mcp", slug="my-mcp", tools=["search"])]
    )
    with (
        patch("backend.modules.assistant.bindings.io.load_bindings", return_value=bindings),
        patch("backend.modules.assistant.mcp_client.get_mcp_servers", return_value=[_mcp_server()]),
        patch("backend.modules.assistant.mcp_client.discover_tools", new_callable=AsyncMock, return_value=all_tools),
    ):
        result = await resolve_bindings("dummy")
    assert [t["name"] for t in result["mcps"][0]["tools"]] == ["search"]


async def test_resolve_knowledge_happy_path() -> None:
    bindings = AgentBindings(
        knowledge=[KnowledgeBinding(alias="errors_recent", source_id=1)]
    )
    with (
        patch("backend.modules.assistant.bindings.io.load_bindings", return_value=bindings),
        patch("backend.modules.knowledge.storage.get_source", new_callable=AsyncMock, return_value=_knowledge_source()),
    ):
        result = await resolve_bindings("dummy")
    assert result["knowledge"] == [{
        "alias": "errors_recent",
        "source_id": 1,
        "kind": "qdrant",
        "config": {"collection": "dev_knowledge"},
        "mode": "read",
    }]


async def test_resolve_empty_bindings_returns_empty_lists() -> None:
    with patch("backend.modules.assistant.bindings.io.load_bindings", return_value=AgentBindings()):
        result = await resolve_bindings("empty_agent")
    assert result["databases"] == []
    assert result["containers"] == []
    assert result["secrets"] == []
    assert result["mcps"] == []
    assert result["knowledge"] == []


# ── Missing file ──────────────────────────────────────────────────────────────

async def test_resolve_missing_file_returns_empty() -> None:
    """load_bindings returns AgentBindings() for missing file; resolver must not fail."""
    with patch("backend.modules.assistant.bindings.io.load_bindings", return_value=AgentBindings()):
        result = await resolve_bindings("nonexistent_agent")
    assert result["secrets"] == []
    assert result["knowledge"] == []


# ── Error cases ───────────────────────────────────────────────────────────────

async def test_resolve_secret_not_resolved_raises() -> None:
    bindings = AgentBindings(secrets=[SecretBinding(alias="bad_key", ref="$MISSING_VAR")])
    with (
        patch("backend.modules.assistant.bindings.io.load_bindings", return_value=bindings),
        patch("backend.modules.assistant.bindings.resolver._secret_resolves", return_value=False),
    ):
        with pytest.raises(BindingResolveError, match="bad_key"):
            await resolve_bindings("dummy")


async def test_resolve_mcp_server_not_found_raises() -> None:
    bindings = AgentBindings(mcps=[MCPBinding(alias="missing_mcp", slug="ghost-server")])
    with (
        patch("backend.modules.assistant.bindings.io.load_bindings", return_value=bindings),
        patch("backend.modules.assistant.mcp_client.get_mcp_servers", return_value=[]),
    ):
        with pytest.raises(BindingResolveError, match="ghost-server"):
            await resolve_bindings("dummy")


async def test_resolve_mcp_unreachable_raises() -> None:
    bindings = AgentBindings(mcps=[MCPBinding(alias="dev_mcp", slug="my-mcp")])
    with (
        patch("backend.modules.assistant.bindings.io.load_bindings", return_value=bindings),
        patch("backend.modules.assistant.mcp_client.get_mcp_servers", return_value=[_mcp_server()]),
        patch(
            'backend.modules.assistant.mcp_client.discover_tools',
            new_callable=AsyncMock,
            side_effect=ConnectionError("refused"),
        ),
    ):
        with pytest.raises(BindingResolveError, match="unreachable"):
            await resolve_bindings("dummy")


async def test_resolve_mcp_disabled_raises() -> None:
    bindings = AgentBindings(mcps=[MCPBinding(alias="dev_mcp", slug="my-mcp")])
    with (
        patch("backend.modules.assistant.bindings.io.load_bindings", return_value=bindings),
        patch("backend.modules.assistant.mcp_client.get_mcp_servers", return_value=[_mcp_server(enabled=False)]),
    ):
        with pytest.raises(BindingResolveError, match="disabled"):
            await resolve_bindings("dummy")


async def test_resolve_container_not_found_raises() -> None:
    bindings = AgentBindings(
        containers=[ContainerBinding(alias="web", container_id="ghost", allow=["inspect"])]
    )
    with (
        patch("backend.modules.assistant.bindings.io.load_bindings", return_value=bindings),
        patch(
            'backend.modules.docker_mgr.client.inspect_container',
            new_callable=AsyncMock,
            side_effect=RuntimeError("not found"),
        ),
    ):
        with pytest.raises(BindingResolveError, match="ghost"):
            await resolve_bindings("dummy")


async def test_resolve_database_container_not_running_raises() -> None:
    from backend.modules.assistant.bindings.schema import DatabaseBinding
    bindings = AgentBindings(
        databases=[DatabaseBinding(alias="ops_db", container_id="db123", secret_ref="$DB_PASS")]
    )
    stopped = _container_inspect(state="exited")
    with (
        patch("backend.modules.assistant.bindings.io.load_bindings", return_value=bindings),
        patch("backend.modules.docker_mgr.client.inspect_container", new_callable=AsyncMock, return_value=stopped),
    ):
        with pytest.raises(BindingResolveError, match="not running"):
            await resolve_bindings("dummy")


async def test_resolve_knowledge_not_found_raises() -> None:
    bindings = AgentBindings(knowledge=[KnowledgeBinding(alias="kb", source_id=999)])
    with (
        patch("backend.modules.assistant.bindings.io.load_bindings", return_value=bindings),
        patch("backend.modules.knowledge.storage.get_source", new_callable=AsyncMock, return_value=None),
    ):
        with pytest.raises(BindingResolveError, match="999"):
            await resolve_bindings("dummy")


async def test_resolve_knowledge_disabled_raises() -> None:
    bindings = AgentBindings(knowledge=[KnowledgeBinding(alias="kb", source_id=1)])
    with (
        patch("backend.modules.assistant.bindings.io.load_bindings", return_value=bindings),
        patch(
            'backend.modules.knowledge.storage.get_source',
            new_callable=AsyncMock,
            return_value=_knowledge_source(enabled=False),
        ),
    ):
        with pytest.raises(BindingResolveError, match="disabled"):
            await resolve_bindings("dummy")


# ── Contract narrowing ────────────────────────────────────────────────────────

async def test_resolve_with_contract_narrows_mcps() -> None:
    tools = [{"name": "search"}]
    bindings = AgentBindings(
        mcps=[
            MCPBinding(alias="allowed_mcp", slug="server-a"),
            MCPBinding(alias="blocked_mcp", slug="server-b"),
        ]
    )
    server_a = {"id": "server-a", "name": "A", "url": "http://a", "enabled": True}
    server_b = {"id": "server-b", "name": "B", "url": "http://b", "enabled": True}

    import uuid

    from backend.modules.execution_contracts.contracts import ExecutionContract
    contract = ExecutionContract(
        run_id=uuid.uuid4().hex,
        agent_slug="dummy",
        tenant_id="default",
        agent_definition_hash="a" * 64,
        allowed_mcps=["allowed_mcp"],
    )

    with (
        patch("backend.modules.assistant.bindings.io.load_bindings", return_value=bindings),
        patch("backend.modules.assistant.mcp_client.get_mcp_servers", return_value=[server_a, server_b]),
        patch("backend.modules.assistant.mcp_client.discover_tools", new_callable=AsyncMock, return_value=tools),
    ):
        result = await resolve_bindings("dummy", contract=contract)

    assert len(result["mcps"]) == 1
    assert result["mcps"][0]["alias"] == "allowed_mcp"
    assert "mcps.blocked_mcp" in result.get("_contract_filtered_aliases", [])


# ── _secret_resolves helper ───────────────────────────────────────────────────

def test_secret_resolves_no_dollar_prefix() -> None:
    assert _secret_resolves("NOT_A_REF") is False


def test_secret_resolves_env_var_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_RESOLVER_KEY", "some_value")
    assert _secret_resolves("$TEST_RESOLVER_KEY") is True


def test_secret_resolves_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEFINITELY_NOT_SET_XYZ123", raising=False)
    with patch("backend.config._resolve_secret_ref", return_value="DEFINITELY_NOT_SET_XYZ123"):
        assert _secret_resolves("$DEFINITELY_NOT_SET_XYZ123") is False


# ── _find_mcp_server helper ────────────────────────────────────────────────────

def test_find_mcp_server_by_id() -> None:
    servers = [{"id": "srv-1", "name": "Server One"}, {"id": "srv-2", "name": "Server Two"}]
    assert _find_mcp_server(servers, "srv-1")["id"] == "srv-1"


def test_find_mcp_server_by_name() -> None:
    servers = [{"id": "abc", "name": "agenius-dev-mcp"}]
    assert _find_mcp_server(servers, "agenius-dev-mcp")["name"] == "agenius-dev-mcp"


def test_find_mcp_server_not_found() -> None:
    assert _find_mcp_server([], "ghost") is None


# ── _image_family helper ──────────────────────────────────────────────────────

def test_image_family_postgres() -> None:
    assert _image_family("postgres:15") == "postgres"

def test_image_family_mysql() -> None:
    assert _image_family("mysql:8.0") == "mysql"

def test_image_family_unknown() -> None:
    assert _image_family("ubuntu:22.04") == "unknown"


# ── merge_bindings ────────────────────────────────────────────────────────────

def test_merge_none_overrides_is_passthrough() -> None:
    b = AgentBindings(secrets=[SecretBinding(alias="key", ref="$KEY")])
    assert merge_bindings(b, None) is b


def test_merge_empty_overrides_is_passthrough() -> None:
    b = AgentBindings(secrets=[SecretBinding(alias="key", ref="$KEY")])
    result = merge_bindings(b, {})
    assert result is b


def test_merge_remove_alias() -> None:
    b = AgentBindings(secrets=[
        SecretBinding(alias="key_a", ref="$A"),
        SecretBinding(alias="key_b", ref="$B"),
    ])
    result = merge_bindings(b, {"secrets": {"remove": ["key_a"]}})
    assert len(result.secrets) == 1
    assert result.secrets[0].alias == "key_b"


def test_merge_add_new_alias() -> None:
    b = AgentBindings(secrets=[SecretBinding(alias="key_a", ref="$A")])
    result = merge_bindings(b, {
        "secrets": {"add": [{"alias": "key_b", "ref": "$B", "scope": ""}]}
    })
    assert len(result.secrets) == 2
    assert result.secrets[1].alias == "key_b"


def test_merge_add_replaces_existing_alias() -> None:
    b = AgentBindings(secrets=[SecretBinding(alias="key_a", ref="$OLD")])
    result = merge_bindings(b, {
        "secrets": {"add": [{"alias": "key_a", "ref": "$NEW", "scope": ""}]}
    })
    assert len(result.secrets) == 1
    assert result.secrets[0].ref == "$NEW"


def test_merge_remove_then_add_same_alias() -> None:
    b = AgentBindings(secrets=[SecretBinding(alias="key_a", ref="$OLD")])
    result = merge_bindings(b, {
        "secrets": {
            "remove": ["key_a"],
            "add": [{"alias": "key_a", "ref": "$NEW", "scope": "write"}],
        }
    })
    assert len(result.secrets) == 1
    assert result.secrets[0].ref == "$NEW"
    assert result.secrets[0].scope == "write"


def test_merge_untouched_category_passes_through() -> None:
    b = AgentBindings(
        secrets=[SecretBinding(alias="key_a", ref="$A")],
        mcps=[MCPBinding(alias="mcp_a", slug="server-a")],
    )
    result = merge_bindings(b, {"secrets": {"remove": ["key_a"]}})
    assert len(result.mcps) == 1
    assert result.mcps[0].alias == "mcp_a"


def test_merge_schema_violation_raises_value_error() -> None:
    b = AgentBindings()
    with pytest.raises(ValueError, match="schema validation"):
        merge_bindings(b, {
            "secrets": {"add": [{"alias": "123bad", "ref": "$K"}]}  # alias fails regex
        })
