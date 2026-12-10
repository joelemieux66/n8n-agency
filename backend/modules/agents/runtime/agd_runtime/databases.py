"""agd_runtime.databases — lazy DSN assembly for database bindings.

Spec: docs/specs/d1-agent-resource-bindings.md §4.3.1 / §9.3

DatabaseHandle wraps a resolved database binding. The DSN is assembled lazily
on first call to .dsn() so the secret is only fetched when the agent actually
needs a DB connection.
"""

from __future__ import annotations

from typing import Any


class DatabaseHandle:
    """Lazy DSN handle for a database binding.

    Usage in agent code:
        dsn = await agd.databases["ops_db"].dsn()
        # dsn = "postgres://ageniusdesk:<password>@10.0.0.1:5432/mydb?sslmode=disable"
    """

    def __init__(self, binding: dict[str, Any], secrets_client: Any) -> None:
        self._binding = binding
        self._secrets = secrets_client
        self._cached_dsn: str | None = None

    async def dsn(self) -> str:
        """Assemble and return the connection DSN.

        Fetches the password secret on first call; caches the result for the
        lifetime of the handle (the grant is valid for the run duration).
        """
        if self._cached_dsn is not None:
            return self._cached_dsn

        b = self._binding
        family = b.get("image_family", "postgres")
        host = b.get("host", "127.0.0.1")
        port = b.get("port", _default_port(family))
        database = b.get("database") or _default_db(family)
        read_only = b.get("read_only", True)
        secret_ref = b.get("secret_ref")

        password = ""
        if secret_ref:
            # secret_ref is "$NAME"; alias used to fetch via grant is the alias
            # the binding declared. We use the binding's alias, not the raw $NAME,
            # because the grant is keyed by alias.
            alias = b.get("alias", "")
            password = await self._secrets.get(alias) if alias else ""

        self._cached_dsn = _assemble_dsn(family, host, port, database, password, read_only)
        return self._cached_dsn


# ── DSN assembly ─────────────────────────────────────────────────────────────


def _default_port(family: str) -> int:
    return {"postgres": 5432, "mysql": 3306, "mariadb": 3306, "mongo": 27017,
            "redis": 6379, "qdrant": 6333}.get(family, 5432)


def _default_db(family: str) -> str:
    return {"redis": "0", "mongo": "admin"}.get(family, "postgres")


def _assemble_dsn(
    family: str, host: str, port: int, database: str, password: str, read_only: bool
) -> str:
    """Assemble a connection string for the given image family.

    read_only=True appends image-family-specific read-only options per spec §4.3.1.
    """
    user = "ageniusdesk"
    pw_part = f":{password}" if password else ""

    if family in ("postgres",):
        base = f"postgres://{user}{pw_part}@{host}:{port}/{database}?sslmode=disable"
        if read_only:
            base += "&options=-csession_authorization%3Dreadonly"
        return base

    if family in ("mysql", "mariadb"):
        base = f"mysql://{user}{pw_part}@{host}:{port}/{database}"
        return base

    if family == "mongo":
        base = f"mongodb://{user}{pw_part}@{host}:{port}/{database}"
        if read_only:
            base += "?readPreference=secondaryPreferred"
        return base

    if family == "redis":
        base = f"redis://:{password}@{host}:{port}/{database}" if password else f"redis://{host}:{port}/{database}"
        # READONLY is sent after connect; we can only hint it in the URL via scheme
        return base

    if family == "qdrant":
        return f"http://{host}:{port}"

    # Unknown family — generic host:port
    return f"{family}://{user}{pw_part}@{host}:{port}/{database}"
