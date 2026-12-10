"""Forwarding received OTLP traces to an external backend (issue #36).

The backend is a respx stub on loopback; nothing leaves the process.
"""

import asyncio
import json

import httpx
import pytest
import respx
from httpx import Response

from backend import config as cfg
from backend.config import settings
from backend.modules.observability import export
from tests.test_otel_receiver import PB, TRACE_HEX, _post, _sample_request

otlp = pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
from google.protobuf.json_format import MessageToJson  # noqa: E402

BACKEND = "http://127.0.0.1:4318"
TRACES = f"{BACKEND}/v1/traces"


@pytest.fixture(autouse=True)
async def _forwarder_state(monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "")
    monkeypatch.setattr(export, "_RETRY_WAIT_SEC", 0)
    export._stats.update(export._new_stats())
    yield
    await export.stop()


def _forward_on(monkeypatch, url=BACKEND, headers=""):
    monkeypatch.setattr(settings, "agd_otel_forward_url", url)
    monkeypatch.setattr(settings, "agd_otel_forward_headers", headers)


async def _status(client) -> dict:
    return (await client.get("/api/otel/status")).json()["forward"]


async def _stored(client) -> int:
    return len((await client.get(f"/api/otel/traces/{TRACE_HEX}")).json()["spans"])


# ── Settings ─────────────────────────────────────────────────────────────────


def test_forward_is_off_by_default():
    assert export.forward_config() == export.ForwardConfig()
    assert export.forward_status()["enabled"] is False


@pytest.mark.parametrize("raw, want", [
    ("http://tempo:4318", "http://tempo:4318/v1/traces"),
    ("http://tempo:4318/", "http://tempo:4318/v1/traces"),
    ("https://otlp.example.com/otlp", "https://otlp.example.com/otlp/v1/traces"),
    ("https://otlp.example.com/otlp/v1/traces", "https://otlp.example.com/otlp/v1/traces"),
])
def test_forward_url_gets_the_traces_path(monkeypatch, raw, want):
    _forward_on(monkeypatch, raw)
    assert export.forward_config().url == want


@pytest.mark.parametrize("raw", ["ftp://tempo:4318", "tempo:4318", "https://user:pw@tempo.example.com"])
def test_forward_url_refused(monkeypatch, raw):
    _forward_on(monkeypatch, raw)
    c = export.forward_config()
    assert not c.enabled and c.error.startswith("AGD_OTEL_FORWARD_URL")


def test_forward_headers_are_secret_references_only(monkeypatch):
    _forward_on(monkeypatch, headers="authorization=Bearer $TEMPO_TOKEN, x-scope-orgid=$TEMPO.tenant")
    c = export.forward_config()
    assert c.enabled
    assert c.headers == {"authorization": ("Bearer", "$TEMPO_TOKEN"), "x-scope-orgid": ("", "$TEMPO.tenant")}
    for bad in ("authorization=Bearer abc123", "authorization=abc123", "x=$A $B", "content-type=$X", "novalue"):
        _forward_on(monkeypatch, headers=bad)
        c = export.forward_config()
        assert not c.enabled and c.error.startswith("AGD_OTEL_FORWARD_HEADERS"), bad
        assert "abc123" not in c.error


# ── Through the receiver ─────────────────────────────────────────────────────


@respx.mock
async def test_nothing_is_sent_while_forwarding_is_off(client):
    route = respx.post(TRACES).mock(return_value=Response(200))
    assert (await _post(client)).status_code == 200
    await export.drain()
    assert not route.called
    assert (await _status(client))["enabled"] is False


@respx.mock
async def test_protobuf_payload_is_forwarded_and_still_stored(client, monkeypatch):
    cfg.set_secret("TEMPO_TOKEN", "s3cret-value")
    _forward_on(monkeypatch, headers="authorization=Bearer $TEMPO_TOKEN")
    route = respx.post(TRACES).mock(return_value=Response(200, json={"partialSuccess": {}}))
    body = _sample_request().SerializeToString()

    assert (await _post(client)).status_code == 200
    await export.drain()

    assert route.call_count == 1
    sent = route.calls.last.request
    assert sent.content == body
    assert sent.headers["content-type"] == "application/x-protobuf"
    assert sent.headers["authorization"] == "Bearer s3cret-value"
    assert sent.headers[export.FORWARDED_HEADER] == "1"
    assert await _stored(client) == 2

    st = await _status(client)
    assert (st["enabled"], st["forwarded"], st["failed"], st["dropped"]) == (True, 1, 0, 0)
    assert st["endpoint"] == TRACES and st["headers"] == ["authorization"]
    assert st["last_success_at"] and "s3cret-value" not in json.dumps(st)


@respx.mock
async def test_json_payload_is_forwarded_as_json(client, monkeypatch):
    _forward_on(monkeypatch)
    route = respx.post(TRACES).mock(return_value=Response(200))
    payload = MessageToJson(_sample_request())
    r = await client.post("/api/otel/v1/traces", content=payload, headers={"Content-Type": "application/json"})
    assert r.status_code == 200
    await export.drain()
    sent = route.calls.last.request
    assert sent.headers["content-type"] == "application/json" and sent.content == payload.encode()


@respx.mock
async def test_unparseable_payload_is_not_forwarded(client, monkeypatch):
    _forward_on(monkeypatch)
    route = respx.post(TRACES).mock(return_value=Response(200))
    r = await client.post("/api/otel/v1/traces", content=b"\xff\xff not otlp", headers=PB)
    assert r.status_code == 400
    await export.drain()
    assert not route.called


