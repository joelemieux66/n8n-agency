"""LLM Cost model lifecycle: keys, feeds, matching, scan, refs, cycle, alerts, API."""

import json
from pathlib import Path

import pytest

from backend.modules.llm_cost.lifecycle import app_models, keys, scan, service
from backend.modules.llm_cost.lifecycle import catalog as cat
from backend.modules.llm_cost.lifecycle import store as lstore

FIX = Path(__file__).parent / "fixtures" / "lifecycle"
TODAY = "2026-10-01"
COLLECT_APP_MODELS = app_models.collect


def _payloads():
    return {
        "deprecations_info": json.loads((FIX / "deprecations_info.json").read_text()),
        "endoflife": {"anthropic": json.loads((FIX / "endoflife_claude.json").read_text()),
                      "openai": json.loads((FIX / "endoflife_openai.json").read_text())},
    }


def _catalog(extra_layers=None):
    p = _payloads()
    layers = {"deprecations_info": cat.parse_source("deprecations_info", p["deprecations_info"]),
              "endoflife": cat.parse_source("endoflife", p["endoflife"])}
    layers.update(extra_layers or {})
    return cat.merge(layers, TODAY)


def _match(catalog, platform, raw, overrides=None):
    cid, kind = cat.resolve(platform, raw, keys.lifecycle_key(raw), catalog, overrides or {})
    return cid, kind, catalog.get(cid) if cid else None


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    from backend import pricing

    monkeypatch.setattr(pricing, "PRICE_BOOK_FILE", tmp_path / "price_book.json")
    monkeypatch.setattr(pricing, "_cache", None)
    monkeypatch.setenv("AGD_PRICEBOOK_DISABLE_REFRESH", "1")
    monkeypatch.setattr(service, "_today", lambda: TODAY)
    monkeypatch.setattr(cat, "parse_genai_prices", lambda: {})
    # The app's own models are covered by their own tests below.
    monkeypatch.setattr(app_models, "collect", lambda: [])


# ── keys + platforms ───────────────────────────────────────────────────────


@pytest.mark.parametrize("raw,key", [
    ("anthropic/claude-sonnet-4.5", "claude-sonnet-4-5"),
    ("us.anthropic.claude-3-5-sonnet-20241022-v2:0", "claude-3-5-sonnet-20241022"),
    ("models/gemini-2.0-flash", "gemini-2-0-flash"),
    ("openai/gpt-4o:free", "gpt-4o"),
    ("claude-sonnet-4-5-20250929", "claude-sonnet-4-5-20250929"),
    ("gpt-4o-2024-08-06", "gpt-4o-2024-08-06"),
    ("GPT-4.1", "gpt-4-1"),
])
def test_lifecycle_key(raw, key):
    assert keys.lifecycle_key(raw) == key


def test_split_date_and_floating():
    assert keys.split_date("claude-sonnet-4-5-20250929") == ("claude-sonnet-4-5", "20250929")
    assert keys.split_date("gpt-4o-2024-08-06") == ("gpt-4o", "20240806")
    assert keys.split_date("gpt-4o") == ("gpt-4o", None)
    assert keys.is_floating("claude-3-5-sonnet-latest")


def test_platform_inference():
    assert keys.node_platform("@n8n/n8n-nodes-langchain.lmChatAzureOpenAi") == "azure"
    assert keys.node_platform("@n8n/n8n-nodes-langchain.lmChatOpenAi") == "openai"
    assert keys.node_platform("@n8n/n8n-nodes-langchain.lmChatAnthropic") == "anthropic"
    assert keys.node_platform("@n8n/n8n-nodes-langchain.lmChatOpenRouter") == "openrouter"
    assert keys.runtime_platform("anthropic/claude-sonnet-4.5") == "openrouter"
    assert keys.runtime_platform("claude-opus-4-1") == "anthropic"
    assert keys.match_platforms("openrouter", "openai/gpt-4o") == ["openrouter", "openai"]
    assert keys.match_platforms("azure", "gpt-4o") == ["azure"]
    assert keys.looks_like_model_id("gpt-5.6-sol")
    assert not keys.looks_like_model_id("The most capable cyber model available to you.")


# ── catalog ────────────────────────────────────────────────────────────────


def test_merge_statuses_and_projected_eol_ignored():
    c = _catalog()
    assert c["anthropic:claude-opus-4-1-20250805"]["status"] == cat.RETIRED
    assert c["anthropic:claude-sonnet-4-5-20250929"]["status"] == cat.DEPRECATED
    active = c["anthropic:claude-sonnet-5-5"]
    assert active["status"] == cat.ACTIVE and active["retires_on"] is None


