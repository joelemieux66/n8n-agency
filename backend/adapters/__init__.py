"""Platform adapter registry + auto-discovery.

Walks `backend/adapters/platforms/` at import time, imports each module,
and picks up `PlatformAdapter` subclasses by their `PLATFORM_KEY` attr.
Import failures are caught + logged so a single broken adapter can't
prevent the app from starting — Phase 1 will add adapters incrementally
and this isolation is what lets an in-progress adapter land on a branch
without crashing the whole app.

Public API:
    list_platforms()           -> list[dict] adapter manifest
    get_adapter_class(key)     -> type[PlatformAdapter]
    get_adapter(instance_dict) -> PlatformAdapter   (constructed)
"""

from __future__ import annotations

import importlib
import inspect
import logging
import pkgutil
from typing import Any

from backend.adapters.base import PlatformAdapter

logger = logging.getLogger(__name__)

_REGISTRY: dict[str, type[PlatformAdapter]] = {}
_DISCOVERED = False


def _discover() -> None:
    """Populate `_REGISTRY` from `backend.adapters.platforms.*`. Idempotent."""
    global _DISCOVERED
    if _DISCOVERED:
        return

    try:
        platforms_pkg = importlib.import_module("backend.adapters.platforms")
    except Exception as e:
        logger.warning("adapters.platforms package missing or unimportable: %s", e)
        _DISCOVERED = True
        return

    pkg_path = getattr(platforms_pkg, "__path__", None)
    if not pkg_path:
        _DISCOVERED = True
        return

    for _finder, mod_name, is_pkg in pkgutil.iter_modules(pkg_path):
        full = f"backend.adapters.platforms.{mod_name}"
        try:
            mod = importlib.import_module(full)
        except Exception:
            # Isolation: a broken adapter module must not block app startup.
            logger.exception("failed to import adapter module %s (skipped)", full)
            continue

        for _, obj in inspect.getmembers(mod, inspect.isclass):
            if obj is PlatformAdapter:
                continue
            if not issubclass(obj, PlatformAdapter):
                continue
            key = getattr(obj, "PLATFORM_KEY", "")
            if not key:
                logger.warning(
                    "adapter %s.%s has empty PLATFORM_KEY; skipped", full, obj.__name__
                )
                continue
            existing = _REGISTRY.get(key)
            if existing is not None and existing is not obj:
                logger.warning(
                    "adapter PLATFORM_KEY collision for %r: %s replaces %s",
                    key, obj.__name__, existing.__name__,
                )
            _REGISTRY[key] = obj
            logger.info("registered adapter %r -> %s", key, obj.__name__)

    _DISCOVERED = True


def _ensure_discovered() -> None:
    if not _DISCOVERED:
        _discover()


def list_platforms() -> list[dict]:
    """Return the adapter manifest for the frontend platform picker."""
    _ensure_discovered()
    out: list[dict] = []
    for key, cls in sorted(_REGISTRY.items()):
        out.append(
            {
                "key": key,
                "display_name": cls.DISPLAY_NAME or key,
                "supports_streaming": bool(cls.SUPPORTS_STREAMING),
                "supports_cost_data": bool(cls.SUPPORTS_COST_DATA),
                "config_schema": cls.get_config_schema(),
            }
        )
    return out


def get_adapter_class(platform_key: str) -> type[PlatformAdapter]:
    """Look up the adapter class for a platform key. Raises KeyError on miss."""
    _ensure_discovered()
    if platform_key not in _REGISTRY:
        raise KeyError(f"no adapter registered for platform {platform_key!r}")
    return _REGISTRY[platform_key]


def get_adapter(instance: dict[str, Any]) -> PlatformAdapter:
    """Construct an adapter for the given instance row.

    Args:
        instance: A dict with at minimum `id`, `platform`, and the decrypted
                  `config` (or `adapter_config_json` parsed into a dict).
                  Callers are responsible for decrypting any Fernet-wrapped
                  config fields before passing them here.
    """
    platform = instance.get("platform", "")
    if not platform:
        raise ValueError("instance is missing 'platform' field")
    cls = get_adapter_class(platform)
    config = instance.get("config") or instance.get("adapter_config_json") or {}
    if isinstance(config, str):
        # adapter_config_json came through un-parsed. Callers should parse
        # and decrypt before invoking us, but handle the easy case.
        import json
        try:
            config = json.loads(config)
        except Exception:
            config = {}
    return cls(instance_id=instance.get("id", ""), config=config)


def _reset_registry_for_tests() -> None:
    """Test helper: clear the registry + force re-discovery on next call.
    Not part of the public API."""
    global _DISCOVERED
    _REGISTRY.clear()
    _DISCOVERED = False


__all__ = [
    "list_platforms",
    "get_adapter_class",
    "get_adapter",
]
