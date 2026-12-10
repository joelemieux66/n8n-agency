"""n8n read cache (backend/modules/n8n_proxy/cache.py): scope keying and invalidation."""

import asyncio
import importlib
import types

import httpx
import pytest
import respx

from backend.modules.n8n_proxy import cache, client

A = {"id": "a", "name": "A", "url": "http://a.test", "api_key": "ka"}
B = {"id": "b", "name": "B", "url": "http://b.test", "api_key": "kb"}


def _wf(*names):
    return httpx.Response(200, json={"data": [{"id": n, "name": n, "active": True} for n in names]})


@pytest.fixture()
def fleet(monkeypatch):
    """Two instances in config; `cfg["active_instance"]` picks the active one."""
    cfg = {"instances": [dict(A), dict(B)], "active_instance": "a"}
    monkeypatch.setattr("backend.config.instances_store", _Rows(lambda: {i["id"]: dict(i) for i in cfg["instances"]}))
    monkeypatch.setattr("backend.config.settings_store",
                        _Rows(lambda: {k: v for k, v in cfg.items() if k != "instances"}))
    return cfg


class _Rows:
    """Read side of a state store over a dict the test edits in place."""

    def __init__(self, read):
        self._read = read

    def all(self):
        return self._read()

    def get(self, key, default=None):
        return self._read().get(key, default)

    def keys(self):
        return list(self._read())

    def __contains__(self, key):
        return key in self._read()


# ── Core behaviour ───────────────────────────────────────────────────────────


async def test_fresh_hit_returns_a_copy():
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        return {"rows": [{"id": 1}]}

    key = cache.make_key("a", "u", "k", "/p")
    first = await cache.cached(key, load)
    first["rows"][0]["silent"] = True  # a route decorating rows
    second = await cache.cached(key, load)
    assert calls == 1
    assert "silent" not in second["rows"][0]


async def test_concurrent_reads_share_one_load():
    calls = 0
    gate = asyncio.Event()

    async def load():
        nonlocal calls
        calls += 1
        await gate.wait()
        return {"ok": True}

    key = cache.make_key("a", "u", "k", "/p")
    tasks = [asyncio.create_task(cache.cached(key, load)) for _ in range(5)]
    await asyncio.sleep(0)
    gate.set()
    results = await asyncio.gather(*tasks)
    assert calls == 1
    assert all(r == {"ok": True} for r in results)


async def test_failures_are_not_cached():
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        raise RuntimeError("n8n down")

    key = cache.make_key("a", "u", "k", "/p")
    for _ in range(2):
        with pytest.raises(RuntimeError):
            await cache.cached(key, load)
    assert calls == 2
    assert cache.stats()["entries"] == 0


