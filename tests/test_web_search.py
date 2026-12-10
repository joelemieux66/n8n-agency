"""Assistant web search: SearXNG as a bundle member (both tiles), an external SearXNG,
or Brave; env, recovery, the probe parser, health roles and chart values
(spec 2026-10-03-n8n-ai-assistant-sandbox, section 4.9)."""

from __future__ import annotations

import pytest

from backend import n8n_topology as nt
from backend.modules.docker_mgr import bundle as bundle_mod
from backend.modules.docker_mgr import deployer, sandbox_probe, templates
from backend.modules.docker_mgr.post_deploy_hooks import HOOK_REGISTRY, validate_hook_names
from backend.modules.k8s_mgr import values
from backend.modules.k8s_mgr.clusters import Cluster


@pytest.fixture(autouse=True)
def _no_disk(monkeypatch):
    monkeypatch.setattr(templates.template_state, "update_field", lambda *a, **k: None)
    monkeypatch.setattr(templates.template_state, "load", lambda *a, **k: {})


def _n8n_fields(**over):
    base = {"instance_name": "n8n-sbx", "port": 5680, "username": "admin", "password": "supersecret",
            "timezone": "UTC", "n8n_version": "2.35.5", "runners_auth_token": "TOKEN123"}
    base.update(over)
    return base


def _tile_fields(**over):
    base = {"instance_name": "sandbox-1", "port": 8088, "api_key": "ADMINKEY",
            "runner_registration_token": "REGTOKEN", "runner_api_key": "RUNNERKEY"}
    base.update(over)
    return base


def _env(spec) -> dict[str, str]:
    return dict(item.split("=", 1) for item in spec.config["Env"])


def _by_name(specs):
    return {s.name: s for s in specs}


def _member(name, image, env=()):
    return nt.Member(name=name, image=image, env=tuple(env))


# ── Model and env ────────────────────────────────────────────────────────────


def test_default_has_no_web_search_and_round_trips():
    assert nt.AssistantRef().web_search == "none"
    t = nt.Topology(assistant=nt.AssistantRef(web_search="searxng"))
    assert nt.from_dict(nt.to_dict(t)) == t
    assert t.summary().endswith("web search (searxng)")
    assert "web search" not in nt.Topology().summary()


@pytest.mark.parametrize("a, problem", [
    (nt.AssistantRef(web_search="bing"), "web_search"),
    (nt.AssistantRef(web_search="searxng-external"), "SearXNG needs a URL"),
])
def test_validate_catches_bad_web_search(a, problem):
    assert any(problem in p for p in nt.Topology(assistant=a).validate())


def test_web_search_env_is_independent_of_the_sandbox_kind():
    ctx = nt.EnvContext()
    assert nt.assistant_env(nt.AssistantRef(web_search="searxng"), ctx) == [
        "N8N_INSTANCE_AI_SEARXNG_URL=http://searxng:8080"]
    ext = nt.AssistantRef(kind="n8n-sandbox", web_search="searxng-external", searxng_url="http://sx.lan:8080/")
    env = nt.assistant_env(ext, nt.EnvContext(sandbox_api_key="k"))
    assert "N8N_INSTANCE_AI_SEARXNG_URL=http://sx.lan:8080" in env and "N8N_INSTANCE_AI_SANDBOX_ENABLED=true" in env
    brave = nt.AssistantRef(web_search="brave", brave_api_key_ref="$BRAVE")
    assert nt.assistant_env(brave, nt.EnvContext()) == []           # no value, no variable
    assert nt.assistant_env(brave, nt.EnvContext(brave_api_key="BSA")) == ["INSTANCE_AI_BRAVE_SEARCH_API_KEY=BSA"]
    main = nt.env_for(nt.Topology(assistant=nt.AssistantRef(web_search="searxng")), "main", nt.EnvContext())
    assert "N8N_INSTANCE_AI_SEARXNG_URL=http://searxng:8080" in main
    assert not any("SEARXNG" in e for e in nt.env_for(nt.Topology(assistant=nt.AssistantRef(web_search="searxng")),
                                                      "worker", nt.EnvContext()))


