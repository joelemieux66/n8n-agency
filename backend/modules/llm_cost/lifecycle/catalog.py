"""Lifecycle catalog: public deprecation feeds parsed per platform, merged by layer, matched to refs."""

from __future__ import annotations

import datetime as dt
import logging
import os
import re
from typing import Any, Iterable, Optional

import httpx

from backend.modules.llm_cost.lifecycle.keys import (
    feed_platform,
    lifecycle_key,
    looks_like_model_id,
    match_platforms,
    split_date,
)

logger = logging.getLogger(__name__)

DEPRECATIONS_INFO_URL = "https://deprecations.info/v1/deprecations.json"
ENDOFLIFE_URLS = {
    "anthropic": "https://endoflife.date/api/v1/products/claude/",
    "openai": "https://endoflife.date/api/v1/products/openai-api-models/",
}
SOURCES = ("deprecations_info", "endoflife", "genai_prices")
# Merge order, lowest precedence first; overrides apply after all of these.
LAYER_ORDER = ("genai_prices", "endoflife", "deprecations_info")
FEED_LAYERS = ("endoflife", "deprecations_info")
# endoflife.date products whose eolFrom is the earliest date a model may retire, not a retirement date.
EARLIEST_ONLY_PLATFORMS = ("anthropic",)
LATEST_SUFFIX = "-latest"

ACTIVE, DEPRECATED, RETIRED, UNKNOWN, IGNORED = "active", "deprecated", "retired", "unknown", "ignored"
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def catalog_id(platform: str, key: str) -> str:
    return f"{platform}:{key}"


def _date(v: Any) -> Optional[str]:
    s = str(v or "").strip()[:10]
    return s if _ISO.match(s) else None


def _earliest(*dates: Optional[str]) -> Optional[str]:
    vals = [d for d in dates if d]
    return min(vals) if vals else None


def _replacements(values: Iterable[Any]) -> list[str]:
    out: list[str] = []
    for v in values or []:
        s = str(v or "").strip()
        if s and s.upper() != "N/A" and s not in out:
            out.append(s[:200])
    return out[:8]


def _entry(platform: str, model_id: str, deprecated: bool, deprecated_on: Optional[str], retires_on: Optional[str],
           replacements: list[str], url: str, retires_earliest: Optional[str] = None) -> dict:
    row = {"platform": platform, "model_key": lifecycle_key(model_id), "model_id": model_id,
           "deprecated": deprecated, "deprecated_on": deprecated_on, "retires_on": retires_on,
           "replacements": replacements, "url": url}
    if retires_earliest:
        row["retires_earliest"] = retires_earliest
    return row


# ── parsers ────────────────────────────────────────────────────────────────


def parse_deprecations_info(payload: Any) -> dict[str, dict]:
    """deprecations.info /v1/deprecations.json: every row is a deprecation notice for one platform."""
    items = payload if isinstance(payload, list) else (payload or {}).get("deprecations") or []
    out: dict[str, dict] = {}
    for it in items:
        if not isinstance(it, dict) or not it.get("model_id"):
            continue
        platform = feed_platform(str(it.get("provider") or ""))
        row = _entry(platform, str(it["model_id"]), True,
                     _date(it.get("deprecation_date") or it.get("announcement_date")), _date(it.get("shutdown_date")),
                     _replacements(it.get("replacement_models") or []), str(it.get("url") or "")[:500])
        if not row["model_key"] or not platform:
            continue
        cid = catalog_id(platform, row["model_key"])
        prev = out.get(cid)
        if prev:
            row["deprecated_on"] = _earliest(prev["deprecated_on"], row["deprecated_on"])
            row["retires_on"] = _earliest(prev["retires_on"], row["retires_on"])
            row["replacements"] = prev["replacements"] or row["replacements"]
            row["url"] = prev["url"] or row["url"]
        out[cid] = row
    return out


def parse_endoflife(payload: Any, platform: str) -> dict[str, dict]:
    """endoflife.date v1 product. Dates count only once a model is past active support.

    For the platforms in EARLIEST_ONLY_PLATFORMS, eolFrom goes to `retires_earliest`, never to `retires_on`,
    and isEol does not flag the model.
    """
    releases = (((payload or {}).get("result") or {}).get("releases")) or []
    earliest_only = platform in EARLIEST_ONLY_PLATFORMS
    out: dict[str, dict] = {}
    for rel in releases:
        if not isinstance(rel, dict) or not rel.get("name"):
            continue
        custom = rel.get("custom") or {}
        flagged = bool(rel.get("isEoas") or (rel.get("isEol") and not earliest_only))
        eol = _date(rel.get("eolFrom"))
        names = [str(rel["name"])] + [a.strip() for a in str(custom.get("aliases") or "").split(",") if a.strip()]
        for name in names:
            row = _entry(platform, name, flagged, _date(rel.get("eoasFrom")) if flagged else None,
                         eol if flagged and not earliest_only else None,
                         _replacements([custom.get("recommendedReplacement")]) if flagged else [], "",
                         retires_earliest=eol if earliest_only else None)
            cid = catalog_id(platform, row["model_key"])
            if row["model_key"] and cid not in out:
                out[cid] = row
    return out


