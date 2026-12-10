"""Qdrant search over the collections named in SB_COLLECTIONS.

Off until QDRANT_URL, SB_COLLECTIONS and EMBED_BASE_URL are all set.
Dense-only, on the vector named `dense`. Queries get an instruction prefix,
documents do not.
"""

import asyncio
import os
from typing import Any

import httpx

QUERY_INSTRUCTION = "Given a question, retrieve the passages that answer it"

NOT_CONFIGURED = "not configured: set QDRANT_URL, SB_COLLECTIONS and EMBED_BASE_URL"


def _config() -> tuple[str, str, str | None]:
    return (
        os.environ.get("QDRANT_URL", "").strip().rstrip("/"),
        os.environ.get("SB_COLLECTIONS", "").strip(),
        os.environ.get("QDRANT_API_KEY"),
    )


def _embed_config() -> tuple[str, str]:
    return (
        os.environ.get("EMBED_BASE_URL", "").strip().rstrip("/"),
        os.environ.get("EMBED_MODEL", "").strip() or "qwen3-embedding:8b-q8_0",
    )


def configured() -> bool:
    """True when every setting the Qdrant search needs is present."""
    url, collections, _ = _config()
    return bool(url and collections and _embed_config()[0])


async def _embed_query(text: str) -> list[float] | None:
    base_url, model = _embed_config()
    prompt = f"Instruct: {QUERY_INSTRUCTION}\nQuery: {text}"
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.post(
                f"{base_url}/embeddings",
                headers={"Content-Type": "application/json"},
                json={"model": model, "input": [prompt]},
            )
    except httpx.HTTPError:
        return None
    if r.status_code != 200:
        return None
    return r.json()["data"][0]["embedding"]


async def _search_one(
    client: httpx.AsyncClient, url: str, collection: str, vec: list[float],
    limit: int, headers: dict[str, str],
) -> list[dict[str, Any]]:
    r = await client.post(
        f"{url}/collections/{collection}/points/query",
        headers=headers,
        json={"query": vec, "using": "dense", "limit": limit, "with_payload": True},
    )
    if r.status_code >= 400:
        return []
    points = r.json().get("result", {}).get("points", [])
    out = []
    for p in points:
        payload = p.get("payload") or {}
        out.append(
            {
                "id": p.get("id"),
                "score": p.get("score"),
                "text": payload.get("text", ""),
                "source": payload.get("source", ""),
                "entity": payload.get("entity", ""),
                "path": payload.get("path", ""),
                "title": payload.get("title", ""),
                "heading": payload.get("heading", ""),
                "collection": collection,
            }
        )
    return out


async def search(query: str, limit: int = 10) -> dict[str, Any]:
    if not configured():
        return {"configured": False, "error": NOT_CONFIGURED, "results": []}
    url, collections_csv, qdrant_key = _config()
    collections = [c.strip() for c in collections_csv.split(",") if c.strip()]

    vec = await _embed_query(query)
    if not vec:
        return {"error": "embedding failed (embedding endpoint unreachable?)", "results": []}

    headers = {"Content-Type": "application/json"}
    if qdrant_key:
        headers["api-key"] = qdrant_key

    async with httpx.AsyncClient(timeout=30) as client:
        batches = await asyncio.gather(
            *(_search_one(client, url, c, vec, limit, headers) for c in collections),
            return_exceptions=True,
        )

    results: list[dict[str, Any]] = []
    for b in batches:
        if isinstance(b, list):
            results.extend(b)

    results.sort(key=lambda r: r.get("score") or 0, reverse=True)
    return {
        "query": query,
        "collections": collections,
        "results": results[:limit],
    }
