"""Host-services facade: dual-mode (isolated subprocess vs in-process).

A community module cannot import the AgeniusDesk host when it runs in an
out-of-process worker (the `backend` import is blocked in the sandbox). This is
the single place that knows the difference:

  - When AGD_BRIDGE_URL is set (the host spawned us in an isolated subprocess),
    every privileged action goes through the loopback host capability bridge
    (`/api/_host/*`), authed by the per-spawn AGD_BRIDGE_TOKEN.
  - Otherwise (a default in_process install) it calls the host packages directly.

The direct branch imports `backend.*`; AgeniusDesk's module scanner flags those
as host-import HIGH, which is accurate: in_process there is no sandbox, so the
module really does reach host internals. Under isolation this file makes only
HTTP calls to 127.0.0.1 and imports nothing from the host.

Every host op is async here (the bridge path is HTTP); callers await uniformly.
"""

from __future__ import annotations

import os
from typing import Any

import httpx

ISOLATED = bool(os.environ.get("AGD_BRIDGE_URL"))
_BRIDGE_URL = os.environ.get("AGD_BRIDGE_URL", "").rstrip("/")
_BRIDGE_TOKEN = os.environ.get("AGD_BRIDGE_TOKEN", "")
_TIMEOUT = 300.0


class HostError(RuntimeError):
    """A host bridge / host-call failure with an operator-facing message."""


# ── bridge transport (isolated mode) ──────────────────────────────────────────


async def _bridge(path: str, payload: dict) -> httpx.Response:
    headers = {"authorization": f"Bearer {_BRIDGE_TOKEN}"}
    async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
        return await c.post(f"{_BRIDGE_URL}{path}", json=payload, headers=headers)


def _raise_for(resp: httpx.Response, action: str) -> None:
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail")
        except Exception:
            detail = resp.text[:200]
        raise HostError(f"{action} failed (HTTP {resp.status_code}): {detail}")


# ── notes namespace ───────────────────────────────────────────────────────────


async def notes_write(rel: str, content: str) -> dict:
    if ISOLATED:
        r = await _bridge("/api/_host/notes/write", {"path": rel, "content": content})
        _raise_for(r, "notes.write")
        return r.json()
    from backend.modules.notes import storage as vault
    return await vault.write(rel, content)


async def notes_read(rel: str) -> str | None:
    """Note content, or None if it does not exist."""
    if ISOLATED:
        r = await _bridge("/api/_host/notes/read", {"path": rel})
        if r.status_code == 404:
            return None
        _raise_for(r, "notes.read")
        return r.json().get("content")
    from backend.modules.notes import storage as vault
    try:
        return vault.read(rel)
    except FileNotFoundError:
        return None


async def notes_append(rel: str, content: str) -> dict:
    """Append to a note (create if missing)."""
    if ISOLATED:
        r = await _bridge("/api/_host/notes/append", {"path": rel, "content": content})
        _raise_for(r, "notes.append")
        return r.json()
    from backend.modules.notes import storage as vault
    return await vault.append(rel, content)


async def notes_search(query: str, *, tag: str = "", limit: int = 30) -> list[dict]:
    """Full-text vault search. Isolated results are scoped to the module's declared
    read paths host-side; in_process returns the unscoped host search."""
    if ISOLATED:
        r = await _bridge("/api/_host/notes/search", {"query": query, "tag": tag, "limit": limit})
        _raise_for(r, "notes.search")
        return r.json().get("results", [])
    from backend.modules.notes import index
    return await index.search(query, tag or None, limit)


async def notes_move(src: str, dst: str) -> None:
    """Move a note (write dst, archive src). Missing src is a no-op."""
    if ISOLATED:
        r = await _bridge("/api/_host/notes/move", {"src": src, "dst": dst})
        if r.status_code == 404:
            return
        _raise_for(r, "notes.move")
        return
    from backend.modules.notes import storage as vault
    try:
        content = vault.read(src)
    except FileNotFoundError:
        return
    await vault.write(dst, content)
    try:
        await vault.archive(src)
    except FileNotFoundError:
        pass


async def notes_make_folder(rel: str) -> None:
    if ISOLATED:
        r = await _bridge("/api/_host/notes/make-folder", {"rel": rel})
        _raise_for(r, "notes.make_folder")
        return
    from backend.modules.notes import storage as vault
    (vault.VAULT_DIR / rel).mkdir(parents=True, exist_ok=True)


async def notes_list_folders(rel: str) -> list[str]:
    if ISOLATED:
        r = await _bridge("/api/_host/notes/list-folders", {"rel": rel})
        if r.status_code == 404:
            return []
        _raise_for(r, "notes.list_folders")
        return r.json().get("folders", [])
    from backend.modules.notes import storage as vault
    target = vault.VAULT_DIR / rel
    if not target.is_dir():
        return []
    return sorted(
        c.name for c in target.iterdir() if c.is_dir() and not c.is_symlink() and not c.name.startswith(".")
    )


