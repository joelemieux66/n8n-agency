"""Workers and queues: the read paths, the RESP probe, the detectors and the API."""

from __future__ import annotations

import asyncio
import time

import pytest
import respx
from httpx import Response

from backend.config import add_instance, get_instance_by_id
from backend.modules.queues import collector, paths, redis_probe, store
from backend.modules.queues import constants as C

N8N = "http://n8n.test:5678"

QUEUE_TOPOLOGY = {"mode": "queue", "workers": 2, "worker_concurrency": 10,
                  "database": {"kind": "external", "host": "pg"}, "redis": {"kind": "external", "host": "redis.test"}}

METRICS_TEXT = """# HELP n8n_scaling_mode_queue_jobs_waiting Current number of enqueued jobs
# TYPE n8n_scaling_mode_queue_jobs_waiting gauge
n8n_scaling_mode_queue_jobs_waiting 7
n8n_scaling_mode_queue_jobs_active 3
n8n_scaling_mode_queue_jobs_completed 1200
n8n_scaling_mode_queue_jobs_failed 4
n8n_version_info{version="2.37.10"} 1
"""


@pytest.fixture()
def queue_instance(tmp_data_dir):
    add_instance({"id": "q1", "name": "entstack", "url": N8N, "api_key": "k", "topology": QUEUE_TOPOLOGY})
    return get_instance_by_id("q1")


@pytest.fixture()
def standalone_instance(tmp_data_dir):
    add_instance({"id": "s1", "name": "solo", "url": N8N, "api_key": "k", "topology": {"mode": "standalone"}})
    return get_instance_by_id("s1")


# ── metrics path ─────────────────────────────────────────────────────────────


def test_parse_metrics_reads_the_four_queue_gauges():
    assert paths.parse_metrics(METRICS_TEXT) == {"waiting": 7, "active": 3, "completed": 1200, "failed": 4}


def test_parse_metrics_honours_prefix_and_returns_none_without_queue_metrics():
    assert paths.parse_metrics(METRICS_TEXT.replace("n8n_", "lab_"), prefix="lab_")["waiting"] == 7
    assert paths.parse_metrics("n8n_version_info 1\n") is None


@respx.mock
async def test_sample_metrics_distinguishes_off_from_missing(queue_instance):
    respx.get(f"{N8N}/metrics").mock(return_value=Response(404))
    s = await paths.sample_metrics(queue_instance)
    assert not s["ok"] and "N8N_METRICS=true" in s["error"]

    respx.get(f"{N8N}/metrics").mock(return_value=Response(200, text="n8n_version_info 1\n"))
    s = await paths.sample_metrics(queue_instance)
    assert not s["ok"] and "INCLUDE_QUEUE_METRICS" in s["error"]

    respx.get(f"{N8N}/metrics").mock(return_value=Response(200, text=METRICS_TEXT))
    s = await paths.sample_metrics(queue_instance)
    assert s["ok"] and s["source"] == "metrics" and s["waiting"] == 7 and s["active"] == 3


# ── redis probe ──────────────────────────────────────────────────────────────


def test_resp_encoding():
    assert redis_probe.encode("LLEN", "bull:jobs:wait") == b"*2\r\n$4\r\nLLEN\r\n$14\r\nbull:jobs:wait\r\n"


async def test_probe_refuses_write_commands():
    p = redis_probe.RedisProbe("localhost")
    with pytest.raises(redis_probe.RedisProbeError):
        await p.cmd("DEL", "bull:jobs:wait")
    with pytest.raises(redis_probe.RedisProbeError):
        await p.cmd("flushall")


async def _fake_redis(replies: dict[bytes, bytes]):
    """A loopback server answering RESP commands from a verb-keyed table."""
    async def handle(reader, writer):
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                n = int(line[1:])
                parts = []
                for _ in range(n):
                    ln = int((await reader.readline())[1:])
                    parts.append((await reader.readexactly(ln + 2))[:-2])
                writer.write(replies.get(parts[0].upper(), b"-ERR unknown\r\n"))
                await writer.drain()
        finally:
            writer.close()
    return await asyncio.start_server(handle, "127.0.0.1", 0)


