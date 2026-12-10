"""agd_runtime.containers — container handle with verb allow-list enforcement.

Spec: docs/specs/d1-agent-resource-bindings.md §4.3.2 / §9.3

ContainerHandle exposes one method per allowed verb. At call time the handler
re-asserts the verb is in the binding's allow list (defense in depth per §7.2).
Calls route to the dashboard API at http://localhost:3000/api/containers/...
with AGD_SCOPE_TOKEN as a Bearer header when present (matches secrets.py pattern).
"""

from __future__ import annotations

import os
from typing import Any


class BindingDenied(Exception):
    """Raised when a verb is called that is not in the binding's allow-list."""


class ContainerHandle:
    """Proxy handle for container operations bounded by an explicit allow-list.

    Usage:
        logs = await agd.containers["n8n_prod"].logs(tail=100)
        await agd.containers["n8n_prod"].restart()
    """

    def __init__(self, binding: dict[str, Any]) -> None:
        self._binding = binding
        self._container_id = binding["container_id"]
        self._allow: set[str] = set(binding.get("allow", []))

    def _assert_allowed(self, verb: str) -> None:
        if verb not in self._allow:
            raise BindingDenied(
                f"ContainerHandle: verb '{verb}' is not in the allow-list "
                f"for container '{self._binding.get('alias', self._container_id)}' "
                f"(allowed: {sorted(self._allow)})"
            )

    async def inspect(self) -> dict[str, Any]:
        """GET /api/containers/{id}/inspect."""
        self._assert_allowed("inspect")
        return await _api_get(f"/api/containers/{self._container_id}/inspect")

    async def logs(self, tail: int = 200) -> str:
        """GET /api/containers/{id}/logs?tail=N. The route answers Server-Sent Events; returns the lines as text."""
        self._assert_allowed("logs")
        text = await _api_get_text(f"/api/containers/{self._container_id}/logs", params={"tail": tail})
        return "\n".join(_sse_lines(text))

    async def restart(self) -> dict[str, Any]:
        """POST /api/containers/{id}/restart."""
        self._assert_allowed("restart")
        return await _api_post(f"/api/containers/{self._container_id}/restart")

    async def recreate(self) -> dict[str, Any]:
        """POST /api/containers/{id}/recreate."""
        self._assert_allowed("recreate")
        return await _api_post(f"/api/containers/{self._container_id}/recreate")

    async def destroy(self) -> dict[str, Any]:
        """DELETE /api/containers/{id}.

        destroy is never in the default allow-list. The operator must
        explicitly add it in the bindings picker.
        """
        self._assert_allowed("destroy")
        return await _api_delete(f"/api/containers/{self._container_id}")


# ── Internal HTTP helpers ─────────────────────────────────────────────────────


_DASHBOARD_BASE = "http://localhost:3000"


def _auth_headers() -> dict[str, str]:
    token = os.environ.get("AGD_SCOPE_TOKEN", "")
    return {"Authorization": f"Bearer {token}"} if token else {}


async def _api_get(path: str, params: dict | None = None) -> dict[str, Any]:
    import httpx

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(f"{_DASHBOARD_BASE}{path}", params=params, headers=_auth_headers())
            resp.raise_for_status()
            return resp.json()
    except httpx.RequestError as exc:
        raise RuntimeError(f"ContainerHandle: dashboard API unreachable: {exc}") from exc


def _sse_lines(text: str) -> list[str]:
    """Log lines out of the SSE body: each event is `data: <JSON string>`, the last one is "__END__"."""
    import json

    lines: list[str] = []
    for raw in text.splitlines():
        if not raw.startswith("data:"):
            continue
        try:
            value = json.loads(raw[5:].strip())
        except ValueError:
            continue
        if value == "__END__":
            break
        if isinstance(value, str):
            lines.append(value)
    return lines


async def _api_get_text(path: str, params: dict | None = None) -> str:
    import httpx

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(f"{_DASHBOARD_BASE}{path}", params=params, headers=_auth_headers())
            resp.raise_for_status()
            return resp.text
    except httpx.RequestError as exc:
        raise RuntimeError(f"ContainerHandle: dashboard API unreachable: {exc}") from exc


async def _api_delete(path: str) -> dict[str, Any]:
    import httpx

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.delete(f"{_DASHBOARD_BASE}{path}", headers=_auth_headers())
            resp.raise_for_status()
            return resp.json()
    except httpx.RequestError as exc:
        raise RuntimeError(f"ContainerHandle: dashboard API unreachable: {exc}") from exc


async def _api_post(path: str, body: dict | None = None) -> dict[str, Any]:
    import httpx

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(f"{_DASHBOARD_BASE}{path}", json=body or {}, headers=_auth_headers())
            resp.raise_for_status()
            return resp.json()
    except httpx.RequestError as exc:
        raise RuntimeError(f"ContainerHandle: dashboard API unreachable: {exc}") from exc