async def notes_list_files(rel: str) -> list[str]:
    if ISOLATED:
        r = await _bridge("/api/_host/notes/list-files", {"rel": rel})
        if r.status_code == 404:
            return []
        _raise_for(r, "notes.list_files")
        return r.json().get("files", [])
    from backend.modules.notes import storage as vault
    target = vault.VAULT_DIR / rel
    if not target.is_dir():
        return []
    return sorted(
        c.name for c in target.iterdir() if c.is_file() and not c.is_symlink() and not c.name.startswith(".")
    )


async def remove_empty_dir(rel: str) -> None:
    """Prune an empty directory (cosmetic cleanup after a move). No-op under
    isolation: the bridge has no rmdir, and leaving an empty folder is harmless."""
    if ISOLATED:
        return
    from backend.modules.notes import storage as vault
    target = vault.VAULT_DIR / rel
    try:
        if target.is_dir() and not any(target.iterdir()):
            target.rmdir()
    except OSError:
        pass


async def ensure_research_root() -> None:
    """Ensure the vault + research/ exist. The host ensures the vault at startup
    under isolation; in_process we ensure it ourselves."""
    if not ISOLATED:
        from backend.modules.notes import storage as vault
        vault.ensure_vault()
    await notes_make_folder("research")


# ── assistant namespace (isolated mode only; in_process uses llm.py directly) ──


async def assistant_models(provider: str) -> dict:
    if ISOLATED:
        response = await _bridge("/api/_host/assistant/models", {"provider": provider})
        _raise_for(response, "assistant.models")
        return response.json()
    from backend.modules._runtime.bridge import model_catalog
    return await model_catalog(provider)


async def assistant_complete(system: str, user: str, *, model: str = "", max_tokens: int = 8000) -> str:
    r = await _bridge(
        "/api/_host/assistant/complete",
        {"system": system, "user": user, "model": model, "max_tokens": max_tokens},
    )
    _raise_for(r, "assistant.complete")
    return r.json().get("text", "")


# ── http.request namespace (sidecars through the host bridge) ────────────────

MODULE_ID = "youtube-research"


async def _http_via_bridge(payload: dict, timeout: float) -> dict:
    headers = {"authorization": f"Bearer {_BRIDGE_TOKEN}"}
    async with httpx.AsyncClient(timeout=timeout) as c:
        r = await c.post(f"{_BRIDGE_URL}/api/_host/http/request", json=payload, headers=headers)
    _raise_for(r, "http.request")
    return r.json()


async def _grant_via_bridge() -> list[dict]:
    headers = {"authorization": f"Bearer {_BRIDGE_TOKEN}"}
    async with httpx.AsyncClient(timeout=10.0) as c:
        r = await c.get(f"{_BRIDGE_URL}/api/_host/http/endpoints", headers=headers)
    _raise_for(r, "http.endpoints")
    return list(r.json().get("endpoints") or [])


async def _http_in_process(payload: dict) -> dict:
    from backend.modules._runtime import http_bridge  # the one permitted host import

    try:
        return await http_bridge.request(MODULE_ID, payload)
    except http_bridge.HttpBridgeError as e:
        raise HostError(f"http.request failed (HTTP {e.status}): {e.detail}")


def _grant_in_process() -> list[dict]:
    from backend.modules._runtime import http_bridge

    return http_bridge.grant_summary(MODULE_ID)


async def http_request(
    endpoint: str,
    method: str = "GET",
    path: str = "",
    query: dict | None = None,
    headers: dict | None = None,
    body: Any = None,
    timeout: float = _TIMEOUT,
) -> dict:
    """Host-mediated call to a declared endpoint: `{status, headers, body, truncated}`.
    `status` is the upstream status; HostError only on transport or policy failure."""
    payload = {"endpoint": endpoint, "method": method, "path": path,
               "query": query, "headers": headers, "body": body}
    if ISOLATED:
        return await _http_via_bridge(payload, timeout)
    return await _http_in_process(payload)


async def http_grant(endpoint: str) -> dict:
    """What the operator granted on `endpoint`: `{status, methods, host}`. Never raises."""
    try:
        eps = await _grant_via_bridge() if ISOLATED else _grant_in_process()
    except Exception:
        eps = []
    for ep in eps:
        if ep.get("id") == endpoint:
            methods = [m.upper() for m in ep.get("methods") or []]
            return {"status": ep.get("status", "unknown"), "methods": methods, "host": ep.get("host", "")}
    return {"status": "unknown", "methods": [], "host": ""}