async def test_sample_redis_reads_bull_keys_and_info(queue_instance):
    info = (b"# Memory\r\nused_memory:1048576\r\nmaxmemory:0\r\nconnected_clients:4\r\n"
            b"evicted_keys:0\r\nredis_version:7.2.4\r\n")
    server = await _fake_redis({b"PING": b"+PONG\r\n", b"LLEN": b":12\r\n", b"ZCARD": b":2\r\n",
                                b"INFO": b"$%d\r\n%s\r\n" % (len(info), info)})
    port = server.sockets[0].getsockname()[1]
    from backend.config import update_instance
    update_instance("q1", {"queue": {"redis_host": "127.0.0.1", "redis_port": port}})
    try:
        s = await paths.sample_redis(get_instance_by_id("q1"))
    finally:
        server.close()
        await server.wait_closed()
    assert s["ok"] and s["source"] == "redis"
    assert s["waiting"] == 12 and s["active"] == 12 and s["delayed"] == 2 and s["failed"] == 2
    assert s["redis"]["used_memory"] == 1048576 and s["redis"]["connected_clients"] == 4
    assert s["redis"]["key_prefix"] == "bull:jobs" and s["redis"]["redis_version"] == "7.2.4"


async def test_redis_target_reasons(queue_instance, standalone_instance):
    target, reason = await paths.redis_target(queue_instance)
    assert target["hosts"] == ["redis.test"] and target["port"] == 6379 and reason == ""
    inst = {**queue_instance, "topology": {**QUEUE_TOPOLOGY, "redis": {"kind": "private"}}, "runtime": "kubernetes"}
    target, reason = await paths.redis_target(inst)
    assert target is None and "port-forward" in reason


# ── worker path ──────────────────────────────────────────────────────────────


async def test_sample_workers_is_unknown_off_docker(queue_instance):
    s = await paths.sample_workers(queue_instance)
    assert not s["ok"] and "external" in s["error"]


@respx.mock
async def test_sample_workers_probes_bundle_containers(monkeypatch, queue_instance):
    from backend.modules.docker_mgr import client as docker

    async def list_containers(all=True):
        return [{"id_full": "w1", "name": "agd-q1-worker-1", "image": "n8nio/n8n:2.37.10",
                 "labels": {"ageniusdesk.bundle": "b1", "ageniusdesk.bundle.member": "worker-1"}},
                {"id_full": "w2", "name": "agd-q1-worker-2", "image": "n8nio/n8n:2.37.10",
                 "labels": {"ageniusdesk.bundle": "b1", "ageniusdesk.bundle.member": "worker-2"}},
                {"id_full": "m", "name": "agd-q1-n8n", "image": "n8nio/n8n:2.37.10",
                 "labels": {"ageniusdesk.bundle": "b1", "ageniusdesk.bundle.member": "n8n"}}]

    async def inspect(cid):
        return {"NetworkSettings": {"Networks": {"bundle": {"IPAddress": f"10.9.0.{cid[-1]}"}}}}

    monkeypatch.setattr(docker, "list_containers", list_containers)
    monkeypatch.setattr(docker, "inspect_container", inspect)
    respx.get("http://agd-q1-worker-1:5678/healthz").mock(return_value=Response(200))
    respx.get("http://agd-q1-worker-1:5678/healthz/readiness").mock(return_value=Response(200))
    respx.get("http://agd-q1-worker-2:5678/healthz").mock(return_value=Response(200))
    respx.get("http://agd-q1-worker-2:5678/healthz/readiness").mock(return_value=Response(503))

    inst = {**queue_instance, "runtime": "docker", "deploy_ref": {"bundle_id": "b1"}}
    s = await paths.sample_workers(inst)
    assert s["ok"]
    rows = {w["member"]: w for w in s["workers"]}
    assert set(rows) == {"worker-1", "worker-2"}
    assert rows["worker-1"]["ready"] and rows["worker-1"]["healthy"]
    assert rows["worker-2"]["healthy"] and not rows["worker-2"]["ready"] and "503" in rows["worker-2"]["error"]


# ── store and detectors ──────────────────────────────────────────────────────


async def _seed_window(iid: str, seconds: int, waiting: int, active: int, ready: bool = True, source="metrics",
                       now: int | None = None):
    """Samples on one tick grid ending at `now`. Pass the same `now` to reseed the same ticks."""
    now = now or int(time.time())
    for back in range(seconds, -1, -int(C.TICK_SEC)):
        ts = now - back
        await store.insert_queue_sample(iid, {"ts": ts, "source": source, "ok": True, "waiting": waiting,
                                              "active": active, "delayed": 0, "failed": 0, "completed": 0})
        await store.insert_worker_samples(iid, ts, [{"member": "worker-1", "role": "worker", "healthy": True,
                                                     "ready": ready, "latency_ms": 2.0, "error": ""}])


