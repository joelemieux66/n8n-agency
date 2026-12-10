"""Tests for the themes module: list, get, set active, retired-id migration."""

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

REAL_THEMES_DIR = Path(__file__).parent.parent / "frontend" / "themes"


@pytest.fixture()
def theme_dirs(tmp_path):
    """Create a temp built-in theme directory with one sample theme."""
    builtin = tmp_path / "builtin"
    builtin.mkdir()

    (builtin / "default-dark.json").write_text(json.dumps({
        "name": "Default Dark",
        "author": "Flow Dashboard",
        "colors": {"bg-void": "#0a0a0f", "accent": "#ff6d5a"},
        "fonts": {"body": "system-ui"},
    }))

    # The __init__.py re-exports `router`, shadowing the module name.
    # Patch on the actual module object via sys.modules.
    mod = sys.modules["backend.modules.themes.router"]
    with patch.object(mod, "BUILTIN_THEMES_DIR", builtin):
        yield builtin


class TestBuiltinThemeFiles:
    """The shipped theme files: exactly four, same token keys in each."""

    def test_exactly_four_themes(self):
        from backend.config import THEME_IDS
        shipped = sorted(p.stem for p in REAL_THEMES_DIR.glob("*.json"))
        assert shipped == sorted(THEME_IDS)

    def test_same_token_keys(self):
        from backend.config import THEME_IDS
        keys = {tid: set(json.loads((REAL_THEMES_DIR / f"{tid}.json").read_text())["colors"])
                for tid in THEME_IDS}
        first = keys[THEME_IDS[0]]
        for tid, k in keys.items():
            assert k == first, f"{tid} differs: {k ^ first}"


class TestThemeListing:
    """Test GET /api/themes."""

    async def test_list_themes(self, client, theme_dirs):
        resp = await client.get("/api/themes")
        assert resp.status_code == 200
        themes = resp.json()["themes"]
        assert [t["id"] for t in themes] == ["default-dark"]
        assert themes[0]["name"] == "Default Dark"
        assert themes[0]["builtin"] is True

    async def test_list_real_themes(self, client):
        resp = await client.get("/api/themes")
        assert [t["id"] for t in resp.json()["themes"]] == [
            "n8n-dark", "n8n-light", "default-dark", "default-light"]


class TestThemeGet:
    """Test GET /api/themes/{theme_id}."""

    async def test_get_theme(self, client, theme_dirs):
        resp = await client.get("/api/themes/default-dark")
        assert resp.status_code == 200
        data = resp.json()
        assert data["name"] == "Default Dark"
        assert "colors" in data

    async def test_get_theme_not_found(self, client, theme_dirs):
        resp = await client.get("/api/themes/nonexistent")
        assert resp.status_code == 404

    async def test_get_retired_theme_resolves(self, client, theme_dirs):
        resp = await client.get("/api/themes/matrix")
        assert resp.status_code == 200
        assert resp.json()["name"] == "Default Dark"


class TestSetActiveTheme:
    """Test POST /api/themes/active/{theme_id}."""

    async def test_set_active_theme(self, client, tmp_data_dir):
        resp = await client.post("/api/themes/active/n8n-light")
        assert resp.status_code == 200
        assert resp.json()["theme"] == "n8n-light"

        from backend.config import get_active_theme
        assert get_active_theme() == "n8n-light"

    async def test_set_retired_theme_rejected(self, client, tmp_data_dir):
        resp = await client.post("/api/themes/active/cyberpunk")
        assert resp.status_code == 404


class TestCustomThemesAreNotLoaded:
    """A theme file in data/themes/ is not listed or served, and none can be saved."""

    async def test_data_themes_file_is_ignored(self, client, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        custom = tmp_path / "data" / "themes"
        custom.mkdir(parents=True, exist_ok=True)
        (custom / "my-custom.json").write_text(json.dumps({"name": "Mine", "colors": {"accent": "#123456"}}))

        listed = (await client.get("/api/themes")).json()["themes"]
        assert [t["id"] for t in listed] == ["n8n-dark", "n8n-light", "default-dark", "default-light"]
        assert (await client.get("/api/themes/my-custom")).status_code == 404
        assert (await client.post("/api/themes/active/my-custom")).status_code == 404

    async def test_custom_theme_save_route_is_gone(self, client):
        resp = await client.post("/api/themes", json={"name": "Mine", "colors": {"accent": "#123456"}})
        assert resp.status_code == 405


class TestRetiredThemeMigration:
    """A stored theme id that no longer exists maps to the nearest built-in."""

    @pytest.mark.parametrize("stored,expected", [
        ("cyberpunk", "default-dark"),
        ("matrix", "default-dark"),
        ("minimal", "default-dark"),
        ("n8n-new", "n8n-dark"),
        ("my-custom-theme", "n8n-dark"),
        ("default-light", "default-light"),
        (None, "n8n-dark"),
    ])
    def test_get_active_theme_migrates(self, tmp_data_dir, stored, expected):
        from backend.config import get_active_theme, save_config
        save_config({"theme": stored} if stored else {})
        assert get_active_theme() == expected
