"""Shared outbound-network safety helpers.

Every module that fetches an operator- or user-influenced URL server-side must
route it through :func:`assert_safe_probe_url` first, and every ``httpx`` client
must pass :func:`tls_verify` so ``AGD_TLS_VERIFY`` is honored uniformly. These
lived in ``modules/assistant/providers.py``; they were promoted here so no module
has to cross-import from ``assistant`` to get the guard (see the 2026-07-01
cross-module review, findings C1/C2).
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import socket
import urllib.request
from urllib.parse import urlparse

import httpcore
import httpx

logger = logging.getLogger(__name__)


class UnsafeProbeURL(ValueError):
    """Raised when an operator-supplied fetch URL targets a blocked host."""


def _egress_allow_networks() -> list:
    """Parse AGD_EGRESS_ALLOW_CIDRS into networks. Empty list = no allowlist."""
    from backend.config import settings

    raw = (settings.agd_egress_allow_cidrs or "").strip()
    if not raw:
        return []
    nets = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            nets.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            # A typo must not silently widen egress to everything, so an
            # unparseable entry is dropped loudly and the rest still applies.
            logger.warning("AGD_EGRESS_ALLOW_CIDRS: ignoring invalid entry %r", item)
    return nets


# Cloud metadata services outside link-local space: AWS (IPv6), Alibaba, Oracle, Azure WireServer.
_METADATA = tuple(ipaddress.ip_network(n) for n in (
    "fd00:ec2::254/128", "100.100.100.200/32", "192.0.0.192/32", "168.63.129.16/32"))


def _refusal(ip, *, public: bool, allow_nets: list, additive: bool = False) -> str:
    """Why an address may not be dialed. Empty when it may.

    `additive`: the allowlist adds private ranges to the public internet instead of replacing it.
    """
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if any(ip in net for net in _METADATA):
        return "Target address is not allowed"
    if public:
        if any(ip in net for net in allow_nets):
            return ""
        return "" if ip.is_global and not ip.is_multicast else "Target address is not allowed"
    if ip.is_loopback:
        return ""
    if ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return "Target address is not allowed"
    if allow_nets and not any(ip in net for net in allow_nets):
        if additive and ip.is_global:
            return ""
        return "Target address is outside AGD_EGRESS_ALLOW_CIDRS"
    return ""


def assert_safe_probe_url(raw: str, *, allowlist_additive: bool = False) -> str:
    """Validate an operator-supplied URL before the server fetches it.

    Self-hosted services (Ollama, MCP servers, Qdrant, LAN n8n) legitimately run
    on loopback or a private LAN/Docker host, so those ranges stay allowed by
    default — blocking RFC1918 would break the product's core use case. We block
    the SSRF targets that are never a real service: the cloud metadata endpoints
    (link-local space, 169.254.0.0/16 and fe80::/10, plus the addresses in
    `_METADATA`), multicast, and reserved/unspecified addresses. Hostnames are
    resolved so a name pointing at metadata is caught too.

    An operator who wants a tighter boundary sets ``AGD_EGRESS_ALLOW_CIDRS``;
    then every resolved address must also fall inside one of those ranges, which
    turns "any private host" into "only the subnet my n8n fleet lives on".
    With ``allowlist_additive`` a public address passes as well (see
    :func:`assert_idp_url`). Returns the trimmed base URL (no trailing slash).
    """
    base = (raw or "").strip()
    if not base:
        raise UnsafeProbeURL("No URL provided")
    parsed = urlparse(base if "://" in base else f"http://{base}")
    if parsed.scheme not in ("http", "https"):
        raise UnsafeProbeURL("Only http/https URLs are allowed")
    host = parsed.hostname
    if not host:
        raise UnsafeProbeURL("URL has no host")
    try:
        addrinfos = socket.getaddrinfo(host, parsed.port or 80, proto=socket.IPPROTO_TCP)
    except OSError as e:
        raise UnsafeProbeURL(f"Host could not be resolved: {e}") from e
    allow_nets = _egress_allow_networks()
    # Every resolved address must pass: a name that resolves to both an allowed
    # and a disallowed address is not safe to fetch.
    for info in addrinfos:
        why = _refusal(ipaddress.ip_address(info[4][0]), public=False, allow_nets=allow_nets,
                       additive=allowlist_additive)
        if why:
            raise UnsafeProbeURL(why)
    return base.rstrip("/")


def assert_idp_url(raw: str) -> str:
    """Validate an identity-provider URL outside cloud mode.

    The org admin is the installation's own, so a provider on loopback or the LAN
    is legitimate. ``AGD_EGRESS_ALLOW_CIDRS`` is written for the n8n fleet's
    subnets; held to it alone, a public provider (Entra ID, Okta, Google) would be
    refused. For these fetches the list is additive, as in
    :func:`assert_public_url`: a public address passes, a private one needs its
    range listed. Link-local, multicast and reserved addresses never pass.
    """
    return assert_safe_probe_url(raw, allowlist_additive=True)


def assert_public_url(raw: str) -> str:
    """Validate a URL a tenant supplied before the server fetches it.

    The opposite default from :func:`assert_safe_probe_url`: a tenant of a shared
    installation has no business reaching the installation's loopback, its
    private network or a metadata endpoint, so the URL must be https and every
    address it resolves to must be globally routable. An operator who runs an
    identity provider on a private subnet lists that subnet in
    ``AGD_EGRESS_ALLOW_CIDRS``.
    """
    base = (raw or "").strip()
    parsed = urlparse(base)
    if parsed.scheme != "https":
        raise UnsafeProbeURL("Only https URLs are allowed")
    host = parsed.hostname
    if not host:
        raise UnsafeProbeURL("URL has no host")
    try:
        addrinfos = socket.getaddrinfo(host, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except OSError as e:
        raise UnsafeProbeURL("Host could not be resolved") from e
    allow_nets = _egress_allow_networks()
    for info in addrinfos:
        why = _refusal(ipaddress.ip_address(info[4][0]), public=True, allow_nets=allow_nets)
        if why:
            raise UnsafeProbeURL(why)
    return base


def idp_fetch_hooks() -> dict:
    """httpx event hooks for a client that fetches identity-provider URLs.

    The hook runs before every request the client sends, redirects included, so
    each hop of a discovery document (JWKS, token, userinfo) and each redirect of
    a metadata URL is checked, not only the URL an admin typed. In cloud mode the
    URL comes from a tenant and gets the strict check; elsewhere the org admin is
    the installation's own and a provider on the LAN is legitimate
    (:func:`assert_idp_url`).
    """
    import asyncio

    async def _check(request) -> None:
        from backend.auth import mode

        check = assert_public_url if mode.is_cloud() else assert_idp_url
        await asyncio.to_thread(check, str(request.url))

    return {"request": [_check]}


def _public_only() -> bool:
    """Cloud mode: a tenant supplies the URL, so only public or allowlisted addresses are dialed."""
    from backend.auth import mode

    return mode.is_cloud()


def checked_addresses(host: str, port: int) -> list[str]:
    """Resolve a host and return its addresses. Raises UnsafeProbeURL when any of them is refused, OSError when
    the name does not resolve."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    public, allow_nets = _public_only(), _egress_allow_networks()
    out: list[str] = []
    for info in infos:
        text = info[4][0]
        why = _refusal(ipaddress.ip_address(text.split("%", 1)[0]), public=public, allow_nets=allow_nets)
        if why:
            raise UnsafeProbeURL(f"{why}: {host} resolves to {text}")
        if text not in out:
            out.append(text)
    return out


