"""The AI Assistant section of the n8n topology and template: env per kind, the
bundled sandbox members, recovery from a running bundle, and the chart values
(spec 2026-10-03-n8n-ai-assistant-sandbox, sections 4.1, 4.2, 4.3)."""

from __future__ import annotations

import pytest

from backend import n8n_topology as nt
from backend.modules.docker_mgr import bundle as bundle_mod
from backend.modules.docker_mgr import templates
from backend.modules.k8s_mgr import values
from backend.modules.k8s_mgr.clusters import Cluster


@pytest.fixture(autouse=True)
def _no_disk(monkeypatch):
    monkeypatch.setattr(templates.template_state, "update_field", lambda *a, **k: None)
    monkeypatch.setattr(templates.template_state, "load", lambda *a, **k: {})


def _fields(**over):
    base = {
        "instance_name": "n8n-sbx",
        "port": 5680,
        "username": "admin",
        "password": "supersecret",
        "timezone": "UTC",
        "n8n_version": "2.35.5",
        "runners_auth_token": "TOKEN123",
    }
    base.update(over)
    return base


def _env(spec) -> dict[str, str]:
    return dict(item.split("=", 1) for item in spec.config["Env"])


def _by_name(specs):
    return {s.name: s for s in specs}


# ── Model ────────────────────────────────────────────────────────────────────


def test_default_topology_has_no_assistant_and_round_trips():
    t = nt.Topology()
    assert t.assistant == nt.AssistantRef() and t.assistant.kind == "none"
    assert "assistant" not in t.summary()
    t2 = nt.Topology(assistant=nt.AssistantRef(kind="n8n-sandbox", runners=2))
    assert nt.from_dict(nt.to_dict(t2)) == t2
    assert t2.summary().endswith("assistant (n8n-sandbox, 2 runners)")
    assert nt.from_dict({"assistant": {"kind": "daytona", "bogus": 1}}).assistant.kind == "daytona"
    assert nt.from_dict({"mode": "standalone"}).assistant == nt.AssistantRef()


@pytest.mark.parametrize("a, problem", [
    (nt.AssistantRef(kind="bogus"), "assistant.kind"),
    (nt.AssistantRef(kind="n8n-sandbox", runners=0), "at least one runner"),
    (nt.AssistantRef(kind="external"), "service URL"),
])
def test_validate_catches_bad_assistant_shapes(a, problem):
    assert any(problem in p for p in nt.Topology(assistant=a).validate())


def test_summary_marks_agents_without_a_knowledge_base():
    s = nt.Topology(assistant=nt.AssistantRef(kind="n8n-sandbox", agents_module=True)).summary()
    assert s.endswith("agents (no knowledge base)")
    assert nt.Topology(assistant=nt.AssistantRef(kind="daytona", agents_module=True)).summary().endswith("agents")


# ── Env ──────────────────────────────────────────────────────────────────────


def test_env_is_untouched_when_the_assistant_is_off():
    env = nt.env_for(nt.Topology(), "main", nt.EnvContext())
    assert not any(k.startswith(("N8N_INSTANCE_AI", "N8N_SANDBOX", "DAYTONA", "N8N_ENABLED_MODULES"))
                   for k in (e.split("=", 1)[0] for e in env))


def test_bundled_sandbox_env_points_at_the_bundle_alias_and_only_on_main():
    t = nt.Topology(mode="queue", workers=1, redis=nt.RedisRef(kind="private"),
                    assistant=nt.AssistantRef(kind="n8n-sandbox"))
    ctx = nt.EnvContext(sandbox_api_key="ADMINKEY")
    main = nt.env_for(t, "main", ctx)
    assert main[-4:] == ["N8N_INSTANCE_AI_SANDBOX_ENABLED=true", "N8N_INSTANCE_AI_SANDBOX_PROVIDER=n8n-sandbox",
                         "N8N_SANDBOX_SERVICE_URL=http://sandbox-api:8080", "N8N_SANDBOX_SERVICE_API_KEY=ADMINKEY"]
    for role in ("worker", "webhook", "runners"):
        assert not any("INSTANCE_AI" in e or "SANDBOX_SERVICE" in e for e in nt.env_for(t, role, ctx))


