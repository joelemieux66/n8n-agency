"""The dial-time guard on fetches of user-supplied URLs (issue #25)."""

from __future__ import annotations

import pathlib
import re
import socket

import httpcore
import httpx
import pytest

from backend import net
from backend.config import settings

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _resolves_to(monkeypatch, *ips: str):
    def fake(host, port, *a, **k):
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]

    monkeypatch.setattr(net.socket, "getaddrinfo", fake)


class _Dialed(Exception):
    pass


class _Recorder(httpcore.AsyncNetworkBackend):
    """Stands in for the real socket layer and records what was dialed."""

    def __init__(self):
        self.dialed: list[tuple[str, int]] = []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.dialed.append((host, port))
        raise httpcore.ConnectError("recorded")

    async def sleep(self, seconds):
        return None


@pytest.fixture
def cloud(monkeypatch):
    monkeypatch.setattr(net, "_public_only", lambda: True)


@pytest.fixture(autouse=True)
def _no_allowlist(monkeypatch):
    monkeypatch.setattr(settings, "agd_egress_allow_cidrs", "")
    monkeypatch.setattr(net, "_env_proxy", lambda: False)


@pytest.mark.parametrize("ip", ["127.0.0.1", "::1", "10.1.2.3", "192.168.1.9", "172.16.0.4", "93.184.216.34"])
def test_loopback_private_and_public_pass_outside_cloud_mode(monkeypatch, ip):
    _resolves_to(monkeypatch, ip)
    assert net.checked_addresses("n8n.example", 443) == [ip]


@pytest.mark.parametrize("ip", ["169.254.169.254", "fe80::1", "224.0.0.1", "0.0.0.0", "240.0.0.1",
                                "::ffff:169.254.169.254"])
def test_metadata_and_reserved_addresses_are_refused(monkeypatch, ip):
    _resolves_to(monkeypatch, ip)
    with pytest.raises(net.UnsafeProbeURL):
        net.checked_addresses("n8n.example", 80)


def test_one_bad_address_refuses_the_name(monkeypatch):
    _resolves_to(monkeypatch, "93.184.216.34", "169.254.169.254")
    with pytest.raises(net.UnsafeProbeURL):
        net.checked_addresses("rebind.example", 80)


def test_allowlist_narrows_private_targets(monkeypatch):
    monkeypatch.setattr(settings, "agd_egress_allow_cidrs", "10.99.0.0/24")
    _resolves_to(monkeypatch, "10.99.0.80")
    assert net.checked_addresses("n8n.lan", 5678) == ["10.99.0.80"]
    _resolves_to(monkeypatch, "10.20.0.80")
    with pytest.raises(net.UnsafeProbeURL):
        net.checked_addresses("other.lan", 5678)


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.1.2.3", "192.168.1.9", "169.254.169.254", "::1"])
def test_cloud_mode_refuses_loopback_and_private(monkeypatch, cloud, ip):
    _resolves_to(monkeypatch, ip)
    with pytest.raises(net.UnsafeProbeURL):
        net.checked_addresses("tenant.example", 443)


def test_cloud_mode_passes_public_and_allowlisted(monkeypatch, cloud):
    _resolves_to(monkeypatch, "93.184.216.34")
    assert net.checked_addresses("tenant.example", 443) == ["93.184.216.34"]
    monkeypatch.setattr(settings, "agd_egress_allow_cidrs", "10.99.0.0/24")
    _resolves_to(monkeypatch, "10.99.0.80")
    assert net.checked_addresses("n8n.lan", 443) == ["10.99.0.80"]


async def test_backend_dials_the_address_it_checked(monkeypatch):
    _resolves_to(monkeypatch, "10.99.0.80")
    inner = _Recorder()
    with pytest.raises(httpcore.ConnectError):
        await net.GuardedBackend(inner).connect_tcp("n8n.lan", 5678)
    assert inner.dialed == [("10.99.0.80", 5678)]


async def test_backend_never_dials_a_refused_address(monkeypatch):
    _resolves_to(monkeypatch, "169.254.169.254")
    inner = _Recorder()
    with pytest.raises(net.BlockedAddress):
        await net.GuardedBackend(inner).connect_tcp("metadata.example", 80)
    assert inner.dialed == []


async def test_backend_reports_an_unresolvable_name_as_a_connect_error(monkeypatch):
    def boom(*a, **k):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(net.socket, "getaddrinfo", boom)
    with pytest.raises(httpcore.ConnectError) as err:
        await net.GuardedBackend(_Recorder()).connect_tcp("nope.example", 80)
    assert not isinstance(err.value, net.BlockedAddress)


async def test_client_surfaces_a_refusal_as_a_connect_error(monkeypatch):
    _resolves_to(monkeypatch, "169.254.169.254")
    async with net.guarded_client(timeout=2) as client:
        with pytest.raises(httpx.ConnectError) as err:
            await client.get("http://metadata.example/latest/meta-data/")
    assert net.is_blocked(err.value)
    assert "not allowed" in str(err.value)


