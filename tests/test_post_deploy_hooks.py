"""Tests for the post-deploy hook engine (backend/modules/docker_mgr/post_deploy_hooks/__init__.py).

Covers:
- Hook registration and HOOK_REGISTRY structure.
- Sequential firing (order is preserved).
- 60-second wall-clock timeout per hook.
- Partial failure: one hook fails, subsequent hooks still run.
- Unknown-hook validation.
- Multi-hook tile: two hooks on one tile (covers the future agd:mcp_register slot).
"""

from __future__ import annotations

import asyncio
import sys
import types
from unittest.mock import patch

import pytest

# aiodocker is not installed in the test environment (it's a Docker-runtime dep).
# Stub it out before any docker_mgr sub-module is imported so the package
# __init__.py can load without error.
if "aiodocker" not in sys.modules:
    sys.modules["aiodocker"] = types.ModuleType("aiodocker")
    sys.modules["aiodocker"].DockerError = type("DockerError", (Exception,), {})  # type: ignore[attr-defined]

from backend.modules.docker_mgr.post_deploy_hooks import (
    HOOK_REGISTRY,
    HookResult,
    UnknownHookError,
    run_hooks,
    validate_hook_names,
)

_CID = "abc123def456"


# ── Registry ──────────────────────────────────────────────────────────────────


def test_hook_registry_contains_vault_bootstrap() -> None:
    assert "agd:vault_bootstrap" in HOOK_REGISTRY


def test_hook_registry_values_are_callable() -> None:
    for name, fn in HOOK_REGISTRY.items():
        assert callable(fn), f"{name!r} is not callable"


# ── validate_hook_names ───────────────────────────────────────────────────────


def test_validate_known_hook_does_not_raise() -> None:
    validate_hook_names(["agd:vault_bootstrap"])


def test_validate_empty_list_does_not_raise() -> None:
    validate_hook_names([])


def test_validate_unknown_hook_raises() -> None:
    with pytest.raises(UnknownHookError, match="agd:does_not_exist"):
        validate_hook_names(["agd:vault_bootstrap", "agd:does_not_exist"])


def test_validate_entirely_unknown_hook_raises() -> None:
    with pytest.raises(UnknownHookError):
        validate_hook_names(["agd:fantasy"])


# ── run_hooks — empty list ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_run_hooks_empty_returns_all_ok() -> None:
    result = await run_hooks(_CID, [])
    assert result.all_ok is True
    assert result.results == []


# ── run_hooks — single hook success ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_run_hooks_single_success() -> None:
    async def _ok(container_id: str) -> HookResult:
        return HookResult(hook="agd:test_a", ok=True, details={"x": 1})

    with patch.dict(HOOK_REGISTRY, {"agd:test_a": _ok}):
        result = await run_hooks(_CID, ["agd:test_a"])

    assert result.all_ok is True
    assert len(result.results) == 1
    assert result.results[0].ok is True
    assert result.results[0].details == {"x": 1}


# ── run_hooks — sequential order is preserved ────────────────────────────────


@pytest.mark.asyncio
async def test_run_hooks_sequential_order() -> None:
    """Hooks fire in declaration order; each sees the result state of its predecessor."""
    call_order: list[str] = []

    async def _hook_a(container_id: str) -> HookResult:
        call_order.append("a")
        return HookResult(hook="agd:test_a", ok=True)

    async def _hook_b(container_id: str) -> HookResult:
        call_order.append("b")
        return HookResult(hook="agd:test_b", ok=True)

    with patch.dict(HOOK_REGISTRY, {"agd:test_a": _hook_a, "agd:test_b": _hook_b}):
        result = await run_hooks(_CID, ["agd:test_a", "agd:test_b"])

    assert call_order == ["a", "b"]
    assert result.all_ok is True
    assert [r.hook for r in result.results] == ["agd:test_a", "agd:test_b"]


# ── run_hooks — two hooks, one fails, both still run ────────────────────────