def test_merge_takes_the_earliest_feed_date():
    layers = {"deprecations_info": {"openai:x-1": cat._entry("openai", "x-1", True, None, "2027-03-01", [], "")},
              "endoflife": {"openai:x-1": cat._entry("openai", "x-1", True, None, "2027-01-01", [], "")}}
    row = cat.merge(layers, TODAY)["openai:x-1"]
    assert row["retires_on"] == "2027-01-01"
    assert set(row["sources"]) == {"deprecations_info", "endoflife"}


def test_platforms_never_cross():
    c = _catalog()
    _, _, openai = _match(c, "openai", "gpt-4o")
    _, _, azure = _match(c, "azure", "gpt-4o")
    assert openai["retires_on"] == "2026-10-23"
    assert azure["retires_on"] == "2026-12-09"
    cid, kind, _ = _match(c, "anthropic", "claude-sonnet-4-5")
    assert (cid, kind) == ("anthropic:claude-sonnet-4-5-20250929", "alias")


def test_equality_only_gpt4_does_not_flag_gpt4o_mini():
    c = _catalog()
    _, _, row = _match(c, "openai", "gpt-4o-mini")
    assert row["status"] == cat.ACTIVE
    cid, kind, _ = _match(c, "openai", "gpt-4-turbo-preview")
    assert (cid, kind) == (None, "none")


def test_weak_price_list_entry_does_not_mask_a_feed_alias():
    weak = {"anthropic:claude-opus-4-1": cat._entry("anthropic", "claude-opus-4-1", False, None, None, [], "")}
    c = _catalog({"genai_prices": weak})
    cid, kind, row = _match(c, "anthropic", "claude-opus-4-1")
    assert kind == "alias" and row["status"] == cat.RETIRED


def test_openrouter_follows_the_upstream_vendor():
    c = _catalog()
    cid, _, row = _match(c, "openrouter", "openai/gpt-4o")
    assert cid == "openai:gpt-4o" and row["status"] == cat.DEPRECATED


def test_levels():
    c = _catalog()
    s = {"lifecycle_warn_days": 90, "lifecycle_error_days": 30, "lifecycle_critical_days": 7}
    assert cat.level_for(c["anthropic:claude-opus-4-1-20250805"], TODAY, s) == "critical"
    assert cat.level_for(c["openai:gpt-4o"], TODAY, s) == "error"
    assert cat.level_for(c["anthropic:claude-sonnet-4-5-20250929"], TODAY, s) == "warn"
    assert cat.level_for(c["anthropic:claude-sonnet-5-5"], TODAY, s) is None
    assert cat.level_for({"status": "deprecated", "retires_on": None}, TODAY, s) == "info"


def test_replacement_skips_prose_and_dead_models():
    c = _catalog()
    assert cat.replacement_for(c["openai:gpt-5-4-cyber"], c, {}, TODAY) is None
    assert cat.replacement_for(c["anthropic:claude-sonnet-4-5-20250929"], c, {}, TODAY) == "claude-sonnet-5-5"
    prose_first = {"replacements": ["the newest model", "claude-sonnet-5-5"], "platform": "anthropic"}
    assert cat.replacement_for(prose_first, c, {}, TODAY) == "claude-sonnet-5-5"
    chain = {"replacements": ["claude-opus-4-1-20250805"], "platform": "anthropic"}
    assert cat.replacement_for(chain, c, {}, TODAY) == "claude-opus-4-8"


def test_overrides_ignore_alias_and_dates():
    c = _catalog()
    ov = {"gpt-4o": {"ignore": True}}
    cid, _, row = _match(c, "openai", "gpt-4o", ov)
    assert cat.apply_override(row, ov["gpt-4o"], "gpt-4o", TODAY)["status"] == cat.IGNORED
    alias = {"prod-gpt": {"alias_of": "gpt-4o"}}
    assert cat.resolve("azure", "prod-gpt", "prod-gpt", c, alias) == ("azure:gpt-4o", "override")
    dated = cat.apply_override(None, {"retires_on": "2026-10-05"}, "my-model", TODAY, "openai")
    assert dated["status"] == cat.DEPRECATED and cat.level_for(dated, TODAY, {}) == "critical"


# ── static scan ────────────────────────────────────────────────────────────