async def test_client_checks_a_redirect_target(monkeypatch):
    """The second hop is dialed through the same backend."""
    seen: list[str] = []

    def fake(host, port, *a, **k):
        seen.append(host)
        ip = "169.254.169.254" if host == "metadata.example" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(net.socket, "getaddrinfo", fake)

    class _Redirecting(net.GuardedBackend):
        async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            if host == "ok.example":
                net.checked_addresses(host, port)
                return httpcore.AsyncMockStream([
                    b"HTTP/1.1 302 Found\r\nLocation: http://metadata.example/x\r\nContent-Length: 0\r\n\r\n"])
            return await super().connect_tcp(host, port, timeout, local_address, socket_options)

    transport = net.GuardedTransport()
    transport._pool = httpcore.AsyncConnectionPool(network_backend=_Redirecting(_Recorder()))
    async with httpx.AsyncClient(transport=transport, follow_redirects=True) as client:
        with pytest.raises(httpx.ConnectError) as err:
            await client.get("http://ok.example/start")
    assert net.is_blocked(err.value)
    assert seen == ["ok.example", "metadata.example"]


async def test_behind_an_env_proxy_the_request_hook_checks_the_name(monkeypatch):
    monkeypatch.setattr(net, "_env_proxy", lambda: True)
    _resolves_to(monkeypatch, "169.254.169.254")
    async with net.guarded_client(timeout=2, trust_env=True) as client:
        assert not isinstance(client._transport, net.GuardedTransport)
        with pytest.raises(httpx.ConnectError) as err:
            await client.get("http://metadata.example/")
    assert net.is_blocked(err.value)


def test_guarded_client_keeps_the_tls_setting():
    client = net.guarded_client(timeout=3, verify=False)
    assert isinstance(client._transport, net.GuardedTransport)
    assert client.timeout.connect == 3


async def test_connection_test_reports_a_refusal(monkeypatch):
    from backend.modules.n8n_proxy import client as n8n

    _resolves_to(monkeypatch, "169.254.169.254")
    out = await n8n.test_connection_with("http://metadata.example", "key")
    assert out["connected"] is False and "not allowed" in out["message"]


# Files whose outbound calls go to a URL a user supplied. Each must build its client with guarded_client.
GUARDED_FILES = {
    "backend/modules/n8n_proxy/client.py": 0,
    "backend/modules/n8n_proxy/coverage.py": 0,
    "backend/modules/n8n_events/n8n_api.py": 0,
    "backend/modules/n8n_promote/promote.py": 0,
    "backend/modules/n8n_credentials/router.py": 0,
    "backend/modules/n8n_credentials/mappings.py": 0,
    "backend/n8n_session.py": 0,
    "backend/modules/observability/backfill.py": 0,
    "backend/modules/observability/instance_map.py": 0,
    "backend/modules/queues/paths.py": 0,
    "backend/modules/health/roles.py": 0,
    "backend/modules/llm_cost/lifecycle/scan.py": 0,
    "backend/modules/errors/router.py": 0,
    "backend/modules/assistant/mcp_client.py": 0,
    "backend/modules/assistant/rag.py": 0,
    # Fixed provider endpoints (OpenRouter, OpenAI, Anthropic, embedders) keep the plain client.
    "backend/modules/assistant/providers.py": 11,
    "backend/modules/assistant/completion.py": 1,
    "backend/modules/assistant/router.py": 3,
    "backend/modules/knowledge/backends.py": 2,
}


@pytest.mark.parametrize("path,plain", sorted(GUARDED_FILES.items()))
def test_user_url_fetch_sites_use_the_guarded_client(path, plain):
    text = (ROOT / path).read_text()
    assert "guarded_client(" in text, f"{path} no longer uses guarded_client"
    found = len(re.findall(r"httpx\.AsyncClient\(", text))
    assert found == plain, f"{path}: {found} plain httpx.AsyncClient( calls, expected {plain}"


# Cloud metadata services that are not link-local.
METADATA = ["fd00:ec2::254", "100.100.100.200", "192.0.0.192", "168.63.129.16", "::ffff:100.100.100.200"]


@pytest.mark.parametrize("address", METADATA)
@pytest.mark.parametrize("cloud", [False, True])
def test_metadata_addresses_outside_link_local_are_refused(monkeypatch, address, cloud):
    monkeypatch.setattr(net, "_public_only", lambda: cloud)
    _resolves_to(monkeypatch, address)
    with pytest.raises(net.UnsafeProbeURL):
        net.checked_addresses("metadata.example", 80)
    if not cloud:
        with pytest.raises(net.UnsafeProbeURL):
            net.assert_safe_probe_url("http://metadata.example/latest")


def test_an_allowlist_does_not_readmit_a_metadata_address(monkeypatch):
    monkeypatch.setattr(settings, "agd_egress_allow_cidrs", "100.64.0.0/10, fd00::/8")
    for address in ("100.100.100.200", "fd00:ec2::254"):
        _resolves_to(monkeypatch, address)
        with pytest.raises(net.UnsafeProbeURL):
            net.checked_addresses("metadata.example", 80)
    _resolves_to(monkeypatch, "100.100.100.201")
    assert net.checked_addresses("neighbour.example", 80) == ["100.100.100.201"]
