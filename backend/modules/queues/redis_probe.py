"""A read-only RESP client for sampling a queue's Redis.

Deliberately not redis-py: the command surface is six verbs and the allowlist is
enforced here, so no code path can ever write to a customer's Redis.
"""

from __future__ import annotations

import asyncio
import ssl
from typing import Any, Optional

from backend.net import checked_addresses

ALLOWED = frozenset({"PING", "INFO", "LLEN", "ZCARD", "SCARD", "AUTH", "SELECT"})


class RedisProbeError(RuntimeError):
    pass


def encode(*parts: str) -> bytes:
    out = [f"*{len(parts)}\r\n".encode()]
    for p in parts:
        b = p.encode()
        out.append(f"${len(b)}\r\n".encode() + b + b"\r\n")
    return b"".join(out)


async def _read_reply(reader: asyncio.StreamReader) -> Any:
    line = await reader.readline()
    if not line:
        raise RedisProbeError("connection closed")
    kind, body = line[:1], line[1:-2]
    if kind == b"+":
        return body.decode()
    if kind == b"-":
        raise RedisProbeError(body.decode())
    if kind == b":":
        return int(body)
    if kind == b"$":
        n = int(body)
        if n < 0:
            return None
        data = await reader.readexactly(n + 2)
        return data[:-2].decode(errors="replace")
    if kind == b"*":
        n = int(body)
        if n < 0:
            return None
        return [await _read_reply(reader) for _ in range(n)]
    raise RedisProbeError(f"unexpected reply {line[:20]!r}")


class RedisProbe:
    def __init__(self, host: str, port: int = 6379, password: str = "", db: int = 0, tls: bool = False,
                 timeout_s: float = 3.0) -> None:
        self.host, self.port, self.password = host, port, password
        self.db, self.tls, self.timeout_s = db, tls, timeout_s
        self._r: Optional[asyncio.StreamReader] = None
        self._w: Optional[asyncio.StreamWriter] = None

    async def __aenter__(self) -> "RedisProbe":
        ctx = ssl.create_default_context() if self.tls else None
        # Resolve, check and dial one address, as the HTTP clients do. Raises UnsafeProbeURL when refused.
        ips = await asyncio.wait_for(asyncio.to_thread(checked_addresses, self.host, self.port), self.timeout_s)
        last: Optional[Exception] = None
        for ip in ips:
            try:
                self._r, self._w = await asyncio.wait_for(
                    asyncio.open_connection(ip, self.port, ssl=ctx, server_hostname=self.host if ctx else None),
                    self.timeout_s)
                break
            except (OSError, asyncio.TimeoutError) as exc:
                last = exc
        else:
            raise last or OSError(f"{self.host} has no address")
        if self.password:
            await self.cmd("AUTH", self.password)
        if self.db:
            await self.cmd("SELECT", str(self.db))
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self._w is not None:
            self._w.close()
            try:
                await self._w.wait_closed()
            except Exception:  # noqa: BLE001 - closing is best effort
                pass

    async def cmd(self, verb: str, *args: str) -> Any:
        verb = verb.upper()
        if verb not in ALLOWED:
            raise RedisProbeError(f"{verb} is not a read-only probe command")
        assert self._r is not None and self._w is not None
        self._w.write(encode(verb, *args))
        await self._w.drain()
        return await asyncio.wait_for(_read_reply(self._r), self.timeout_s)

    async def info(self, *sections: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for section in sections or ("default",):
            raw = await self.cmd("INFO", section)
            for line in str(raw or "").splitlines():
                if ":" in line and not line.startswith("#"):
                    k, _, v = line.partition(":")
                    out[k.strip()] = v.strip()
        return out
