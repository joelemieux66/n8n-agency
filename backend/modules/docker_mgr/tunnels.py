"""SSH tunnels to remote Docker sockets.

One `ssh -N -L 127.0.0.1:<port>:/var/run/docker.sock user@host` per ssh host,
kept alive for the process; the private key lives in a mode-600 file inside
a 0700 temp dir for the tunnel's life. Host keys are pinned on first use in
data/ssh_known_hosts.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import socket
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import hosts as hosts_mod

logger = logging.getLogger(__name__)

SSH_BIN = "ssh"
KNOWN_HOSTS = Path("data/ssh_known_hosts")
CONNECT_TIMEOUT_S = 20.0


@dataclass
class Tunnel:
    host_id: str
    port: int
    proc: asyncio.subprocess.Process
    keydir: str

    @property
    def alive(self) -> bool:
        return self.proc.returncode is None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


_tunnels: dict[str, Tunnel] = {}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def ssh_args(h: hosts_mod.DockerHost, key_path: str, port: int) -> list[str]:
    return [
        SSH_BIN, "-N",
        "-o", "BatchMode=yes",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", f"UserKnownHostsFile={KNOWN_HOSTS}",
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=3",
        "-o", "IdentitiesOnly=yes",
        "-i", key_path,
        "-p", str(h.port),
        "-L", f"127.0.0.1:{port}:{h.ssh_socket}",
        f"{h.user}@{h.hostname}",
    ]


async def open_tunnel(h: hosts_mod.DockerHost) -> Tunnel:
    key = hosts_mod.resolve(h.ssh_key_ref)
    if not key:
        raise RuntimeError(f"ssh key reference {h.ssh_key_ref!r} did not resolve")
    if not shutil.which(SSH_BIN):
        raise RuntimeError("ssh client not found in the image")
    KNOWN_HOSTS.parent.mkdir(parents=True, exist_ok=True)
    keydir = tempfile.mkdtemp(prefix="agd-ssh-")
    os.chmod(keydir, 0o700)
    key_path = os.path.join(keydir, "id")
    with open(key_path, "w", encoding="utf-8") as fh:
        fh.write(key.rstrip("\n") + "\n")
    os.chmod(key_path, stat.S_IRUSR | stat.S_IWUSR)
    port = _free_port()
    proc = await asyncio.create_subprocess_exec(
        *ssh_args(h, key_path, port),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    t = Tunnel(host_id=h.id, port=port, proc=proc, keydir=keydir)
    deadline = asyncio.get_event_loop().time() + CONNECT_TIMEOUT_S
    while asyncio.get_event_loop().time() < deadline:
        if proc.returncode is not None:
            err = (await proc.stderr.read()).decode("utf-8", "replace") if proc.stderr else ""
            shutil.rmtree(keydir, ignore_errors=True)
            raise RuntimeError(f"ssh exited {proc.returncode}: {err.strip()[:400]}")
        if _port_open(port):
            _tunnels[h.id] = t
            logger.info("ssh tunnel to %s up on 127.0.0.1:%s", h.id, port)
            return t
        await asyncio.sleep(0.25)
    await close_tunnel(t)
    raise RuntimeError(f"ssh tunnel to {h.hostname} did not come up in {CONNECT_TIMEOUT_S:.0f}s")


async def ensure(h: hosts_mod.DockerHost) -> Tunnel:
    t = _tunnels.get(h.id)
    if t and t.alive:
        return t
    if t:
        await close_tunnel(t)
    return await open_tunnel(h)


async def close_tunnel(t: Tunnel) -> None:
    _tunnels.pop(t.host_id, None)
    if t.proc.returncode is None:
        t.proc.terminate()
        try:
            await asyncio.wait_for(t.proc.wait(), timeout=5)
        except asyncio.TimeoutError:
            t.proc.kill()
    shutil.rmtree(t.keydir, ignore_errors=True)


async def close_all() -> None:
    for t in list(_tunnels.values()):
        await close_tunnel(t)


def get(host_id: str) -> Optional[Tunnel]:
    return _tunnels.get(host_id)