def test_form_maps_web_search_kinds_and_keeps_only_refs():
    assert nt.assistant_from_form({"web_search": "off"}).web_search == "none"
    sx = nt.assistant_from_form({"ai_assistant": "n8n-sandbox", "web_search": "searxng",
                                 "searxng_version": "2026.9.30-x"})
    assert sx.web_search == "searxng" and sx.searxng_version == "2026.9.30-x" and sx.kind == "n8n-sandbox"
    ext = nt.assistant_from_form({"web_search": "searxng-external", "searxng_url": " http://sx:8080 "})
    assert ext.web_search == "searxng-external" and ext.searxng_url == "http://sx:8080" and ext.kind == "none"
    brave = nt.assistant_from_form({"web_search": "brave", "brave_api_key_ref": "$BRAVE"})
    assert brave.brave_api_key_ref == "$BRAVE"
    assert nt.assistant_from_form({"web_search": "brave", "brave_api_key_ref": "rawvalue"}).brave_api_key_ref == ""
    with pytest.raises(ValueError, match="web_search"):
        nt.assistant_from_form({"web_search": "google"})
    with pytest.raises(ValueError, match="SearXNG needs a URL"):
        nt.topology_from_form(_n8n_fields(web_search="searxng-external"))


# ── Templates ────────────────────────────────────────────────────────────────


def test_n8n_tile_with_searxng_adds_the_member_and_its_secret():
    t = templates.get("n8n")
    f = _n8n_fields(web_search="searxng", searxng_secret="SXSECRET")
    assert t.auto_secrets_for(f)[-1] == "searxng_secret"
    specs = t.build(f)
    norm = bundle_mod.normalise_build_result(specs, fallback_name="n8n-sbx")
    bundle_mod.validate_bundle(norm)
    assert [s.name for s in norm] == ["n8n", "runners", "postgres", "searxng"]
    by = _by_name(norm)
    assert by["n8n"].depends_on == ["postgres"]
    assert _env(by["n8n"])["N8N_INSTANCE_AI_SEARXNG_URL"] == "http://searxng:8080"
    assert "N8N_INSTANCE_AI_SANDBOX_ENABLED" not in _env(by["n8n"])
    sx = by["searxng"]
    assert sx.config["Image"] == f"searxng/searxng:{nt.SEARXNG_VERSION}"
    assert _env(sx) == {"SEARXNG_SECRET": "SXSECRET", "SEARXNG_BASE_URL": "http://searxng:8080/"}
    assert sx.volumes == ["agd-n8n-n8n-sbx-searxng-config", "agd-n8n-n8n-sbx-searxng-cache"]
    assert sx.init["image"] == sx.config["Image"] and sx.init["user"] == "0"
    assert "formats: [html, json]" in sx.init["cmd"][0] and "[ -f /etc/searxng/settings.yml ] ||" in sx.init["cmd"][0]
    assert sx.healthcheck["test"][-1].endswith("/healthz")
    assert sx.config["Labels"]["ageniusdesk.template"] == "n8n"
    assert "SXSECRET" not in " ".join(by["n8n"].config["Env"])


def test_n8n_tile_external_searxng_and_brave_only_add_env(monkeypatch):
    monkeypatch.setattr(templates.cfg, "resolve_ref", lambda r: {"$BRAVE": "BSA-key"}.get(r, r))
    t = templates.get("n8n")
    ext = _by_name(t.build(_n8n_fields(web_search="searxng-external", searxng_url="http://sx.lan:8080")))
    assert set(ext) == {"n8n", "runners", "postgres"}
    assert _env(ext["n8n"])["N8N_INSTANCE_AI_SEARXNG_URL"] == "http://sx.lan:8080"
    brave = _by_name(t.build(_n8n_fields(web_search="brave", brave_api_key_ref="$BRAVE")))
    assert set(brave) == {"n8n", "runners", "postgres"}
    assert _env(brave["n8n"])["INSTANCE_AI_BRAVE_SEARCH_API_KEY"] == "BSA-key"
    assert "BSA-key" not in " ".join(brave["runners"].config["Env"])
    assert t.auto_secrets_for(_n8n_fields(web_search="brave")) == ["runners_auth_token", "encryption_key",
                                                                   "db_password"]