def _node(name, short, params, **extra):
    return {"name": name, "type": f"@n8n/n8n-nodes-langchain.{short}", "parameters": params, **extra}


def test_refs_for_workflow_shapes():
    wf = {"id": "w1", "name": "Triage", "active": True, "nodes": [
        _node("A", "lmChatAnthropic", {"model": {"__rl": True, "value": "claude-sonnet-4-5", "mode": "list"}}),
        _node("B", "lmChatOpenAi", {"model": "gpt-4o"}),
        _node("C", "lmChatOpenAi", {"model": "={{ $json.model }}"}),
        _node("D", "lmChatOpenAi", {"model": "=gpt-4o-mini"}),
        _node("E", "lmChatAzureOpenAi", {"model": "prod-gpt"}),
        _node("F", "lmChatOllama", {"model": "llama3.1"}),
        _node("G", "lmChatOpenAi", {"model": "gpt-4"}, disabled=True),
        _node("H", "embeddingsOpenAi", {}),
        _node("I", "lmChatGoogleGemini", {"modelName": "models/gemini-2.0-flash"}),
        {"name": "J", "type": "n8n-nodes-base.httpRequest",
         "parameters": {"url": "https://api.anthropic.com/v1/messages",
                        "jsonBody": '{"model": "claude-opus-4-1", "max_tokens": 10}'}},
        {"name": "K", "type": "n8n-nodes-base.httpRequest",
         "parameters": {"url": "https://example.com/x", "jsonBody": '{"model": "gpt-4"}'}},
    ]}
    by = {r["node_name"]: r for r in scan.refs_for_workflow(wf)}
    assert set(by) == {"A", "B", "C", "D", "E", "H", "I", "J"}
    assert (by["A"]["platform"], by["A"]["model_key"]) == ("anthropic", "claude-sonnet-4-5")
    assert by["C"]["dynamic"] and by["C"]["model_key"] == ""
    assert by["D"]["model_key"] == "gpt-4o-mini" and not by["D"]["dynamic"]
    assert by["E"]["unresolved"] and by["E"]["platform"] == "azure"
    assert by["H"]["unresolved"] and by["H"]["model_key"] == ""
    assert (by["I"]["platform"], by["I"]["model_key"]) == ("google", "gemini-2-0-flash")
    assert by["J"]["http_body"] and by["J"]["platform"] == "anthropic"
    grouped = scan.group_refs("inst1", wf)
    pairs = {(g["platform"], g["model_key"]) for g in grouped}
    assert pairs >= {("openai", "gpt-4o"), ("anthropic", "claude-opus-4-1")}


async def test_scan_all_isolates_a_failing_instance(monkeypatch):
    async def fake(inst):
        if inst["id"] == "bad":
            raise RuntimeError("401")
        return [{"instance_id": inst["id"], "workflow_id": "w", "model_key": "gpt-4o", "platform": "openai"}]

    monkeypatch.setattr(scan, "scan_instance", fake)
    results, errors = await scan.scan_all([{"id": "good"}, {"id": "bad"}])
    assert list(results) == ["good"] and "401" in errors["bad"]


# ── refs ───────────────────────────────────────────────────────────────────


def _static(iid, wid, key, platform="openai"):
    return {"instance_id": iid, "workflow_id": wid, "platform": platform, "model_key": key, "workflow_name": wid,
            "model_raw": key, "node_names": ["n"], "node_types": ["t"], "http_body": False, "dynamic": False,
            "unresolved": False, "workflow_active": True}


def test_rebuild_refs_keeps_unscanned_instances_and_refreshes_runtime():
    prev = [{**_static("a", "w1", "gpt-4o"), "static_seen": True, "runtime_seen": False, "last_seen_at": 5},
            {**_static("b", "w2", "gpt-4"), "static_seen": True, "runtime_seen": True, "last_seen_at": 5, "calls": 9}]
    runtime_rows = [{"instance_id": "b", "workflow_id": "w9", "platform": "openai", "model_key": "gpt-4o",
                     "model_raw": "gpt-4o", "workflow_name": "Nine", "last_called_at": 50, "calls": 3,
                     "tokens_in": 10.0, "tokens_out": 5.0, "cost": 0.01}]
    rows = service.rebuild_refs(prev, {"b": [_static("b", "w3", "gpt-5")]}, runtime_rows, 100)
    by = {(r["instance_id"], r["workflow_id"]): r for r in rows}
    assert by[("a", "w1")]["static_seen"] and by[("a", "w1")]["last_seen_at"] == 5
    assert ("b", "w2") not in by
    assert by[("b", "w3")]["static_seen"] and by[("b", "w3")]["last_seen_at"] == 100
    assert by[("b", "w9")]["runtime_seen"] and by[("b", "w9")]["calls"] == 3