class BlockedAddress(httpcore.ConnectError):
    """The guard refused the address. httpx reports it as a ConnectError with this as its cause."""


def is_blocked(exc: BaseException) -> bool:
    """True when an httpx error is the guard refusing the target."""
    return isinstance(exc, BlockedAddress) or isinstance(exc.__cause__, BlockedAddress)


class GuardedBackend(httpcore.AsyncNetworkBackend):
    """Resolves, checks and dials in one step, so the address checked is the address dialed. TLS still verifies
    against the host name."""

    def __init__(self, inner: httpcore.AsyncNetworkBackend | None = None):
        self._inner = inner or httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            ips = await asyncio.to_thread(checked_addresses, host, port)
        except UnsafeProbeURL as e:
            raise BlockedAddress(str(e)) from e
        except OSError as e:
            raise httpcore.ConnectError(str(e)) from e
        last: Exception | None = None
        for ip in ips:
            try:
                return await self._inner.connect_tcp(
                    ip, port, timeout=timeout, local_address=local_address, socket_options=socket_options
                )
            except Exception as e:  # noqa: BLE001 - try the next checked address
                last = e
        raise last or httpcore.ConnectError(f"{host} has no address")

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise httpcore.ConnectError("unix sockets are not permitted")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class GuardedTransport(httpx.AsyncHTTPTransport):
    """httpx transport whose connections go through GuardedBackend."""

    def __init__(self, verify=True):
        super().__init__(verify=verify)
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(verify=verify),
            network_backend=GuardedBackend(),
            max_connections=100,
            max_keepalive_connections=20,
            keepalive_expiry=5.0,
            http1=True,
            http2=False,
        )


