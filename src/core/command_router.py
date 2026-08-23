# -*- coding: utf-8 -*-

# src/core/command_router.py

"""Browser command routing: validation, optimistic state and upstream dispatch.

What it is:
    The action registry of the AFC WebSocket protocol (``afc.ws.v1``).  Every
    browser ``command`` frame is validated here, mapped to a Proxy action or a
    local operation and answered with ``command.accepted`` / ``command.result``
    / ``command.rejected`` - the same vocabulary the Proxy uses.

Why it is needed:
    Operators must see immediate feedback (pending operation, pending state
    change) and a truthful final outcome (CONFIRMED with readback, FAILED,
    stale revision).  Process-state changes require the CAS triple
    (authority_epoch, scope_revision, fingerprint) which only the server holds.

How it works:
    ``create_command_router(context)`` builds a dispatch table of
    ``functools.partial`` handlers.  ``route_command(router, session, frame)``
    validates the envelope, executes the handler and returns the reply
    frames.  Handlers never mutate entities directly except for optimistic
    markers that the ingest path later overwrites with upstream truth.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import copy
import logging
import re
import time
import uuid

from functools import partial

from src.core.event_ingest import (
    ingest_config_mirror, ingest_nodes_reply, ingest_operation_reply, ingest_runtime_status)
from src.core.state_register import (
    register_get, register_get_document, register_get_value, register_history,
    register_list, register_patch, register_put, register_set_document, register_snapshot,
    register_statistics)
from src.library.json_canon import fingerprint
from src.library.metrics import metric_inc, metric_observe, metrics_snapshot


LOGGER = logging.getLogger("afc.commands")

PROTOCOL = "afc.ws.v1"
WRITE_ACTIONS = frozenset(("actuator.write", "state.set", "process.active", "node.state.set", "node.drain",
                           "persist.load", "upstream.reconnect", "settings.set", "plant.reload"))
BOOL_TRUE_TOKENS = frozenset(("1", "true", "on", "yes", "ein", "an"))
BOOL_FALSE_TOKENS = frozenset(("0", "false", "off", "no", "aus"))
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
UUID_PATTERN = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
PASSTHROUGH_ACTIONS = ("runtime.status", "nodes.list", "node.get", "config.get", "config.history",
                       "operation.get", "sites.list", "audit.list", "node.state.set", "node.drain")
PROCESS_STATE_FIELDS = ("mode_id", "value_id", "parameters")


# =============================================================================
# REPLY HELPERS
# =============================================================================

def _rejected(request_id, action, code, message=None, details=None):
    frame = {"protocol": PROTOCOL, "type": "command.rejected", "request_id": request_id,
             "action": action, "code": code, "message": message}
    if details is not None:
        frame["details"] = details
    return [frame]


def _accepted(request_id, action, state, operation_id=None, result=None):
    frames = [{"protocol": PROTOCOL, "type": "command.accepted", "request_id": request_id,
               "action": action, "state": state, "operation_id": operation_id}]
    if result is not None:
        frames.append({"protocol": PROTOCOL, "type": "command.result", "request_id": request_id,
                       "action": action, "result": result})
    return frames


def _upstream_to_frames(request_id, action, result):
    if not isinstance(result, dict):
        return _rejected(request_id, action, "internal_error", "upstream returned no result")
    if result.get("ok") is True:
        return _accepted(request_id, action, result.get("state") or "ACCEPTED",
                         result.get("operation_id"), result.get("reply"))
    return _rejected(request_id, action, result.get("code") or "rejected",
                     result.get("message"), result.get("details"))


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _as_float(value):
    try:
        if isinstance(value, bool):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


# =============================================================================
# ACTUATOR WRITE
# =============================================================================

async def _handle_actuator_write(router, session, request_id, payload):
    action = "actuator.write"
    controller_uuid = str(payload.get("controller_uuid") or "")
    actuator_id = payload.get("actuator_id")
    if not UUID_PATTERN.match(controller_uuid):
        return _rejected(request_id, action, "invalid_payload", "controller_uuid must be a UUID")
    if not _is_int(actuator_id) and not (isinstance(actuator_id, str) and actuator_id.strip()):
        return _rejected(request_id, action, "invalid_payload", "actuator_id is required")
    key = "{}:{}".format(controller_uuid, actuator_id)
    entity = register_get(router["register"], "actuator", key)
    if entity is None:
        return _rejected(request_id, action, "not_found", "actuator is unknown to the register")
    meta = entity.get("meta") or {}
    value = payload.get("value")
    if meta.get("value_kind") == "bool":
        if isinstance(value, str):
            token = value.strip().lower()
            if token in BOOL_TRUE_TOKENS:
                value = True
            elif token in BOOL_FALSE_TOKENS:
                value = False
            else:
                return _rejected(request_id, action, "invalid_payload",
                                 "coil value must be boolean (got {!r})".format(value[:32]))
        elif not isinstance(value, bool):
            numeric = _as_float(value)
            if numeric is None:
                return _rejected(request_id, action, "invalid_payload", "coil value must be boolean")
            value = numeric > 0.5
    else:
        numeric = _as_float(value)
        if numeric is None:
            return _rejected(request_id, action, "invalid_payload", "register value must be numeric")
        low = _as_float(meta.get("eng_min"))
        high = _as_float(meta.get("eng_max"))
        if low is not None and high is not None and not (min(low, high) <= numeric <= max(low, high)):
            return _rejected(request_id, action, "invalid_payload",
                             "value {} outside engineering range {}..{}".format(numeric, low, high))
        value = numeric
    upstream_payload = {"controller_uuid": controller_uuid, "actuator_id": actuator_id, "value": value,
                        "idempotent": bool(payload.get("idempotent", False)),
                        "device_command_id_supported": False}
    idempotency_key = str(payload.get("idempotency_key") or "afc:{}:{}".format(session.get("session_id", "s")[:8], uuid.uuid4().hex[:12]))
    result = await router["upstream"]["send_command"](
        "actuator.request", upstream_payload, request_id=request_id,
        idempotency_key=idempotency_key, principal={"subject": session.get("subject") or "afc-browser"})
    if result.get("ok") and result.get("operation_id"):
        operation_id = str(result["operation_id"])
        now = time.time()
        existing = register_get_value(router["register"], "operation", operation_id) or {}
        merged = dict(existing)
        merged.update({
            "operation_id": operation_id,
            "state": existing.get("state") or result.get("state") or "ROUTED",
            "action": "actuator.request", "controller_uuid": controller_uuid,
            "actuator_id": actuator_id, "requested_value": value,
            "request_id": request_id, "session_id": session.get("session_id"),
            "created_ts": existing.get("created_ts") or now,
            "updated_ts": existing.get("updated_ts") or now,
            "label": entity["value"].get("label") if isinstance(entity.get("value"), dict) else key,
        })
        register_put(router["register"], "operation", operation_id, merged)
        if not existing.get("terminal_state"):
            register_patch(router["register"], "actuator", key, {
                "pending_operation_id": operation_id, "pending_value": value, "pending_ts": now})
    metric_inc(router["metrics"], "commands_total", action=action,
               outcome="ok" if result.get("ok") else str(result.get("code") or "error"))
    return _upstream_to_frames(request_id, action, result)


# =============================================================================
# PROCESS STATE CHANGES (config.propose with CAS)
# =============================================================================

def _state_scope(router, state_value):
    scope = state_value.get("scope")
    if scope:
        return scope
    owner = state_value.get("owner_node_id")
    if owner:
        return "node:{}".format(owner)
    configs = register_list(router["register"], "config")
    node_scopes = [entity["key"] for entity in configs if str(entity["key"]).startswith("node:")]
    return node_scopes[0] if len(node_scopes) == 1 else None


def _build_state_operations(state_id, current, patch):
    operations = []
    if "mode_id" in patch:
        operations.append({"op": "replace_field", "section": "process_states",
                           "entity_key": "state:{}".format(state_id),
                           "json_pointer": "/payload/mode_id", "value": int(patch["mode_id"]),
                           "expected_value_hash": fingerprint(current.get("mode_id"))})
    if "value_id" in patch:
        operations.append({"op": "replace_field", "section": "process_states",
                           "entity_key": "state:{}".format(state_id),
                           "json_pointer": "/payload/value_id", "value": int(patch["value_id"]),
                           "expected_value_hash": fingerprint(current.get("value_id"))})
    for name, value in (patch.get("parameters") or {}).items():
        previous = (current.get("parameters") or {}).get(name)
        operation = {"op": "replace_field", "section": "process_states",
                     "entity_key": "state:{}".format(state_id),
                     "json_pointer": "/payload/parameters/{}".format(name), "value": value}
        if previous is not None:
            operation["expected_value_hash"] = fingerprint(previous)
        operations.append(operation)
    return operations


async def _handle_state_set(router, session, request_id, payload):
    action = "state.set"
    state_id = payload.get("state_id")
    if not _is_int(state_id):
        return _rejected(request_id, action, "invalid_payload", "state_id must be an integer")
    entity = register_get(router["register"], "state", state_id)
    if entity is None or not isinstance(entity.get("value"), dict):
        return _rejected(request_id, action, "not_found", "process state is unknown")
    current = entity["value"]
    patch = {}
    if "mode_id" in payload:
        if not _is_int(payload["mode_id"]) or payload["mode_id"] not in (1, 2, 3):
            return _rejected(request_id, action, "invalid_payload", "mode_id must be 1, 2 or 3")
        patch["mode_id"] = payload["mode_id"]
    if "value_id" in payload:
        if not _is_int(payload["value_id"]) or payload["value_id"] not in (1, 2, 3, 4):
            return _rejected(request_id, action, "invalid_payload", "value_id must be 1..4")
        patch["value_id"] = payload["value_id"]
    if "parameters" in payload:
        parameters = payload.get("parameters")
        if not isinstance(parameters, dict) or not parameters:
            return _rejected(request_id, action, "invalid_payload", "parameters must be a non-empty object")
        clean = {}
        for name, value in parameters.items():
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$", str(name)):
                return _rejected(request_id, action, "invalid_payload", "invalid parameter name " + str(name))
            if isinstance(value, (dict, list)):
                return _rejected(request_id, action, "invalid_payload", "parameter values must be scalars")
            clean[str(name)] = value
        patch["parameters"] = clean
    if not patch:
        return _rejected(request_id, action, "invalid_payload", "nothing to change")
    scope = _state_scope(router, current)
    if not scope:
        return _rejected(request_id, action, "not_ready", "scope of the process state is unknown")
    config_entity = register_get_value(router["register"], "config", scope)
    if not config_entity or config_entity.get("scope_revision") is None:
        refreshed = await router["upstream"]["refresh_scope"](scope)
        config_entity = register_get_value(router["register"], "config", scope)
        if not refreshed.get("ok") or not config_entity:
            return _rejected(request_id, action, "not_ready", "configuration mirror for {} unavailable".format(scope))
    if config_entity.get("stale"):
        await router["upstream"]["refresh_scope"](scope)
        config_entity = register_get_value(router["register"], "config", scope) or config_entity
    target_node = scope.partition(":")[2]
    upstream_payload = {
        "target_node_id": target_node,
        "operation": "scope_operations",
        "operation_format": "config_scope_operations_v1",
        "scope": scope,
        "base_authority_epoch": int(config_entity.get("authority_epoch") or 0),
        "base_scope_revision": int(config_entity.get("scope_revision") or 0),
        "base_scope_fingerprint": str(config_entity.get("fingerprint") or ""),
        "operations": _build_state_operations(state_id, current, patch),
        "reason": str(payload.get("reason") or "AFC state change by {}".format(session.get("subject") or "operator"))[:2048],
    }
    result = await router["upstream"]["send_command"](
        "config.propose", upstream_payload, request_id=request_id,
        idempotency_key="afc:state:{}:{}".format(state_id, uuid.uuid4().hex[:12]),
        principal={"subject": session.get("subject") or "afc-browser"})
    if result.get("ok"):
        register_patch(router["register"], "state", state_id, {
            "pending": {"patch": patch, "operation_id": result.get("operation_id"),
                        "request_id": request_id, "ts": time.time()}})
        router["pending_states"][str(result.get("operation_id"))] = {"state_id": state_id, "scope": scope}
    metric_inc(router["metrics"], "commands_total", action=action,
               outcome="ok" if result.get("ok") else str(result.get("code") or "error"))
    frames = _upstream_to_frames(request_id, action, result)
    if result.get("ok"):
        frames[0]["scope"] = scope
        frames[0]["operations"] = len(upstream_payload["operations"])
    return frames


async def _handle_process_active(router, session, request_id, payload):
    action = "process.active"
    p_id = payload.get("p_id")
    if not _is_int(p_id):
        return _rejected(request_id, action, "invalid_payload", "p_id must be an integer")
    active = bool(payload.get("active", True))
    state_type = str(payload.get("state_type") or "")
    frames = []
    targets = [entity for entity in register_list(router["register"], "state")
               if isinstance(entity.get("value"), dict) and entity["value"].get("p_id") == p_id
               and (not state_type or entity["value"].get("state_type") == state_type)]
    if not targets:
        return _rejected(request_id, action, "not_found", "no process state for p_id {}".format(p_id))
    for index, entity in enumerate(targets):
        sub_request = "{}-{}".format(request_id, index)
        frames.extend(await _handle_state_set(router, session, sub_request, {
            "state_id": entity["value"]["state_id"], "value_id": 1 if active else 2}))
    summary = {"protocol": PROTOCOL, "type": "command.accepted", "request_id": request_id,
               "action": action, "state": "RELAYED", "operation_id": None,
               "states": [entity["value"]["state_id"] for entity in targets]}
    return [summary] + frames


# =============================================================================
# PASSTHROUGH AND LOCAL ACTIONS
# =============================================================================

async def _handle_passthrough(router, session, request_id, payload, action):
    result = await router["upstream"]["send_command"](
        action, copy.deepcopy(payload), request_id=request_id,
        principal={"subject": session.get("subject") or "afc-browser"})
    reply = result.get("reply") if result.get("ok") else None
    if isinstance(reply, dict):
        if action == "nodes.list":
            ingest_nodes_reply(router["ingest_context"], reply)
        elif action == "runtime.status":
            ingest_runtime_status(router["ingest_context"], reply)
        elif action == "operation.get":
            ingest_operation_reply(router["ingest_context"], reply)
        elif action == "config.get" and isinstance(reply.get("mirror"), dict):
            ingest_config_mirror(router["ingest_context"], reply["mirror"], origin="command")
    metric_inc(router["metrics"], "commands_total", action=action,
               outcome="ok" if result.get("ok") else str(result.get("code") or "error"))
    return _upstream_to_frames(request_id, action, result)


async def _handle_history(router, session, request_id, payload):
    action = "history.get"
    identifiers = payload.get("ids") or ([payload.get("id")] if payload.get("id") else [])
    if not identifiers or not all(isinstance(item, str) for item in identifiers):
        return _rejected(request_id, action, "invalid_payload", "ids must be a list of entity ids")
    limit = payload.get("limit", 2000)
    if not _is_int(limit) or limit < 1 or limit > 20000:
        limit = 2000
    series = {}
    for identifier in identifiers[:64]:
        series[identifier] = register_history(router["register"], identifier,
                                              since=payload.get("since"), until=payload.get("until"),
                                              limit=limit)
    return _accepted(request_id, action, "COMPLETED", None, {"ok": True, "series": series, "ts": time.time()})


async def _handle_snapshot(router, session, request_id, payload):
    kinds = payload.get("kinds")
    snapshot = register_snapshot(router["register"], kinds=kinds if isinstance(kinds, list) else None)
    return _accepted(request_id, "snapshot.get", "COMPLETED", None, {"ok": True, "snapshot": snapshot})


async def _handle_document(router, session, request_id, payload):
    name = str(payload.get("name") or "")
    document = register_get_document(router["register"], name)
    if document is None:
        return _rejected(request_id, "document.get", "not_found", "unknown document " + name)
    return _accepted(request_id, "document.get", "COMPLETED", None, {"ok": True, "document": document})


async def _handle_plant_list(router, session, request_id, payload):
    plants = router["plants"]["list"]()
    return _accepted(request_id, "plant.list", "COMPLETED", None, {"ok": True, "plants": plants})


async def _handle_plant_get(router, session, request_id, payload):
    plant_id = str(payload.get("plant_id") or "")
    plant = router["plants"]["get"](plant_id)
    if plant is None:
        return _rejected(request_id, "plant.get", "not_found", "unknown plant " + plant_id)
    return _accepted(request_id, "plant.get", "COMPLETED", None, {"ok": True, "plant": plant})


async def _handle_plant_reload(router, session, request_id, payload):
    result = router["plants"]["reload"]()
    return _accepted(request_id, "plant.reload", "COMPLETED", None, {"ok": True, "plants": result})


async def _handle_persist(router, session, request_id, payload, mode):
    persistence = router.get("persistence")
    if persistence is None:
        return _rejected(request_id, "persist." + mode, "not_ready", "persistence is disabled")
    if mode == "save":
        outcome = persistence["save"](reason="command")
    else:
        outcome = persistence["load"]()
    return _accepted(request_id, "persist." + mode, "COMPLETED", None, outcome)


async def _handle_upstream_status(router, session, request_id, payload):
    status = router["upstream"]["status"]()
    return _accepted(request_id, "upstream.status", "COMPLETED", None, {"ok": True, "upstream": status})


async def _handle_upstream_reconnect(router, session, request_id, payload):
    upstream = router["upstream"]
    await upstream["stop"]()
    await upstream["start"]()
    return _accepted(request_id, "upstream.reconnect", "COMPLETED", None, {"ok": True})


async def _handle_alarm_ack(router, session, request_id, payload):
    alarm_id = str(payload.get("alarm_id") or "")
    if not alarm_id:
        return _rejected(request_id, "alarm.ack", "invalid_payload", "alarm_id is required")
    now = time.time()
    register_patch(router["register"], "alarm", alarm_id, {
        "alarm_id": alarm_id, "acked": True, "acked_by": session.get("subject") or session.get("session_id"),
        "acked_ts": now, "plant_id": payload.get("plant_id")})
    return _accepted(request_id, "alarm.ack", "COMPLETED", None, {"ok": True, "alarm_id": alarm_id, "ts": now})


async def _handle_alarm_state(router, session, request_id, payload):
    """Browsers publish evaluated alarm states so all clients share them."""
    alarm_id = str(payload.get("alarm_id") or "")
    if not alarm_id:
        return _rejected(request_id, "alarm.state", "invalid_payload", "alarm_id is required")
    existing = register_get_value(router["register"], "alarm", alarm_id) or {}
    value = dict(existing)
    active = bool(payload.get("active"))
    value.update({
        "alarm_id": alarm_id, "plant_id": payload.get("plant_id"), "active": active,
        "severity": str(payload.get("severity") or existing.get("severity") or "warn"),
        "message": str(payload.get("message") or existing.get("message") or alarm_id),
        "value": payload.get("value"), "register_id": payload.get("register_id"),
        "latching": bool(payload.get("latching", existing.get("latching", False))),
        "ack_required": bool(payload.get("ack_required", existing.get("ack_required", False))),
        "ts": time.time(),
    })
    if active and not existing.get("active"):
        value["raised_ts"] = time.time()
        value["acked"] = False
        value["count"] = int(existing.get("count") or 0) + 1
    if not active and existing.get("active"):
        value["cleared_ts"] = time.time()
    register_put(router["register"], "alarm", alarm_id, value)
    return _accepted(request_id, "alarm.state", "COMPLETED", None, {"ok": True})


async def _handle_settings_get(router, session, request_id, payload):
    document = register_get_document(router["register"], "settings")
    return _accepted(request_id, "settings.get", "COMPLETED", None,
                     {"ok": True, "settings": (document or {}).get("document") or {}})


async def _handle_settings_set(router, session, request_id, payload):
    settings = payload.get("settings")
    if not isinstance(settings, dict):
        return _rejected(request_id, "settings.set", "invalid_payload", "settings must be an object")
    document = register_get_document(router["register"], "settings")
    merged = dict((document or {}).get("document") or {})
    merged.update(copy.deepcopy(settings))
    register_set_document(router["register"], "settings", merged, meta={"updated_by": session.get("subject")})
    return _accepted(request_id, "settings.set", "COMPLETED", None, {"ok": True, "settings": merged})


async def _handle_metrics_get(router, session, request_id, payload):
    return _accepted(request_id, "metrics.get", "COMPLETED", None, {
        "ok": True, "metrics": metrics_snapshot(router["metrics"]),
        "register": register_statistics(router["register"]),
        "hub": router["hub_status"]() if callable(router.get("hub_status")) else {},
        "upstream": router["upstream"]["status"](),
    })


async def _handle_client_metrics(router, session, request_id, payload):
    """Browser-reported latencies close the end-to-end measurement loop."""
    metrics = router["metrics"]
    render = _as_float(payload.get("render_latency_ms"))
    if render is not None and render >= 0:
        metric_observe(metrics, "ws_client_render_latency_seconds", render / 1000.0)
    roundtrip = _as_float(payload.get("roundtrip_ms"))
    if roundtrip is not None and roundtrip >= 0:
        metric_observe(metrics, "ws_client_roundtrip_seconds", roundtrip / 1000.0)
    e2e = _as_float(payload.get("sensor_e2e_ms"))
    if e2e is not None and e2e >= 0:
        metric_observe(metrics, "e2e_sensor_latency_seconds", e2e / 1000.0)
    applied = payload.get("applied_entities")
    if _is_int(applied):
        metric_inc(metrics, "ws_client_applied_entities_total", applied)
    return _accepted(request_id, "client.metrics", "COMPLETED", None, {"ok": True})


async def _handle_ping(router, session, request_id, payload):
    return _accepted(request_id, "ping", "COMPLETED", None,
                     {"ok": True, "server_ts": time.time(), "client_ts": payload.get("client_ts")})


# =============================================================================
# ROUTER
# =============================================================================

def create_command_router(context):
    router = {
        "register": context["register"], "upstream": context["upstream"], "metrics": context["metrics"],
        "plants": context["plants"], "persistence": context.get("persistence"),
        "ingest_context": context["upstream"]["ingest_context"], "hub_status": context.get("hub_status"),
        "cluster_writable": context.get("cluster_writable"),
        "pending_states": {},
    }
    handlers = {
        "actuator.write": partial(_handle_actuator_write, router),
        "state.set": partial(_handle_state_set, router),
        "process.active": partial(_handle_process_active, router),
        "history.get": partial(_handle_history, router),
        "snapshot.get": partial(_handle_snapshot, router),
        "document.get": partial(_handle_document, router),
        "plant.list": partial(_handle_plant_list, router),
        "plant.get": partial(_handle_plant_get, router),
        "plant.reload": partial(_handle_plant_reload, router),
        "persist.save": partial(_handle_persist, router, mode="save"),
        "persist.load": partial(_handle_persist, router, mode="load"),
        "upstream.status": partial(_handle_upstream_status, router),
        "upstream.reconnect": partial(_handle_upstream_reconnect, router),
        "alarm.ack": partial(_handle_alarm_ack, router),
        "alarm.state": partial(_handle_alarm_state, router),
        "settings.get": partial(_handle_settings_get, router),
        "settings.set": partial(_handle_settings_set, router),
        "metrics.get": partial(_handle_metrics_get, router),
        "client.metrics": partial(_handle_client_metrics, router),
        "ping": partial(_handle_ping, router),
    }
    for action in PASSTHROUGH_ACTIONS:
        handlers[action] = partial(_handle_passthrough, router, action=action)
    router["handlers"] = handlers
    return router


def list_actions(router):
    return sorted(router["handlers"].keys())


async def route_command(router, session, frame):
    """Validate one ``command`` frame and return the reply frames."""
    request_id = frame.get("request_id")
    action = frame.get("action")
    if not isinstance(request_id, str) or not REQUEST_ID_PATTERN.match(request_id):
        return _rejected(str(request_id)[:128] if request_id else None, action, "invalid_payload", "request_id is invalid")
    if not isinstance(action, str) or action not in router["handlers"]:
        return _rejected(request_id, action, "invalid_payload", "unknown action " + str(action))
    payload = frame.get("payload")
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        return _rejected(request_id, action, "invalid_payload", "payload must be an object")
    if action in WRITE_ACTIONS:
        if session.get("read_only"):
            return _rejected(request_id, action, "authorization_denied", "session is read-only")
        writable = router.get("cluster_writable")
        if callable(writable) and not writable():
            return _rejected(request_id, action, "standby_read_only",
                             "this instance is a standby replica; use the active instance for writes")
    started = time.monotonic()
    try:
        frames = await router["handlers"][action](session, request_id, payload)
    except Exception as exc:
        LOGGER.exception("command %s failed", action)
        frames = _rejected(request_id, action, "internal_error", str(exc))
    metric_observe(router["metrics"], "command_handler_seconds", time.monotonic() - started, action=action)
    return frames