async def test_backlog_needs_the_whole_window(test_db, queue_instance):
    from backend.modules.alerts import store as alerts

    now = int(time.time())
    await _seed_window("q1", 60, waiting=500, active=5, now=now)
    out = await collector.judge(queue_instance, at=now)
    assert out == {"backlog": False, "starved": False}
    assert await alerts.list_open("queue") == []

    await _seed_window("q1", C.BACKLOG_SUSTAINED_SEC + 30, waiting=500, active=5, now=now)
    out = await collector.judge(queue_instance, at=now)
    assert out["backlog"] is True
    open_ = await alerts.list_open("queue")
    assert len(open_) == 1 and open_[0]["dedup_key"] == "queue|q1|backlog" and open_[0]["instance_id"] == "q1"

    await _seed_window("q1", C.BACKLOG_SUSTAINED_SEC + 30, waiting=0, active=0, now=now)
    out = await collector.judge(queue_instance, at=now)
    assert out["backlog"] is False and await alerts.list_open("queue") == []


async def test_starved_requires_a_ready_worker(test_db, queue_instance):
    from backend.modules.alerts import store as alerts

    now = int(time.time())
    await _seed_window("q1", C.STARVED_SUSTAINED_SEC + 30, waiting=3, active=0, ready=False, now=now)
    assert (await collector.judge(queue_instance, at=now))["starved"] is False

    await _seed_window("q1", C.STARVED_SUSTAINED_SEC + 30, waiting=3, active=0, ready=True, now=now)
    out = await collector.judge(queue_instance, at=now)
    assert out["starved"] is True
    assert [a["dedup_key"] for a in await alerts.list_open("queue")] == ["queue|q1|starved"]


async def test_series_downsamples_and_latest_per_source(test_db, queue_instance):
    await _seed_window("q1", 3600, waiting=1, active=1)
    await store.insert_queue_sample("q1", {"ts": int(time.time()), "source": "redis", "ok": True, "waiting": 9,
                                           "active": 1, "delayed": 0, "failed": 0, "completed": 0,
                                           "redis": {"used_memory": 5}})
    latest = await store.latest("q1")
    assert set(latest) == {"metrics", "redis"} and latest["redis"]["redis"]["used_memory"] == 5
    pts = await store.series("q1", int(time.time()) - 3700, max_points=50)
    assert 0 < len(pts) <= 60
    assert await store.prune(days=0) > 0


# ── API ──────────────────────────────────────────────────────────────────────


def _mock_paths(monkeypatch):
    async def m(inst):
        return {"source": "metrics", "ts": 0, "ok": True, "waiting": 7, "active": 3, "completed": 10, "failed": 1}

    async def r(inst):
        return {"source": "redis", "ts": 0, "ok": False, "error": "redis.test: ConnectionRefusedError"}

    async def w(inst):
        return {"source": "worker", "ts": 0, "ok": True,
                "workers": [{"member": "worker-1", "role": "worker", "healthy": True, "ready": True,
                             "latency_ms": 1.0, "error": ""}]}

    monkeypatch.setattr(paths, "sample_metrics", m)
    monkeypatch.setattr(paths, "sample_redis", r)
    monkeypatch.setattr(paths, "sample_workers", w)


async def test_api_lists_only_queue_mode_instances(client, queue_instance, standalone_instance, monkeypatch):
    _mock_paths(monkeypatch)
    r = await client.get("/api/queues/instances")
    assert r.status_code == 200
    body = r.json()
    assert [i["instance_id"] for i in body["instances"]] == ["q1"]
    card = body["instances"][0]
    assert card["counts"] == {} and card["topology_summary"].startswith("queue")

    r = await client.get("/api/queues/instances/s1")
    assert r.status_code == 200 and r.json()["queue_mode"] is False
    r = await client.post("/api/queues/instances/s1/sample")
    assert r.status_code == 400


