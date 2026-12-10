"""Bundle init-container step (backend/modules/docker_mgr/deployer.py).

A nonzero init exit must abort the member deploy instead of reporting the
volume as prepared; the one-shot container is removed either way.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.modules.docker_mgr.deployer import _run_init_container

_SPEC = SimpleNamespace(name="runner", config={"Image": "n8nio/runners:1"})
_INIT = {"cmd": ["echo hi"], "binds": ["vol:/data"]}


def _docker(wait_result):
    container = SimpleNamespace(
        start=AsyncMock(),
        wait=AsyncMock(return_value=wait_result),
        delete=AsyncMock(),
    )
    docker = SimpleNamespace(
        images=SimpleNamespace(pull=AsyncMock()),
        containers=SimpleNamespace(create=AsyncMock(return_value=container)),
    )
    return docker, container


async def test_nonzero_exit_raises_and_removes_container():
    docker, container = _docker({"StatusCode": 2})
    step = AsyncMock()

    with pytest.raises(RuntimeError, match=r"runner exited with status 2"):
        await _run_init_container(docker, _SPEC, _INIT, step)

    container.delete.assert_awaited_once_with(force=True)
    assert not any("config prepared" in c.args[0] for c in step.await_args_list)


async def test_zero_exit_reports_prepared():
    docker, container = _docker({"StatusCode": 0})
    step = AsyncMock()

    await _run_init_container(docker, _SPEC, _INIT, step)

    container.delete.assert_awaited_once_with(force=True)
    assert step.await_args_list[-1].args[0] == "runner config prepared."


async def test_missing_status_is_a_failure():
    docker, _ = _docker(None)

    with pytest.raises(RuntimeError):
        await _run_init_container(docker, _SPEC, _INIT, AsyncMock())


async def test_init_config_runs_as_root_with_binds():
    docker, _ = _docker({"StatusCode": 0})

    await _run_init_container(docker, _SPEC, _INIT, AsyncMock())

    cfg = docker.containers.create.await_args.args[0]
    assert cfg["Image"] == "n8nio/runners:1"
    assert cfg["User"] == "0"
    assert cfg["HostConfig"]["Binds"] == ["vol:/data"]