async def test_stale_entry_served_then_refreshed_in_background(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(cache, "_clock", lambda: now[0])
    version = [1]

    async def load():
        return {"v": version[0]}

    key = cache.make_key("a", "u", "k", "/p")
    assert await cache.cached(key, load, ttl=(10, 60)) == {"v": 1}
    version[0] = 2
    now[0] += 20  # past fresh, inside stale
    assert await cache.cached(key, load, ttl=(10, 60)) == {"v": 1}  # served at once
    await asyncio.sleep(0.01)  # background refresh lands
    assert await cache.cached(key, load, ttl=(10, 60)) == {"v": 2}
    now[0] += 120  # past stale: a blocking reload, never older data
    version[0] = 3
    assert await cache.cached(key, load, ttl=(10, 60)) == {"v": 3}


async def test_load_started_before_invalidation_is_not_stored():
    gate = asyncio.Event()

    async def load():
        await gate.wait()
        return {"before": "write"}

    key = cache.make_key("a", "u", "k", "/p")
    task = asyncio.create_task(cache.cached(key, load))
    await asyncio.sleep(0)
    cache.invalidate("write")
    gate.set()
    await task
    assert cache.stats()["entries"] == 0


async def test_read_after_write_does_not_join_the_older_load():
    gate = asyncio.Event()
    version = [1]
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        seen = version[0]
        if seen == 1:
            await gate.wait()
        return {"v": seen}

    key = cache.make_key("a", "u", "k", "/p")
    first = asyncio.create_task(cache.cached(key, load))
    while calls == 0:  # the pre-write load is running
        await asyncio.sleep(0)
    version[0] = 2
    cache.invalidate("write")
    second = await cache.cached(key, load)  # must not wait for, or return, the pre-write load
    assert second == {"v": 2}
    assert calls == 2
    gate.set()
    assert await first == {"v": 1}
    assert await cache.cached(key, load) == {"v": 2}  # the pre-write result was not stored


async def test_bypass_header_skips_cached_entry():
    version = [1]

    async def load():
        return {"v": version[0]}

    key = cache.make_key("a", "u", "k", "/p")
    await cache.cached(key, load)
    version[0] = 2
    tokens = cache.begin_request("no-cache")
    try:
        assert await cache.cached(key, load) == {"v": 2}
    finally:
        cache.end_request(tokens)
    assert await cache.cached(key, load) == {"v": 2}  # the forced read refreshed the entry


async def test_shared_read_returns_the_cached_object_without_a_copy():
    async def load():
        return {"rows": [{"id": 1}]}

    key = cache.make_key("a", "u", "k", "/p")
    first = await cache.cached(key, load, shared=True)
    assert await cache.cached(key, load, shared=True) is first
    copied = await cache.cached(key, load)  # the default still isolates the caller
    assert copied == first and copied is not first and copied["rows"][0] is not first["rows"][0]


@respx.mock
async def test_list_helpers_read_the_cache_without_copying_it(fleet, monkeypatch):
    """The executions read used to deep-copy the whole workflow list for its name map."""
    respx.get("http://a.test/api/v1/workflows").mock(return_value=httpx.Response(200, json={"data": [
        {"id": "w", "name": "w", "active": True, "tags": [{"name": "t"}],
         "nodes": [{"type": "n8n-nodes-base.webhook"}]},
    ]}))
    respx.get("http://a.test/api/v1/executions").mock(return_value=httpx.Response(200, json={"data": [
        {"id": "1", "workflowId": "w", "status": "success"},
    ]}))

    def no_copy(value):
        raise AssertionError("deep copy on a read-only cache read")

    monkeypatch.setattr(cache, "copy", types.SimpleNamespace(deepcopy=no_copy))

    wfs = await client.list_workflows(limit=250)
    runs = await client.list_executions(limit=20)
    # What a caller does to its rows stays with that caller.
    wfs["workflows"][0]["name"] = "renamed"
    wfs["workflows"][0]["tags"].append("mine")
    wfs["workflows"].append({"id": "x"})
    runs["executions"][0]["silent"] = True

    again = await client.list_workflows(limit=250)
    assert again["workflows"] == [{
        "id": "w", "name": "w", "active": True, "is_archived": False, "trigger_type": "webhook",
        "created_at": "", "updated_at": "", "tags": ["t"],
    }]
    rerun = (await client.list_executions(limit=20))["executions"]
    assert rerun[0]["workflow_name"] == "w" and "silent" not in rerun[0]
    assert cache.stats()["entries"] == 2  # all of the above were cache reads


# ── Scope keying ─────────────────────────────────────────────────────────────


def test_key_depends_on_instance_and_target():
    base = cache.make_key("a", "http://a.test", "ka", "/api/v1/workflows", {"limit": 250})
    assert base == cache.make_key("a", "http://a.test", "ka", "/api/v1/workflows", {"limit": "250"})
    assert base != cache.make_key("b", "http://a.test", "ka", "/api/v1/workflows", {"limit": 250})
    assert base != cache.make_key("a", "http://other.test", "ka", "/api/v1/workflows", {"limit": 250})
    assert base != cache.make_key("a", "http://a.test", "rotated", "/api/v1/workflows", {"limit": 250})
    assert base != cache.make_key("a", "http://a.test", "ka", "/api/v1/workflows", {"limit": 250, "active": "true"})
    assert "ka" not in repr(base)  # the key never carries the API key


@respx.mock
async def test_switching_active_instance_never_serves_the_other_instance(fleet):
    respx.get("http://a.test/api/v1/workflows").mock(return_value=_wf("from-a"))
    respx.get("http://b.test/api/v1/workflows").mock(return_value=_wf("from-b"))

    assert [w["name"] for w in (await client.list_workflows(limit=250))["workflows"]] == ["from-a"]
    fleet["active_instance"] = "b"
    assert [w["name"] for w in (await client.list_workflows(limit=250))["workflows"]] == ["from-b"]


@respx.mock
async def test_repointed_instance_misses_the_cache(fleet):
    respx.get("http://a.test/api/v1/workflows").mock(return_value=_wf("old-target"))
    respx.get("http://a2.test/api/v1/workflows").mock(return_value=_wf("new-target"))

    await client.list_workflows(limit=250)
    fleet["instances"][0]["url"] = "http://a2.test"
    names = [w["name"] for w in (await client.list_workflows(limit=250))["workflows"]]
    assert names == ["new-target"]


@respx.mock
async def test_background_refresh_stays_on_its_instance(fleet, monkeypatch):
    """A stale-window refresh that runs after an instance switch still reads the
    instance its key belongs to."""
    now = [1000.0]
    monkeypatch.setattr(cache, "_clock", lambda: now[0])
    a_route = respx.get("http://a.test/api/v1/workflows").mock(return_value=_wf("a1"))
    b_route = respx.get("http://b.test/api/v1/workflows").mock(return_value=_wf("b1"))

    await client.list_workflows(limit=250)  # warm A
    now[0] += cache.TTL_WORKFLOWS[0] + 1
    task_holder = []
    orig = cache._load

    def spy(key, loader, cacheable):
        t = orig(key, loader, cacheable)
        task_holder.append(t)
        return t

    monkeypatch.setattr(cache, "_load", spy)
    await client.list_workflows(limit=250)  # stale hit on A schedules a refresh
    fleet["active_instance"] = "b"  # switch before the refresh runs
    await asyncio.gather(*task_holder)
    assert a_route.call_count == 2
    assert b_route.call_count == 0


@respx.mock
async def test_fleet_health_scope_filter_runs_before_the_cache(monkeypatch):
    """Org/workspace scope picks the instances; a warm cache for another scope's
    instance is never included."""
    monkeypatch.setattr("backend.config.get_instances", lambda: [dict(A), dict(B)])
    monkeypatch.setattr("backend.config.get_active_instance_id", lambda: "a")
    for inst in (A, B):
        respx.get(f"{inst['url']}/api/v1/workflows").mock(return_value=_wf(f"wf-{inst['id']}"))
        respx.get(f"{inst['url']}/api/v1/executions").mock(return_value=httpx.Response(200, json={"data": []}))

    async def no_coverage(inst):
        return {"status": "ok", "affected_workflows": [], "reason": ""}, True

    monkeypatch.setattr("backend.modules.n8n_proxy.coverage.probe_data_save_coverage", no_coverage)

    everything = await client.fleet_health(scope=None)  # warms both instances
    assert {i["id"] for i in everything["instances"]} == {"a", "b"}
    only_b = await client.fleet_health(scope=["b"])
    assert [i["id"] for i in only_b["instances"]] == ["b"]
    assert only_b["totals"]["workflows_total"] == 1
    nothing = await client.fleet_health(scope=[])
    assert nothing["instances"] == []


@respx.mock
async def test_unreachable_instance_is_reprobed(monkeypatch):
    monkeypatch.setattr("backend.config.get_instances", lambda: [dict(A)])
    monkeypatch.setattr("backend.config.get_active_instance_id", lambda: "a")
    route = respx.get("http://a.test/api/v1/workflows").mock(side_effect=httpx.ConnectError("down"))
    await client.fleet_health()
    await client.fleet_health()
    assert route.call_count == 2


def _one_instance(monkeypatch, coverage_results):
    """Instance A only; the coverage check answers from `coverage_results` in turn."""
    monkeypatch.setattr("backend.config.get_instances", lambda: [dict(A)])
    monkeypatch.setattr("backend.config.get_active_instance_id", lambda: "a")
    results = iter(coverage_results)

    async def probe(inst):
        return next(results)

    monkeypatch.setattr("backend.modules.n8n_proxy.coverage.probe_data_save_coverage", probe)


_COVERED = ({"status": "ok", "affected_workflows": [], "reason": ""}, True)
_RUNS = httpx.Response(200, json={"data": [
    {"id": "1", "workflowId": "w", "status": "error"},
    {"id": "2", "workflowId": "w", "status": "success"},
]})


@respx.mock
@pytest.mark.parametrize("failure", [httpx.Response(401), httpx.Response(503), httpx.ReadTimeout("slow")])
async def test_fleet_health_with_a_failed_executions_call_is_not_cached(monkeypatch, failure):
    """Reachable, but the executions call failed: "0 runs, 0% errors" is not replayed."""
    _one_instance(monkeypatch, [_COVERED, _COVERED])
    respx.get("http://a.test/api/v1/workflows").mock(return_value=_wf("w"))
    runs = respx.get("http://a.test/api/v1/executions").mock(side_effect=[failure, _RUNS])

    first = (await client.fleet_health())["instances"][0]
    assert first["reachable"] is True and first["exec_total"] == 0
    assert cache.stats()["entries"] == 0

    second = (await client.fleet_health())["instances"][0]
    assert (second["exec_total"], second["error_rate"]) == (2, 50)
    await client.fleet_health()  # the complete result is cached
    assert runs.call_count == 2


@respx.mock
async def test_fleet_health_with_a_failed_coverage_check_is_not_cached(monkeypatch):
    unknown = ({"status": "unknown", "affected_workflows": [], "reason": "instance unreachable"}, False)
    _one_instance(monkeypatch, [unknown, _COVERED])
    respx.get("http://a.test/api/v1/workflows").mock(return_value=_wf("w"))
    runs = respx.get("http://a.test/api/v1/executions").mock(return_value=_RUNS)

    assert (await client.fleet_health())["instances"][0]["data_save_coverage"] == "unknown"
    assert cache.stats()["entries"] == 0
    assert (await client.fleet_health())["instances"][0]["data_save_coverage"] == "ok"
    await client.fleet_health()
    assert runs.call_count == 2


async def test_insights_cache_is_per_org(monkeypatch):
    from backend.modules.insights import aggregator
    from backend.workspaces import set_org

    aggregator.invalidate()
    builds = []

    async def fake_build(instance_id, range_key):
        builds.append(instance_id)
        return {"summary": {}}

    monkeypatch.setattr(aggregator, "_build_payload", fake_build)
    try:
        set_org("org-1")
        await aggregator.get_insights("", "24h")
        await aggregator.get_insights("", "24h")
        set_org("org-2")
        await aggregator.get_insights("", "24h")
        assert len(builds) == 2
    finally:
        set_org(None)
        aggregator.invalidate()


# ── Reads that decide a write ────────────────────────────────────────────────


@respx.mock
async def test_fresh_read_skips_the_cache(fleet):
    wf = respx.get("http://a.test/api/v1/workflows").mock(return_value=_wf("w"))
    ex = respx.get("http://a.test/api/v1/executions").mock(return_value=httpx.Response(200, json={"data": []}))

    await client.list_workflows(limit=250)
    await client.list_executions(limit=20)
    assert (wf.call_count, ex.call_count) == (1, 1)
    await client.list_workflows(limit=250, fresh=True)
    assert wf.call_count == 2
    await client.list_executions(limit=20, fresh=True)
    assert (wf.call_count, ex.call_count) == (2, 2)


@respx.mock
async def test_fresh_executions_reread_names_only_for_an_unknown_workflow(fleet):
    names = ["w"]
    execs = [{"id": "1", "workflowId": "w"}]
    wf = respx.get("http://a.test/api/v1/workflows").mock(side_effect=lambda request: _wf(*names))
    respx.get("http://a.test/api/v1/executions").mock(
        side_effect=lambda request: httpx.Response(200, json={"data": list(execs)})
    )

    await client.list_executions(limit=20)
    await client.list_executions(limit=20, fresh=True)  # every row's workflow is in the cached map
    assert wf.call_count == 1

    names.append("new")
    execs.append({"id": "2", "workflowId": "new"})
    out = await client.list_executions(limit=20, fresh=True)
    assert [e["workflow_name"] for e in out["executions"]] == ["w", "new"]
    assert wf.call_count == 2


@respx.mock
async def test_errors_sync_sees_a_failure_newer_than_the_cached_list(fleet, test_db):
    """No error-handler webhook on the instance: the sync is the only way a new
    failure arrives, and it is exempt from invalidation."""
    errors_router = importlib.import_module("backend.modules.errors.router")
    failed: list[dict] = []
    respx.get("http://a.test/api/v1/workflows").mock(return_value=_wf("w"))
    respx.get("http://a.test/api/v1/executions").mock(
        side_effect=lambda request: httpx.Response(200, json={"data": list(failed)})
    )
    respx.get(url__startswith="http://a.test/api/v1/executions/7").mock(return_value=httpx.Response(200, json={
        "id": "7", "workflowId": "w", "status": "error", "workflowData": {"name": "w"},
        "data": {"resultData": {"error": {"message": "boom"}}},
    }))

    assert (await client.list_executions(status="error", limit=100))["executions"] == []  # cached
    failed.append({"id": "7", "workflowId": "w", "status": "error"})

    out = await errors_router.sync_errors_from_n8n(limit=100, active=fleet["active_instance"])
    assert out["synced"] == 1


@respx.mock
async def test_handler_install_sees_a_handler_created_after_the_cache_was_filled(fleet, monkeypatch):
    errors_router = importlib.import_module("backend.modules.errors.router")

    rows = [{"id": "w", "name": "w", "active": True}]
    respx.get("http://a.test/api/v1/workflows").mock(
        side_effect=lambda request: httpx.Response(200, json={"data": list(rows)})
    )
    create = respx.post("http://a.test/api/v1/workflows").mock(return_value=httpx.Response(200, json={"id": "dup"}))
    monkeypatch.setattr(errors_router, "is_configured", lambda: True)

    async def not_stale(wf_id):
        return False

    monkeypatch.setattr(errors_router, "_refresh_stale_handler", not_stale)

    assert (await errors_router.handler_status(workspace="all"))["installed"] is False  # fills the cache
    rows.append({"id": "h1", "name": "Global Error Handler → AgeniusDesk", "active": True})  # installed in n8n itself
    assert (await errors_router.handler_status(workspace="all"))["installed"] is False  # the status read is cached

    out = await errors_router.install_handler(errors_router._InstallHandlerRequest())
    assert out["already_existed"] is True and out["workflow_id"] == "h1"
    assert not create.called


@respx.mock
async def test_purging_a_workflows_executions_reads_the_list_fresh(fleet):
    execs = [{"id": "1", "workflowId": "w"}]
    respx.get("http://a.test/api/v1/workflows").mock(return_value=_wf("w"))
    respx.get("http://a.test/api/v1/executions").mock(
        side_effect=lambda request: httpx.Response(200, json={"data": list(execs)})
    )
    gone = respx.delete(url__regex=r"http://a\.test/api/v1/executions/\d+").mock(
        return_value=httpx.Response(200, json={})
    )

    await client.list_executions(workflow_id="w", limit=250)  # cached with one run
    execs.append({"id": "2", "workflowId": "w"})  # a run that finished since
    out = await client.delete_executions_for_workflow("w")
    assert out["deleted"] == 2
    assert gone.call_count == 2


# ── Invalidation on writes ───────────────────────────────────────────────────


@respx.mock
async def test_raw_httpx_write_invalidates(fleet):
    route = respx.get("http://a.test/api/v1/workflows").mock(return_value=_wf("w"))
    respx.post("http://a.test/api/v1/workflows/w/deactivate").mock(return_value=httpx.Response(200, json={}))

    await client.list_workflows(limit=250)
    await client.list_workflows(limit=250)
    assert route.call_count == 1
    assert (await client.set_workflow_active("w", False))["success"] is True
    await client.list_workflows(limit=250)
    assert route.call_count == 2


@respx.mock
async def test_failed_write_still_invalidates(fleet):
    route = respx.get("http://a.test/api/v1/workflows").mock(return_value=_wf("w"))
    respx.delete("http://a.test/api/v1/workflows/w").mock(side_effect=httpx.ConnectError("mid-write"))

    await client.list_workflows(limit=250)
    assert (await client.delete_workflow("w"))["success"] is False
    await client.list_workflows(limit=250)
    assert route.call_count == 2


@respx.mock
async def test_helper_writes_invalidate(fleet):
    route = respx.get("http://a.test/api/v1/executions").mock(return_value=httpx.Response(200, json={"data": []}))
    respx.get("http://a.test/api/v1/workflows").mock(return_value=_wf("w"))
    respx.delete("http://a.test/api/v1/executions/9").mock(return_value=httpx.Response(200, json={}))

    await client.list_executions(limit=20)
    await client.list_executions(limit=20)
    assert route.call_count == 1
    await client.delete_execution("9")
    await client.list_executions(limit=20)
    assert route.call_count == 2


@respx.mock
@pytest.mark.parametrize("outcome", ["ok", "timeout"])
async def test_trigger_drops_a_list_cached_while_the_workflow_ran(fleet, outcome):
    """Trigger, then list_executions: a dashboard read that landed during the
    run must not hide the new execution from the caller."""
    execs: list[dict] = []
    respx.get("http://a.test/api/v1/workflows/w").mock(return_value=httpx.Response(200, json={
        "id": "w", "name": "w", "active": True,
        "nodes": [{"name": client.DASHBOARD_TRIGGER_NODE_NAME, "parameters": {"path": "dash-w"}}],
    }))
    respx.get("http://a.test/api/v1/workflows").mock(return_value=_wf("w"))
    respx.get("http://a.test/api/v1/executions").mock(
        side_effect=lambda request: httpx.Response(200, json={"data": list(execs)})
    )

    async def run(request):
        assert (await client.list_executions(limit=20))["executions"] == []  # cached mid-run
        execs.append({"id": "9", "workflowId": "w", "status": "success"})
        if outcome == "timeout":
            raise httpx.ReadTimeout("still running")
        return httpx.Response(200, text="done")

    respx.post("http://a.test/webhook/dash-w").mock(side_effect=run)

    assert (await client.trigger_workflow("w"))["success"] is True
    assert [e["id"] for e in (await client.list_executions(limit=20))["executions"]] == ["9"]


def test_which_requests_invalidate():
    assert cache.invalidates("POST", "/api/n8n/instances/a/activate", 200)
    assert cache.invalidates("DELETE", "/api/n8n/workflows/w", 200)
    assert cache.invalidates("PUT", "/api/workspaces/x", 204)
    assert cache.invalidates("POST", "/api/promote/run", 200)
    assert not cache.invalidates("GET", "/api/n8n/workflows", 200)
    assert not cache.invalidates("POST", "/api/n8n/workflows/w/active", 403)
    assert not cache.invalidates("POST", "/api/errors/sync", 200)  # runs on every page view
    assert not cache.invalidates("POST", "/api/otel/v1/traces", 200)  # span ingest
    assert not cache.invalidates("POST", "/api/n8n/events/ingest/a", 202)


async def test_api_write_through_the_app_drops_the_cache(client):
    async def load():
        return {"x": 1}

    await cache.cached(cache.make_key("a", "u", "k", "/p"), load)
    assert cache.stats()["entries"] == 1
    r = await client.get("/api/insights/consumption/summary")
    assert cache.stats()["entries"] == 1, r.status_code  # reads keep it
    r = await client.post("/api/insights/refresh")
    assert r.status_code == 200
    assert cache.stats()["entries"] == 0


async def test_request_refused_by_the_session_gate_never_reaches_the_cache_hooks(client, monkeypatch):
    """Edge mode with AGD_REQUIRE_AUTH: the session middleware answers 401 outside
    the cache middleware, so a refused write drops nothing and cannot bypass."""
    from backend.auth import mode
    from backend.config import settings

    mode.reset_warnings()
    monkeypatch.setattr(settings, "agd_auth_mode", "edge")
    monkeypatch.setattr(settings, "agd_require_auth", True)
    monkeypatch.setattr(settings, "agd_admin_token", "t0ken")
    seen = []
    real = cache.begin_request

    def spy(cache_control):
        seen.append(cache_control)
        return real(cache_control)

    monkeypatch.setattr(cache, "begin_request", spy)

    async def load():
        return {"x": 1}

    await cache.cached(cache.make_key("a", "u", "k", "/p"), load)
    generation = cache.stats()["generation"]

    r = await client.post("/api/insights/refresh", headers={"Cache-Control": "no-cache"})
    assert r.status_code == 401
    assert seen == []
    assert cache.stats()["entries"] == 1 and cache.stats()["generation"] == generation

    r = await client.post("/api/insights/refresh", headers={"X-Forwarded-User": "ops@example.com"})
    assert r.status_code == 200
    assert len(seen) == 1
    assert cache.stats()["entries"] == 0


def test_max_entries_malformed_env_falls_back():
    assert cache._max_entries("lots") == 4096
    assert cache._max_entries(None) == 4096
    assert cache._max_entries("") == 4096
    assert cache._max_entries("10") == 64
    assert cache._max_entries("9000") == 9000
