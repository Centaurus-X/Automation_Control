# -*- coding: utf-8 -*-

# src/adapter/upstream_proxy.py

"""Upstream adapter: Automation Proxy Gateway client (``automation.proxy.websocket.v1``).

What it is:
    A functional WSS/HTTPS client that logs in at the Proxy Gateway, opens the
    ``/ws/v1/control`` and ``/ws/v1/events`` sockets, subscribes with logical
    resource filters, replays from the last seen sequence and correlates
    commands with ``command.accepted`` / ``command.result`` / ``command.rejected``.

Why it is needed:
    Browsers cannot set headers on WebSockets and must not hold Proxy
    credentials.  The AFC server is the one authenticated Proxy client; it
    absorbs replay/resync, generation changes, connection-age limits and
    reconnects, and presents a stable stream to the register.

How it works:
    ``create_proxy_upstream(config, on_event, ...)`` returns the capability
    map.  ``start`` launches a supervisor task that performs the
    authenticate -> control -> events -> run cycle and reconnects with
    exponential backoff.  ``send_command`` sends on the control socket and
    awaits the correlated reply (future keyed by ``request_id``).  The
    ``websockets`` library provides the client transport, ``aiohttp`` the
    HTTPS login/session calls.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import asyncio
import copy
import json
import logging
import os
import time
import uuid

from functools import partial
from http.cookies import SimpleCookie

import aiohttp
import websockets

from src.library.json_canon import dump_compact, loads_strict
from src.library.metrics import metric_inc, metric_observe, metric_set
from src.library.tls_context import build_client_context


LOGGER = logging.getLogger("afc.upstream.proxy")

PROTOCOL = "automation.proxy.websocket.v1"
EVENTS_PATH = "/ws/v1/events"
CONTROL_PATH = "/ws/v1/control"
MUTATING_ACTIONS = frozenset((
    "config.propose", "config.rollback", "actuator.request", "user.create",
    "api_tokens.create", "api_tokens.revoke", "node.drain", "node.state.set",
    "node.admission.approve", "terminal.execute",
))
RECONNECT_BEFORE_MAX_AGE_S = 1700.0


# =============================================================================
# HELP FUNCTIONS
# =============================================================================

def _metrics(context):
    return context.get("metrics")


def _observe_state(context, state, detail=None):
    context["state"] = state
    context["state_changed_at"] = time.time()
    metrics = _metrics(context)
    if metrics is not None:
        metric_set(metrics, "upstream_state", 1.0 if state == "connected" else 0.0, adapter="proxy")
    handler = context.get("on_state")
    if callable(handler):
        try:
            result = handler(state, detail or {})
            if asyncio.iscoroutine(result):
                asyncio.ensure_future(result)
        except Exception:
            LOGGER.exception("state handler failed")


def _parse_set_cookie(headers):
    cookies = {}
    for value in headers.getall("Set-Cookie", []):
        parsed = SimpleCookie()
        try:
            parsed.load(value)
        except Exception:
            continue
        for name, morsel in parsed.items():
            cookies[name] = morsel.value
    return cookies


def _cookie_header(context):
    cookies = context["session"].get("cookies") or {}
    return "; ".join("{}={}".format(name, value) for name, value in cookies.items())


def _wss_headers(context):
    headers = {"User-Agent": context["user_agent"]}
    if context["session"].get("bearer"):
        headers["Authorization"] = "Bearer " + context["session"]["bearer"]
    elif context["session"].get("cookies"):
        headers["Cookie"] = _cookie_header(context)
    return headers


def _secret_from_env(name):
    return os.environ.get(str(name or ""), "") if name else ""


# =============================================================================
# HTTPS SESSION
# =============================================================================

async def _http_json(context, method, path, **kwargs):
    proxy = context["proxy_config"]
    url = proxy["https_url"].rstrip("/") + path
    headers = {"Accept": "application/json", "User-Agent": context["user_agent"],
               "Origin": proxy["origin"]}
    if context["session"].get("bearer"):
        headers["Authorization"] = "Bearer " + context["session"]["bearer"]
    elif context["session"].get("cookies"):
        headers["Cookie"] = _cookie_header(context)
    if kwargs.get("csrf") and context["session"].get("cookies", {}).get("automation_csrf"):
        headers["X-CSRF-Token"] = context["session"]["cookies"]["automation_csrf"]
    timeout = aiohttp.ClientTimeout(total=float(kwargs.get("timeout", 15.0)))
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.request(
                method, url, json=kwargs.get("body"), headers=headers,
                ssl=context["ssl_context"]) as response:
            text = await response.text()
            cookies = _parse_set_cookie(response.headers)
            if cookies:
                context["session"].setdefault("cookies", {}).update(cookies)
            try:
                body = json.loads(text) if text else {}
            except ValueError:
                body = {"ok": False, "code": "invalid_json", "raw": text[:200]}
            return {"status": response.status, "body": body}


async def _authenticate(context):
    auth = context["proxy_config"]["auth"]
    mode = str(auth.get("mode") or "session")
    if mode == "bearer":
        bearer = _secret_from_env(auth.get("bearer_env"))
        if not bearer:
            raise RuntimeError("bearer token environment variable {} is empty".format(auth.get("bearer_env")))
        context["session"] = {"bearer": bearer, "cookies": {}, "mode": "bearer"}
    else:
        password = _secret_from_env(auth.get("password_env"))
        if not password:
            raise RuntimeError("password environment variable {} is empty".format(auth.get("password_env")))
        context["session"] = {"bearer": "", "cookies": {}, "mode": "session"}
        response = await _http_json(context, "POST", "/api/v1/auth/login", body={
            "username": auth.get("username") or "admin", "password": password})
        password = ""
        if response["status"] != 200 or response["body"].get("ok") is not True:
            raise RuntimeError("proxy login rejected: {} {}".format(
                response["status"], response["body"].get("code")))
        if not context["session"]["cookies"].get("automation_session"):
            raise RuntimeError("proxy login did not issue automation_session")
    session = await _http_json(context, "GET", "/api/v1/auth/session")
    principal = session["body"].get("principal") if isinstance(session["body"], dict) else None
    context["principal"] = copy.deepcopy(principal) if isinstance(principal, dict) else {}
    context["session"]["authenticated_at"] = time.time()
    LOGGER.info("authenticated at proxy as %s (%s)", context["principal"].get("username"),
                context["session"]["mode"])


async def _refresh_session(context):
    if context["session"].get("mode") != "session":
        return
    response = await _http_json(context, "POST", "/api/v1/auth/session", body={}, csrf=True)
    if response["status"] == 200:
        context["session"]["authenticated_at"] = time.time()
        LOGGER.debug("proxy session rotated")
    else:
        LOGGER.warning("session rotation failed: %s", response["status"])


# =============================================================================
# WEBSOCKET HELPERS
# =============================================================================

async def _connect(context, path):
    proxy = context["proxy_config"]
    url = proxy["wss_url"].rstrip("/") + path
    return await websockets.connect(
        url,
        ssl=context["ssl_context"] if url.startswith("wss") else None,
        origin=proxy["origin"],
        additional_headers=_wss_headers(context),
        open_timeout=10.0,
        close_timeout=5.0,
        max_size=4 * 1024 * 1024,
        max_queue=64,
        ping_interval=20.0,
        ping_timeout=20.0,
        compression=None,
    )


async def _recv_json(socket, timeout=None):
    message = await asyncio.wait_for(socket.recv(), timeout=timeout)
    if not isinstance(message, str):
        raise ValueError("binary frame from proxy")
    return loads_strict(message)


async def _open_control(context):
    socket = await _connect(context, CONTROL_PATH)
    ready = await _recv_json(socket, timeout=10.0)
    if ready.get("type") != "connection.ready":
        await socket.close(code=1000)
        raise RuntimeError("control endpoint did not send connection.ready")
    context["control_client_id"] = ready.get("client_id")
    return socket


async def _open_events(context):
    socket = await _connect(context, EVENTS_PATH)
    subscribe = {
        "protocol": PROTOCOL, "type": "subscribe",
        "request_id": "sub-" + uuid.uuid4().hex[:12],
        "filters": copy.deepcopy(context["proxy_config"].get("filters") or []),
    }
    if context["last_sequence"] is not None:
        subscribe["last_event_id"] = int(context["last_sequence"])
    await socket.send(dump_compact(subscribe))
    reply = await _recv_json(socket, timeout=10.0)
    if reply.get("type") == "replay.resync_required":
        await socket.close(code=1000)
        context["last_sequence"] = None
        context["statistics"]["resyncs"] += 1
        raise RuntimeError("replay resync required; resubscribing without cursor")
    if reply.get("type") != "subscription.accepted":
        await socket.close(code=1000)
        raise RuntimeError("subscription rejected: {}".format(reply.get("code")))
    context["generation"] = reply.get("generation")
    high_watermark = reply.get("replay_high_watermark")
    context["replay_high_watermark"] = high_watermark
    if context["last_sequence"] is None and isinstance(high_watermark, int):
        # First subscription: skip history older than the cursor, but keep the
        # sequence so a reconnect within the TTL replays what we missed.
        context["last_sequence"] = high_watermark
    metrics = _metrics(context)
    if metrics is not None and isinstance(high_watermark, int) and context["last_sequence"] is not None:
        metric_set(metrics, "upstream_replay_lag_events", max(0, high_watermark - int(context["last_sequence"])), adapter="proxy")
    return socket


# =============================================================================
# READERS
# =============================================================================

async def _events_reader(context, socket):
    metrics = _metrics(context)
    async for message in socket:
        if not isinstance(message, str):
            continue
        try:
            envelope = loads_strict(message)
        except ValueError:
            context["statistics"]["invalid_frames"] += 1
            continue
        frame_type = envelope.get("type")
        if frame_type == "replay.resync_required":
            context["statistics"]["resyncs"] += 1
            context["last_sequence"] = None
            raise RuntimeError("replay resync required by proxy")
        if frame_type in ("subscription.accepted", "subscription.rejected"):
            if frame_type == "subscription.accepted":
                context["generation"] = envelope.get("generation")
            continue
        if envelope.get("protocol") != "automation.control.v1":
            context["statistics"]["invalid_frames"] += 1
            continue
        extensions = envelope.get("extensions") if isinstance(envelope.get("extensions"), dict) else {}
        sequence = extensions.get("live_sequence", extensions.get("replay_sequence"))
        if isinstance(sequence, int):
            context["last_sequence"] = max(int(context["last_sequence"] or 0), sequence)
        context["statistics"]["events"] += 1
        context["last_event_at"] = time.time()
        if metrics is not None:
            metric_inc(metrics, "upstream_events_total", adapter="proxy",
                       event_type=str(envelope.get("event_type") or "unknown"))
        try:
            result = context["on_event"](envelope)
            if asyncio.iscoroutine(result):
                await result
        except Exception:
            LOGGER.exception("event handler failed")


async def _control_reader(context, socket):
    async for message in socket:
        if not isinstance(message, str):
            continue
        try:
            frame = loads_strict(message)
        except ValueError:
            context["statistics"]["invalid_frames"] += 1
            continue
        request_id = frame.get("request_id")
        waiter = context["waiters"].get(request_id) if request_id else None
        frame_type = frame.get("type")
        if waiter is None:
            context["statistics"]["orphan_replies"] += 1
            continue
        if frame_type == "command.accepted":
            waiter["accepted"] = frame
            if not waiter["expect_result"] or waiter.get("result") is not None:
                _resolve_waiter(waiter)
            else:
                # Reads deliver command.result right after command.accepted;
                # give it a short grace window before resolving with accepted.
                waiter["grace_handle"] = asyncio.get_running_loop().call_later(
                    0.5, _resolve_waiter, waiter)
        elif frame_type == "command.result":
            waiter["result"] = frame
            _resolve_waiter(waiter)
        elif frame_type == "command.rejected":
            waiter["rejected"] = frame
            _resolve_waiter(waiter)


def _resolve_waiter(waiter):
    handle = waiter.get("grace_handle")
    if handle is not None:
        handle.cancel()
        waiter["grace_handle"] = None
    future = waiter["future"]
    if not future.done():
        future.set_result(True)


# =============================================================================
# SUPERVISOR
# =============================================================================

async def _session_cycle(context):
    """One authenticated cycle: control + events sockets until failure."""
    await _authenticate(context)
    control = await _open_control(context)
    context["control_socket"] = control
    events = await _open_events(context)
    context["events_socket"] = events
    _observe_state(context, "connected", {
        "principal": context["principal"].get("username"), "generation": context["generation"]})
    context["connected_at"] = time.time()
    context["statistics"]["connections"] += 1
    tasks = [
        asyncio.create_task(_events_reader(context, events), name="AFC-ProxyEvents"),
        asyncio.create_task(_control_reader(context, control), name="AFC-ProxyControl"),
        asyncio.create_task(_maintenance(context), name="AFC-ProxyMaintenance"),
    ]
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if task.cancelled():
                continue
            exception = task.exception()
            if exception is not None:
                raise exception
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for name in ("events_socket", "control_socket"):
            socket = context.get(name)
            context[name] = None
            if socket is not None:
                try:
                    await socket.close(code=1000)
                except Exception:
                    pass
        _fail_waiters(context, "connection_lost")


async def _maintenance(context):
    refresh = float(context["proxy_config"].get("session_refresh_s") or 600.0)
    while True:
        await asyncio.sleep(min(refresh, 60.0))
        age = time.time() - (context.get("connected_at") or time.time())
        if age >= RECONNECT_BEFORE_MAX_AGE_S:
            raise RuntimeError("proactive reconnect before proxy connection age limit")
        if time.time() - (context["session"].get("authenticated_at") or 0) >= refresh:
            try:
                await _refresh_session(context)
            except Exception as exc:
                LOGGER.warning("session refresh failed: %s", exc)


def _fail_waiters(context, code):
    for request_id, waiter in list(context["waiters"].items()):
        waiter["rejected"] = {"type": "command.rejected", "request_id": request_id,
                              "code": code, "message": "upstream connection lost"}
        _resolve_waiter(waiter)


async def _supervisor(context):
    proxy = context["proxy_config"]
    minimum = float(proxy.get("reconnect_min_s") or 1.0)
    maximum = float(proxy.get("reconnect_max_s") or 30.0)
    backoff = minimum
    metrics = _metrics(context)
    while not context["stop_event"].is_set():
        _observe_state(context, "connecting", {"attempt": context["statistics"]["reconnects"] + 1})
        try:
            await _session_cycle(context)
            backoff = minimum
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            context["last_error"] = "{}: {}".format(type(exc).__name__, exc)
            context["statistics"]["reconnects"] += 1
            if metrics is not None:
                metric_inc(metrics, "upstream_reconnects_total", adapter="proxy")
            LOGGER.warning("proxy upstream cycle ended: %s (retry in %.1fs)", context["last_error"], backoff)
        if context["stop_event"].is_set():
            break
        _observe_state(context, "disconnected", {"error": context["last_error"], "retry_in_s": backoff})
        try:
            await asyncio.wait_for(context["stop_event"].wait(), timeout=backoff)
        except asyncio.TimeoutError:
            pass
        backoff = min(maximum, backoff * 2.0)
    _observe_state(context, "stopped")


# =============================================================================
# CAPABILITIES
# =============================================================================

async def _start(context):
    if context["task"] is not None:
        return {"ok": True, "state": context["state"]}
    context["stop_event"] = asyncio.Event()
    context["task"] = asyncio.create_task(_supervisor(context), name="AFC-ProxySupervisor")
    return {"ok": True, "state": "connecting"}


async def _stop(context):
    if context["task"] is None:
        return {"ok": True, "state": "stopped"}
    context["stop_event"].set()
    task = context["task"]
    context["task"] = None
    for name in ("events_socket", "control_socket"):
        socket = context.get(name)
        if socket is not None:
            try:
                await socket.close(code=1000)
            except Exception:
                pass
    try:
        await asyncio.wait_for(task, timeout=10.0)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        task.cancel()
    _observe_state(context, "stopped")
    return {"ok": True, "state": "stopped"}


def _reply_to_result(waiter, action, started):
    latency = time.monotonic() - started
    rejected = waiter.get("rejected")
    if rejected is not None:
        return {"ok": False, "code": rejected.get("code") or "rejected",
                "message": rejected.get("message"), "details": rejected.get("details"),
                "latency_s": round(latency, 6), "transport": "proxy"}
    accepted = waiter.get("accepted") or {}
    result = {"ok": True, "state": accepted.get("state") or "ACCEPTED",
              "operation_id": accepted.get("operation_id"), "latency_s": round(latency, 6),
              "transport": "proxy", "action": action}
    if waiter.get("result") is not None:
        result["reply"] = (waiter["result"] or {}).get("result")
    return result


async def _send_command(context, action, payload, **kwargs):
    socket = context.get("control_socket")
    if socket is None or context["state"] != "connected":
        return {"ok": False, "code": "not_ready", "message": "proxy upstream is not connected",
                "transport": "proxy"}
    request_id = str(kwargs.get("request_id") or "afc-" + uuid.uuid4().hex[:16])
    request_id = "".join(ch for ch in request_id if ch.isalnum() or ch in "._:-")[:128] or "afc"
    envelope = {
        "protocol": PROTOCOL, "type": "command.request", "request_id": request_id,
        "action": str(action), "payload": copy.deepcopy(payload or {}),
        "ttl_s": float(kwargs.get("ttl_s") or 30.0),
    }
    if action in MUTATING_ACTIONS:
        envelope["idempotency_key"] = str(kwargs.get("idempotency_key") or
                                          "afc:{}:{}".format(action, uuid.uuid4().hex[:12]))[:128]
        if context["session"].get("mode") == "session":
            envelope["csrf_token"] = context["session"].get("cookies", {}).get("automation_csrf", "")
    loop = asyncio.get_running_loop()
    waiter = {"future": loop.create_future(), "accepted": None, "result": None,
              "rejected": None, "expect_result": action not in MUTATING_ACTIONS,
              "grace_handle": None}
    context["waiters"][request_id] = waiter
    started = time.monotonic()
    metrics = _metrics(context)
    try:
        await socket.send(dump_compact(envelope))
        context["statistics"]["commands"] += 1
        try:
            await asyncio.wait_for(waiter["future"], timeout=float(
                kwargs.get("timeout_s") or context["proxy_config"].get("command_timeout_s") or 30.0))
        except asyncio.TimeoutError:
            waiter["rejected"] = {"code": "timeout", "message": "no reply from proxy"}
    except Exception as exc:
        waiter["rejected"] = {"code": "transport_error", "message": str(exc)}
    finally:
        context["waiters"].pop(request_id, None)
        handle = waiter.get("grace_handle")
        if handle is not None:
            handle.cancel()
    result = _reply_to_result(waiter, action, started)
    if metrics is not None:
        outcome = "ok" if result.get("ok") else str(result.get("code") or "error")
        metric_inc(metrics, "upstream_commands_total", adapter="proxy", action=str(action), outcome=outcome)
        metric_observe(metrics, "upstream_command_latency_seconds", result["latency_s"],
                       adapter="proxy", action=str(action))
    return result


def _status(context):
    return {
        "name": "proxy", "state": context["state"], "state_changed_at": context.get("state_changed_at"),
        "connected_at": context.get("connected_at"), "last_error": context.get("last_error"),
        "principal": {"username": context["principal"].get("username"),
                      "subject": context["principal"].get("subject"),
                      "permissions": context["principal"].get("permissions")} if context.get("principal") else None,
        "generation": context.get("generation"), "last_sequence": context.get("last_sequence"),
        "replay_high_watermark": context.get("replay_high_watermark"),
        "last_event_at": context.get("last_event_at"), "control_client_id": context.get("control_client_id"),
        "wss_url": context["proxy_config"]["wss_url"], "https_url": context["proxy_config"]["https_url"],
        "auth_mode": context["proxy_config"]["auth"].get("mode"),
        "statistics": copy.deepcopy(context["statistics"]),
        "pending_commands": len(context["waiters"]),
    }


# =============================================================================
# PUBLIC INTERFACE
# =============================================================================

def create_proxy_upstream(config, on_event, **kwargs):
    proxy_config = copy.deepcopy((config.get("upstream") or {}).get("proxy") or {})
    context = {
        "proxy_config": proxy_config,
        "ssl_context": build_client_context(proxy_config.get("tls") or {}),
        "user_agent": "AutomationFrontendControl/0.0.1",
        "on_event": on_event,
        "on_state": kwargs.get("on_state"),
        "metrics": kwargs.get("metrics"),
        "session": {"bearer": "", "cookies": {}, "mode": proxy_config.get("auth", {}).get("mode", "session")},
        "principal": {},
        "state": "created",
        "state_changed_at": time.time(),
        "task": None,
        "stop_event": None,
        "control_socket": None,
        "events_socket": None,
        "waiters": {},
        "generation": None,
        "last_sequence": None,
        "replay_high_watermark": None,
        "last_error": None,
        "statistics": {"connections": 0, "reconnects": 0, "events": 0, "commands": 0,
                       "resyncs": 0, "invalid_frames": 0, "orphan_replies": 0},
    }
    return {
        "name": "proxy",
        "context": context,
        "start": partial(_start, context),
        "stop": partial(_stop, context),
        "send_command": partial(_send_command, context),
        "status": partial(_status, context),
    }
