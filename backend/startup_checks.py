"""Configuration checks run first in the lifespan: refuse an unsafe start, warn about a weak one."""

from __future__ import annotations

import logging
import os

from backend.auth import mode
from backend.config import CONFIG_FILE, DATA_DIR, SECRET_KEY_FILE, SECRETS_FILE, settings

logger = logging.getLogger(__name__)


class StartupRefused(RuntimeError):
    """The configuration is unsafe. The message names the setting to change."""


def secret_key_from_env() -> bool:
    return bool(os.environ.get("SECRET_KEY"))


def check_secret_key() -> None:
    """Cloud mode needs SECRET_KEY from the environment. Other modes warn when the file key is used."""
    if secret_key_from_env():
        return
    if mode.is_cloud():
        raise StartupRefused(
            "AGD_AUTH_MODE=cloud needs SECRET_KEY in the environment. Without it the encryption key is the file "
            f"{SECRET_KEY_FILE}, in the same volume as the values it encrypts. Set SECRET_KEY from a secret "
            "manager. To keep existing values readable, set it to the content of that file, then remove the file."
        )
    logger.warning(
        "SECRET_KEY IS NOT SET IN THE ENVIRONMENT. The encryption key is the file %s, stored in the same volume "
        "as data/secrets.json and data/config.json. Anyone who can read that volume can decrypt every stored "
        "secret. Set SECRET_KEY from the environment or a secret manager. To keep existing values readable, set "
        "it to the content of that file, then remove the file.",
        SECRET_KEY_FILE,
    )


def check_open_edge() -> None:
    """Edge mode with AGD_REQUIRE_AUTH off starts only with AGD_ALLOW_OPEN_EDGE=true."""
    if mode.effective() != "edge" or settings.agd_require_auth:
        return
    if not settings.agd_allow_open_edge:
        raise StartupRefused(
            "Edge mode with AGD_REQUIRE_AUTH=false gives every caller that reaches the port the operator role, "
            "with no login. Choose one: AGD_AUTH_MODE=local for accounts and a sign-in page; "
            "AGD_REQUIRE_AUTH=true behind a proxy that authenticates users and strips client-sent identity "
            "headers, or with AGD_ADMIN_TOKEN; or AGD_ALLOW_OPEN_EDGE=true to accept an open install on a port "
            "that only you can reach."
        )
    logger.warning(
        "AGD_ALLOW_OPEN_EDGE is on: edge mode runs with AGD_REQUIRE_AUTH off. Every caller that reaches the "
        "port is an operator. Installation administration (secrets, containers, modules, setup) still needs "
        "the AGD_ADMIN_TOKEN bearer. Keep the port on loopback or behind an authenticating proxy."
    )


def check_cloud_mode() -> None:
    """Cloud mode starts only with AGD_ALLOW_CLOUD_MODE=true."""
    if not mode.is_cloud():
        return
    if not settings.agd_allow_cloud_mode:
        raise StartupRefused(
            "AGD_AUTH_MODE=cloud is not supported in this release. Cloud mode (self-signup, social sign-in, "
            "several organizations per user) is out of scope for now. Set AGD_AUTH_MODE=local for accounts and "
            "a sign-in page, or leave it unset for edge mode. AGD_ALLOW_CLOUD_MODE=true starts cloud mode "
            "anyway, for development and tests only; it is unsupported."
        )
    logger.warning(
        "AGD_ALLOW_CLOUD_MODE is on: cloud mode runs, but it is not supported in this release. Use it for "
        "development and tests only. Supported sign-in modes are edge and local."
    )


def check_data_dir() -> None:
    """The process must own its data: the directory writable, the key and the stores readable.

    The image runs as uid 10001 since 2026-11-24. A data volume written by an older, root image fails here.
    """
    if not DATA_DIR.exists():
        return
    blocked = [str(DATA_DIR)] if not os.access(DATA_DIR, os.W_OK | os.X_OK) else []
    blocked += [str(f) for f in (SECRET_KEY_FILE, CONFIG_FILE, SECRETS_FILE)
                if f.exists() and not os.access(f, os.R_OK | os.W_OK)]
    if not blocked:
        return
    uid, gid = (os.getuid(), os.getgid()) if hasattr(os, "getuid") else ("?", "?")
    raise StartupRefused(
        f"The process runs as uid {uid}, gid {gid} and cannot read or write {', '.join(blocked)}. The image runs "
        "as uid 10001 since 2026-11-24, and a data volume created by an older image belongs to root. Hand the "
        "volume over once, as root: chown -R 10001:10001 /app/data (docs/upgrading.md has the command for each "
        "package). To keep running as root instead, set the container user to 0:0 (AGD_UID=0 and AGD_GID=0 in "
        "the shipped compose files)."
    )


ENGINE_SOCKET = "/var/run/docker.sock"


def check_engine_socket() -> None:
    """Warn when the engine socket is mounted but this user cannot open it."""
    if not os.path.exists(ENGINE_SOCKET) or os.access(ENGINE_SOCKET, os.R_OK | os.W_OK):
        return
    try:
        owner = os.stat(ENGINE_SOCKET).st_gid
    except OSError:
        owner = "?"
    logger.warning(
        "%s is mounted but the process (uid %s) cannot open it, so the Containers view, bundle deploys and "
        "container-isolated modules will fail. The socket belongs to group %s inside the container: add that "
        "group to the container (DOCKER_GID=%s in the shipped compose files, or group_add / --group-add).",
        ENGINE_SOCKET, os.getuid() if hasattr(os, "getuid") else "?", owner, owner,
    )


def run() -> None:
    """Every check, in order. Raises StartupRefused on the first refusal."""
    check_data_dir()
    check_engine_socket()
    check_open_edge()
    check_cloud_mode()
    check_secret_key()
