"""Integration provider registry + auto-discovery.

Same pattern as `backend.adapters`: walks `backend/integrations/providers/`
on first access, imports each module, registers `IntegrationProvider`
subclasses by `PROVIDER_KEY`. Import failures are caught + logged so one
broken provider can't block app startup.

Public API:
    list_providers()                -> list[dict] provider manifest
    get_provider_class(key)         -> type[IntegrationProvider]
    get_provider(integration_row)   -> IntegrationProvider
"""

from __future__ import annotations

import importlib
import inspect
import logging
import pkgutil
from typing import Any

from backend.integrations.base import IntegrationProvider

logger = logging.getLogger(__name__)

_REGISTRY: dict[str, type[IntegrationProvider]] = {}
_DISCOVERED = False


def _discover() -> None:
    global _DISCOVERED
    if _DISCOVERED:
        return

    try:
        providers_pkg = importlib.import_module("backend.integrations.providers")
    except Exception as e:
        logger.warning("integrations.providers package missing or unimportable: %s", e)
        _DISCOVERED = True
        return

    pkg_path = getattr(providers_pkg, "__path__", None)
    if not pkg_path:
        _DISCOVERED = True
        return

    for _finder, mod_name, _is_pkg in pkgutil.iter_modules(pkg_path):
        full = f"backend.integrations.providers.{mod_name}"
        try:
            mod = importlib.import_module(full)
        except Exception:
            logger.exception("failed to import integration provider %s (skipped)", full)
            continue

        for _, obj in inspect.getmembers(mod, inspect.isclass):
            if obj is IntegrationProvider:
                continue
            if not issubclass(obj, IntegrationProvider):
                continue
            key = getattr(obj, "PROVIDER_KEY", "")
            if not key:
                logger.warning(
                    "provider %s.%s has empty PROVIDER_KEY; skipped", full, obj.__name__
                )
                continue
            existing = _REGISTRY.get(key)
            if existing is not None and existing is not obj:
                logger.warning(
                    "integration PROVIDER_KEY collision for %r: %s replaces %s",
                    key, obj.__name__, existing.__name__,
                )
            _REGISTRY[key] = obj
            logger.info("registered integration %r -> %s", key, obj.__name__)

    _DISCOVERED = True


def _ensure_discovered() -> None:
    if not _DISCOVERED:
        _discover()


def list_providers() -> list[dict]:
    """Return the provider manifest for the frontend integrations page."""
    _ensure_discovered()
    out: list[dict] = []
    for key, cls in sorted(_REGISTRY.items()):
        out.append(
            {
                "key": key,
                "display_name": cls.DISPLAY_NAME or key,
                "kind": cls.KIND,
                "config_schema": cls.get_config_schema(),
            }
        )
    return out


def get_provider_class(provider_key: str) -> type[IntegrationProvider]:
    _ensure_discovered()
    if provider_key not in _REGISTRY:
        raise KeyError(f"no provider registered for {provider_key!r}")
    return _REGISTRY[provider_key]


def get_provider(integration: dict[str, Any]) -> IntegrationProvider:
    """Construct a provider for the given integrations row.

    Args:
        integration: A dict with `id`, `provider`, and decrypted `config`
                     (or `config_json` that's been parsed + decrypted).
    """
    provider_key = integration.get("provider", "")
    if not provider_key:
        raise ValueError("integration is missing 'provider' field")
    cls = get_provider_class(provider_key)
    config = integration.get("config") or integration.get("config_json") or {}
    if isinstance(config, str):
        import json
        try:
            config = json.loads(config)
        except Exception:
            config = {}
    return cls(integration_id=integration.get("id", ""), config=config)


def _reset_registry_for_tests() -> None:
    """Test helper: clear registry + force re-discovery. Not public API."""
    global _DISCOVERED
    _REGISTRY.clear()
    _DISCOVERED = False


__all__ = [
    "list_providers",
    "get_provider_class",
    "get_provider",
]
