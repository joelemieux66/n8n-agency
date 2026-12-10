"""Instance rename and API-key rotation (ported from AgeniusDesk CE).

PATCH /api/n8n/instances/{id} renames without touching any other field.
POST /api/n8n/instances/{id}/rotate-key verifies the new key connects before
swapping the stored one; a failed probe leaves the old key untouched.
"""

import importlib

from backend.config import add_instance, decrypt_value, get_instances

n8n_router = importlib.import_module("backend.modules.n8n_proxy.router")


def _seed(inst_id: str = "renametest01") -> dict:
    add_instance({"id": inst_id, "name": "Old Name", "url": "http://n8n.test:5678",
                  "api_key": "old-key-1234567890", "color": "#123456"})
    return next(i for i in get_instances() if i["id"] == inst_id)


async def test_rename_changes_name_only(client):
    inst = _seed()
    r = await client.patch(f"/api/n8n/instances/{inst['id']}", json={"name": "  New Name  "})
    assert r.status_code == 200 and r.json() == {"success": True, "name": "New Name"}
    after = next(i for i in get_instances() if i["id"] == inst["id"])
    assert after["name"] == "New Name" and after["api_key"] == inst["api_key"] and after["color"] == "#123456"


async def test_rename_rejects_empty_and_unknown(client):
    inst = _seed()
    assert (await client.patch(f"/api/n8n/instances/{inst['id']}", json={"name": " "})).status_code == 400
    assert (await client.patch("/api/n8n/instances/nope", json={"name": "x"})).status_code == 404


async def test_rename_and_rotate_need_auth_when_gated(client, monkeypatch):
    from backend.config import settings

    inst = _seed()
    monkeypatch.setattr(settings, "agd_require_auth", True)
    assert (await client.patch(f"/api/n8n/instances/{inst['id']}", json={"name": "x"})).status_code in (401, 403)
    r = await client.post(f"/api/n8n/instances/{inst['id']}/rotate-key", json={"api_key": "k"})
    assert r.status_code in (401, 403)


async def test_rotate_swaps_key_after_successful_probe(client, monkeypatch):
    inst = _seed()
    probes = []

    async def fake_probe(url, api_key):
        probes.append((url, api_key))
        return {"connected": True, "error_class": "", "message": ""}

    async def no_caps(_id):
        return None

    monkeypatch.setattr(n8n_router.client, "test_connection_with", fake_probe)
    monkeypatch.setattr(n8n_router, "_refresh_capabilities_quietly", no_caps)
    r = await client.post(f"/api/n8n/instances/{inst['id']}/rotate-key", json={"api_key": "new-key-abcdef9999"})
    assert r.status_code == 200 and r.json() == {"success": True, "key_hint": "...9999"}
    assert probes == [("http://n8n.test:5678", "new-key-abcdef9999")]
    after = next(i for i in get_instances() if i["id"] == inst["id"])
    assert decrypt_value(after["api_key"]) == "new-key-abcdef9999"
    assert after["name"] == "Old Name"


async def test_rotate_failed_probe_keeps_old_key(client, monkeypatch):
    inst = _seed()

    async def fake_probe(url, api_key):
        return {"connected": False, "error_class": "auth", "message": "401 from n8n"}

    monkeypatch.setattr(n8n_router.client, "test_connection_with", fake_probe)
    r = await client.post(f"/api/n8n/instances/{inst['id']}/rotate-key", json={"api_key": "bad-key-xxxxxxxxx"})
    assert r.status_code == 400 and r.json()["detail"]["message"] == "401 from n8n"
    after = next(i for i in get_instances() if i["id"] == inst["id"])
    assert decrypt_value(after["api_key"]) == "old-key-1234567890"


async def test_rotate_rejects_blank_key_and_unknown_instance(client):
    inst = _seed()
    assert (await client.post(f"/api/n8n/instances/{inst['id']}/rotate-key", json={"api_key": "  "})).status_code == 400
    assert (await client.post("/api/n8n/instances/nope/rotate-key", json={"api_key": "k"})).status_code == 404