def parse_genai_prices() -> dict[str, dict]:
    """genai-prices `deprecated` flag per provider. Status only; absent package means an empty layer."""
    try:
        from genai_prices import data
    except Exception:
        return {}
    out: dict[str, dict] = {}
    for p in getattr(data, "providers", []) or []:
        platform = feed_platform(str(getattr(p, "id", "") or ""))
        for m in getattr(p, "models", []) or []:
            row = _entry(platform, str(getattr(m, "id", "") or ""), bool(getattr(m, "deprecated", False)), None, None,
                         [], "")
            cid = catalog_id(platform, row["model_key"])
            if row["model_key"] and platform and cid not in out:
                out[cid] = row
    return out


# ── fetch ──────────────────────────────────────────────────────────────────


def fetch_disabled() -> bool:
    """AGD_LIFECYCLE_DISABLE_FETCH=1 or AGD_OFFLINE=true."""
    from backend.config import settings

    return os.environ.get("AGD_LIFECYCLE_DISABLE_FETCH") == "1" or bool(settings.agd_offline)


def _tls_verify() -> bool:
    return os.environ.get("AGD_TLS_VERIFY", "true").strip().lower() not in ("0", "false", "no", "off")


async def fetch_json(url: str) -> Any:
    async with httpx.AsyncClient(timeout=20, verify=_tls_verify(), follow_redirects=True) as client:
        resp = await client.get(url, headers={"Accept": "application/json", "User-Agent": "n8n-agency-lifecycle/1"})
        resp.raise_for_status()
        return resp.json()


async def fetch_source(name: str) -> Any:
    """Raw payload for one source. Raises on any failure so the caller keeps last good."""
    if name == "deprecations_info":
        return await fetch_json(DEPRECATIONS_INFO_URL)
    if name == "endoflife":
        return {platform: await fetch_json(url) for platform, url in ENDOFLIFE_URLS.items()}
    raise ValueError(f"unknown lifecycle source {name!r}")


def parse_source(name: str, payload: Any) -> dict[str, dict]:
    if name == "deprecations_info":
        return parse_deprecations_info(payload)
    if name == "endoflife":
        out: dict[str, dict] = {}
        for platform, body in (payload or {}).items():
            for cid, row in parse_endoflife(body, platform).items():
                out.setdefault(cid, row)
        return out
    if name == "genai_prices":
        return parse_genai_prices()
    return {}


# ── merge ──────────────────────────────────────────────────────────────────


def derive_status(deprecated: bool, retires_on: Optional[str], listed: bool, today: str) -> str:
    if retires_on and retires_on <= today:
        return RETIRED
    if deprecated:
        return DEPRECATED
    return ACTIVE if listed else UNKNOWN


def merge(layers: dict[str, dict[str, dict]], today: Optional[str] = None) -> dict[str, dict]:
    """One catalog row per (platform, model). Highest layer wins per field; feed dates take the earliest."""
    today = today or dt.date.today().isoformat()
    ids: set[str] = set()
    for rows in layers.values():
        ids.update(rows)
    out: dict[str, dict] = {}
    for cid in ids:
        hits = [(name, layers[name][cid]) for name in LAYER_ORDER if cid in layers.get(name, {})]
        first = hits[0][1]
        row: dict[str, Any] = {"catalog_id": cid, "platform": first["platform"], "model_key": first["model_key"],
                               "model_id": "", "replacements": [], "source_url": "", "sources": {}}
        deprecated = False
        for name, hit in hits:
            row["model_id"] = hit.get("model_id") or row["model_id"]
            row["replacements"] = hit.get("replacements") or row["replacements"]
            row["source_url"] = hit.get("url") or row["source_url"]
            deprecated = deprecated or bool(hit.get("deprecated"))
            row["sources"][name] = {"deprecated": bool(hit.get("deprecated")),
                                    "deprecated_on": hit.get("deprecated_on"), "retires_on": hit.get("retires_on")}
            if hit.get("retires_earliest"):
                row["sources"][name]["retires_earliest"] = hit["retires_earliest"]
        feed = [hit for name, hit in hits if name in FEED_LAYERS]
        row["deprecated_on"] = _earliest(*(h.get("deprecated_on") for h in feed))
        row["retires_on"] = _earliest(*(h.get("retires_on") for h in feed))
        row["status"] = derive_status(deprecated, row["retires_on"], bool(hits), today)
        out[cid] = row
    return out


