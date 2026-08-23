# -*- coding: utf-8 -*-

# src/core/ws_hub.py

"""Browser WebSocket hub for the ``afc.ws.v1`` protocol.

What it is:
    Session management, subscription filters, snapshot delivery, coalesced
    delta fan-out, command dispatch and per-client backpressure for every
    browser connected to the AFC.

Why it is needed:
    All sensor/actuator/state traffic between browser and AFC must be event
    based over WS/WSS.  Many browsers share one register; each needs a
    consistent snapshot followed by ordered deltas and bounded queues so a
    slow tab can never stall the plant view of another operator.

How it works:
    ``create_hub(context)`` subscribes to register changes.  Changes are
    buffered and flushed every ``delta_flush_ms`` (coalesced per entity id).
    Each session owns an ``asyncio.Queue``; a writer task drains it to the
    socket, a reader task parses frames.  Metrics are recorded for every
    message, byte, drop and the register-to-enqueue latency.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import asyncio
import copy
import fnmatch
import logging
import time
import uuid

from functools import partial

from aiohttp import WSMsgType, web

from src.core.command_router import list_actions, route_command
from src.core.state_register import register_list_documents, register_snapshot, register_subscribe
from src.library.json_canon import dump_compact, loads_strict
from src.library.metrics import metric_inc, metric_observe, metric_set


LOGGER = logging.getLogger("afc.hub")

PROTOCOL = "afc.ws.v1"
SERVER_VERSION = "0.0.1"
CRITICAL_FRAME_TYPES = frozenset(("command.accepted", "command.result", "command.rejected",
                                  "snapshot", "welcome", "subscription.accepted", "subscription.rejected"))


# =============================================================================
# SESSION HELPERS
# =============================================================================

def _session_matches(session, kind, key):
    filters = session.get("filters") or []
    if not filters:
        return True
    for item in filters:
        if item["kind"] in ("*", kind) and fnmatch.fnmatchcase(str(key), item["pattern"]):
            return True
    return False


def _normalize_filters(filters):
    if not isinstance(filters, list) or len(filters) > 64:
        return None
    normalized = []
    for item in filters:
        if not isinstance(item, dict):
            return None
        kind = str(item.get("kind") or "*")[:64]
        pattern = str(item.get("pattern") or "*")[:256]
        normalized.append({"kind": kind, "pattern": pattern})
    return normalized


def _enqueue(hub, session, frame, **kwargs):
    """Queue one frame; drop non-critical frames under backpressure."""
    queue = session["queue"]
    critical = frame.get("type") in CRITICAL_FRAME_TYPES or kwargs.get("critical")
    if queue.full():
        if critical:
            session["overflow"] = True
            return False
        try:
            dropped = queue.get_nowait()
            queue.task_done()
            session["statistics"]["dropped"] += 1
            metric_inc(hub["metrics"], "ws_drops_total", reason="backpressure",
                       frame_type=str(dropped.get("type")))
        except asyncio.QueueEmpty:
            pass
    try:
        queue.put_nowait(frame)
        return True
    except asyncio.QueueFull:
        session["statistics"]["dropped"] += 1
        metric_inc(hub["metrics"], "ws_drops_total", reason="queue_full", frame_type=str(frame.get("type")))
        return False


def _server_info(hub):
    config = hub["config"]
    return {
        "instance_id": config["afc"]["instance_id"], "site_id": config["afc"]["site_id"],
        "version": SERVER_VERSION, "protocol": PROTOCOL,
        "upstream_mode": hub["upstream"]["mode"],
        "delta_flush_ms": config["server"]["delta_flush_ms"],
        "default_language": config["afc"].get("default_language", "de"),
        "default_theme": config["afc"].get("default_theme", "dark"),
        "cluster": copy.deepcopy(hub["cluster_status"]() if callable(hub.get("cluster_status")) else (hub.get("cluster_status") or {})),
        "features": ["snapshot", "delta", "history", "commands", "alarms", "metrics", "persistence"],
    }


def _cluster_writable(hub):
    checker = hub.get("cluster_writable")
    return bool(checker()) if callable(checker) else True


def _welcome_frame(hub, session):
    return {
        "protocol": PROTOCOL, "type": "welcome", "session_id": session["session_id"],
        "server": _server_info(hub), "plants": hub["plants"]["list"](),
        "actions": list_actions(hub["router"]), "ts": time.time(),
        "read_only": bool(session.get("read_only")) or not _cluster_writable(hub),
    }


# =============================================================================
# REGISTER FAN-OUT
# =============================================================================

def _on_register_change(hub, change):
    hub["pending"][change["id"]] = change
    hub["pending_since"].setdefault(change["id"], time.monotonic())


async def _flush_loop(hub):
    interval = max(0.01, hub["config"]["server"]["delta_flush_ms"] / 1000.0)
    while not hub["stop_event"].is_set():
        try:
            await asyncio.wait_for(hub["stop_event"].wait(), timeout=interval)
            break
        except asyncio.TimeoutError:
            pass
        if not hub["pending"]:
            continue
        pending = hub["pending"]
        since = hub["pending_since"]
        hub["pending"] = {}
        hub["pending_since"] = {}
        now = time.monotonic()
        for identifier, started in since.items():
            metric_observe(hub["metrics"], "ws_fanout_latency_seconds", now - started)
        entities = []
        documents = []
        for change in pending.values():
            if change["op"] == "document":
                documents.append({"name": change["key"], "meta": change.get("meta"), "seq": change["seq"]})
            else:
                entities.append(change)
        metric_observe(hub["metrics"], "ws_delta_batch_size", len(entities),
                       _buckets=(1, 5, 10, 25, 50, 100, 250, 500, 1000))
        for session in list(hub["sessions"].values()):
            if not session.get("subscribed"):
                continue
            selected = [change for change in entities if _session_matches(session, change["kind"], change["key"])]
            if selected:
                _enqueue(hub, session, {"protocol": PROTOCOL, "type": "update", "seq": hub["register"]["seq"],
                                        "ts": time.time(), "entities": selected})
            if documents:
                _enqueue(hub, session, {"protocol": PROTOCOL, "type": "documents", "documents": documents,
                                        "ts": time.time()})
        _update_queue_metrics(hub)


def _update_queue_metrics(hub):
    depth = max([session["queue"].qsize() for session in hub["sessions"].values()] or [0])
    metric_set(hub["metrics"], "ws_queue_depth", depth)
    metric_set(hub["metrics"], "ws_connections_active", len(hub["sessions"]))


# =============================================================================
# FRAME HANDLING
# =============================================================================

async def _handle_frame(hub, session, frame):
    frame_type = frame.get("type")
    metric_inc(hub["metrics"], "ws_messages_total", direction="in", frame_type=str(frame_type))
    if frame_type == "hello":
        client = frame.get("client") if isinstance(frame.get("client"), dict) else {}
        session["client"] = {"lang": str(client.get("lang") or "")[:8],
                             "theme": str(client.get("theme") or "")[:32],
                             "user_agent": str(client.get("user_agent") or "")[:256],
                             "version": str(client.get("version") or "")[:32]}
        subject = frame.get("subject")
        if isinstance(subject, str) and subject.strip():
            session["subject"] = subject.strip()[:128]
        _enqueue(hub, session, {"protocol": PROTOCOL, "type": "hello.ack", "session_id": session["session_id"],
                                "server_ts": time.time(), "client_ts": frame.get("client_ts")})
        return
    if frame_type == "subscribe":
        request_id = frame.get("request_id")
        filters = _normalize_filters(frame.get("filters") if frame.get("filters") is not None else [])
        if filters is None:
            _enqueue(hub, session, {"protocol": PROTOCOL, "type": "subscription.rejected",
                                    "request_id": request_id, "code": "invalid_payload"})
            return
        session["filters"] = filters
        session["subscribed"] = True
        _enqueue(hub, session, {"protocol": PROTOCOL, "type": "subscription.accepted",
                                "request_id": request_id, "filters": filters,
                                "seq": hub["register"]["seq"]})
        if frame.get("snapshot", True):
            kinds = sorted({item["kind"] for item in filters if item["kind"] != "*"}) or None
            snapshot = register_snapshot(hub["register"], kinds=kinds)
            _enqueue(hub, session, {"protocol": PROTOCOL, "type": "snapshot", "seq": snapshot["seq"],
                                    "ts": snapshot["ts"], "entities": snapshot["entities"],
                                    "documents": register_list_documents(hub["register"])})
        return
    if frame_type == "command":
        replies = await route_command(hub["router"], session, frame)
        for reply in replies:
            _enqueue(hub, session, reply, critical=True)
        return
    if frame_type == "pong":
        sent = frame.get("server_ts")
        if isinstance(sent, (int, float)):
            metric_observe(hub["metrics"], "ws_client_roundtrip_seconds", max(0.0, time.time() - float(sent)))
        return
    _enqueue(hub, session, {"protocol": PROTOCOL, "type": "error", "code": "invalid_payload",
                            "message": "unknown frame type " + str(frame_type)})


async def _reader(hub, session):
    ws = session["ws"]
    max_bytes = hub["config"]["server"]["max_message_bytes"]
    async for message in ws:
        if message.type == WSMsgType.TEXT:
            size = len(message.data.encode("utf-8"))
            session["statistics"]["received"] += 1
            metric_inc(hub["metrics"], "ws_bytes_total", size, direction="in")
            if size > max_bytes:
                _enqueue(hub, session, {"protocol": PROTOCOL, "type": "error", "code": "invalid_payload",
                                        "message": "frame exceeds size limit"})
                continue
            try:
                frame = loads_strict(message.data)
                if not isinstance(frame, dict):
                    raise ValueError("frame root must be an object")
            except ValueError as exc:
                _enqueue(hub, session, {"protocol": PROTOCOL, "type": "error", "code": "invalid_payload",
                                        "message": str(exc)})
                continue
            try:
                await _handle_frame(hub, session, frame)
            except Exception:
                LOGGER.exception("frame handling failed")
                _enqueue(hub, session, {"protocol": PROTOCOL, "type": "error", "code": "internal_error"})
        elif message.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
            break
        elif message.type == WSMsgType.BINARY:
            _enqueue(hub, session, {"protocol": PROTOCOL, "type": "error", "code": "invalid_payload",
                                    "message": "binary frames are forbidden"})


async def _writer(hub, session):
    ws = session["ws"]
    queue = session["queue"]
    while True:
        frame = await queue.get()
        try:
            if frame is None:
                return
            if session.get("overflow"):
                await ws.close(code=1013, message=b"response backpressure")
                return
            encoded = dump_compact(frame)
            await ws.send_str(encoded)
            session["statistics"]["sent"] += 1
            metric_inc(hub["metrics"], "ws_messages_total", direction="out", frame_type=str(frame.get("type")))
            metric_inc(hub["metrics"], "ws_bytes_total", len(encoded.encode("utf-8")), direction="out")
        finally:
            queue.task_done()


async def _ping_loop(hub, session):
    interval = float(hub["config"]["server"].get("ping_interval_s") or 20.0)
    while True:
        await asyncio.sleep(interval)
        _enqueue(hub, session, {"protocol": PROTOCOL, "type": "ping", "server_ts": time.time()})


# =============================================================================
# CONNECTION HANDLER
# =============================================================================

def _authorized(hub, request):
    token = str(hub["config"]["server"].get("access_token") or "")
    if not token:
        return True, False
    supplied = request.query.get("token") or request.cookies.get("afc_token") or ""
    if supplied == token:
        return True, False
    readonly_token = str(hub["config"]["server"].get("readonly_token") or "")
    if readonly_token and supplied == readonly_token:
        return True, True
    return False, True


async def websocket_handler(hub, request):
    allowed, read_only = _authorized(hub, request)
    if not allowed:
        metric_inc(hub["metrics"], "ws_rejections_total", reason="authentication")
        raise web.HTTPUnauthorized(text="access token required")
    origin = request.headers.get("Origin")
    allowlist = hub["config"]["server"].get("origin_allowlist") or []
    if allowlist and origin and origin not in allowlist:
        metric_inc(hub["metrics"], "ws_rejections_total", reason="origin")
        raise web.HTTPForbidden(text="origin denied")
    if len(hub["sessions"]) >= int(hub["config"]["server"].get("max_clients") or 256):
        metric_inc(hub["metrics"], "ws_rejections_total", reason="connection_limit")
        raise web.HTTPServiceUnavailable(text="connection limit")
    ws = web.WebSocketResponse(heartbeat=float(hub["config"]["server"].get("ping_interval_s") or 20.0),
                               max_msg_size=int(hub["config"]["server"]["max_message_bytes"]))
    await ws.prepare(request)
    session = {
        "session_id": str(uuid.uuid4()), "ws": ws, "created": time.time(),
        "queue": asyncio.Queue(maxsize=int(hub["config"]["server"].get("client_queue_maxsize") or 512)),
        "filters": [], "subscribed": False, "client": {}, "subject": None,
        "read_only": read_only, "overflow": False,
        "remote": request.remote, "statistics": {"sent": 0, "received": 0, "dropped": 0},
    }
    LOGGER.info("browser session %s connected from %s", session["session_id"][:8], request.remote)
    # Welcome is queued before the session becomes visible to broadcasts, so it is always frame #1.
    _enqueue(hub, session, _welcome_frame(hub, session))
    hub["sessions"][session["session_id"]] = session
    metric_inc(hub["metrics"], "ws_connections_total")
    _update_queue_metrics(hub)
    tasks = [
        asyncio.create_task(_reader(hub, session), name="AFC-WSReader"),
        asyncio.create_task(_writer(hub, session), name="AFC-WSWriter"),
        asyncio.create_task(_ping_loop(hub, session), name="AFC-WSPing"),
    ]
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if not task.cancelled() and task.exception() and not isinstance(task.exception(), (ConnectionResetError,)):
                LOGGER.debug("session task ended: %s", task.exception())
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        hub["sessions"].pop(session["session_id"], None)
        _update_queue_metrics(hub)
        if not ws.closed:
            await ws.close()
        LOGGER.info("browser session %s closed", session["session_id"][:8])
    return ws


# =============================================================================
# HUB LIFECYCLE
# =============================================================================

def hub_status(hub):
    sessions = []
    for session in hub["sessions"].values():
        sessions.append({
            "session_id": session["session_id"], "created": session["created"], "remote": session.get("remote"),
            "subscribed": session.get("subscribed"), "filters": session.get("filters"),
            "queue": session["queue"].qsize(), "client": session.get("client"), "subject": session.get("subject"),
            "read_only": session.get("read_only"), "statistics": copy.deepcopy(session["statistics"]),
        })
    return {"sessions": sessions, "count": len(sessions), "pending_changes": len(hub["pending"])}


def broadcast(hub, frame, **kwargs):
    """Fan out one frame to every subscribed session (``subscribed_only=False`` reaches all)."""
    subscribed_only = kwargs.pop("subscribed_only", True)
    for session in list(hub["sessions"].values()):
        if subscribed_only and not session.get("subscribed"):
            continue
        _enqueue(hub, session, frame, **kwargs)


async def start_hub(hub):
    hub["stop_event"] = asyncio.Event()
    hub["flush_task"] = asyncio.create_task(_flush_loop(hub), name="AFC-HubFlush")
    return True


async def stop_hub(hub):
    if hub.get("stop_event") is not None:
        hub["stop_event"].set()
    task = hub.get("flush_task")
    if task is not None:
        await asyncio.gather(task, return_exceptions=True)
    for session in list(hub["sessions"].values()):
        try:
            await session["ws"].close(code=1001, message=b"server shutdown")
        except Exception:
            pass
    if callable(hub.get("unsubscribe")):
        hub["unsubscribe"]()
    return True


def create_hub(context):
    hub = {
        "config": context["config"], "register": context["register"], "metrics": context["metrics"],
        "upstream": context["upstream"], "plants": context["plants"], "router": None,
        "sessions": {}, "pending": {}, "pending_since": {}, "stop_event": None, "flush_task": None,
        "cluster_status": context.get("cluster_status") or {},
        "cluster_writable": context.get("cluster_writable"),
    }
    hub["unsubscribe"] = register_subscribe(context["register"], partial(_on_register_change, hub))
    hub["handler"] = partial(websocket_handler, hub)
    hub["status"] = partial(hub_status, hub)
    hub["start"] = partial(start_hub, hub)
    hub["stop"] = partial(stop_hub, hub)
    hub["broadcast"] = partial(broadcast, hub)
    return hub
