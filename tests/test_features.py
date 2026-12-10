"""Feature switches: resolution, the HTTP gate, and the admin API."""

import pytest
from fastapi import HTTPException

from backend import features
from backend.config import load_config, save_config


@pytest.fixture()
def admin(monkeypatch):
    import backend.roles

    monkeypatch.setattr(backend.roles, "_admin_token_ok", lambda request: True)


def test_default_is_everything_on(tmp_data_dir):
    assert features.profile_id() is None
    assert features.enabled("reliability") and features.enabled("codelab")
    assert features.enabled("not-in-the-catalog")
    assert features.gate("/api/reliability/findings") is None


def test_profile_then_overrides_then_dependencies(tmp_data_dir):
    features.set_state(profile="agency")
    assert features.enabled("reliability") and not features.enabled("codelab")
    features.set_state(override={"codelab": True, "reliability": False})
    on = features.enabled_set()
    assert "codelab" in on and "reliability" not in on
    # consumption needs insights: switching insights off takes consumption with it
    features.set_state(override={"insights": False})
    assert not features.enabled("consumption")
    # a profile change with reset drops the overrides
    features.set_state(profile="builder", reset_overrides=True)
    assert features.overrides() == {} and not features.enabled("reliability") and features.enabled("codelab")


def test_core_cannot_be_switched_off(tmp_data_dir):
    with pytest.raises(ValueError):
        features.set_state(override={"workflows": False})
    with pytest.raises(ValueError):
        features.set_state(profile="nope")
    with pytest.raises(ValueError):
        features.set_state(override={"nope": True})


def test_gate_prefers_the_longest_prefix_and_keeps_ingest_open(tmp_data_dir):
    features.set_state(override={"consumption": False})
    assert features.gate("/api/insights/consumption/summary") == "consumption"
    assert features.gate("/api/insights/summary") is None
    features.set_state(override={"llm_cost": False})
    assert features.gate("/api/llm-cost/card") == "llm_cost"
    assert features.gate("/api/llm-cost/ingest") is None
    assert features.gate("/api/llm-costly") is None
    features.set_state(override={"observe": False})
    assert features.gate("/api/otel/status") == "observe"
    assert features.gate("/api/otel/v1/traces") is None  # the receiver keeps accepting spans


def test_cache_follows_the_file(tmp_data_dir):
    features.set_state(override={"promote": False})
    assert not features.enabled("promote")
    cfg = load_config()
    cfg["features"] = {}
    save_config(cfg)
    assert features.enabled("promote")


ROUTE_GATED = ("dashboard_mcp", "log_streaming", "external_secrets", "sso_ldap")


def test_route_gated_switches_are_on_in_every_profile_and_can_be_switched_off(tmp_data_dir):
    for profile in features.PROFILES:
        features.set_state(profile=profile, reset_overrides=True)
        assert all(features.enabled(f) for f in ROUTE_GATED), profile
    for fid in ROUTE_GATED:
        features.require(fid)
        features.set_state(override={fid: False})
        assert not features.enabled(fid)
        with pytest.raises(HTTPException) as exc:
            features.require(fid)
        assert exc.value.status_code == 404 and exc.value.detail == "feature_disabled"


def test_legacy_feature_overrides_carry_over_once(tmp_data_dir):
    """`feature_overrides.<id> = false` from before the licence module went switches the feature off."""
    cfg = load_config()
    cfg["feature_overrides"] = {"dashboard_mcp": False, "log_streaming": False, "external_secrets": True,
                                "notes": False, "unknown": False}
    save_config(cfg)
    assert all(features.enabled(f) for f in ROUTE_GATED)  # the old key alone does nothing
    assert features.carry_legacy_overrides() == ["dashboard_mcp", "log_streaming"]
    assert features.overrides() == {"dashboard_mcp": False, "log_streaming": False}
    assert features.enabled("external_secrets") and features.enabled("sso_ldap") and features.enabled("harness")
    cfg = load_config()
    assert cfg["feature_overrides"]["dashboard_mcp"] is False  # the old key is left in place
    assert cfg["_migrations"]["feature_overrides_carried_v1"] is True

    # Switched back on in Settings: the next boot does not switch it off again.
    features.set_state(override={"dashboard_mcp": None})
    assert features.carry_legacy_overrides() == []
    assert features.enabled("dashboard_mcp") and not features.enabled("log_streaming")


def test_legacy_carry_over_keeps_an_override_already_set_and_skips_a_clean_config(tmp_data_dir):
    assert features.carry_legacy_overrides() == []
    assert load_config() == {}  # no old key: nothing written
    features.set_state(override={"sso_ldap": True})
    cfg = load_config()
    cfg["feature_overrides"] = {"sso_ldap": False, "external_secrets": 0}
    save_config(cfg)
    assert features.carry_legacy_overrides() == ["external_secrets"]
    assert features.enabled("sso_ldap") and not features.enabled("external_secrets")


class TestApi:
    async def test_read_change_and_gate(self, client, admin):
        s = (await client.get("/api/features")).json()
        assert s["profile"] is None and {p["id"] for p in s["profiles"]} >= {"agency", "msp", "enterprise", "builder"}
        assert next(f for f in s["features"] if f["id"] == "workflows")["core"] is True
        r = await client.put("/api/features", json={"profile": "agency"})
        assert r.status_code == 200 and r.json()["profile"] == "agency"
        assert (await client.get("/api/status")).json()["features"]["enabled"]["codelab"] is False
        assert (await client.get("/api/status")).json()["features"]["views"]["codelab"] == "codelab"
        r = await client.put("/api/features/reliability", json={"enabled": False})
        assert r.status_code == 200
        r = await client.get("/api/reliability/findings")
        assert r.status_code == 404 and r.json() == {"detail": "feature_disabled", "feature": "reliability"}
        r = await client.put("/api/features/reliability", json={"enabled": None})
        assert next(f for f in r.json()["features"] if f["id"] == "reliability")["override"] is None
        assert (await client.get("/api/reliability/findings")).status_code == 200
        assert (await client.put("/api/features/workflows", json={"enabled": False})).status_code == 400
        assert (await client.put("/api/features", json={})).status_code == 400

    async def test_route_gated_switches_are_listed_and_toggle(self, client, admin):
        listed = {f["id"]: f for f in (await client.get("/api/features")).json()["features"]}
        assert all(listed[f]["enabled"] and not listed[f]["core"] for f in ROUTE_GATED)
        for fid in ROUTE_GATED:
            r = await client.put(f"/api/features/{fid}", json={"enabled": False})
            assert r.status_code == 200, r.text
        status = (await client.get("/api/status")).json()["features"]["enabled"]
        assert not any(status[f] for f in ROUTE_GATED)

    async def test_change_needs_admin(self, client):
        assert (await client.put("/api/features", json={"profile": "agency"})).status_code == 403
        assert (await client.get("/api/features")).status_code == 200