def test_cost_delta():
    assert service.cost_delta("claude-opus-4-1", "claude-opus-4-8", 1_000_000, 1_000_000)["usd"] == pytest.approx(
        (5.0 - 15.0) + (25.0 - 75.0))
    static = service.cost_delta("claude-opus-4-1", "claude-opus-4-8", 0, 0)
    assert static["usd"] is None and static["perMillionIn"] == -10.0
    assert service.cost_delta("claude-opus-4-1", "not-a-priced-model-zzz", 1, 1) is None


# ── cycle + alerts (Postgres) ──────────────────────────────────────────────


def _settings(**kw):
    from backend.modules.llm_cost import store

    return {**store.DEFAULT_SETTINGS, "lifecycle_sources": ["deprecations_info", "endoflife"], **kw}


async def _run(monkeypatch, fail=False, scan_results=None):
    async def fetch(name):
        if fail:
            raise RuntimeError("feed down")
        return _payloads()[name]

    async def fake_scan(instances):
        return (scan_results if scan_results is not None else {"i1": [
            {**_static("i1", "w1", "gpt-4o"), "workflow_name": "Billing"},
            {**_static("i1", "w2", "claude-opus-4-1", "anthropic"), "workflow_name": "Monthly QBR",
             "workflow_active": False},
            {**_static("i1", "w3", "claude-sonnet-5-5", "anthropic"), "workflow_name": "Fresh"},
            {**_static("i1", "w4", "mystery-model-x"), "workflow_name": "Odd"},
        ]}), {"i2": "HTTP 401"}

    monkeypatch.setattr(cat, "fetch_source", fetch)
    monkeypatch.setattr(scan, "scan_all", fake_scan)
    monkeypatch.setattr("backend.config.get_instances",
                        lambda: [{"id": "i1", "name": "prod", "url": "", "api_key": ""}, {"id": "i2", "name": "lab"}])
    return await service.run(_settings(), catalog=True, do_scan=True)


async def test_cycle_builds_view_and_raises_alerts(test_db, monkeypatch):
    status = await _run(monkeypatch)
    assert status["catalog"]["ok"] and status["scan"]["errors"] == {"i2": "HTTP 401"}
    v = await service.build_view(None, _settings())
    by = {m["modelKey"]: m for m in v["models"]}
    assert by["claude-opus-4-1"]["status"] == "retired" and by["claude-opus-4-1"]["level"] == "critical"
    assert by["claude-opus-4-1"]["replacement"] == "claude-opus-4-8"
    assert by["gpt-4o"]["level"] == "error" and by["gpt-4o"]["daysLeft"] == 22
    assert by["claude-sonnet-5-5"]["level"] is None
    assert by["claude-sonnet-5-5"]["earliestRetirement"] == "2027-09-28"
    assert by["gpt-4o"]["earliestRetirement"] is None
    assert by["mystery-model-x"]["status"] == "unknown"
    assert any(u["modelKey"] == "mystery-model-x" for u in v["untracked"])
    assert v["models"][0]["modelKey"] == "claude-opus-4-1"

    from backend.modules.alerts import store as astore

    open_ = {a["dedup_key"]: a for a in await astore.list_open("cost")}
    assert open_["lifecycle|anthropic:claude-opus-4-1"]["severity"] == "high"
    assert open_["lifecycle|openai:gpt-4o"]["severity"] == "medium"
    assert not any("claude-sonnet-5-5" in k for k in open_)


async def test_cycle_keeps_last_good_on_feed_failure_and_resolves_alerts(test_db, monkeypatch):
    await _run(monkeypatch)
    status = await _run(monkeypatch, fail=True, scan_results={"i1": [_static("i1", "w3", "claude-sonnet-5-5",
                                                                              "anthropic")]})
    assert not status["catalog"]["ok"]
    assert status["catalog"]["sources"]["deprecations_info"]["stale"]
    assert len(await lstore.load_catalog()) > 0

    from backend.modules.alerts import store as astore

    assert not [a for a in await astore.list_open("cost") if a["dedup_key"].startswith("lifecycle|")]


