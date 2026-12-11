"""Theme API routes: list, get and set the active theme.

There are exactly four built-in themes (frontend/themes/*.json). Retired ids
resolve to the nearest built-in theme (backend.config.resolve_theme_id).
"""

import json
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException

from backend.config import RETIRED_THEME_IDS, THEME_IDS, load_config, resolve_theme_id, save_config
from backend.roles import require_install_org

router = APIRouter(prefix="/api/themes", tags=["themes"])

BUILTIN_THEMES_DIR = Path(__file__).parent.parent.parent.parent / "frontend" / "themes"


def _load_theme_file(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except Exception:
        return None


@router.get("")
async def list_themes():
    """List the built-in themes, in THEME_IDS order."""
    themes = []
    for theme_id in THEME_IDS:
        theme = _load_theme_file(BUILTIN_THEMES_DIR / f"{theme_id}.json")
        if theme:
            themes.append({
                "id": theme_id,
                "name": theme.get("name", theme_id),
                "author": theme.get("author", ""),
                "scheme": theme.get("scheme", "dark"),
                "builtin": True,
                "colors": theme.get("colors", {}),
            })
    return {"themes": themes}


@router.get("/{theme_id}")
async def get_theme(theme_id: str):
    """Get a built-in theme by id. Retired ids resolve to their replacement."""
    if theme_id not in THEME_IDS and theme_id not in RETIRED_THEME_IDS:
        raise HTTPException(status_code=404, detail="Theme not found")
    theme = _load_theme_file(BUILTIN_THEMES_DIR / f"{resolve_theme_id(theme_id)}.json")
    if theme is None:
        raise HTTPException(status_code=404, detail="Theme not found")
    return theme


@router.post("/active/{theme_id}", dependencies=[Depends(require_install_org("operator"))])
async def set_active_theme(theme_id: str):
    """Set the active theme, the default for every org. Only the four built-in ids are accepted; only the install's
    own org sets it in local and cloud mode."""
    if theme_id not in THEME_IDS:
        raise HTTPException(status_code=404, detail="Theme not found")
    config = load_config()
    config["theme"] = theme_id
    save_config(config)
    return {"theme": theme_id}