def test_sandbox_tile_with_web_search_adds_searxng_on_the_joined_networks():
    t = templates.get("n8n-sandbox")
    assert t.auto_secrets_for(_tile_fields()) == ["api_key", "runner_registration_token", "runner_api_key"]
    f = _tile_fields(web_search="searxng", searxng_secret="SXS", join_networks="workflow-lab_default")
    assert t.auto_secrets_for(f)[-1] == "searxng_secret"
    specs = t.build(f)
    norm = bundle_mod.normalise_build_result(specs, fallback_name="sandbox-1")
    bundle_mod.validate_bundle(norm)
    assert [s.name for s in norm] == ["sandbox-api", "sandbox-runner-1", "searxng"]
    sx = _by_name(norm)["searxng"]
    assert sx.networks == ["workflow-lab_default"] and sx.role == "service" and sx.depends_on == []
    assert sx.volumes[0] == "agd-n8n-sandbox-sandbox-1-searxng-config"
    assert sx.config["Labels"]["ageniusdesk.template"] == "n8n-sandbox"
    assert [s.name for s in t.build(_tile_fields())] == ["sandbox-api", "sandbox-runner-1"]


def test_template_json_exposes_web_search_fields_with_show_when():
    j = {x["id"]: x for x in templates.as_json()}
    n8n = {f["id"]: f for f in j["n8n"]["fields"]}
    assert n8n["web_search"]["options"] == ["off", "searxng", "searxng-external", "brave"]
    assert n8n["web_search"]["group"] == "assistant"
    assert n8n["searxng_url"]["show_when"] == {"web_search": "searxng-external"}
    assert n8n["brave_api_key_ref"]["type"] == "secret"
    assert n8n["brave_api_key_ref"]["show_when"] == {"web_search": "brave"}
    assert n8n["searxng_version"]["show_when"] == {"web_search": "searxng"}
    tile = {f["id"]: f for f in j["n8n-sandbox"]["fields"]}
    assert tile["web_search"]["options"] == ["off", "searxng"]


# ── Hooks and probe ──────────────────────────────────────────────────────────


def test_bundle_hook_names_adds_the_searxng_probe_when_the_member_exists():
    assert "agd:searxng_probe" in HOOK_REGISTRY
    validate_hook_names(["agd:searxng_probe"])
    n8n = templates.get("n8n")
    assert deployer.bundle_hook_names(n8n, n8n.build(_n8n_fields(web_search="searxng"))) == ["agd:searxng_probe"]
    both = n8n.build(_n8n_fields(ai_assistant="n8n-sandbox", web_search="searxng"))
    assert deployer.bundle_hook_names(n8n, both) == ["agd:sandbox_probe", "agd:searxng_probe"]
    tile = templates.get("n8n-sandbox")
    assert deployer.bundle_hook_names(tile, tile.build(_tile_fields(web_search="searxng"))) == [
        "agd:sandbox_probe", "agd:searxng_probe"]


SEARCH_OK = ('{"query":"n8n workflow automation","results":[{"title":"n8n","url":"https://n8n.io","content":"x",'
             '"engines":["google cse"]},{"title":"Docs","url":"https://docs.n8n.io","engines":["google cse","bing"]}],'
             '"unresponsive_engines":[["duckduckgo","CAPTCHA"]]}\nAGD_SEARCH http=200 s=1.234\n')


def test_searxng_probe_parser():
    ok = sandbox_probe.parse_searxng_output(SEARCH_OK)
    assert ok["ok"] is True and ok["results"] == 2 and ok["search_ms"] == 1234
    assert ok["engines"] == ["bing", "google cse"] and ok["unresponsive"] == ["duckduckgo"]
    forbidden = sandbox_probe.parse_searxng_output("<html>forbidden</html>\nAGD_SEARCH http=403 s=0.01\n")
    assert forbidden["ok"] is False and "json format" in forbidden["error"]
    down = sandbox_probe.parse_searxng_output("curl: (7) Failed to connect\nAGD_SEARCH http=000 s=0.000\n")
    assert down["ok"] is False and "unreachable" in down["error"]
    empty = sandbox_probe.parse_searxng_output('{"results":[],"unresponsive_engines":[["brave","too many requests"]]}\n'
                                               'AGD_SEARCH http=200 s=0.5\n')
    assert empty["ok"] is False and "0 results" in empty["error"] and "brave" in empty["error"]