def apply_override(row: Optional[dict], override: Optional[dict], key: str, today: str,
                   platform: str = "") -> Optional[dict]:
    """Operator layer on top of one catalog row (or none). `ignore` wins over everything."""
    if not override:
        return row
    base = dict(row) if row else {"catalog_id": catalog_id(platform, key), "platform": platform, "model_key": key,
                                  "model_id": key, "replacements": [], "source_url": "", "sources": {},
                                  "deprecated_on": None, "retires_on": None, "status": UNKNOWN}
    for field in ("deprecated_on", "retires_on"):
        if override.get(field):
            base[field] = override[field]
    if override.get("replacements") is not None:
        base["replacements"] = override["replacements"]
    if override.get("status"):
        base["status"] = override["status"]
    elif override.get("deprecated_on") or override.get("retires_on"):
        base["status"] = derive_status(True, base["retires_on"], True, today)
    elif base["status"] in (ACTIVE, DEPRECATED) and base.get("retires_on") and base["retires_on"] <= today:
        base["status"] = RETIRED
    if override.get("ignore"):
        base["status"] = IGNORED
    base["overridden"] = True
    base["note"] = override.get("note") or ""
    return base


def _newest_dated(platform: str, base: str, catalog: dict[str, dict], strong: bool) -> Optional[str]:
    """Catalog id of the newest dated snapshot of `base` on one platform, or None."""
    dated = []
    for cid, row in catalog.items():
        if row["platform"] != platform or has_evidence(row) != strong:
            continue
        b, d = split_date(row["model_key"])
        if d and b == base:
            dated.append((d, cid))
    return max(dated)[1] if dated else None


def resolve(platform: str, model_raw: str, key: str, catalog: dict[str, dict],
            overrides: dict[str, dict]) -> tuple[Optional[str], str]:
    """(catalog id, match kind) for a ref. Kinds: exact, alias, override, none. Never crosses platforms.

    A `-latest` id maps to its newest dated snapshot first; with no snapshot it resolves like any other id.
    """
    ov = overrides.get(key) or {}
    if ov.get("alias_of"):
        target = lifecycle_key(ov["alias_of"])
        for p in match_platforms(platform, ov["alias_of"]) or [platform]:
            if catalog_id(p, target) in catalog:
                return catalog_id(p, target), "override"
        return None, "override"
    _, date = split_date(key)
    platforms = match_platforms(platform, model_raw or key)
    if key.endswith(LATEST_SUFFIX):
        base = key[: -len(LATEST_SUFFIX)]
        for strong in (True, False):
            for p in platforms:
                cid = _newest_dated(p, base, catalog, strong)
                if cid:
                    return cid, "alias"
    for strong in (True, False):
        for p in platforms:
            cid = catalog_id(p, key)
            if cid in catalog and has_evidence(catalog[cid]) == strong:
                return cid, "exact"
            if date is not None:
                continue
            cid = _newest_dated(p, key, catalog, strong)
            if cid:
                return cid, "alias"
    return None, "none"


def has_evidence(row: dict) -> bool:
    """A feed lists it, or a price list flags it deprecated. A bare price-list entry is weak."""
    sources = row.get("sources") or {}
    return any(n in sources for n in FEED_LAYERS) or bool((sources.get("genai_prices") or {}).get("deprecated"))


def earliest_retirement(row: Optional[dict]) -> Optional[str]:
    """Earliest date a feed says the model may retire. Not a retirement date."""
    dates = [(src or {}).get("retires_earliest") for src in ((row or {}).get("sources") or {}).values()]
    return _earliest(*dates)


def days_until(date: Optional[str], today: str) -> Optional[int]:
    if not date:
        return None
    try:
        return (dt.date.fromisoformat(date) - dt.date.fromisoformat(today)).days
    except ValueError:
        return None


def level_for(row: Optional[dict], today: str, settings: dict) -> Optional[str]:
    """info / warn / error / critical for a referenced model, or None when nothing is due."""
    if not row or row.get("status") in (ACTIVE, UNKNOWN, IGNORED):
        return None
    if row["status"] == RETIRED:
        return "critical"
    days = days_until(row.get("retires_on"), today)
    if days is None:
        return "info"
    if days <= int(settings.get("lifecycle_critical_days", 7)):
        return "critical"
    if days <= int(settings.get("lifecycle_error_days", 30)):
        return "error"
    if days <= int(settings.get("lifecycle_warn_days", 90)):
        return "warn"
    return "info"


def replacement_for(row: Optional[dict], catalog: dict[str, dict], overrides: dict[str, dict],
                    today: str) -> Optional[str]:
    """First replacement id that is not itself deprecated or retired, following the chain on one platform."""
    seen: set[str] = set()
    current = row
    while current:
        nxt = None
        for cand in current.get("replacements") or []:
            if not looks_like_model_id(cand):
                continue
            key = lifecycle_key(cand)
            if key in seen:
                continue
            seen.add(key)
            platform = current.get("platform") or ""
            cid, _ = resolve(platform, cand, key, catalog, overrides)
            crow = apply_override(catalog.get(cid) if cid else None, overrides.get(key), key, today, platform)
            if crow is None or crow.get("status") in (ACTIVE, UNKNOWN):
                return cand
            nxt = crow
            break
        current = nxt
        if len(seen) > 10:
            break
    return None
