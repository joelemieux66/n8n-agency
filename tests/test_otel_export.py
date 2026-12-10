"""OTLP auto-export: Docker bundle env, Kubernetes values + Secret, and the surfaces
that consume silent-failure verdicts (errors occurred_at, insights summary)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend import n8n_topology as nt
from backend.config import settings
from backend.modules.docker_mgr import templates
from backend.modules.k8s_mgr import clusters, deployer, k8s_secrets, values
from backend.modules.observability import export


@pytest.fixture(autouse=True)
def _no_disk(monkeypatch):
    monkeypatch.setattr(templates.template_state, "update_field", lambda *a, **k: None)
    monkeypatch.setattr(templates.template_state, "load", lambda *a, **k: {})


def _otel_on(monkeypatch, url="http://localhost:3066", token="otel-tok"):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_public_url", url)
    monkeypatch.setattr(settings, "agd_otel_token", token)


def _build(**over):
    f = {"instance_name": "lab-1", "port": 5678, "username": "admin", "password": "hunter2hunter2",
         "timezone": "UTC", "n8n_version": "2.36.5", "runners_auth_token": "tok",
         "db_password": "pgpass", "encryption_key": "enc"}
    f.update(over)
    return {s.name: s for s in templates._build_n8n(f)}


# ── Docker bundle ────────────────────────────────────────────────────────────


def test_otel_export_wired_when_enabled(monkeypatch):
    _otel_on(monkeypatch)
    env = _build()["n8n"].config["Env"]
    assert "N8N_OTEL_ENABLED=true" in env
    assert "N8N_OTEL_EXPORTER_OTLP_ENDPOINT=http://host.docker.internal:3066/api/otel" in env
    assert "N8N_OTEL_EXPORTER_OTLP_HEADERS=authorization=Bearer otel-tok" in env
    assert "OTEL_RESOURCE_ATTRIBUTES=agd.instance.name=lab-1" in env


def test_otel_export_traces_manual_runs(monkeypatch):
    # n8n defaults N8N_OTEL_TRACES_PRODUCTION_ONLY to true, which hides manual test runs.
    _otel_on(monkeypatch)
    assert "N8N_OTEL_TRACES_PRODUCTION_ONLY=false" in _build()["n8n"].config["Env"]
    assert "N8N_OTEL_TRACES_PRODUCTION_ONLY=false" in nt.otel_env("http://agd:3000/api/otel")


def test_otel_export_reaches_workers_and_webhooks(monkeypatch):
    _otel_on(monkeypatch)
    by = _build(mode="queue", workers=1, webhook_processors=1, redis="private")
    for name in ("worker-1", "webhook-1"):
        assert "N8N_OTEL_ENABLED=true" in by[name].config["Env"]
    assert not any(e.startswith("N8N_OTEL_") for e in by["runners"].config["Env"])


def test_otel_export_lan_ip_passthrough(monkeypatch):
    _otel_on(monkeypatch, url="http://192.168.1.50:3066")
    env = _build()["n8n"].config["Env"]
    assert "N8N_OTEL_EXPORTER_OTLP_ENDPOINT=http://192.168.1.50:3066/api/otel" in env


def test_otel_export_token_optional(monkeypatch):
    _otel_on(monkeypatch, token="")
    env = _build()["n8n"].config["Env"]
    assert "N8N_OTEL_ENABLED=true" in env
    assert not any(e.startswith("N8N_OTEL_EXPORTER_OTLP_HEADERS=") for e in env)


def test_otel_export_noop_when_disabled(monkeypatch):
    _otel_on(monkeypatch)
    monkeypatch.setattr(settings, "agd_otel_enabled", False)
    env = _build()["n8n"].config["Env"]
    assert not any(e.startswith("N8N_OTEL_") for e in env)


def test_otel_export_noop_when_no_public_url(monkeypatch):
    _otel_on(monkeypatch, url="")
    env = _build()["n8n"].config["Env"]
    assert not any(e.startswith("N8N_OTEL_") for e in env)


def test_otel_env_percent_encodes_the_stamp():
    env = nt.otel_env("http://agd:3000/api/otel", "t", "a,b=c d")
    assert env[-1] == "OTEL_RESOURCE_ATTRIBUTES=agd.instance.name=a%2Cb%3Dc%20d"


def test_export_endpoint_loopback_skipped_for_kubernetes(monkeypatch):
    _otel_on(monkeypatch, url="http://127.0.0.1:3000")
    assert export.export_endpoint(docker=False) == ""
    assert export.export_endpoint(docker=True) == "http://host.docker.internal:3000/api/otel"


# ── Kubernetes ───────────────────────────────────────────────────────────────


BARE = clusters.Cluster(id="bare", name="bare", kubeconfig_ref="$KUBE_BARE")
SQLITE = nt.Topology(database=nt.DatabaseRef(kind="sqlite"))


def test_values_render_otel_extra_env_with_secret_ref():
    spec = values.ReleaseSpec(release="r1", host="", otel_endpoint="https://agd.example.com/api/otel",
                              otel_instance_name="r1", otel_token=True)
    env = values.render(SQLITE, spec, BARE)["config"]["extraEnv"]
    by = {e["name"]: e for e in env}
    assert by["N8N_OTEL_ENABLED"]["value"] == "true"
    assert by["N8N_OTEL_EXPORTER_OTLP_ENDPOINT"]["value"] == "https://agd.example.com/api/otel"
    assert by["N8N_OTEL_TRACES_PRODUCTION_ONLY"]["value"] == "false"
    assert by["OTEL_RESOURCE_ATTRIBUTES"]["value"] == "agd.instance.name=r1"
    assert by["N8N_OTEL_EXPORTER_OTLP_HEADERS"] == {
        "name": "N8N_OTEL_EXPORTER_OTLP_HEADERS",
        "valueFrom": {"secretKeyRef": {"name": "r1-otel", "key": "headers"}},
    }
    assert "Bearer" not in str(env)


def test_release_spec_follows_the_n8n_telemetry_setting(monkeypatch):
    assert deployer.spec_from_fields(BARE, {"instance_name": "Prod"}).n8n_telemetry is False
    monkeypatch.setattr(settings, "agd_n8n_telemetry", True)
    assert deployer.spec_from_fields(BARE, {"instance_name": "Prod"}).n8n_telemetry is True


def test_values_render_no_otel_by_default():
    env = values.render(SQLITE, values.ReleaseSpec(release="r1", host=""), BARE)["config"]["extraEnv"]
    assert not any(e["name"].startswith(("N8N_OTEL_", "OTEL_")) for e in env)


def test_secrets_emit_otel_headers_secret(tmp_data_dir, monkeypatch):
    from backend import config as cfg

    monkeypatch.setattr(settings, "agd_otel_token", "otel-tok")
    cfg.set_secret("E", "k")
    spec = values.ReleaseSpec(release="r1", host="", otel_endpoint="https://agd/api/otel", otel_token=True)
    ms = k8s_secrets.manifests(nt.Topology(database=nt.DatabaseRef(kind="sqlite"), runners=False), spec, BARE, "ns",
                               {"encryption_key": "$E"})
    by = {m["metadata"]["name"]: m for m in ms}
    assert by["r1-otel"]["stringData"] == {"headers": "authorization=Bearer otel-tok"}


def test_deployer_spec_carries_otel_fields(monkeypatch):
    _otel_on(monkeypatch, url="https://agd.example.com")
    spec = deployer.spec_from_fields(BARE, {"instance_name": "Prod"})
    assert spec.otel_endpoint == "https://agd.example.com/api/otel"
    assert spec.otel_instance_name == "prod" and spec.otel_token is True
    monkeypatch.setattr(settings, "agd_otel_enabled", False)
    assert deployer.spec_from_fields(BARE, {"instance_name": "Prod"}).otel_endpoint == ""


# ── Consumers ────────────────────────────────────────────────────────────────


async def test_store_error_honors_caller_occurred_at(test_db):
    from backend.modules.errors import collector

    await collector.store_error({"instance_id": "i1", "workflow_id": "w", "error_message": "x",
                                 "occurred_at": "2026-01-02 03:04:05"})
    rows = await test_db.fetch("SELECT occurred_at FROM errors")
    assert rows[0]["occurred_at"] == "2026-01-02 03:04:05"
    await collector.store_error({"instance_id": "i1", "workflow_id": "w", "error_message": "y", "occurred_at": ""})
    rows = await test_db.fetch("SELECT occurred_at FROM errors ORDER BY id")
    assert rows[1]["occurred_at"].startswith(str(datetime.now(timezone.utc).year))


async def test_insights_summary_counts_silent_failures(test_db, monkeypatch):
    from backend.modules.errors import collector
    from backend.modules.insights import aggregator

    async def no_execs(*a, **k):
        return []

    monkeypatch.setattr(aggregator, "_fetch_executions", no_execs)
    aggregator.invalidate()
    for et in ("Silent failure", "Silent failure", "Error"):
        await collector.store_error({"instance_id": "i1", "workflow_id": "w", "error_message": "x", "error_type": et})
    payload = await aggregator.get_insights("i1", "24h")
    assert payload["summary"]["silent_failures"] == 2
