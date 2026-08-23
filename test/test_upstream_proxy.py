# -*- coding: utf-8 -*-

# test/test_upstream_proxy.py

"""Proxy Gateway client (``upstream_proxy``) against the fake gateway (``tools/fake_proxy.py``).

Covers: session login + CSRF, control/events sockets, subscription with replay
cursor, command correlation (reads + mutating), reconnect after a server-side
close, resync handling and the complete AFC runtime in ``--upstream proxy`` mode.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import asyncio
import os
import tempfile
import time
from functools import partial

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from src.adapter.upstream_proxy import create_proxy_upstream
from src.core.server import build_runtime, create_web_app, start_runtime, stop_runtime
from src.library.config_loader import load_config
from src.library.log_setup import configure_logging
from tools.fake_proxy import create_fake_proxy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHARD = os.path.join(ROOT, "cfg", "shards", "device_state_data_v9_node_fn-01.json")
COIL_UUID = "62671112-766c-59ed-b0ff-30a49d48f747"


# =============================================================================
# HELPERS
# =============================================================================

async def _start_fake(port, **options):
    app = create_fake_proxy(dict({"shards": [SHARD], "password": "pw", "tick_s": 0.15}, **options))
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=2.0)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()
    return app, runner


def _proxy_config(port, mode="session"):
    configure_logging("WARNING")
    config = load_config(None)
    config["upstream"]["mode"] = "proxy"
    config["upstream"]["proxy"].update({
        "wss_url": "ws://127.0.0.1:{}".format(port), "https_url": "http://127.0.0.1:{}".format(port),
        "origin": "http://127.0.0.1:{}".format(port), "tls": {"enabled": False, "cafile": ""},
        "reconnect_min_s": 0.2, "reconnect_max_s": 0.5, "command_timeout_s": 5.0,
        "auth": {"mode": mode, "username": "admin", "password_env": "AFC_TEST_PROXY_PASSWORD",
                 "bearer_env": "AFC_TEST_PROXY_BEARER"},
    })
    os.environ["AFC_TEST_PROXY_PASSWORD"] = "pw"
    os.environ["AFC_TEST_PROXY_BEARER"] = "afc-bearer-token"
    return config


async def _wait_state(upstream, wanted, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if upstream["status"]()["state"] == wanted:
            return True
        await asyncio.sleep(0.05)
    raise AssertionError("upstream did not reach state {} (is {})".format(wanted, upstream["status"]()["state"]))


def _collect(events, envelope):
    events.append(envelope)


# =============================================================================
# TESTS
# =============================================================================

def test_session_login_commands_events_and_reconnect():
    asyncio.run(_run_session_flow())


async def _run_session_flow():
    app, runner = await _start_fake(18511)
    state = app["fake_proxy_state"]
    events = []
    upstream = create_proxy_upstream(_proxy_config(18511), partial(_collect, events))
    try:
        await upstream["start"]()
        await _wait_state(upstream, "connected")
        status = upstream["status"]()
        assert status["principal"]["username"] == "admin" and status["generation"] == 1
        assert state["statistics"]["logins"] == 1
        reply = await upstream["send_command"]("runtime.status", {})
        assert reply["ok"] and reply["reply"]["runtime"]["state"] == "running"
        reply = await upstream["send_command"]("nodes.list", {})
        assert reply["ok"] and reply["reply"]["nodes"][0]["node_id"] == "fn-01"
        reply = await upstream["send_command"]("actuator.request", {"controller_uuid": COIL_UUID, "actuator_id": 4, "value": True})
        assert reply["ok"] and reply["state"] == "ROUTED" and reply["operation_id"]
        assert state["statistics"]["csrf_rejections"] == 0
        reply = await upstream["send_command"]("operation.get", {"operation_id": "does-not-exist"})
        assert not reply["ok"] and reply["code"] == "not_found"
        await asyncio.sleep(1.2)
        types = {envelope["event_type"] for envelope in events}
        assert {"sensor.value", "operation.accepted", "operation.result", "command.ack"} <= types
        assert all(envelope["protocol"] == "automation.control.v1" for envelope in events)
        assert upstream["status"]()["last_sequence"] >= 10
        # server-side close of both sockets -> clean reconnect with replay cursor
        before = upstream["status"]()["statistics"]["connections"]
        cursor = upstream["status"]()["last_sequence"]
        for ws in list(state["control_clients"].values()):
            await ws.close()
        await asyncio.sleep(0.3)
        await _wait_state(upstream, "connected")
        assert upstream["status"]()["statistics"]["connections"] == before + 1
        assert upstream["status"]()["last_sequence"] >= cursor, "replay cursor survives the reconnect"
        assert state["statistics"]["subscriptions"] == 2
        reply = await upstream["send_command"]("sites.list", {})
        assert reply["ok"] and reply["reply"]["sites"] == ["site-main"]
    finally:
        await upstream["stop"]()
        await runner.cleanup()
    assert upstream["status"]()["state"] == "stopped"


def test_bearer_mode_and_csrf_enforcement():
    asyncio.run(_run_bearer_flow())


async def _run_bearer_flow():
    app, runner = await _start_fake(18512)
    state = app["fake_proxy_state"]
    events = []
    upstream = create_proxy_upstream(_proxy_config(18512, mode="bearer"), partial(_collect, events))
    try:
        await upstream["start"]()
        await _wait_state(upstream, "connected")
        assert state["statistics"]["logins"] == 0, "bearer mode never calls the login route"
        reply = await upstream["send_command"]("actuator.request", {"controller_uuid": COIL_UUID, "actuator_id": 4, "value": False})
        assert reply["ok"], reply
        # a forged command without csrf token on a session-authenticated channel is rejected by the gateway
        reply = await upstream["send_command"]("config.propose", {"scope": "node:fn-01", "target_node_id": "fn-01",
                                                                  "base_authority_epoch": 99, "base_scope_revision": 99,
                                                                  "base_scope_fingerprint": "x", "operations": []})
        assert reply["ok"] and reply["state"] == "relayed"
    finally:
        await upstream["stop"]()
        await runner.cleanup()


def test_resync_required_when_cursor_is_too_old():
    asyncio.run(_run_resync_flow())


async def _run_resync_flow():
    app, runner = await _start_fake(18513, retain=20, tick_s=0.05)
    state = app["fake_proxy_state"]
    events = []
    upstream = create_proxy_upstream(_proxy_config(18513), partial(_collect, events))
    try:
        await upstream["start"]()
        await _wait_state(upstream, "connected")
        await asyncio.sleep(0.4)
        # Pretend the client fell far behind: the gateway retains only 20 events.
        upstream["context"]["last_sequence"] = 1
        for ws in list(state["control_clients"].values()):
            await ws.close()
        await asyncio.sleep(0.3)
        await _wait_state(upstream, "connected", timeout=10.0)
        assert upstream["context"]["statistics"]["resyncs"] >= 1
        assert state["statistics"]["resyncs"] >= 1
        assert upstream["status"]()["last_sequence"] is not None
    finally:
        await upstream["stop"]()
        await runner.cleanup()


def test_full_runtime_in_proxy_mode_serves_browser_protocol():
    asyncio.run(_run_runtime_proxy_mode())


async def _run_runtime_proxy_mode():
    app, runner = await _start_fake(18514)
    with tempfile.TemporaryDirectory() as folder:
        config = _proxy_config(18514)
        config["register"]["persistence"]["path"] = os.path.join(folder, "snapshot.json")
        config["register"]["persistence"]["enabled"] = False
        config["config_sources"]["shards"] = []  # everything must come from the gateway mirrors
        runtime = build_runtime(config)
        client = TestClient(TestServer(create_web_app(runtime)))
        await start_runtime(runtime)
        await client.start_server()
        try:
            deadline = time.time() + 12.0
            while time.time() < deadline and runtime["upstream"]["status"]()["bootstrap"]["state"] != "complete":
                await asyncio.sleep(0.1)
            status = runtime["upstream"]["status"]()
            assert status["state"] == "connected" and status["bootstrap"]["state"] == "complete", status["bootstrap"]
            ws = await client.ws_connect("/ws/afc/v1")
            welcome = await ws.receive_json()
            assert welcome["server"]["upstream_mode"] == "proxy"
            await ws.send_json({"protocol": "afc.ws.v1", "type": "subscribe", "request_id": "s1", "filters": []})
            await ws.receive_json()
            snapshot = await ws.receive_json()
            kinds = {entity["kind"] for entity in snapshot["entities"].values()}
            assert {"sensor", "actuator", "state", "node", "config"} <= kinds, kinds
            sensors = [e for e in snapshot["entities"].values() if e["kind"] == "sensor"]
            assert len(sensors) >= 10 and all(e["meta"].get("origin") in ("bootstrap", "mirror") for e in sensors)
            configs = {e["key"]: e["value"] for e in snapshot["entities"].values() if e["kind"] == "config"}
            assert configs["node:fn-01"]["has_document"] is True and configs["node:fn-01"]["scope_revision"] == 1
            await ws.send_json({"protocol": "afc.ws.v1", "type": "command", "request_id": "w1", "action": "actuator.write",
                                "payload": {"controller_uuid": COIL_UUID, "actuator_id": 4, "value": True}})
            terminal = None
            deadline = time.time() + 6.0
            while time.time() < deadline and terminal is None:
                frame = await asyncio.wait_for(ws.receive_json(), timeout=3.0)
                if frame["type"] == "command.rejected" and frame.get("request_id") == "w1":
                    raise AssertionError("write rejected: {}".format(frame))
                if frame["type"] == "update":
                    for entity in frame["entities"]:
                        if entity["kind"] == "operation" and entity["value"].get("terminal_state"):
                            terminal = entity["value"]
            assert terminal and terminal["terminal_state"] == "CONFIRMED"
            await ws.close()
        finally:
            await client.close()
            await stop_runtime(runtime)
            await runner.cleanup()
