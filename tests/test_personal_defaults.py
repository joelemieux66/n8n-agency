"""No personal host, channel or path is a default; a blanked feature reads as not configured (#42)."""

import re
from pathlib import Path

import httpx

from backend.modules.notifications import dispatch
from backend.modules.second_brain import qdrant

ROOT = Path(__file__).resolve().parent.parent
_SB_ENV = ("QDRANT_URL", "SB_COLLECTIONS", "EMBED_BASE_URL", "EMBED_MODEL", "QDRANT_API_KEY")


def _no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("no outbound call expected")

    monkeypatch.setattr(httpx, "AsyncClient", refuse)


async def test_second_brain_is_off_without_settings(monkeypatch):
    for name in _SB_ENV:
        monkeypatch.delenv(name, raising=False)
    _no_network(monkeypatch)
    assert qdrant.configured() is False
    assert qdrant._config()[:2] == ("", "")
    out = await qdrant.search("anything")
    assert out == {"configured": False, "error": qdrant.NOT_CONFIGURED, "results": []}


def test_second_brain_is_on_with_its_three_settings(monkeypatch):
    monkeypatch.setenv("QDRANT_URL", "http://qdrant.example:6333/")
    monkeypatch.setenv("SB_COLLECTIONS", "docs")
    monkeypatch.setenv("EMBED_BASE_URL", "http://embed.example/v1")
    assert qdrant.configured() is True
    assert qdrant._config()[0] == "http://qdrant.example:6333"


async def test_second_brain_search_route_answers_when_not_configured(install_admin_client, monkeypatch):
    client = install_admin_client
    for name in _SB_ENV:
        monkeypatch.delenv(name, raising=False)
    r = await client.get("/api/second-brain/search", params={"q": "webhook"})
    assert r.status_code == 200
    assert r.json()["memory"] == {"configured": False, "error": qdrant.NOT_CONFIGURED, "results": []}
    stats = (await client.get("/api/second-brain/stats")).json()
    assert stats["qdrant_configured"] is False and stats["qdrant_url"] == ""


def test_seeded_notification_routes_name_no_channel():
    classes = [r[0] for r in dispatch.DEFAULT_ROUTES]
    assert classes == ["errors.n8n_workflow", "errors.p0", "incident.escalation", "backup.failure"]
    assert all(slack == "" and discord == "" for _, slack, discord, _, _ in dispatch.DEFAULT_ROUTES)


async def test_a_seeded_route_sends_nothing_until_it_has_a_channel(client, monkeypatch):
    await dispatch.ensure_default_routes()
    _no_network(monkeypatch)
    out = await dispatch.send("errors.n8n_workflow", "boom")
    assert out == {"ok": False, "reason": "no-sinks"}
    routes = (await client.get("/api/notifications/config")).json()["routes"]
    seeded = {r["event_class"]: r for r in routes}
    assert not {"morning.brief", "analytics.daily_digest", "analytics.anomaly", "cantique.order"} & set(seeded)
    assert all(not r["slack_channel"] and not r["discord_channel"] for r in seeded.values())


def test_startup_pulls_only_the_configured_infisical_path():
    source = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
    assert source.count("infisical_client.hydrate_env(") == 1
    assert "hydrate_env(path=" not in source


def test_backend_holds_no_private_address_default():
    private = re.compile(r"\b(10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+)\b")
    hits = []
    for path in (ROOT / "backend").rglob("*.py"):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if "environ.get(" in code and private.search(code):
                hits.append(f"{path.relative_to(ROOT)}:{number}")
    assert hits == []