async def test_alias_override_maps_an_azure_deployment(test_db, monkeypatch):
    dep = {**_static("i1", "w5", "prod-gpt", "azure"), "unresolved": True, "workflow_name": "Azure flow"}
    await _run(monkeypatch, scan_results={"i1": [dep]})
    v = await service.build_view(None, _settings())
    assert any(u["modelKey"] == "prod-gpt" for u in v["untracked"])
    await lstore.upsert_override("prod-gpt", {"alias_of": "gpt-4o"})
    v = await service.build_view(None, _settings())
    m = {m["modelKey"]: m for m in v["models"]}["prod-gpt"]
    assert (m["catalogId"], m["match"], m["retiresOn"]) == ("azure:gpt-4o", "override", "2026-12-09")
    assert not v["untracked"]


async def test_override_silences_a_model(test_db, monkeypatch):
    await _run(monkeypatch)
    await lstore.upsert_override("gpt-4o", {"ignore": True})
    v = await service.build_view(None, _settings())
    assert {m["modelKey"]: m for m in v["models"]}["gpt-4o"]["status"] == "ignored"
    out = await service.sync_alerts(v, await lstore.get_status(), _settings())
    assert out["resolved"] == 1


def test_due():
    s = _settings()
    assert service.due({}, s, 1_000_000) == (True, True, True)
    status = {"catalog": {"at": 1_000_000, "ok": True}, "scan": {"at": 1_000_000}, "last_run_at": 1_000_000}
    assert service.due(status, s, 1_000_000 + 60) == (False, False, False)
    assert service.due({**status, "catalog": {"at": 1_000_000, "ok": False}}, s, 1_000_000 + 3700)[0]


# ── API ────────────────────────────────────────────────────────────────────


async def test_lifecycle_api(client, monkeypatch):
    await _run(monkeypatch)
    r = await client.get("/api/llm-cost/lifecycle")
    assert r.status_code == 200
    body = r.json()
    assert body["summary"]["retired"] >= 1 and body["models"]
    refs = (await client.get("/api/llm-cost/lifecycle/refs", params={"model": "gpt-4o"})).json()["refs"]
    assert [x["workflowName"] for x in refs] == ["Billing"]
    bad = await client.put("/api/llm-cost/lifecycle/overrides", json={"model": "gpt-4o", "retires_on": "soon"})
    assert bad.status_code == 422
    ok = await client.put("/api/llm-cost/lifecycle/overrides", json={"model": "GPT-4o", "ignore": True})
    assert ok.status_code == 200 and ok.json()["model_key"] == "gpt-4o"
    assert (await client.get("/api/llm-cost/lifecycle/overrides")).json()["overrides"][0]["ignore"]
    assert (await client.delete("/api/llm-cost/lifecycle/overrides/gpt-4o")).status_code == 200
    assert (await client.delete("/api/llm-cost/lifecycle/overrides/gpt-4o")).status_code == 404
    assert (await client.post("/api/llm-cost/lifecycle/refresh", json={})).json()["requested"]


async def test_settings_lifecycle_validation_and_partial_save(client):
    bad = await client.put("/api/llm-cost/settings", json={"lifecycle_error_days": 120})
    assert bad.status_code == 400
    ok = await client.put("/api/llm-cost/settings", json={"lifecycle_warn_days": 60, "lifecycle_error_days": 20})
    assert ok.status_code == 200
    again = await client.put("/api/llm-cost/settings", json={"spend_daily_warn": 5})
    assert again.json()["lifecycle_warn_days"] == 60


# ── endoflife earliest retirement and -latest aliases ──────────────────────

LIVE_DAY = "2026-11-23"


def _release(name, eoas=None, eol=None, is_eol=False, replacement="N/A"):
    return {"name": name, "codename": None, "isLts": False, "isEoas": bool(eoas), "eoasFrom": eoas,
            "isEol": is_eol, "eolFrom": eol, "isMaintained": not is_eol,
            "custom": {"recommendedReplacement": replacement}}


def _notice(provider, model_id, deprecated, shutdown, replacements):
    return {"provider": provider, "model_id": model_id, "announcement_date": deprecated,
            "deprecation_date": deprecated, "shutdown_date": shutdown, "replacement_models": replacements,
            "url": "https://platform.claude.com/docs/en/about-claude/model-deprecations"}