@respx.mock
async def test_backend_down_never_fails_ingest(client, monkeypatch):
    _forward_on(monkeypatch)
    route = respx.post(TRACES).mock(side_effect=httpx.ConnectError("refused"))

    assert (await _post(client)).status_code == 200
    await export.drain()

    assert route.call_count == export._ATTEMPTS  # one retry, then give up
    assert await _stored(client) == 2
    st = await _status(client)
    assert (st["forwarded"], st["failed"], st["dropped"]) == (0, 1, 0)
    assert st["last_error"] == "ConnectError from the forward endpoint" and st["last_error_at"]


@respx.mock
async def test_retry_only_on_retryable_status(client, monkeypatch):
    _forward_on(monkeypatch)
    route = respx.post(TRACES).mock(side_effect=[Response(503), Response(200)])
    await _post(client)
    await export.drain()
    assert route.call_count == 2 and export._stats["forwarded"] == 1

    route = respx.post(TRACES).mock(return_value=Response(401))
    await _post(client)
    await export.drain()
    assert route.call_count == 3  # the same route: two calls above, one here, no retry on 401
    assert export._stats["failed"] == 1 and export._stats["last_error"] == "HTTP 401 from the forward endpoint"


@respx.mock
async def test_plain_text_header_value_drops_and_reports(client, monkeypatch):
    _forward_on(monkeypatch, headers="authorization=Bearer plain-token")
    route = respx.post(TRACES).mock(return_value=Response(200))
    assert (await _post(client)).status_code == 200
    await export.drain()
    assert not route.called
    st = await _status(client)
    assert st["enabled"] is False and st["dropped"] == 1
    assert "must be a $SECRET reference" in st["config_error"] and "plain-token" not in json.dumps(st)


@respx.mock
async def test_missing_secret_fails_the_send(client, monkeypatch):
    _forward_on(monkeypatch, headers="authorization=$NO_SUCH_FORWARD_SECRET")
    route = respx.post(TRACES).mock(return_value=Response(200))
    assert (await _post(client)).status_code == 200
    await export.drain()
    assert not route.called
    st = await _status(client)
    assert st["failed"] == 1 and "$NO_SUCH_FORWARD_SECRET" in st["last_error"]


@respx.mock
async def test_destination_passes_the_egress_guard(client, monkeypatch):
    _forward_on(monkeypatch, "http://169.254.169.254")
    route = respx.post("http://169.254.169.254/v1/traces").mock(return_value=Response(200))
    assert (await _post(client)).status_code == 200
    await export.drain()
    assert not route.called
    st = await _status(client)
    assert st["failed"] == 1 and st["last_error"].startswith("egress refused")


@respx.mock
async def test_a_forwarded_payload_is_not_forwarded_again(client, monkeypatch):
    _forward_on(monkeypatch)
    route = respx.post(TRACES).mock(return_value=Response(200))
    assert (await _post(client, headers={**PB, export.FORWARDED_HEADER: "1"})).status_code == 200
    await export.drain()
    assert not route.called and await _stored(client) == 2


# ── Queue bounds ─────────────────────────────────────────────────────────────


async def test_full_queue_drops_and_never_blocks(monkeypatch):
    _forward_on(monkeypatch)
    monkeypatch.setattr(settings, "agd_otel_forward_queue", 1)
    release = asyncio.Event()
    sent = []

    async def slow_send(client, body, content_type):
        await release.wait()
        sent.append(body)

    monkeypatch.setattr(export, "_send", slow_send)
    # No await between the calls: the worker has not taken anything yet.
    results = [export.forward(b"p%d" % i, "application/x-protobuf") for i in range(3)]
    assert results == [True, False, False]
    assert export._stats["dropped"] == 2 and export._stats["last_error"] == "forward queue full"
    release.set()
    await export.drain()
    assert sent == [b"p0"] and export._stats["forwarded"] == 1


async def test_queue_is_bounded_by_bytes(monkeypatch):
    _forward_on(monkeypatch)
    monkeypatch.setattr(export, "_MAX_QUEUED_BYTES", 10)
    release = asyncio.Event()

    async def slow_send(client, body, content_type):
        await release.wait()

    monkeypatch.setattr(export, "_send", slow_send)
    assert export.forward(b"12345678", "application/x-protobuf") is True
    assert export.forward(b"12345678", "application/x-protobuf") is False
    release.set()
    await export.drain()


# ── Who sees what ────────────────────────────────────────────────────────────


async def test_cloud_tenant_sees_counters_only(client, monkeypatch):
    from backend.auth import mode

    _forward_on(monkeypatch, headers="authorization=$TEMPO_TOKEN")
    monkeypatch.setattr(mode, "is_cloud", lambda: True)
    export._fail("failed", "HTTP 500 from the forward endpoint")

    tenant = await _status(client)
    assert tenant["enabled"] is True and tenant["failed"] == 1 and tenant["last_error_at"]
    assert not {"endpoint", "headers", "last_error", "config_error"} & set(tenant)

    token = "install-admin-token-for-this-test"
    monkeypatch.setattr(settings, "agd_admin_token", token)
    r = await client.get("/api/otel/status", headers={"Authorization": f"Bearer {token}"})
    admin = r.json()["forward"]
    assert admin["endpoint"] == TRACES and admin["headers"] == ["authorization"]
    assert admin["last_error"] == "HTTP 500 from the forward endpoint"
