#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# tools/fake_proxy.py

"""Fake Automation Proxy Gateway (``automation.proxy.websocket.v1``).

What it is:
    A standalone aiohttp server that speaks the real Proxy Gateway client
    contract (HTTPS login with ``automation_session``/``automation_csrf``
    cookies, ``/ws/v1/control`` command channel, ``/ws/v1/events`` event
    stream with subscription filters, replay cursor and resync) on top of the
    in-process simulation core.

Why it is needed:
    The AFC ``upstream_proxy`` adapter is the production path to the control
    plane.  Without a Proxy Gateway at hand, this fake lets you run AFC in
    ``--upstream proxy`` mode end to end (including WSS/TLS and session
    rotation) and is the fixture for the automated adapter tests.

How it works:
    ``python3 tools/fake_proxy.py --port 8444 [--tls-cert cert --tls-key key]``
    ``create_fake_proxy(config)`` builds the aiohttp application; ``serve()``
    runs it.  Every ``command.request`` is answered with ``command.accepted``
    (+ ``command.result`` for read actions) or ``command.rejected``.  Events
    produced by the simulator receive monotonically increasing sequence
    numbers, are retained in a ring for replay and fanned out to subscribers
    whose filters match the event's resource classification.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import argparse
import asyncio
import collections
import fnmatch
import logging
import os
import secrets
import ssl
import sys
import time
import uuid
from functools import partial

from aiohttp import web, WSMsgType

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.adapter.simulation_core import create_simulation, simulation_command, simulation_tick  # noqa: E402
from src.adapter.upstream_simulator import load_documents  # noqa: E402
from src.library.json_canon import dump_compact, loads_strict  # noqa: E402


# =============================================================================
# CONSTANTS
# =============================================================================

LOGGER = logging.getLogger("fake_proxy")
PROTOCOL = "automation.proxy.websocket.v1"
EVENT_PROTOCOL = "automation.control.v1"
READ_ACTIONS = frozenset((
    "runtime.status", "nodes.list", "node.get", "sites.list", "config.get", "config.history",
    "operation.get", "audit.list", "users.list", "roles.list", "permissions.list", "api_tokens.list",
))
MUTATING_ACTIONS = frozenset((
    "config.propose", "config.rollback", "actuator.request", "user.create", "api_tokens.create",
    "api_tokens.revoke", "node.drain", "node.state.set",
))
DEFAULT_PRINCIPAL = {"subject": "user:admin", "username": "admin", "roles": ["operator"],
                     "permissions": ["runtime.read", "config.read", "config.propose", "actuator.request",
                                     "node.manage", "audit.read"]}


# =============================================================================
# RESOURCE CLASSIFICATION (mirrors the Proxy filter semantics)
# =============================================================================

def classify_event(envelope):
    """Return ``(resource_type, resource_key)`` used for subscription filtering."""
    event_type = str(envelope.get("event_type") or "")
    payload = envelope.get("payload") or {}
    if event_type == "sensor.value":
        return "sensor", "{}:{}".format(payload.get("controller_uuid"), payload.get("sensor_id"))
    if event_type == "actuator.state":
        return "actuator", "{}:{}".format(payload.get("controller_uuid"), payload.get("actuator_id"))
    if event_type.startswith("operation."):
        return "operation", str(payload.get("operation_id") or "")
    if event_type.startswith("node."):
        return "node", str(payload.get("node_id") or "")
    if event_type.startswith("config."):
        return "config", str(payload.get("scope") or payload.get("target_node_id") or "")
    if event_type == "command.ack":
        return "command", str(envelope.get("causation_id") or "")
    return "event", event_type


def filters_match(filters, resource_type, resource_key):
    if not filters:
        return True
    for item in filters:
        wanted_type = str(item.get("resource_type") or "*")
        pattern = str(item.get("resource_pattern") or "*")
        if wanted_type in ("*", resource_type) and fnmatch.fnmatchcase(resource_key, pattern):
            return True
    return False


# =============================================================================
# SESSIONS
# =============================================================================

def _issue_session(state):
    token = secrets.token_urlsafe(24)
    csrf = secrets.token_urlsafe(16)
    state["sessions"][token] = {"csrf": csrf, "created": time.time(), "principal": dict(DEFAULT_PRINCIPAL)}
    return token, csrf


def _session_of(state, request):
    bearer = request.headers.get("Authorization", "")
    if bearer.startswith("Bearer "):
        token = bearer[7:].strip()
        if token and token == state["config"]["bearer_token"]:
            return {"csrf": None, "principal": dict(DEFAULT_PRINCIPAL, subject="token:afc"), "bearer": True}
        return None
    token = request.cookies.get("automation_session")
    return state["sessions"].get(token) if token else None


def _set_cookies(response, token, csrf):
    response.set_cookie("automation_session", token, httponly=True, samesite="Strict", path="/")
    response.set_cookie("automation_csrf", csrf, httponly=False, samesite="Strict", path="/")


async def handle_login(state, request):
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "code": "invalid_payload"}, status=400)
    username = str((body or {}).get("username") or "")
    password = str((body or {}).get("password") or "")
    if username != state["config"]["username"] or password != state["config"]["password"]:
        state["statistics"]["login_failures"] += 1
        return web.json_response({"ok": False, "code": "authentication_failed"}, status=401)
    token, csrf = _issue_session(state)
    response = web.json_response({"ok": True, "principal": dict(DEFAULT_PRINCIPAL), "csrf_token": csrf})
    _set_cookies(response, token, csrf)
    state["statistics"]["logins"] += 1
    return response


async def handle_session(state, request):
    session = _session_of(state, request)
    if session is None:
        return web.json_response({"ok": False, "code": "authentication_required"}, status=401)
    if request.method == "POST":
        if not session.get("bearer"):
            supplied = request.headers.get("X-CSRF-Token", "")
            if supplied != session["csrf"]:
                return web.json_response({"ok": False, "code": "csrf_mismatch"}, status=403)
            old_token = request.cookies.get("automation_session")
            state["sessions"].pop(old_token, None)
            token, csrf = _issue_session(state)
            response = web.json_response({"ok": True, "principal": session["principal"], "rotated": True})
            _set_cookies(response, token, csrf)
            state["statistics"]["rotations"] += 1
            return response
    return web.json_response({"ok": True, "principal": session["principal"]})


async def handle_health(state, request):
    return web.json_response({"ok": True, "service": "fake-proxy-gateway", "clients": len(state["subscribers"]),
                              "sequence": state["sequence"], "statistics": state["statistics"]})


# =============================================================================
# EVENT STREAM
# =============================================================================

def _stamp(state, envelope, live):
    state["sequence"] += 1
    envelope = dict(envelope)
    envelope["extensions"] = {"live_sequence" if live else "replay_sequence": state["sequence"]}
    state["retained"].append((state["sequence"], envelope))
    return envelope


async def publish(state, envelopes):
    for envelope in envelopes:
        stamped = _stamp(state, envelope, True)
        resource_type, resource_key = classify_event(stamped)
        encoded = dump_compact(stamped)
        for subscriber in list(state["subscribers"].values()):
            if not filters_match(subscriber["filters"], resource_type, resource_key):
                continue
            try:
                subscriber["queue"].put_nowait(encoded)
            except asyncio.QueueFull:
                subscriber["dropped"] += 1


async def _tick_loop(state):
    interval = state["config"]["tick_s"]
    while True:
        await asyncio.sleep(interval)
        try:
            events = simulation_tick(state["sim"], time.time())
            if events:
                await publish(state, events)
        except Exception:
            LOGGER.exception("tick failed")


async def _events_writer(ws, subscriber):
    while True:
        encoded = await subscriber["queue"].get()
        await ws.send_str(encoded)


async def handle_events(state, request):
    if _session_of(state, request) is None:
        raise web.HTTPUnauthorized(text="authentication required")
    ws = web.WebSocketResponse(heartbeat=20.0, max_msg_size=4 * 1024 * 1024)
    await ws.prepare(request)
    client_id = uuid.uuid4().hex[:12]
    subscriber = None
    writer = None
    try:
        async for message in ws:
            if message.type != WSMsgType.TEXT:
                if message.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.ERROR):
                    break
                continue
            try:
                frame = loads_strict(message.data)
            except ValueError:
                await ws.send_str(dump_compact({"protocol": PROTOCOL, "type": "subscription.rejected",
                                                "code": "invalid_payload"}))
                continue
            if frame.get("type") != "subscribe":
                await ws.send_str(dump_compact({"protocol": PROTOCOL, "type": "error", "code": "invalid_payload",
                                                "message": "expected subscribe"}))
                continue
            filters = frame.get("filters") if isinstance(frame.get("filters"), list) else []
            last_event_id = frame.get("last_event_id")
            oldest = state["retained"][0][0] if state["retained"] else state["sequence"] + 1
            if isinstance(last_event_id, int) and last_event_id < oldest - 1 and state["retained"]:
                state["statistics"]["resyncs"] += 1
                await ws.send_str(dump_compact({"protocol": PROTOCOL, "type": "replay.resync_required",
                                                "request_id": frame.get("request_id"),
                                                "oldest_available": oldest, "generation": state["generation"]}))
                continue
            subscriber = {"filters": filters, "queue": asyncio.Queue(maxsize=2048), "dropped": 0, "client_id": client_id}
            state["subscribers"][client_id] = subscriber
            await ws.send_str(dump_compact({
                "protocol": PROTOCOL, "type": "subscription.accepted", "request_id": frame.get("request_id"),
                "generation": state["generation"], "replay_high_watermark": state["sequence"],
                "filters": filters, "client_id": client_id}))
            if isinstance(last_event_id, int):
                for sequence, envelope in list(state["retained"]):
                    if sequence <= last_event_id:
                        continue
                    resource_type, resource_key = classify_event(envelope)
                    if filters_match(filters, resource_type, resource_key):
                        replayed = dict(envelope)
                        replayed["extensions"] = {"replay_sequence": sequence}
                        await ws.send_str(dump_compact(replayed))
            state["statistics"]["subscriptions"] += 1
            if writer is None:
                writer = asyncio.create_task(_events_writer(ws, subscriber))
    finally:
        if writer is not None:
            writer.cancel()
        state["subscribers"].pop(client_id, None)
        if not ws.closed:
            await ws.close()
    return ws


# =============================================================================
# CONTROL CHANNEL
# =============================================================================

def _reject(request_id, code, message, details=None):
    return {"protocol": PROTOCOL, "type": "command.rejected", "request_id": request_id,
            "code": code, "message": message, "details": details}


async def _handle_command(state, session, frame):
    request_id = frame.get("request_id")
    action = frame.get("action")
    if not isinstance(request_id, str) or not request_id:
        return [_reject(None, "invalid_payload", "request_id is required")]
    if not isinstance(action, str):
        return [_reject(request_id, "invalid_payload", "action is required")]
    if action in MUTATING_ACTIONS and not session.get("bearer"):
        if frame.get("csrf_token") != session.get("csrf"):
            state["statistics"]["csrf_rejections"] += 1
            return [_reject(request_id, "csrf_mismatch", "csrf token does not match the session")]
        if not frame.get("idempotency_key"):
            return [_reject(request_id, "invalid_payload", "idempotency_key is required for " + action)]
    if action in MUTATING_ACTIONS and frame.get("idempotency_key"):
        cached = state["idempotency"].get(frame["idempotency_key"])
        if cached is not None:
            cached = dict(cached)
            cached["request_id"] = request_id
            cached["duplicate"] = True
            return [cached]
    payload = frame.get("payload") if isinstance(frame.get("payload"), dict) else {}
    if action == "actuator.request" and frame.get("idempotency_key"):
        payload = dict(payload, idempotency_key=frame["idempotency_key"])
    principal = {"subject": session["principal"]["subject"]}
    result, events = simulation_command(state["sim"], action, payload, principal=principal, request_id=request_id)
    state["statistics"]["commands"] += 1
    if events:
        await publish(state, events)
    if not result.get("ok"):
        return [_reject(request_id, result.get("code") or "rejected", result.get("message") or "", result.get("details"))]
    accepted = {"protocol": PROTOCOL, "type": "command.accepted", "request_id": request_id,
                "state": result.get("state") or "COMPLETED", "operation_id": result.get("operation_id"),
                "duplicate": bool(result.get("duplicate"))}
    frames = [accepted]
    if result.get("reply") is not None:
        frames.append({"protocol": PROTOCOL, "type": "command.result", "request_id": request_id,
                       "result": result["reply"]})
    if action in MUTATING_ACTIONS and frame.get("idempotency_key"):
        state["idempotency"][frame["idempotency_key"]] = dict(accepted)
    ack = {
        "protocol": EVENT_PROTOCOL, "schema_version": 1, "message_id": str(uuid.uuid4()),
        "correlation_id": request_id, "causation_id": request_id, "idempotency_key": frame.get("idempotency_key"),
        "event_type": "command.ack", "source": {"service": "proxy", "instance_id": "fake-proxy"},
        "target": {"service": "afc", "instance_id": "broadcast"}, "site_id": state["sim"]["site_id"],
        "principal": principal, "issued_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "expires_at": None, "authority_term": state["sim"]["authority_term"],
        "config_revision": state["sim"]["config_revision"],
        "payload": {"command": action, "result": {"ok": True, "state": accepted["state"]}}, "extensions": {},
    }
    if action in MUTATING_ACTIONS:
        await publish(state, [ack])
    return frames


async def handle_control(state, request):
    session = _session_of(state, request)
    if session is None:
        raise web.HTTPUnauthorized(text="authentication required")
    ws = web.WebSocketResponse(heartbeat=20.0, max_msg_size=4 * 1024 * 1024)
    await ws.prepare(request)
    client_id = uuid.uuid4().hex[:12]
    state["control_clients"][client_id] = ws
    await ws.send_str(dump_compact({"protocol": PROTOCOL, "type": "connection.ready", "client_id": client_id,
                                    "principal": session["principal"], "server_time": time.time()}))
    try:
        async for message in ws:
            if message.type != WSMsgType.TEXT:
                if message.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.ERROR):
                    break
                continue
            try:
                frame = loads_strict(message.data)
            except ValueError:
                await ws.send_str(dump_compact(_reject(None, "invalid_payload", "malformed json")))
                continue
            if frame.get("type") != "command.request":
                await ws.send_str(dump_compact(_reject(frame.get("request_id"), "invalid_payload", "expected command.request")))
                continue
            if state["config"].get("drop_commands"):
                continue
            for reply in await _handle_command(state, session, frame):
                await ws.send_str(dump_compact(reply))
    finally:
        state["control_clients"].pop(client_id, None)
        if not ws.closed:
            await ws.close()
    return ws


# =============================================================================
# APPLICATION
# =============================================================================

def create_fake_proxy(config):
    settings = {
        "username": str(config.get("username") or "admin"),
        "password": str(config.get("password") or "admin-secret"),
        "bearer_token": str(config.get("bearer_token") or "afc-bearer-token"),
        "tick_s": float(config.get("tick_s") or 0.5),
        "retain": int(config.get("retain") or 5000),
        "drop_commands": bool(config.get("drop_commands")),
    }
    documents = config.get("documents")
    if documents is None:
        documents = load_documents(config.get("shards") or [])
    state = {
        "config": settings,
        "sim": create_simulation(documents, config.get("simulator") or {}),
        "sessions": {},
        "subscribers": {},
        "control_clients": {},
        "retained": collections.deque(maxlen=settings["retain"]),
        "sequence": 0,
        "generation": int(config.get("generation") or 1),
        "idempotency": {},
        "statistics": {"logins": 0, "login_failures": 0, "rotations": 0, "subscriptions": 0,
                       "commands": 0, "csrf_rejections": 0, "resyncs": 0},
        "tick_task": None,
    }
    app = web.Application()
    app.router.add_post("/api/v1/auth/login", partial(handle_login, state))
    app.router.add_get("/api/v1/auth/session", partial(handle_session, state))
    app.router.add_post("/api/v1/auth/session", partial(handle_session, state))
    app.router.add_get("/api/v1/health", partial(handle_health, state))
    app.router.add_get("/ws/v1/events", partial(handle_events, state))
    app.router.add_get("/ws/v1/control", partial(handle_control, state))
    app.on_startup.append(partial(_on_startup, state))
    app.on_cleanup.append(partial(_on_cleanup, state))
    app["fake_proxy_state"] = state
    return app


async def _on_startup(state, app):
    state["tick_task"] = asyncio.create_task(_tick_loop(state), name="FakeProxyTick")


async def _on_cleanup(state, app):
    task = state.get("tick_task")
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def _ssl_context(cert, key):
    if not cert or not key:
        return None
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    return context


async def serve(config):
    app = create_fake_proxy(config)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=2.0)
    await runner.setup()
    site = web.TCPSite(runner, config.get("host") or "127.0.0.1", int(config.get("port") or 8444),
                       ssl_context=_ssl_context(config.get("tls_cert"), config.get("tls_key")))
    await site.start()
    scheme = "https/wss" if config.get("tls_cert") else "http/ws"
    LOGGER.info("fake proxy gateway listening on %s %s:%s (user %s)", scheme, config.get("host") or "127.0.0.1",
                config.get("port") or 8444, config.get("username") or "admin")
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        await runner.cleanup()


def main(argv):
    parser = argparse.ArgumentParser(description="Fake Automation Proxy Gateway for AFC")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8444)
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password", default=os.environ.get("FAKE_PROXY_PASSWORD", "admin-secret"))
    parser.add_argument("--bearer-token", default=os.environ.get("FAKE_PROXY_BEARER", "afc-bearer-token"))
    parser.add_argument("--tls-cert", default="")
    parser.add_argument("--tls-key", default="")
    parser.add_argument("--shard", action="append", default=[], help="V9/V8 shard JSON (repeatable)")
    parser.add_argument("--tick-ms", type=int, default=500)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv[1:])
    logging.basicConfig(level=getattr(logging, args.log_level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    shards = args.shard or [
        os.path.join(root, "cfg", "shards", "device_state_data_v9_node_fn-01.json"),
        os.path.join(root, "cfg", "shards", "device_state_data_v9_node_fn-02.json"),
        os.path.join(root, "cfg", "shards", "device_state_data_v8_cross_fn-01.json"),
    ]
    config = {"host": args.host, "port": args.port, "username": args.username, "password": args.password,
              "bearer_token": args.bearer_token, "tls_cert": args.tls_cert, "tls_key": args.tls_key,
              "shards": shards, "tick_s": args.tick_ms / 1000.0}
    try:
        asyncio.run(serve(config))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