async def test_api_sample_then_card_and_diagnose(client, queue_instance, monkeypatch):
    _mock_paths(monkeypatch)
    r = await client.post("/api/queues/instances/q1/sample")
    assert r.status_code == 200, r.text
    card = r.json()
    assert card["counts"]["waiting"] == {"value": 7, "source": "metrics"}
    assert card["paths"]["redis"]["ok"] is False and card["workers_ready"] == 1 and card["workers_desired"] == 1
    assert card["conditions"] == {"backlog": False, "starved": False}

    r = await client.get("/api/queues/instances/q1")
    assert r.json()["counts"]["active"]["value"] == 3

    r = await client.get("/api/queues/instances/q1/diagnose")
    d = r.json()
    assert d["paths"]["metrics"]["ok"] and d["paths"]["redis"]["fix"].startswith("Redis refused")
    assert d["paths"]["redis"]["target"]["hosts"] == ["redis.test"]

    r = await client.get("/api/queues/instances/q1/series?hours=1")
    assert r.status_code == 200 and len(r.json()["points"]) == 1


async def test_api_config_merges_thresholds(client, queue_instance):
    r = await client.put("/api/queues/instances/q1/config", json={"thresholds": {"backlog_min": 5}})
    assert r.status_code == 200 and r.json()["config"]["thresholds"] == {"backlog_min": 5}
    r = await client.put("/api/queues/instances/q1/config",
                         json={"redis_host": "10.0.0.5", "thresholds": {"starved_sustained_sec": 30}})
    cfg = r.json()["config"]
    assert cfg["redis_host"] == "10.0.0.5" and cfg["thresholds"] == {"backlog_min": 5, "starved_sustained_sec": 30}
    assert collector.thresholds(get_instance_by_id("q1"))["backlog_min"] == 5
    r = await client.put("/api/queues/instances/q1/config", json={"thresholds": {"backlog_min": 0}})
    assert r.status_code == 400


async def test_api_config_null_clears_the_redis_host(client, queue_instance):
    await client.put("/api/queues/instances/q1/config",
                     json={"redis_host": "10.0.0.5", "thresholds": {"backlog_min": 5}})
    r = await client.put("/api/queues/instances/q1/config", json={"redis_host": None, "thresholds": {}})
    cfg = r.json()["config"]
    assert "redis_host" not in cfg and cfg["thresholds"] == {"backlog_min": 5}
    r = await client.put("/api/queues/instances/q1/config", json={"thresholds": {"backlog_min": 7}})
    assert "redis_host" not in r.json()["config"]
    r = await client.get("/api/queues/instances/nope")
    assert r.status_code == 404


def test_card_prefers_redis_for_lists_and_metrics_for_counters():
    samples = {"metrics": {"ok": True, "ts": 1, "waiting": 0, "active": 0, "completed": 24, "failed": 1},
               "redis": {"ok": True, "ts": 1, "waiting": 22, "active": 2, "delayed": 0, "completed": 0, "failed": 0}}
    c = collector.build_card({"id": "x"}, samples, [])["counts"]
    assert c["waiting"] == {"value": 22, "source": "redis"} and c["active"] == {"value": 2, "source": "redis"}
    assert c["completed"] == {"value": 24, "source": "metrics"} and c["failed"] == {"value": 1, "source": "metrics"}
    only_redis = collector.build_card({"id": "x"}, {"redis": samples["redis"]}, [])["counts"]
    assert only_redis["completed"] == {"value": None, "source": ""} and only_redis["waiting"]["value"] == 22


def test_queue_mode_env_turns_metrics_on_for_the_main_only():
    from backend import n8n_topology as nt

    t = nt.from_dict(QUEUE_TOPOLOGY)
    ctx = nt.EnvContext(encryption_key="k")
    main = nt.env_for(t, "main", ctx)
    assert "N8N_METRICS=true" in main and "N8N_METRICS_INCLUDE_QUEUE_METRICS=true" in main
    assert "N8N_METRICS=true" not in nt.env_for(t, "worker", ctx)
    assert "N8N_METRICS=true" not in nt.env_for(nt.from_dict({"mode": "standalone"}), "main", ctx)


# ── kubernetes worker path ───────────────────────────────────────────────────


