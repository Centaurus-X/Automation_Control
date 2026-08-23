# -*- coding: utf-8 -*-

# test/test_server_e2e.py

"""End-to-end tests of the AFC server over HTTP and the ``afc.ws.v1`` WebSocket protocol.

The full runtime (register, hub, router, simulator upstream, plants, persistence)
is started in-process; an aiohttp test client plays the browser.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import asyncio
import os
import tempfile
import time

from aiohttp.test_utils import TestClient, TestServer

from src.core.server import build_runtime, create_web_app, create_ws_app, start_runtime, stop_runtime
from src.library.config_loader import load_config
from src.library.log_setup import configure_logging

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROTOCOL = "afc.ws.v1"
COIL = {"controller_uuid": "cded47f3-4dc5-5439-9aa6-73f0fff5e335", "actuator_id": 1}
SENSOR_ID = "sensor:62671112-766c-59ed-b0ff-30a49d48f747:1"


# =============================================================================
# FIXTURE HELPERS (plain functions)
# =============================================================================

def _test_config(folder, **overrides):
    configure_logging("WARNING")
    config = load_config(os.path.join(ROOT, "cfg", "afc_config.yaml"))
    config["register"]["persistence"]["enabled"] = True
    config["register"]["persistence"]["path"] = os.path.join(folder, "snapshot.json")
    config["register"]["persistence"]["autosave_s"] = 3600
    config["register"]["persistence"]["restore_on_start"] = False
    config["upstream"]["simulator"]["tick_ms"] = 100
    config["upstream"]["simulator"]["operation_latency_ms"] = 40
    config["upstream"]["simulator"]["fault_injection"] = False
    for key, value in overrides.items():
        section, _sep, name = key.partition("__")
        config[section][name] = value
    return config


async def _start(config):
    runtime = build_runtime(config)
    app = create_web_app(runtime)
    await start_runtime(runtime)
    client = TestClient(TestServer(app))
    await client.start_server()
    return runtime, client


async def _stop(runtime, client):
    await client.close()
    await stop_runtime(runtime)


async def _connect(client, token=None):
    path = "/ws/afc/v1" + ("?token=" + token if token else "")
    ws = await client.ws_connect(path)
    welcome = await ws.receive_json()
    assert welcome["type"] == "welcome" and welcome["protocol"] == PROTOCOL
    await ws.send_json({"protocol": PROTOCOL, "type": "subscribe", "request_id": "s1", "filters": []})
    accepted = await ws.receive_json()
    assert accepted["type"] == "subscription.accepted"
    snapshot = await ws.receive_json()
    assert snapshot["type"] == "snapshot"
    return ws, welcome, snapshot


async def _command(ws, request_id, action, payload, **kwargs):
    """Send a command and collect frames until the reply (plus optional update predicate)."""
    await ws.send_json({"protocol": PROTOCOL, "type": "command", "request_id": request_id,
                        "action": action, "payload": payload})
    predicate = kwargs.get("until")
    deadline = time.time() + float(kwargs.get("timeout", 5.0))
    reply = None
    matched = None
    while time.time() < deadline:
        frame = await asyncio.wait_for(ws.receive_json(), timeout=max(0.1, deadline - time.time()))
        if frame.get("request_id") == request_id and reply is None:
            write_action = action in ("actuator.write", "state.set", "process.active")
            if frame["type"] == "command.rejected" or frame["type"] == ("command.accepted" if write_action else "command.result"):
                reply = frame
            if reply is not None and predicate is None:
                return reply, None
        if predicate is not None and frame["type"] == "update":
            for entity in frame["entities"]:
                if predicate(entity):
                    matched = entity
            if matched is not None and reply is not None:
                return reply, matched
    raise AssertionError("timeout waiting for {} reply={} matched={}".format(action, reply is not None, matched is not None))


def _terminal_operation(entity):
    return entity["kind"] == "operation" and bool(entity["value"].get("terminal_state"))


def _state_updated(entity):
    return entity["kind"] == "state" and entity["key"] == "1" and entity["value"]["parameters"].get("target_temp_c") == 301.5


# =============================================================================
# TESTS
# =============================================================================

async def _http_surface(client):
    response = await client.get("/api/v1/bootstrap")
    bootstrap = await response.json()
    assert response.status == 200 and bootstrap["ws_url"].endswith("/ws/afc/v1") and "de" in bootstrap["languages"]
    response = await client.get("/api/v1/health/ready")
    assert response.status == 200
    response = await client.get("/api/v1/status")
    status = await response.json()
    assert status["upstream"]["state"] == "connected" and status["tls"]["control_web"]["enabled"] is False
    assert status["cluster"]["production_ready"] is False
    response = await client.get("/metrics")
    text = await response.text()
    assert "# TYPE afc_register_seq gauge" in text and "afc_upstream_events_total" in text
    response = await client.get("/api/v1/plants")
    plants = await response.json()
    assert {p["plant_id"] for p in plants["plants"]} >= {"demo_reactor", "plant_factory_test4"}
    response = await client.get("/api/v1/plants/demo_reactor/svg")
    assert response.status == 200 and "image/svg+xml" in response.headers["Content-Type"]
    response = await client.get("/")
    html = await response.text()
    assert "/js/app.js" in html and "Automation Frontend Control" in html
    response = await client.get("/i18n/ja.json")
    assert response.status == 200
    for route in ("/js/app.js", "/css/tokens.css", "/assets/icons.svg"):
        response = await client.get(route)
        assert response.status == 200, route


def test_http_surface_bootstrap_status_metrics_plants_static():
    asyncio.run(_run_http_surface())


async def _run_http_surface():
    with tempfile.TemporaryDirectory() as folder:
        runtime, client = await _start(_test_config(folder))
        try:
            await _http_surface(client)
        finally:
            await _stop(runtime, client)


def test_ws_protocol_snapshot_live_updates_write_and_state_set():
    asyncio.run(_run_ws_protocol())


async def _run_ws_protocol():
    with tempfile.TemporaryDirectory() as folder:
        runtime, client = await _start(_test_config(folder))
        try:
            ws, welcome, snapshot = await _connect(client)
            assert {"actuator.write", "state.set", "history.get", "metrics.get", "plant.get"} <= set(welcome["actions"])
            kinds = {entity["kind"] for entity in snapshot["entities"].values()}
            assert {"sensor", "actuator", "node", "state", "controller", "config", "upstream"} <= kinds
            seen = set()
            deadline = time.time() + 2.0
            while time.time() < deadline and len(seen) < 5:
                frame = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                if frame["type"] == "update":
                    for entity in frame["entities"]:
                        if entity["kind"] == "sensor":
                            seen.add(entity["key"])
            assert len(seen) >= 5, "live sensor deltas arrive"
            reply, operation = await _command(ws, "c1", "actuator.write", dict(COIL, value=True), until=_terminal_operation)
            assert reply["type"] == "command.accepted" and reply["state"] in ("ROUTED", "ACCEPTED")
            assert operation["value"]["terminal_state"] == "CONFIRMED" and operation["value"]["result"]["readback"] == 1
            reply, state = await _command(ws, "c2", "state.set", {"state_id": 1, "parameters": {"target_temp_c": 301.5}, "mode_id": 1}, until=_state_updated, timeout=8.0)
            assert reply["type"] == "command.accepted"
            assert state["value"]["mode_id"] == 1 and state["value"]["parameters"]["target_temp_c"] == 301.5
            reply, _ = await _command(ws, "c3", "history.get", {"ids": [SENSOR_ID], "limit": 100})
            assert reply["type"] == "command.result" and len(reply["result"]["series"][SENSOR_ID]) >= 3
            reply, _ = await _command(ws, "c4", "metrics.get", {})
            metrics = reply["result"]["metrics"]
            assert "ws_fanout_latency_seconds" in metrics["histograms"] and "commands_total" in metrics["counters"]
            reply, _ = await _command(ws, "c5", "plant.get", {"plant_id": "demo_reactor"})
            plant = reply["result"]["plant"]
            assert plant["schema"] == "afc.plant.v1" and len(plant["bindings"]) == 16
            reply, _ = await _command(ws, "c6", "client.metrics", {"render_latency_ms": 1.5, "sensor_e2e_ms": 120, "roundtrip_ms": 3})
            assert reply["type"] == "command.result"
            reply, _ = await _command(ws, "c7", "nonsense.action", {})
            assert reply["type"] == "command.rejected" and reply["code"] == "invalid_payload"
            reply, _ = await _command(ws, "c8", "actuator.write", dict(COIL, value="not-a-bool"))
            assert reply["type"] == "command.rejected"
            await ws.close()
        finally:
            await _stop(runtime, client)


def test_persistence_save_load_and_shared_settings():
    asyncio.run(_run_persistence())


async def _run_persistence():
    with tempfile.TemporaryDirectory() as folder:
        runtime, client = await _start(_test_config(folder))
        try:
            ws, _welcome, _snapshot = await _connect(client)
            reply, _ = await _command(ws, "p1", "settings.set", {"settings": {"shift_note": "night shift"}})
            assert reply["result"]["settings"]["shift_note"] == "night shift"
            reply, _ = await _command(ws, "p2", "persist.save", {})
            assert reply["type"] == "command.result" and reply["result"]["ok"]
            assert os.path.isfile(os.path.join(folder, "snapshot.json"))
            response = await client.get("/api/v1/snapshot/status")
            status = await response.json()
            assert status["file_present"] is True and status["statistics"]["saves"] >= 1
            response = await client.get("/api/v1/snapshot")
            payload = await response.json()
            assert payload["entities"] and payload["documents"]["settings"]["document"]["shift_note"] == "night shift"
            reply, _ = await _command(ws, "p3", "persist.load", {})
            assert reply["type"] == "command.result" and reply["result"]["ok"]
            reply, _ = await _command(ws, "p4", "settings.get", {})
            assert reply["result"]["settings"]["shift_note"] == "night shift"
            await ws.close()
        finally:
            await _stop(runtime, client)


def test_access_token_and_read_only_sessions():
    asyncio.run(_run_tokens())


async def _run_tokens():
    with tempfile.TemporaryDirectory() as folder:
        config = _test_config(folder)
        config["server"]["access_token"] = "secret-token"
        config["server"]["readonly_token"] = "view-only"
        runtime, client = await _start(config)
        try:
            response = await client.get("/ws/afc/v1")
            assert response.status == 401
            ws, welcome, _snapshot = await _connect(client, token="view-only")
            assert welcome["read_only"] is True
            reply, _ = await _command(ws, "r1", "actuator.write", dict(COIL, value=True))
            assert reply["type"] == "command.rejected" and reply["code"] == "authorization_denied"
            reply, _ = await _command(ws, "r2", "history.get", {"ids": [SENSOR_ID]})
            assert reply["type"] == "command.result"
            await ws.close()
            ws, welcome, _snapshot = await _connect(client, token="secret-token")
            assert welcome["read_only"] is False
            await ws.close()
        finally:
            await _stop(runtime, client)


def test_separate_wss_listener_app_serves_websocket_and_health():
    asyncio.run(_run_wss_app())


async def _run_wss_app():
    with tempfile.TemporaryDirectory() as folder:
        runtime = build_runtime(_test_config(folder))
        await start_runtime(runtime)
        client = TestClient(TestServer(create_ws_app(runtime)))
        await client.start_server()
        try:
            response = await client.get("/api/v1/health/ready")
            assert response.status == 200
            ws, welcome, snapshot = await _connect(client)
            assert welcome["server"]["protocol"] == PROTOCOL and snapshot["entities"]
            await ws.close()
            response = await client.get("/")
            assert response.status == 404, "the WSS listener exposes no UI"
        finally:
            await client.close()
            await stop_runtime(runtime)


def test_backpressure_drops_non_critical_frames_only():
    asyncio.run(_run_backpressure())


async def _run_backpressure():
    with tempfile.TemporaryDirectory() as folder:
        config = _test_config(folder)
        config["server"]["client_queue_maxsize"] = 4
        runtime, client = await _start(config)
        try:
            ws, _welcome, _snapshot = await _connect(client)
            await asyncio.sleep(1.5)  # deltas pile up faster than this slow reader drains
            hub = runtime["hub"]["status"]()
            assert hub["count"] == 1
            reply, _ = await _command(ws, "b1", "ping", {"client_ts": 1.0}, timeout=10.0)
            assert reply["type"] == "command.result", "critical command replies survive backpressure"
            await ws.close()
        finally:
            await _stop(runtime, client)
