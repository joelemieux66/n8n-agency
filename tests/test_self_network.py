"""The dashboard joins bundle networks itself, and refuses one that shadows its own database host."""

from __future__ import annotations

import json
import socket
from contextlib import asynccontextmanager

import aiodocker

from backend.modules.docker_mgr import self_network

NET = "agd-bundle-n8n-demo-net"


class FakeDocker:
    def __init__(self, *, containerized=True, on=(), aliases=("redis", "worker-1")):
        self.host = socket.gethostname()
        self.containerized = containerized
        self.on = set(on)
        self.aliases = list(aliases)
        self.connected: list[dict] = []

    async def _query_json(self, path, **_):
        if path == f"containers/{self.host}/json":
            if not self.containerized:
                raise aiodocker.DockerError(404, {"message": "no such container"})
            return {"Id": "self-id", "Config": {"Hostname": self.host},
                    "NetworkSettings": {"Networks": {n: {} for n in self.on}}}
        if path == f"networks/{NET}":
            return {"Name": NET, "Containers": {"m1": {}}}
        if path == "containers/m1/json":
            return {"NetworkSettings": {"Networks": {NET: {"Aliases": self.aliases}}}}
        if path == "networks":
            return [{"Name": NET}, {"Name": "bridge"}]
        raise aiodocker.DockerError(404, {"message": path})

    @asynccontextmanager
    async def _query(self, path, method="GET", data=None, headers=None):
        self.connected.append({"path": path, **json.loads(data)})
        yield None


def test_bundle_network_names():
    assert self_network.is_bundle_network(NET)
    assert not self_network.is_bundle_network("workflow-lab_default")


async def test_join_connects_this_container(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://agd:x@agd-db:5432/agd")
    d = FakeDocker()
    assert await self_network.join(d, NET) == {"joined": True, "reason": "joined"}
    assert d.connected == [{"path": f"networks/{NET}/connect", "Container": "self-id"}]


async def test_join_is_idempotent_and_skips_outside_a_container(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://agd:x@agd-db:5432/agd")
    d = FakeDocker(on=[NET])
    assert (await self_network.join(d, NET))["reason"] == "already_joined"
    d = FakeDocker(containerized=False)
    assert await self_network.join(d, NET) == {"joined": False, "reason": "not_containerized"}
    assert d.connected == []


async def test_join_refuses_a_network_that_shadows_the_database_host(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://agd:x@postgres:5432/agd")
    d = FakeDocker(aliases=["postgres", "agd-n8n-demo-postgres"])
    assert await self_network.join(d, NET) == {"joined": False, "reason": "name_clash:postgres"}
    assert d.connected == []


async def test_rejoin_all_only_touches_bundle_networks(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://agd:x@agd-db:5432/agd")
    d = FakeDocker()
    from backend.modules.docker_mgr import client as docker_client

    monkeypatch.setattr(docker_client, "_get_client", lambda: d)
    assert await self_network.rejoin_all() == [{"network": NET, "joined": True, "reason": "joined"}]