async def test_sample_workers_lists_kubernetes_pods(monkeypatch, tmp_data_dir):
    from contextlib import contextmanager

    from backend.modules.k8s_mgr import clusters, helm, kubeconfig

    add_instance({"id": "k1", "name": "pgo", "url": N8N, "api_key": "k", "topology": QUEUE_TOPOLOGY,
                  "runtime": "kubernetes",
                  "deploy_ref": {"cluster_id": "c1", "namespace": "orders", "release": "pgo-n8n"}})
    inst = get_instance_by_id("k1")

    @contextmanager
    def fake_session(cluster):
        yield object()

    async def fake_workloads(sess, namespace):
        assert namespace == "orders"
        return {"deployments": [{"name": "pgo-n8n-worker", "role": "worker", "desired": 4, "ready": 2},
                                {"name": "pgo-n8n-main", "role": "main", "desired": 1, "ready": 1}],
                "pods": [{"name": "pgo-n8n-main-a", "role": "main", "phase": "Running", "ready": True},
                         {"name": "pgo-n8n-worker-a", "role": "worker", "phase": "Running", "ready": True},
                         {"name": "pgo-n8n-worker-b", "role": "worker", "phase": "Running", "ready": True},
                         {"name": "pgo-n8n-worker-c", "role": "worker", "phase": "Pending", "ready": False}]}

    monkeypatch.setattr(clusters, "get_cluster", lambda cid: object() if cid == "c1" else None)
    monkeypatch.setattr(kubeconfig, "session", fake_session)
    monkeypatch.setattr(helm, "workloads", fake_workloads)
    s = await paths.sample_workers(inst)
    assert s["ok"] and s["desired"] == 4
    assert [w["member"] for w in s["workers"]] == ["pgo-n8n-worker-a", "pgo-n8n-worker-b", "pgo-n8n-worker-c"]
    assert [w["ready"] for w in s["workers"]] == [True, True, False] and s["workers"][2]["error"] == "pending"
    card = collector.build_card(inst, {"worker": s}, s["workers"], desired=s["desired"])
    assert (card["workers_ready"], card["workers_desired"]) == (2, 4)

    # A second n8n release in the same namespace is not counted in this instance's pool.
    async def two_releases(sess, namespace):
        def row(name, instance, **kw):
            return {"name": name, "role": "worker", "instance": instance, **kw}
        return {"deployments": [row("pgo-n8n-worker", "pgo-n8n", desired=2, ready=2),
                                row("other-worker", "other", desired=3, ready=3)],
                "pods": [row("pgo-n8n-worker-a", "pgo-n8n", phase="Running", ready=True),
                         row("other-worker-a", "other", phase="Running", ready=True)]}

    monkeypatch.setattr(helm, "workloads", two_releases)
    s2 = await paths.sample_workers(inst)
    assert s2["desired"] == 2 and [w["member"] for w in s2["workers"]] == ["pgo-n8n-worker-a"]

    inst["deploy_ref"]["cluster_id"] = "gone"
    assert "cluster not registered" in (await paths.sample_workers(inst))["error"]


async def test_redis_target_adds_the_namespace_name_on_kubernetes(tmp_data_dir):
    topo = {**QUEUE_TOPOLOGY, "redis": {"kind": "external", "host": "pgo-redis"}}
    add_instance({"id": "k2", "name": "pgo", "url": N8N, "api_key": "k", "topology": topo, "runtime": "kubernetes",
                  "deploy_ref": {"cluster_id": "c1", "namespace": "orders", "release": "pgo-n8n"}})
    target, _ = await paths.redis_target(get_instance_by_id("k2"))
    assert target["hosts"] == ["pgo-redis", "pgo-redis.orders.svc.cluster.local"]


async def test_worker_series_counts_listed_and_ready_per_tick(test_db, queue_instance):
    now = int(time.time())
    for ts, ready in ((now - 60, [True, True]), (now - 45, [True, True, False, False]), (now - 30, [True] * 4)):
        await store.insert_worker_samples("q1", ts, [{"member": f"w{i}", "role": "worker", "healthy": True, "ready": r}
                                                      for i, r in enumerate(ready)])
    await store.insert_worker_samples(
        "q1", now - 30, [{"member": "hook", "role": "webhook", "healthy": True, "ready": True}])
    rows = await store.worker_series("q1", now - 120)
    assert [(r["listed"], r["ready"]) for r in rows] == [(2, 2), (4, 2), (4, 4)]


# ── redis host override and the stored password ──────────────────────────────

PASSWORD_TOPOLOGY = {**QUEUE_TOPOLOGY,
                     "redis": {"kind": "external", "host": "redis.test", "password_ref": "$Q_REDIS_PW"}}


