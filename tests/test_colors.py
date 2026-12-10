"""Instance and workspace colours are plain CSS colours (issue #22).

The frontend writes the colour into `style` attributes. The server refuses anything
that could end the declaration on write, and reads a stored bad value as empty.
"""

import pytest
from pydantic import ValidationError

from backend.colors import clean_color, is_valid_color, require_color

ACCEPTED = [
    "",
    "#f00",
    "#f00a",
    "#ff6d5a",
    "#FF91ACcc",
    "red",
    "RebeccaPurple",
    "transparent",
    "rgb(255, 0, 0)",
    "rgba(255,0,0,0.5)",
    "rgb(255 0 0 / 50%)",
    "hsl(120, 50%, 50%)",
    "hsla(120 50% 50% / 0.3)",
]

REFUSED = [
    "red;position:fixed;inset:0;z-index:99999;background-image:url(https://evil.example/x.png)",
    "#f00');window.__xss=1;//\" onmouseover=\"window.__xss2=1",
    "#ff",
    "#fffff",
    "#fffffffff",
    "#ggg",
    "ff6d5a",
    "red blue",
    "red;",
    "a" * 25,
    "url(https://evil.example/x.png)",
    "var(--accent)",
    "rgb(0,0,0);position:fixed",
    "rgb(0,0,0) url(x)",
    "rgb(calc(1))",
    "rgb()",
    "expression(alert(1))",
    "red\n",
    "#fff\n",
    "ｒｅｄ",
]

BAD = REFUSED[0]


@pytest.mark.parametrize("value", ACCEPTED)
def test_plain_css_colours_are_accepted(value):
    assert is_valid_color(value)
    assert require_color(value) == value
    assert clean_color(value) == value


@pytest.mark.parametrize("value", REFUSED)
def test_anything_else_is_refused(value):
    assert not is_valid_color(value)
    assert clean_color(value) == ""


@pytest.mark.parametrize("value", [v for v in REFUSED if v.strip() == v])
def test_a_refused_colour_raises_on_write(value):
    with pytest.raises(ValueError, match="Colour must be"):
        require_color(value)


def test_write_side_trims_and_read_side_handles_non_strings():
    assert require_color("  #fff  ") == "#fff"
    assert require_color(None) == ""
    assert clean_color(None) == ""
    assert clean_color(7) == ""
    with pytest.raises(ValueError):
        require_color(7)


# ── Instances ───────────────────────────────────────────────────────────────


def _seed_instance(inst_id: str = "colourtest01", color: str = "#123456") -> None:
    from backend.config import add_instance

    add_instance({"id": inst_id, "name": "Colour", "url": "http://n8n.test:5678",
                  "api_key": "key-1234567890", "color": color})


def _body(color: str) -> dict:
    return {"name": "Colour", "url": "http://n8n.test:5678", "api_key": "", "color": color}


async def test_instance_create_refuses_a_bad_colour(install_admin_client):
    from backend.config import get_instances

    for path in ("/api/n8n/instances", "/api/n8n/setup"):
        r = await install_admin_client.post(path, json={**_body(BAD), "api_key": "key-1234567890"})
        assert r.status_code == 422, path
        assert "Colour must be" in r.text
    assert get_instances() == []


async def test_instance_update_refuses_a_bad_colour_and_keeps_the_stored_one(client):
    from backend.config import get_instance_by_id

    _seed_instance()
    r = await client.put("/api/n8n/instances/colourtest01", json=_body(BAD))
    assert r.status_code == 422 and "Colour must be" in r.text
    assert get_instance_by_id("colourtest01")["color"] == "#123456"

    ok = await client.put("/api/n8n/instances/colourtest01", json=_body("rgb(1, 2, 3)"))
    assert ok.status_code == 200
    assert get_instance_by_id("colourtest01")["color"] == "rgb(1, 2, 3)"


def test_the_instance_store_refuses_a_bad_colour(tmp_data_dir):
    from backend.config import get_instances, update_instance

    with pytest.raises(ValueError, match="Colour must be"):
        _seed_instance(color=BAD)
    assert get_instances() == []

    _seed_instance()
    with pytest.raises(ValueError, match="Colour must be"):
        update_instance("colourtest01", {"color": BAD})
    assert update_instance("colourtest01", {"name": "Renamed"})
    assert get_instances()[0]["color"] == "#123456"


def test_k8s_register_model_refuses_a_bad_colour():
    from backend.modules.k8s_mgr.router import RegisterIn

    assert RegisterIn(api_key="k", color="#fff").color == "#fff"
    with pytest.raises(ValidationError, match="Colour must be"):
        RegisterIn(api_key="k", color=BAD)


async def test_a_stored_bad_instance_colour_reads_as_empty(client):
    from backend.config import get_active_instance, load_config, save_config

    _seed_instance()
    config = load_config()
    config["instances"][0]["color"] = BAD
    save_config(config)

    rows = (await client.get("/api/n8n/instances")).json()["instances"]
    assert [r["color"] for r in rows] == [""]
    assert (await client.get("/api/status")).json()["active_instance"]["color"] == ""
    assert get_active_instance()["color"] == ""