# ── Recovery, health, chart ──────────────────────────────────────────────────


def test_from_members_recovers_each_web_search_kind():
    base = ["N8N_RUNNERS_ENABLED=true", "DB_TYPE=postgresdb", "DB_POSTGRESDB_HOST=postgres"]
    bundled = nt.from_members([
        _member("n8n", "n8nio/n8n:2.35.5", base + ["N8N_INSTANCE_AI_SEARXNG_URL=http://searxng:8080"]),
        _member("postgres", "postgres:18"), _member("searxng", "searxng/searxng:2026.10.2-19ffbcd30")])
    assert bundled.assistant == nt.AssistantRef(web_search="searxng", searxng_version="2026.10.2-19ffbcd30")
    ext = nt.from_members([_member("n8n", "n8nio/n8n:2.35.5", base + [
        "N8N_INSTANCE_AI_SANDBOX_ENABLED=true", "N8N_SANDBOX_SERVICE_URL=http://sbx:8080",
        "N8N_INSTANCE_AI_SEARXNG_URL=http://sx.lan:8080"]), _member("postgres", "postgres:18")])
    assert ext.assistant.kind == "external" and ext.assistant.web_search == "searxng-external"
    assert ext.assistant.searxng_url == "http://sx.lan:8080"
    brave = nt.from_members([_member("n8n", "n8nio/n8n:2.35.5", base + ["INSTANCE_AI_BRAVE_SEARCH_API_KEY=x"]),
                             _member("postgres", "postgres:18")])
    assert brave.assistant == nt.AssistantRef(web_search="brave")   # the key itself is never recovered
    assert brave.validate() == []


def test_health_roles_know_searxng():
    from backend.modules.health import roles
    assert roles.role_of_member("searxng") == "searxng"
    assert "searxng" in roles.ROLE_ORDER and "searxng" in nt.ROLES


LAB = Cluster(id="lab", name="lab", auth="kubeconfig", kubeconfig_ref="$K", ingress_class="traefik",
              host_suffix=".k3s.lan", storage_class="local-path")


def test_chart_renders_bundled_searxng_as_the_sibling_service_and_external_and_brave():
    spec = values.ReleaseSpec(release="n8n", host="")
    sqlite = nt.DatabaseRef(kind="sqlite")
    bundled = values.render(nt.Topology(database=sqlite, assistant=nt.AssistantRef(web_search="searxng")), spec, LAB)
    extra = {e["name"]: e for e in bundled["config"]["extraEnv"]}
    assert extra["N8N_INSTANCE_AI_SEARXNG_URL"]["value"] == "http://n8n-searxng:8080"
    ext = values.render(nt.Topology(database=sqlite, assistant=nt.AssistantRef(
        web_search="searxng-external", searxng_url="http://searxng.search.svc:8080")), spec, LAB)
    extra = {e["name"]: e for e in ext["config"]["extraEnv"]}
    assert extra["N8N_INSTANCE_AI_SEARXNG_URL"]["value"] == "http://searxng.search.svc:8080"
    brave = values.render(nt.Topology(database=sqlite, assistant=nt.AssistantRef(
        web_search="brave", brave_api_key_ref="$BRAVE")), spec, LAB)
    extra = {e["name"]: e for e in brave["config"]["extraEnv"]}
    assert extra["INSTANCE_AI_BRAVE_SEARCH_API_KEY"]["valueFrom"] == {
        "secretKeyRef": {"name": "n8n-assistant", "key": "brave-api-key"}}
    # a stale Brave ref on a non-Brave topology renders nothing
    stale = values.render(nt.Topology(database=sqlite, assistant=nt.AssistantRef(
        web_search="searxng-external", searxng_url="http://sx:8080", brave_api_key_ref="$BRAVE")), spec, LAB)
    assert not any(e["name"] == "INSTANCE_AI_BRAVE_SEARCH_API_KEY" for e in stale["config"]["extraEnv"])