def _env_proxy() -> bool:
    """True when httpx would send requests through a proxy from the environment."""
    return any(k in urllib.request.getproxies() for k in ("http", "https", "all"))


async def _check_before_proxy(request: httpx.Request) -> None:
    """Request hook for the proxy case: check the name when it resolves here. The proxy does the dialing."""
    port = request.url.port or (443 if request.url.scheme == "https" else 80)
    try:
        await asyncio.to_thread(checked_addresses, request.url.host, port)
    except UnsafeProbeURL as e:
        raise httpx.ConnectError(str(e), request=request) from BlockedAddress(str(e))
    except OSError:
        return


def guarded_client(**kwargs) -> httpx.AsyncClient:
    """httpx client for a URL a user supplied: an n8n instance, an MCP server, Ollama, Qdrant.

    Every connection, redirects included, is checked as it is dialed. Outside cloud mode the rule is
    `assert_safe_probe_url`'s: loopback and private addresses pass, link-local (cloud metadata), multicast and
    reserved ones do not, and `AGD_EGRESS_ALLOW_CIDRS` narrows it. In cloud mode only public or allowlisted
    addresses pass. Takes the keyword arguments of `httpx.AsyncClient`.
    """
    if kwargs.get("trust_env", True) and _env_proxy():
        hooks = dict(kwargs.pop("event_hooks", None) or {})
        hooks["request"] = [_check_before_proxy, *hooks.get("request", [])]
        return httpx.AsyncClient(event_hooks=hooks, **kwargs)
    return httpx.AsyncClient(transport=GuardedTransport(verify=kwargs.pop("verify", True)), **kwargs)


def is_loopback_http(url: str) -> bool:
    """`http://localhost[:port]/...` by parsed host, for the development exception to https-only."""
    parsed = urlparse((url or "").strip())
    return parsed.scheme == "http" and (parsed.hostname or "") in ("localhost", "127.0.0.1", "::1")


def tls_verify() -> bool:
    """Global TLS certificate verification default for outbound httpx clients.

    Default on; flip off only for self-signed services on a private LAN via
    ``AGD_TLS_VERIFY=false``. Every outbound client in the app should pass this
    as ``verify=`` so the flag behaves consistently.

    Prefer :func:`tls_verify_for_instance` on any call that targets a specific
    n8n instance: one self-signed box should not cost the whole fleet its cert
    checking.
    """
    val = os.environ.get("AGD_TLS_VERIFY", "true").strip().lower()
    return val not in ("0", "false", "no", "off")


def tls_verify_for_instance(inst: dict | None) -> bool:
    """TLS verification for one n8n instance.

    An instance carrying an explicit ``tls_verify`` wins; otherwise the global
    ``AGD_TLS_VERIFY`` applies. This exists so an operator with one self-signed
    LAN box can turn verification off for that box alone instead of setting
    AGD_TLS_VERIFY=false and silently disabling cert checks for every outbound
    call in the app, including the ones to public HTTPS providers.
    """
    if inst is not None and "tls_verify" in inst:
        return bool(inst["tls_verify"])
    return tls_verify()
