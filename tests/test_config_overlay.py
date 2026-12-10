"""Tests for backend.config_overlay — generic config overlay loader.

Covers:
1. load_config_overlay() returns {} when file is missing.
2. load_config_overlay() returns parsed dict when file exists.
3. apply_overlay_to_settings() applies overlay values when the field is at its default.
4. apply_overlay_to_settings() does NOT overwrite when the field has a non-default value.
5. Simulated restart: write vault overlay, load it, apply it, assert URLs are set.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.config_overlay import apply_overlay_to_settings, load_config_overlay

# ── load_config_overlay ───────────────────────────────────────────────────────


def test_load_returns_empty_when_file_missing(tmp_path: Path) -> None:
    """Returns {} when data/config.json does not exist."""
    missing = tmp_path / "no-such-file.json"
    with patch("backend.config_overlay._CONFIG_FILE", missing):
        result = load_config_overlay()
    assert result == {}


def test_load_returns_parsed_dict(tmp_path: Path) -> None:
    """Returns the parsed JSON dict when the file is present and valid."""
    cfg = tmp_path / "config.json"
    payload = {"vault": {"admin_url": "http://vault:7081", "proxy_url": "http://vault:7080"}, "instances": []}
    cfg.write_text(json.dumps(payload))
    with patch("backend.config_overlay._CONFIG_FILE", cfg):
        result = load_config_overlay()
    assert result["vault"]["admin_url"] == "http://vault:7081"
    assert result["instances"] == []


def test_load_returns_empty_on_malformed_json(tmp_path: Path) -> None:
    """Returns {} and logs a warning when the file contains invalid JSON."""
    cfg = tmp_path / "config.json"
    cfg.write_text("{ this is not json }")
    with patch("backend.config_overlay._CONFIG_FILE", cfg):
        result = load_config_overlay()
    assert result == {}


# ── apply_overlay_to_settings ─────────────────────────────────────────────────


def _make_settings(vault_admin_url=None, vault_proxy_url=None):
    """Return a minimal settings-like namespace."""
    return SimpleNamespace(vault_admin_url=vault_admin_url, vault_proxy_url=vault_proxy_url)


def test_apply_sets_values_when_at_default() -> None:
    """Overlay values are applied when settings fields are at their default (None)."""
    settings = _make_settings()  # both None
    overlay = {"vault": {"admin_url": "http://vault:7081", "proxy_url": "http://vault:7080"}}
    apply_overlay_to_settings(settings, overlay)
    assert settings.vault_admin_url == "http://vault:7081"
    assert settings.vault_proxy_url == "http://vault:7080"


def test_apply_does_not_overwrite_env_supplied_value() -> None:
    """Overlay must NOT overwrite a field that already has a non-default value (env wins)."""
    settings = _make_settings(
        vault_admin_url="http://env-supplied:7081",
        vault_proxy_url="http://env-supplied:7080",
    )
    overlay = {"vault": {"admin_url": "http://overlay:7081", "proxy_url": "http://overlay:7080"}}
    apply_overlay_to_settings(settings, overlay)
    # Values must be unchanged — env value wins.
    assert settings.vault_admin_url == "http://env-supplied:7081"
    assert settings.vault_proxy_url == "http://env-supplied:7080"


def test_apply_env_wins_partial() -> None:
    """When one field is env-supplied and the other is default, only the default-valued field is updated."""
    settings = _make_settings(vault_admin_url="http://env-admin:7081", vault_proxy_url=None)
    overlay = {"vault": {"admin_url": "http://overlay:7081", "proxy_url": "http://overlay:7080"}}
    apply_overlay_to_settings(settings, overlay)
    assert settings.vault_admin_url == "http://env-admin:7081"   # env wins
    assert settings.vault_proxy_url == "http://overlay:7080"     # overlay applied


def test_apply_ignores_unknown_sections() -> None:
    """Unknown overlay sections do not raise or corrupt settings."""
    settings = _make_settings()
    overlay = {"workers": {"my-worker": {"transport_url": "http://..."}}, "future_key": "val"}
    apply_overlay_to_settings(settings, overlay)
    # Known fields untouched.
    assert settings.vault_admin_url is None
    assert settings.vault_proxy_url is None


def test_apply_skips_scalar_top_level_values() -> None:
    """Scalar top-level values in the overlay are ignored (only dicts are processed)."""
    settings = _make_settings()
    overlay = {"vault": "not-a-dict", "instances": []}
    apply_overlay_to_settings(settings, overlay)
    assert settings.vault_admin_url is None


# ── Simulated restart ─────────────────────────────────────────────────────────


def test_simulated_restart_vault_urls_survive(tmp_path: Path) -> None:
    """End-to-end: write vault overlay to config.json, load it, apply it, assert URLs set."""
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({
        "vault": {
            "admin_url": "http://vault:7081",
            "proxy_url": "http://vault:7080",
        },
        "instances": [],
    }))

    with patch("backend.config_overlay._CONFIG_FILE", cfg):
        overlay = load_config_overlay()

    settings = _make_settings()  # fresh restart — fields at default (None)
    apply_overlay_to_settings(settings, overlay)

    assert settings.vault_admin_url == "http://vault:7081"
    assert settings.vault_proxy_url == "http://vault:7080"
