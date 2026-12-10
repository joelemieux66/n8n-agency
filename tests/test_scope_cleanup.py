"""Removed units stay removed and nothing in the tree still points at them (#42)."""

from pathlib import Path

from backend import features

ROOT = Path(__file__).resolve().parent.parent


def test_removed_backend_modules_are_gone():
    for name in ("infra_bus_adapter", "analytics"):
        assert not (ROOT / "backend" / "modules" / name / "__init__.py").exists(), name


async def test_analytics_routes_are_not_mounted(client):
    r = await client.get("/api/analytics/overview")
    assert r.status_code == 404


def test_analytics_is_not_a_feature_or_a_view():
    assert "analytics" not in features.BY_ID
    assert not (ROOT / "frontend" / "js" / "views" / "analytics.js").exists()
    app_js = (ROOT / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
    assert "analytics" not in app_js
    settings_js = (ROOT / "frontend" / "js" / "views" / "settings.js").read_text(encoding="utf-8")
    assert "__nav('analytics')" not in settings_js


def _compose(name="docker-compose.yml"):
    import yaml

    return yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))


def test_root_compose_has_no_personal_services_or_mounts():
    compose = _compose()
    assert set(compose["services"]) == {"postgres", "dashboard", "vault", "youtube-transcribe", "youtube-whisper"}
    dashboard = compose["services"]["dashboard"]
    assert not [v for v in dashboard["volumes"] if "fleet-memory" in str(v)]
    assert "INFRA_BUS_MEMORY_DIR" not in dashboard["environment"]
    for service in compose["services"].values():
        build = service.get("build")
        if isinstance(build, str):
            assert (ROOT / build / "Dockerfile").is_file(), build


def test_personal_agents_are_gone_from_services():
    for name in ("work-update-agent", "memory-reflect-agent"):
        assert not (ROOT / "services" / name / "Dockerfile").exists(), name
    for name in ("youtube-whisper", "youtube-transcribe"):
        assert (ROOT / "services" / name / "Dockerfile").is_file(), name


def test_personal_deploy_script_is_gone():
    assert not (ROOT / "scripts" / "deploy.sh").exists()


def test_non_product_paths_are_gone():
    for rel in ("Archive", "_archive", "research", "docs/handoff", "BACKEND_CODE_REVIEW_REPORT_2026-06-14.md",
                "auth-gate.png", "harness-check.png"):
        assert not (ROOT / rel).exists(), rel