# ── Workspaces ──────────────────────────────────────────────────────────────


async def test_workspace_writes_refuse_a_bad_colour(client):
    r = await client.post("/api/workspaces", json={"name": "Acme", "color": BAD})
    assert r.status_code == 422 and "Colour must be" in r.text

    created = await client.post("/api/workspaces", json={"name": "Acme", "color": "#60a5fa"})
    assert created.status_code == 200
    r = await client.put("/api/workspaces/ws_acme", json={"name": "Acme", "color": BAD})
    assert r.status_code == 422 and "Colour must be" in r.text

    listed = (await client.get("/api/workspaces")).json()["workspaces"]
    assert {w["id"]: w["color"] for w in listed}["ws_acme"] == "#60a5fa"


async def test_the_workspace_store_refuses_a_bad_colour(test_db):
    from backend import workspace_records
    from backend.config import get_workspace

    with pytest.raises(ValueError, match="Colour must be"):
        await workspace_records.create(test_db, org_id="default", name="Acme", color=BAD)
    await workspace_records.create(test_db, org_id="default", name="Acme", color="#60a5fa")
    with pytest.raises(ValueError, match="Colour must be"):
        await workspace_records.update(test_db, "ws_acme", name="Acme", color=BAD)
    assert get_workspace("ws_acme")["color"] == "#60a5fa"


async def test_a_stored_bad_workspace_colour_reads_as_empty(client, test_db):
    from backend import workspace_records

    await workspace_records.create(test_db, org_id="default", name="Acme", color="#60a5fa")
    await test_db.execute("UPDATE workspaces SET color = ? WHERE id = ?", (BAD, "ws_acme"))
    await test_db.commit()
    await workspace_records.refresh(test_db)

    listed = (await client.get("/api/workspaces")).json()["workspaces"]
    assert {w["id"]: w["color"] for w in listed}["ws_acme"] == ""
    assert (await workspace_records.get(test_db, "ws_acme"))["color"] == ""


async def test_config_import_drops_a_bad_workspace_colour(tmp_data_dir, test_db):
    from backend import workspace_records
    from backend.config import get_workspace, load_config, save_config

    config = load_config()
    config["workspaces"] = [{"id": "ws_old", "name": "Old", "color": BAD},
                            {"id": "ws_fine", "name": "Fine", "color": "#a78bfa"}]
    save_config(config)
    await workspace_records.import_from_config(test_db)

    rows = await test_db.fetch("SELECT id, color FROM workspaces WHERE id IN ('ws_old', 'ws_fine') ORDER BY id")
    assert [(r["id"], r["color"]) for r in rows] == [("ws_fine", "#a78bfa"), ("ws_old", "")]
    assert get_workspace("ws_old")["color"] == ""


def test_boot_clean_up_blanks_a_stored_bad_instance_colour(tmp_data_dir):
    from backend.config import add_instance, clean_stored_colors, load_config, save_config

    add_instance({"id": "good", "name": "Good", "url": "http://good.test", "api_key": "k", "color": "#60a5fa"})
    add_instance({"id": "bad", "name": "Bad", "url": "http://bad.test", "api_key": "k", "color": ""})
    config = load_config()
    next(i for i in config["instances"] if i["id"] == "bad")["color"] = BAD
    save_config(config)

    assert clean_stored_colors() == 1
    stored = {i["id"]: i.get("color") for i in load_config()["instances"]}
    assert stored["bad"] == "" and stored["good"] == "#60a5fa"
    assert clean_stored_colors() == 0


async def test_migration_025_blanks_stored_bad_workspace_colours(test_db):
    from backend import workspace_records
    from backend.db import run_migrations

    await workspace_records.create(test_db, org_id="default", name="Acme", color="#60a5fa")
    await workspace_records.create(test_db, org_id="default", name="Beta", color="rgb(1, 2, 3)")
    await workspace_records.create(test_db, org_id="default", name="Gamma", color="red")
    await test_db.execute("UPDATE workspaces SET color = ? WHERE id = ?", (BAD, "ws_acme"))
    await test_db.execute("DELETE FROM schema_migrations WHERE version = '025'")
    await test_db.commit()

    assert await run_migrations(test_db) == ["025"]
    rows = await test_db.fetch("SELECT id, color FROM workspaces")
    colours = {row["id"]: row["color"] for row in rows}
    assert colours["ws_acme"] == ""
    assert colours["ws_beta"] == "rgb(1, 2, 3)" and colours["ws_gamma"] == "red"


def test_migration_025_uses_the_pattern_of_the_colour_module():
    import pathlib

    from backend import colors

    sql = (pathlib.Path(colors.__file__).parent / "migrations" / "025_clean_stored_colors.sql").read_text()
    as_sql = "^(" + colors._COLOR_RE.pattern.replace("(?:", "(") + ")$"
    assert sql.count(as_sql) == 2