def _live_catalog(extra_layers=None):
    """Feeds shaped like the live ones on 2026-11-23."""
    claude = {"result": {"name": "claude", "releases": [
        _release("claude-sonnet-5-5", eol="2027-09-28"),
        _release("claude-haiku-4-5-20251001", eol="2026-10-15", is_eol=True),
        _release("claude-opus-4-1-20250805", eoas="2026-06-05", eol="2026-08-05", is_eol=True,
                 replacement="claude-opus-4-8"),
        _release("claude-3-7-sonnet-20250219", eoas="2025-10-28", eol="2026-02-19", is_eol=True,
                 replacement="claude-sonnet-5-5"),
        _release("claude-3-5-haiku-20241022", eoas="2025-12-19", eol="2026-02-19", is_eol=True,
                 replacement="claude-haiku-4-5-20251001"),
    ]}}
    openai = {"result": {"name": "openai-api-models", "releases": [
        _release("gpt-4-5-preview", eoas="2025-04-14", eol="2025-07-14", is_eol=True, replacement="gpt-4.1"),
        _release("chatgpt-4o-latest", eoas="2025-11-18", eol="2026-02-17", is_eol=True, replacement="gpt-5.1"),
    ]}}
    notices = [
        _notice("Anthropic", "claude-3-7-sonnet-20250219", "2025-10-28", "2026-02-19", ["claude-sonnet-5-5"]),
        _notice("Anthropic", "claude-3-5-haiku-20241022", "2025-12-19", "2026-02-19", ["claude-haiku-4-5-20251001"]),
    ]
    layers = {"deprecations_info": cat.parse_source("deprecations_info", notices),
              "endoflife": cat.parse_source("endoflife", {"anthropic": claude, "openai": openai})}
    layers.update(extra_layers or {})
    return cat.merge(layers, LIVE_DAY)


def test_parse_endoflife_claude_eol_is_the_earliest_retirement():
    rows = cat.parse_endoflife({"result": {"releases": [
        _release("claude-haiku-4-5-20251001", eol="2026-10-15", is_eol=True),
        _release("claude-opus-4-1-20250805", eoas="2026-06-05", eol="2026-08-05", is_eol=True,
                 replacement="claude-opus-4-8"),
    ]}}, "anthropic")
    haiku = rows["anthropic:claude-haiku-4-5-20251001"]
    assert (haiku["deprecated"], haiku["retires_on"], haiku["retires_earliest"]) == (False, None, "2026-10-15")
    opus = rows["anthropic:claude-opus-4-1-20250805"]
    assert (opus["deprecated"], opus["deprecated_on"], opus["retires_on"]) == (True, "2026-06-05", None)
    assert opus["retires_earliest"] == "2026-08-05" and opus["replacements"] == ["claude-opus-4-8"]


def test_parse_endoflife_other_products_keep_eol_as_the_retirement_date():
    rows = cat.parse_endoflife({"result": {"releases": [
        _release("gpt-4-5-preview", eoas="2025-04-14", eol="2025-07-14", is_eol=True)]}}, "openai")
    row = rows["openai:gpt-4-5-preview"]
    assert (row["deprecated"], row["retires_on"]) == (True, "2025-07-14")
    assert "retires_earliest" not in row


def test_claude_past_its_earliest_retirement_stays_active():
    c = _live_catalog()
    cid, kind, row = _match(c, "anthropic", "claude-haiku-4-5")
    assert (cid, kind) == ("anthropic:claude-haiku-4-5-20251001", "alias")
    assert row["status"] == cat.ACTIVE and row["retires_on"] is None
    assert cat.earliest_retirement(row) == "2026-10-15"
    assert cat.level_for(row, LIVE_DAY, {}) is None


def test_claude_is_retired_only_by_the_deprecations_feed():
    c = _live_catalog()
    only_endoflife = c["anthropic:claude-opus-4-1-20250805"]
    assert only_endoflife["status"] == cat.DEPRECATED and only_endoflife["retires_on"] is None
    assert cat.earliest_retirement(only_endoflife) == "2026-08-05"
    both = c["anthropic:claude-3-7-sonnet-20250219"]
    assert both["status"] == cat.RETIRED and both["retires_on"] == "2026-02-19"
    assert c["openai:gpt-4-5-preview"]["status"] == cat.RETIRED