@pytest.fixture()
def password_instance(tmp_data_dir):
    from backend.config import set_secret

    set_secret("Q_REDIS_PW", "stored-redis-password")
    add_instance({"id": "q1", "name": "entstack", "url": N8N, "api_key": "k", "topology": PASSWORD_TOPOLOGY})
    return get_instance_by_id("q1")


async def test_the_topology_host_gets_the_stored_password(password_instance):
    target, _ = await paths.redis_target(password_instance)
    assert target["hosts"] == ["redis.test"] and target["password"] == "stored-redis-password"


async def test_an_operator_override_does_not_get_the_stored_password(client, password_instance):
    r = await client.put("/api/queues/instances/q1/config", json={"redis_host": "attacker.example", "redis_port": 6380})
    assert r.status_code == 200 and paths.REDIS_OVERRIDE_APPROVED not in r.json()["config"]
    target, _ = await paths.redis_target(get_instance_by_id("q1"))
    assert target["hosts"] == ["attacker.example"] and target["password"] == "" and target["password_withheld"]
    d = (await client.get("/api/queues/instances/q1/diagnose")).json()
    assert "password" not in d["paths"]["redis"]["target"]


async def test_an_override_without_approval_sends_no_auth(password_instance):
    seen: list[bytes] = []

    async def handle(reader, writer):
        try:
            while line := await reader.readline():
                parts = []
                for _ in range(int(line[1:])):
                    ln = int((await reader.readline())[1:])
                    parts.append((await reader.readexactly(ln + 2))[:-2])
                seen.append(b" ".join(parts))
                writer.write(b"-NOAUTH Authentication required.\r\n")
                await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    from backend.config import update_instance
    update_instance("q1", {"queue": {"redis_host": "127.0.0.1", "redis_port": server.sockets[0].getsockname()[1]}})
    try:
        s = await paths.sample_redis(get_instance_by_id("q1"))
    finally:
        server.close()
        await server.wait_closed()
    assert not s["ok"] and paths.PASSWORD_WITHHELD in s["error"]
    assert seen == [b"PING"] and not any(b"stored-redis-password" in line for line in seen)


async def test_an_administrator_approves_the_override_and_a_change_drops_it(client, password_instance, monkeypatch):
    from backend.config import settings

    monkeypatch.setattr(settings, "agd_admin_token", "queue-admin-token")
    admin = {"Authorization": "Bearer queue-admin-token"}
    path = "/api/queues/instances/q1/config"
    await client.put(path, json={"redis_host": "10.0.0.5"})
    # The same target saved again by an administrator is approved.
    r = await client.put(path, json={"redis_host": "10.0.0.5"}, headers=admin)
    assert r.json()["config"][paths.REDIS_OVERRIDE_APPROVED] is True
    target, _ = await paths.redis_target(get_instance_by_id("q1"))
    assert target["password"] == "stored-redis-password" and "password_withheld" not in target
    # An operator edit that leaves the target alone keeps the approval.
    r = await client.put(path, json={"redis_host": "10.0.0.5", "thresholds": {"backlog_min": 5}})
    assert r.json()["config"][paths.REDIS_OVERRIDE_APPROVED] is True
    # A new host or port is a new target.
    for change in ({"redis_port": 6380}, {"redis_host": "attacker.example"}):
        await client.put(path, json={"redis_host": "10.0.0.5", "redis_port": None}, headers=admin)
        r = await client.put(path, json=change)
        assert paths.REDIS_OVERRIDE_APPROVED not in r.json()["config"], change
        target, _ = await paths.redis_target(get_instance_by_id("q1"))
        assert target["password"] == "", change
    # A request cannot set the flag itself.
    r = await client.put(path, json={"redis_host": "attacker.example", paths.REDIS_OVERRIDE_APPROVED: True})
    assert paths.REDIS_OVERRIDE_APPROVED not in r.json()["config"]


@pytest.mark.parametrize("host", ["169.254.169.254", "100.100.100.200", "fd00:ec2::254"])
async def test_the_probe_refuses_metadata_addresses(host):
    from backend.net import UnsafeProbeURL

    with pytest.raises(UnsafeProbeURL):
        async with redis_probe.RedisProbe(host, 6379, timeout_s=0.5):
            pass