def test_external_daytona_model_and_agents_env():
    ext = nt.Topology(assistant=nt.AssistantRef(kind="external", service_url="http://sbx.internal:8080/",
                                                model="openrouter/deepseek/deepseek-v4-pro", agents_module=True))
    env = nt.env_for(ext, "main", nt.EnvContext(sandbox_api_key="K", ai_model_api_key="MK"))
    assert "N8N_ENABLED_MODULES=instance-ai,agents" in env
    assert "N8N_SANDBOX_SERVICE_URL=http://sbx.internal:8080" in env
    assert env[-2:] == ["N8N_INSTANCE_AI_MODEL=openrouter/deepseek/deepseek-v4-pro", "N8N_INSTANCE_AI_MODEL_API_KEY=MK"]

    day = nt.Topology(assistant=nt.AssistantRef(kind="daytona", daytona_api_url="https://app.daytona.io/api",
                                                daytona_image="daytonaio/sandbox:0.5.3-slim"))
    env = nt.env_for(day, "main", nt.EnvContext(daytona_api_key="dtn"))
    assert env[-5:] == ["N8N_INSTANCE_AI_SANDBOX_ENABLED=true", "N8N_INSTANCE_AI_SANDBOX_PROVIDER=daytona",
                        "DAYTONA_API_URL=https://app.daytona.io/api", "DAYTONA_API_KEY=dtn",
                        "N8N_INSTANCE_AI_SANDBOX_IMAGE=daytonaio/sandbox:0.5.3-slim"]
    # Secrets absent from the context are simply not emitted (the chart mounts them from a Secret).
    assert "N8N_SANDBOX_SERVICE_API_KEY" not in " ".join(nt.env_for(ext, "main", nt.EnvContext()))


# ── Form ─────────────────────────────────────────────────────────────────────


def test_form_off_and_bundled_and_external_and_daytona():
    assert nt.assistant_from_form({}) == nt.AssistantRef()
    assert nt.assistant_from_form({"ai_assistant": "off", "sandbox_runners": 3}) == nt.AssistantRef()
    bundled = nt.assistant_from_form({"ai_assistant": "n8n-sandbox", "sandbox_runners": "2",
                                      "sandbox_version": "1.5.0", "sandbox_api_key": "$N8N_X_SANDBOX_API_KEY",
                                      "ai_model": "anthropic/claude-opus-4-8", "agents_module": "true"})
    assert bundled == nt.AssistantRef(kind="n8n-sandbox", runners=2, version="1.5.0",
                                      api_key_ref="$N8N_X_SANDBOX_API_KEY", model="anthropic/claude-opus-4-8",
                                      agents_module=True)
    ext = nt.assistant_from_form({"ai_assistant": "external", "sandbox_service_url": " http://sbx:8080 ",
                                  "sandbox_api_key_ref": "$SBX_KEY", "sandbox_runners": "4"})
    assert ext.kind == "external" and ext.service_url == "http://sbx:8080" and ext.api_key_ref == "$SBX_KEY"
    # A raw key typed into a ref field is dropped, never stored.
    assert nt.assistant_from_form({"ai_assistant": "external", "sandbox_service_url": "u",
                                   "sandbox_api_key_ref": "raw-value"}).api_key_ref == ""
    day = nt.assistant_from_form({"ai_assistant": "daytona", "daytona_api_key_ref": "$DTN",
                                  "daytona_sandbox_image": "img"})
    assert day == nt.AssistantRef(kind="daytona", daytona_api_key_ref="$DTN", daytona_image="img",
                                  daytona_api_url="https://app.daytona.io/api")
    with pytest.raises(ValueError, match="ai_assistant must be one of"):
        nt.assistant_from_form({"ai_assistant": "cloud"})
    with pytest.raises(ValueError, match="service URL"):
        nt.topology_from_form({"ai_assistant": "external"})


# ── Template ─────────────────────────────────────────────────────────────────


def test_n8n_template_without_the_assistant_is_unchanged():
    specs = templates.get("n8n").build(_fields())
    assert [s.name for s in specs] == ["n8n", "runners", "postgres"]
    assert not any("INSTANCE_AI" in e for e in specs[0].config["Env"])
    assert templates.get("n8n").auto_secrets_for({}) == ["runners_auth_token", "encryption_key", "db_password"]