def test_latest_alias_maps_to_the_dated_snapshot():
    weak = {"anthropic:claude-3-7-sonnet-latest":
            cat._entry("anthropic", "claude-3-7-sonnet-latest", False, None, None, [], "")}
    c = _live_catalog({"genai_prices": weak})
    assert c["anthropic:claude-3-7-sonnet-latest"]["status"] == cat.ACTIVE
    cid, kind, row = _match(c, "anthropic", "claude-3-7-sonnet-latest")
    assert (cid, kind, row["status"]) == ("anthropic:claude-3-7-sonnet-20250219", "alias", cat.RETIRED)
    cid, kind, row = _match(c, "anthropic", "claude-3-5-haiku-latest")
    assert (cid, kind, row["status"]) == ("anthropic:claude-3-5-haiku-20241022", "alias", cat.RETIRED)
    cid, kind, _ = _match(c, "openrouter", "anthropic/claude-3-5-haiku-latest")
    assert (cid, kind) == ("anthropic:claude-3-5-haiku-20241022", "alias")


def test_latest_id_without_a_snapshot_resolves_as_itself():
    c = _live_catalog()
    cid, kind, row = _match(c, "openai", "chatgpt-4o-latest")
    assert (cid, kind, row["status"]) == ("openai:chatgpt-4o-latest", "exact", cat.RETIRED)
    assert _match(c, "anthropic", "claude-9-latest")[:2] == (None, "none")


# ── the app's own configured models ────────────────────────────────────────


def _app_ref(workflow_id, name, model, platform, source="PROVIDER_DEFAULTS"):
    return app_models._ref(workflow_id, name, model, platform, source)


def test_app_models_cover_defaults_picker_lists_jobs_and_agents(tmp_data_dir, monkeypatch):
    from backend.modules.assistant import providers
    from backend.modules.langgraph_agent import registry

    monkeypatch.delenv("AUTONOMOUS_PIPELINE_REVIEWER_MODEL", raising=False)
    refs = COLLECT_APP_MODELS()
    assert all(r["instance_id"] == "agd" and r["model_key"] and r["platform"] for r in refs)
    by = {(r["workflow_id"], r["model_key"]): r for r in refs}
    for provider in ("openrouter", "openai", "anthropic"):
        default = providers.PROVIDER_DEFAULTS[provider]
        assert by[(f"app:default:{provider}", keys.lifecycle_key(default))]["platform"] == provider
    assert not any(r["workflow_id"] == "app:default:ollama" for r in refs)
    for provider, models in (("openrouter", providers.OPENROUTER_MODELS), ("openai", providers.OPENAI_MODELS),
                             ("anthropic", providers.ANTHROPIC_MODELS)):
        listed = {r["model_key"] for r in refs if r["workflow_id"] == f"app:picker:{provider}"}
        assert listed == {keys.lifecycle_key(m["id"]) for m in models}
    assert {r["workflow_id"] for r in refs} >= {f"app:job:{s}" for s in providers.JOB_SURFACES}
    for agent in registry.all_agents():
        row = by[(f"agent:{agent.id}", keys.lifecycle_key(agent.default_model))]
        assert row["workflow_name"] == f"Agent: {agent.name}" and "default model" in row["node_names"]
        if agent.reviewer_provider:
            reviewer = by[(f"agent:{agent.id}", keys.lifecycle_key(agent.reviewer_model))]
            assert reviewer["platform"] == agent.reviewer_provider and "reviewer model" in reviewer["node_names"]


def test_app_models_follow_an_agent_model_override(tmp_data_dir, monkeypatch):
    from backend.modules.langgraph_agent import registry

    agent = next(a for a in registry.all_agents() if a.model_env)
    monkeypatch.setenv(agent.model_env, "claude-opus-4-1")
    keyed = {(r["workflow_id"], r["model_key"]) for r in COLLECT_APP_MODELS()}
    assert (f"agent:{agent.id}", "claude-opus-4-1") in keyed
    assert (f"agent:{agent.id}", keys.lifecycle_key(agent.default_model)) not in keyed


def test_app_models_skip_a_source_that_fails(tmp_data_dir, monkeypatch):
    def boom():
        raise RuntimeError("registry unreadable")

    monkeypatch.setattr(app_models, "agent_refs", boom)
    refs = COLLECT_APP_MODELS()
    assert refs and not any(r["workflow_id"].startswith("agent:") for r in refs)


