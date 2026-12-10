"""Bundle healthchecks: spec.healthcheck becomes the Docker probe and the deployer
waits for `healthy` before starting dependents."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.modules.docker_mgr.deployer import _docker_healthcheck, _wait_healthy


def test_docker_healthcheck_uses_nanoseconds():
    hc = _docker_healthcheck({"test": ["CMD", "redis-cli", "ping"], "interval_s": 5, "timeout_s": 3,
                              "retries": 7, "start_period_s": 10})
    assert hc == {"Test": ["CMD", "redis-cli", "ping"], "Interval": 5_000_000_000, "Timeout": 3_000_000_000,
                  "Retries": 7, "StartPeriod": 10_000_000_000}
    assert _docker_healthcheck({"test": ["CMD", "true"]})["Retries"] == 12


def _container(*states):
    seq = list(states)

    async def show():
        return {"State": seq.pop(0) if len(seq) > 1 else seq[0]}

    return SimpleNamespace(show=show)


async def test_wait_returns_when_healthy():
    c = _container({"Status": "running", "Health": {"Status": "starting"}},
                   {"Status": "running", "Health": {"Status": "healthy"}})
    step = AsyncMock()
    await _wait_healthy(c, "pg", step, timeout_s=30, poll_s=0)
    assert any("healthy" in call.args[0] for call in step.await_args_list)


async def test_wait_skips_containers_without_a_probe():
    c = _container({"Status": "running"})
    await _wait_healthy(c, "x", AsyncMock(), timeout_s=30, poll_s=0)


async def test_wait_raises_on_unhealthy_or_exit():
    with pytest.raises(RuntimeError, match="failed its health check"):
        await _wait_healthy(_container({"Status": "running", "Health": {"Status": "unhealthy"}}),
                            "pg", AsyncMock(), timeout_s=30, poll_s=0)
    with pytest.raises(RuntimeError, match="failed its health check"):
        await _wait_healthy(_container({"Status": "exited", "Health": {"Status": "starting"}}),
                            "pg", AsyncMock(), timeout_s=30, poll_s=0)


async def test_wait_times_out():
    c = _container({"Status": "running", "Health": {"Status": "starting"}})
    with pytest.raises(RuntimeError, match="did not become healthy within 0s"):
        await _wait_healthy(c, "pg", AsyncMock(), timeout_s=0, poll_s=0)