@pytest.mark.asyncio
async def test_run_hooks_partial_failure_all_hooks_fire() -> None:
    """A failing hook does not prevent subsequent hooks from running."""
    call_order: list[str] = []

    async def _hook_fail(container_id: str) -> HookResult:
        call_order.append("fail")
        return HookResult(hook="agd:test_fail", ok=False, reason="deliberate_failure")

    async def _hook_ok(container_id: str) -> HookResult:
        call_order.append("ok")
        return HookResult(hook="agd:test_ok", ok=True)

    with patch.dict(HOOK_REGISTRY, {"agd:test_fail": _hook_fail, "agd:test_ok": _hook_ok}):
        result = await run_hooks(_CID, ["agd:test_fail", "agd:test_ok"])

    # Both hooks ran.
    assert call_order == ["fail", "ok"]

    # Aggregated result reflects partial failure.
    assert result.all_ok is False
    assert len(result.results) == 2
    assert result.results[0].ok is False
    assert result.results[0].reason == "deliberate_failure"
    assert result.results[1].ok is True

    # failed helper filters correctly.
    assert len(result.failed) == 1
    assert result.failed[0].hook == "agd:test_fail"


# ── run_hooks — unknown hook in list ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_run_hooks_unknown_hook_produces_failed_result() -> None:
    """An unregistered hook name becomes a failed HookResult; engine doesn't crash."""
    result = await run_hooks(_CID, ["agd:completely_unknown"])

    assert result.all_ok is False
    assert len(result.results) == 1
    assert result.results[0].ok is False
    assert result.results[0].reason == "unknown_hook"


# ── run_hooks — 60-second timeout ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_run_hooks_timeout_produces_failed_result() -> None:
    """A hook that exceeds 60 s is killed and yields reason='timeout'."""
    async def _hang(container_id: str) -> HookResult:
        # Simulate an eternally-blocking hook.
        await asyncio.sleep(9999)
        return HookResult(hook="agd:test_hang", ok=True)  # pragma: no cover

    with patch.dict(HOOK_REGISTRY, {"agd:test_hang": _hang}):
        # Patch HOOK_TIMEOUT_SECONDS to 0.01 s so the test is instant.
        with patch("backend.modules.docker_mgr.post_deploy_hooks.HOOK_TIMEOUT_SECONDS", 0.01):
            result = await run_hooks(_CID, ["agd:test_hang"])

    assert result.all_ok is False
    assert result.results[0].ok is False
    assert result.results[0].reason == "timeout"


# ── run_hooks — unexpected exception inside hook ──────────────────────────────


@pytest.mark.asyncio
async def test_run_hooks_unexpected_exception_produces_failed_result() -> None:
    async def _boom(container_id: str) -> HookResult:
        raise RuntimeError("kaboom")

    with patch.dict(HOOK_REGISTRY, {"agd:test_boom": _boom}):
        result = await run_hooks(_CID, ["agd:test_boom"])

    assert result.all_ok is False
    assert result.results[0].reason == "unexpected_error"
    assert "kaboom" in result.results[0].details.get("error", "")


# ── Multi-hook tile: two hooks (agd:vault_bootstrap + stub) ──────────────────


@pytest.mark.asyncio
async def test_multi_hook_tile_both_hooks_fire() -> None:
    """Two-hook tile fires both hooks; simulates future agd:mcp_register pairing."""
    fired: list[str] = []

    # Stub the vault_bootstrap hook so it succeeds without real Vault.
    async def _vault_stub(container_id: str) -> HookResult:
        fired.append("vault_bootstrap")
        return HookResult(hook="agd:vault_bootstrap", ok=True, details={"services_pushed": 4})

    # Stub the (future) mcp_register hook.
    async def _mcp_stub(container_id: str) -> HookResult:
        fired.append("mcp_register")
        return HookResult(hook="agd:mcp_register", ok=True, details={"tools_registered": 3})

    patched = dict(HOOK_REGISTRY)
    patched["agd:vault_bootstrap"] = _vault_stub
    patched["agd:mcp_register"] = _mcp_stub

    with patch.dict(HOOK_REGISTRY, patched, clear=True):
        result = await run_hooks(_CID, ["agd:vault_bootstrap", "agd:mcp_register"])

    assert fired == ["vault_bootstrap", "mcp_register"]
    assert result.all_ok is True
    assert result.results[0].details["services_pushed"] == 4
    assert result.results[1].details["tools_registered"] == 3