def test_n8n_template_with_the_bundled_sandbox_adds_members_and_secrets():
    t = templates.get("n8n")
    f = _fields(ai_assistant="n8n-sandbox", sandbox_runners=2, sandbox_api_key="ADMIN",
                sandbox_runner_registration_token="REG", sandbox_runner_api_key="RUN")
    assert t.auto_secrets_for(f) == ["runners_auth_token", "encryption_key", "db_password", "sandbox_api_key",
                                     "sandbox_runner_registration_token", "sandbox_runner_api_key"]
    specs = t.build(f)
    norm = bundle_mod.normalise_build_result(specs, fallback_name="n8n-sbx")
    bundle_mod.validate_bundle(norm)
    assert [s.name for s in norm] == ["n8n", "runners", "postgres", "sandbox-api", "sandbox-runner-1",
                                      "sandbox-runner-2"]
    by = _by_name(norm)
    assert by["n8n"].depends_on == ["postgres"]  # the instance never waits on the sandbox
    assert by["n8n"].role == "primary" and by["sandbox-api"].role == "service"
    assert by["sandbox-api"].expose_port is None and "PortBindings" not in by["sandbox-api"].config["HostConfig"]
    env = _env(by["n8n"])
    assert env["N8N_INSTANCE_AI_SANDBOX_ENABLED"] == "true"
    assert env["N8N_SANDBOX_SERVICE_URL"] == "http://sandbox-api:8080"
    assert env["N8N_SANDBOX_SERVICE_API_KEY"] == "ADMIN"
    assert _env(by["sandbox-api"])["SANDBOX_API_KEYS"] == "ADMIN"
    assert _env(by["sandbox-runner-2"])["SANDBOX_RUNNER_API_KEYS"] == "RUN"
    assert by["sandbox-api"].volumes[0] == "agd-n8n-n8n-sbx-sandbox-tls-api"
    assert by["sandbox-api"].config["Labels"]["ageniusdesk.template"] == "n8n"
    assert "ADMIN" not in " ".join(by["runners"].config["Env"])


def test_n8n_template_external_and_daytona_only_add_env(monkeypatch):
    monkeypatch.setattr(templates.cfg, "resolve_ref",
                        lambda v: {"$SBX": "sbxkey", "$DTN": "dtnkey", "$MK": "modelkey"}.get(v, v))
    ext = templates.get("n8n").build(_fields(ai_assistant="external", sandbox_service_url="http://sbx:8080",
                                             sandbox_api_key_ref="$SBX", ai_model="anthropic/claude-opus-4-8",
                                             ai_model_api_key_ref="$MK"))
    assert [s.name for s in ext] == ["n8n", "runners", "postgres"]
    env = _env(ext[0])
    assert env["N8N_SANDBOX_SERVICE_URL"] == "http://sbx:8080" and env["N8N_SANDBOX_SERVICE_API_KEY"] == "sbxkey"
    assert env["N8N_INSTANCE_AI_MODEL_API_KEY"] == "modelkey"
    day = templates.get("n8n").build(_fields(ai_assistant="daytona", daytona_api_key_ref="$DTN"))
    env = _env(day[0])
    assert env["N8N_INSTANCE_AI_SANDBOX_PROVIDER"] == "daytona" and env["DAYTONA_API_KEY"] == "dtnkey"
    assert env["DAYTONA_API_URL"] == "https://app.daytona.io/api"


def test_template_json_exposes_the_assistant_fields_with_show_when():
    j = {x["id"]: x for x in templates.as_json()}["n8n"]
    fields = {f["id"]: f for f in j["fields"]}
    assert fields["ai_assistant"]["options"] == ["off", "n8n-sandbox", "external", "daytona"]
    assert fields["sandbox_runners"]["show_when"] == {"ai_assistant": "n8n-sandbox"}
    assert fields["sandbox_api_key_ref"]["type"] == "secret"
    assert fields["sandbox_ignore_br_netfilter"]["group"] == "advanced"
    assert fields["sandbox_ignore_br_netfilter"]["show_when"] == {"ai_assistant": "n8n-sandbox"}


# ── Recovery from a running bundle ───────────────────────────────────────────


def _member(name, image, env=(), cmd=()):
    return nt.Member(name=name, image=image, env=tuple(env), cmd=tuple(cmd))


def test_from_members_recovers_the_bundled_sandbox():
    main_env = ["N8N_RUNNERS_ENABLED=true", "DB_TYPE=postgresdb", "DB_POSTGRESDB_HOST=postgres",
                "N8N_INSTANCE_AI_SANDBOX_ENABLED=true", "N8N_INSTANCE_AI_SANDBOX_PROVIDER=n8n-sandbox",
                "N8N_SANDBOX_SERVICE_URL=http://sandbox-api:8080", "N8N_SANDBOX_SERVICE_API_KEY=secret"]
    topo = nt.from_members([
        _member("n8n", "n8nio/n8n:2.35.5", main_env), _member("runners", "n8nio/runners:2.35.5"),
        _member("postgres", "postgres:18"),
        _member("sandbox-api", "n8nio/n8n-sandbox-service-api:1.6.0"),
        _member("sandbox-runner-1", "n8nio/n8n-sandbox-service-runner-dind:1.6.0"),
        _member("sandbox-runner-2", "n8nio/n8n-sandbox-service-runner-dind:1.6.0"),
    ])
    assert topo.version == "2.35.5"
    assert topo.assistant == nt.AssistantRef(kind="n8n-sandbox", runners=2, version="1.6.0")
    assert topo.validate() == []