def test_no_app_default_or_suggestion_is_deprecated_or_retired(tmp_data_dir, monkeypatch):
    """The app's own defaults, picker lists, jobs and agents, against the recorded and the live-shaped feeds."""
    from backend.modules.langgraph_agent import registry

    for agent in registry.all_agents():
        for env in (agent.model_env, agent.reviewer_model_env):
            if env:
                monkeypatch.delenv(env, raising=False)
    # https://developers.openai.com/api/docs/deprecations: shutdown 2027-01-14.
    shutting_down = {f"openai:{m}": cat._entry("openai", m, True, "2026-10-01", "2027-01-14", [], "")
                     for m in ("gpt-4o", "gpt-4o-mini", "gpt-4.1", "gpt-4.1-mini")}
    refs = COLLECT_APP_MODELS()
    assert len(refs) > 20
    for catalog, day in ((_catalog(), TODAY), (_live_catalog({"genai_prices": shutting_down}), LIVE_DAY)):
        for r in refs:
            row = app_models.lifecycle_of(r["platform"], r["model_raw"], catalog, {}, day)
            if row is None:
                continue
            where = (r["workflow_name"], r["model_raw"], row["status"])
            assert row["status"] not in (cat.DEPRECATED, cat.RETIRED), where
            earliest = cat.earliest_retirement(row)
            assert not earliest or earliest > day, where


async def test_cycle_reports_and_alerts_on_the_apps_own_models(test_db, monkeypatch):
    refs = [_app_ref("app:default:openai", "Provider default (openai)", "gpt-4o", "openai"),
            _app_ref("agent:error-triage", "Agent: Error Triage", "claude-opus-4-1", "anthropic", "default model")]
    monkeypatch.setattr(app_models, "collect", lambda: refs)
    status = await _run(monkeypatch, scan_results={"i1": []})
    assert status["app_models"]["refs"] == 2
    v = await service.build_view(None, _settings())
    by = {m["modelKey"]: m for m in v["models"]}
    wf = by["gpt-4o"]["workflows"][0]
    assert (wf["instanceName"], wf["workflowName"], wf["static"], wf["active"], wf["editorUrl"]) == (
        "AGD", "Provider default (openai)", True, None, "")
    assert by["claude-opus-4-1"]["status"] == "retired"
    _, detail = service._alert_text(by["gpt-4o"])
    assert "AGD / Provider default (openai) (configured, 0 calls in window)" in detail

    from backend.modules.alerts import store as astore

    open_ = {a["dedup_key"] for a in await astore.list_open("cost")}
    assert {"lifecycle|openai:gpt-4o", "lifecycle|anthropic:claude-opus-4-1"} <= open_


async def test_app_models_refresh_on_a_cycle_without_a_scan(test_db, monkeypatch):
    monkeypatch.setattr(app_models, "collect",
                        lambda: [_app_ref("app:default:openai", "Provider default (openai)", "gpt-4o", "openai")])
    await _run(monkeypatch, scan_results={"i1": [_static("i1", "w1", "gpt-4")]})
    monkeypatch.setattr(app_models, "collect",
                        lambda: [_app_ref("app:default:openai", "Provider default (openai)", "gpt-5", "openai")])
    await service.run(_settings(), catalog=False, do_scan=False)
    stored = {(r["instance_id"], r["workflow_id"], r["model_key"]) for r in await lstore.load_refs()}
    assert stored == {("i1", "w1", "gpt-4"), ("agd", "app:default:openai", "gpt-5")}


async def test_flag_models_marks_deprecated_entries_on_copies(test_db, monkeypatch):
    await _run(monkeypatch, scan_results={"i1": []})
    models = [{"id": "gpt-4o", "name": "GPT-4o", "provider": "OpenAI"},
              {"id": "gpt-4o-mini", "name": "GPT-4o Mini", "provider": "OpenAI"}]
    out = await app_models.flag_models("openai", models)
    assert out[0]["lifecycle"]["status"] in ("deprecated", "retired")
    assert out[0]["lifecycle"]["retiresOn"] == "2026-10-23"
    assert "lifecycle" not in out[1]
    assert "lifecycle" not in models[0]
    assert await app_models.flag_models("ollama", models) is models


async def test_assistant_models_route_flags_deprecated_entries(install_admin_client, monkeypatch):
    from backend.modules.assistant import providers

    await _run(monkeypatch, scan_results={"i1": []})

    async def listed(provider):
        return {"models": [{"id": "gpt-4o", "name": "GPT-4o", "provider": "OpenAI"},
                           {"id": "gpt-4o-mini", "name": "GPT-4o Mini", "provider": "OpenAI"}], "source": "fallback"}

    monkeypatch.setattr(providers, "list_provider_models", listed)
    r = await install_admin_client.get("/api/assistant/models", params={"provider": "openai"})
    assert r.status_code == 200
    got = {m["id"]: m for m in r.json()["models"]}
    assert got["gpt-4o"]["lifecycle"]["status"] in ("deprecated", "retired")
    assert "lifecycle" not in got["gpt-4o-mini"]
