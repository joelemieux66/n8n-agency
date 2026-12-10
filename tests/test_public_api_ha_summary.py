"""Tests for the HA summary health_status logic (Codex review finding F6).

Before the fix, `health_status = "healthy" if workflow_count >= 0 else "degraded"`
always read healthy (workflow_count starts at 0), masking n8n outages. The fix
tracks read success explicitly: healthy only on a successful upstream read,
degraded on failure/timeout, unknown when no instance is configured.
"""

from __future__ import annotations

import unittest.mock as mock

import pytest

from backend.modules.public_api import router as ha
from backend.modules.public_api import summary as ha_summary

_COUNTS = {"agent_run_count_today": 0, "agent_run_failed_24h": 0, "in_flight_agent_runs": 0}
_ACTIVE = {"id": "i1", "name": "prod"}


def _patches(*, configured: bool, list_workflows):
    """Common dependency patches; list_workflows is an AsyncMock or side_effect."""
    return [
        mock.patch("backend.config.is_configured", return_value=configured),
        mock.patch("backend.config.get_active_instance", return_value=_ACTIVE),
        mock.patch("backend.config.get_active_instance_id", return_value="i1"),
        mock.patch("backend.modules.n8n_proxy.client.list_workflows", new=list_workflows),
        mock.patch(
            "backend.modules.n8n_proxy.client.list_executions",
            new=mock.AsyncMock(return_value={"data": []}),
        ),
        mock.patch(
            "backend.modules.errors.collector.get_error_count_24h",
            new=mock.AsyncMock(return_value=0),
        ),
        mock.patch.object(ha_summary, "_agent_run_counts", return_value=_COUNTS),
    ]


async def _run(patches) -> dict:
    import contextlib

    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        return await ha.v1_ha_summary(_key={})


@pytest.mark.asyncio
async def test_ha_summary_healthy_on_successful_read() -> None:
    lw = mock.AsyncMock(return_value={"data": [{"id": 1}], "count": 5})
    result = await _run(_patches(configured=True, list_workflows=lw))
    assert result["health_status"] == "healthy"
    assert result["workflow_count"] == 5


@pytest.mark.asyncio
async def test_ha_summary_degraded_on_upstream_failure() -> None:
    lw = mock.AsyncMock(side_effect=TimeoutError("n8n unreachable"))
    result = await _run(_patches(configured=True, list_workflows=lw))
    assert result["health_status"] == "degraded"
    # workflow_count stays at its 0 default, but status no longer masks the failure
    assert result["workflow_count"] == 0


@pytest.mark.asyncio
async def test_ha_summary_unknown_when_not_configured() -> None:
    lw = mock.AsyncMock(return_value={"data": []})
    result = await _run(_patches(configured=False, list_workflows=lw))
    assert result["health_status"] == "unknown"