def test_from_members_recovers_external_daytona_and_off():
    base = ["N8N_RUNNERS_ENABLED=true", "DB_TYPE=postgresdb", "DB_POSTGRESDB_HOST=postgres"]
    ext = nt.from_members([_member("n8n", "n8nio/n8n:2.35.5", base + [
        "N8N_INSTANCE_AI_SANDBOX_ENABLED=true", "N8N_SANDBOX_SERVICE_URL=http://sbx.internal:8080",
        "N8N_ENABLED_MODULES=instance-ai,agents", "N8N_INSTANCE_AI_MODEL=openai/gpt-5.5"]),
        _member("postgres", "postgres:18")])
    assert ext.assistant == nt.AssistantRef(kind="external", service_url="http://sbx.internal:8080",
                                            model="openai/gpt-5.5", agents_module=True)
    day = nt.from_members([_member("n8n", "n8nio/n8n:2.35.5", base + [
        "N8N_INSTANCE_AI_SANDBOX_ENABLED=true", "N8N_INSTANCE_AI_SANDBOX_PROVIDER=daytona",
        "DAYTONA_API_URL=https://app.daytona.io/api", "DAYTONA_API_KEY=x"]), _member("postgres", "postgres:18")])
    assert day.assistant.kind == "daytona" and day.assistant.daytona_api_url == "https://app.daytona.io/api"
    assert day.assistant.daytona_api_key_ref == ""
    off = nt.from_members([_member("n8n", "n8nio/n8n:2.35.5", base), _member("postgres", "postgres:18")])
    assert off.assistant == nt.AssistantRef()


# ── Chart values ─────────────────────────────────────────────────────────────

LAB = Cluster(id="lab", name="lab", auth="kubeconfig", kubeconfig_ref="$K", ingress_class="traefik",
              host_suffix=".k3s.lan", storage_class="local-path")


def test_chart_renders_the_bundled_sandbox_as_the_sibling_release_and_external_and_daytona():
    spec = values.ReleaseSpec(release="n8n", host="")
    sqlite = nt.DatabaseRef(kind="sqlite")
    bundled = values.render(nt.Topology(database=sqlite, assistant=nt.AssistantRef(kind="n8n-sandbox")), spec, LAB)
    extra = {e["name"]: e for e in bundled["config"]["extraEnv"]}
    assert extra["N8N_SANDBOX_SERVICE_URL"]["value"] == "http://n8n-sandbox-api:8080"
    ext = values.render(nt.Topology(database=sqlite, assistant=nt.AssistantRef(
        kind="external", service_url="http://n8n-sandbox-api.sandbox.svc:8080", api_key_ref="$SBX",
        model_api_key_ref="$MK", model="anthropic/claude-opus-4-8")), spec, LAB)
    extra = {e["name"]: e for e in ext["config"]["extraEnv"]}
    assert extra["N8N_INSTANCE_AI_SANDBOX_PROVIDER"]["value"] == "n8n-sandbox"
    assert extra["N8N_SANDBOX_SERVICE_URL"]["value"] == "http://n8n-sandbox-api.sandbox.svc:8080"
    assert extra["N8N_SANDBOX_SERVICE_API_KEY"]["valueFrom"] == {
        "secretKeyRef": {"name": "n8n-assistant", "key": "sandbox-api-key"}}
    assert extra["N8N_INSTANCE_AI_MODEL_API_KEY"]["valueFrom"]["secretKeyRef"]["key"] == "model-api-key"
    assert extra["N8N_INSTANCE_AI_MODEL"]["value"] == "anthropic/claude-opus-4-8"
    day = values.render(nt.Topology(database=sqlite, assistant=nt.AssistantRef(
        kind="daytona", daytona_api_key_ref="$DTN")), spec, LAB)
    extra = {e["name"]: e for e in day["config"]["extraEnv"]}
    assert extra["DAYTONA_API_KEY"]["valueFrom"]["secretKeyRef"]["key"] == "daytona-api-key"
    assert "N8N_SANDBOX_SERVICE_API_KEY" not in extra
    off = values.render(nt.Topology(database=sqlite), spec, LAB)
    assert not any(e["name"].startswith("N8N_INSTANCE_AI") for e in off["config"]["extraEnv"])
