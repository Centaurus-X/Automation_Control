# -*- coding: utf-8 -*-

# src/core/event_ingest.py

"""Normalisation of control-plane envelopes and configuration into the register.

What it is:
    The only place that knows how ``automation.control.v1`` event payloads,
    Proxy reply objects and configuration mirrors map onto register entities.
    Both upstream adapters (Proxy and simulator) hand their envelopes to
    ``ingest_envelope``; configuration documents go through ``seed_entities``.

Why it is needed:
    The HMI must derive actuator state from operation results, scale raw
    sensor values with the configured profiles and keep nodes, operations,
    proposals and configuration revisions consistent - independent of which
    transport delivered the data.

How it works:
    Every function receives the ``context`` dictionary (register + entity
    model + statistics) and performs ``register_put``/``register_patch``
    calls.  Unknown event types are stored generically under ``event:<type>``
    so nothing is silently lost when the control plane grows.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import copy
import datetime
import time

from src.adapter.v9_config_adapter import scale_raw_value
from src.core.state_register import (
    register_get, register_get_value, register_patch, register_put,
    register_set_document)


# =============================================================================
# CONSTANTS
# =============================================================================

TERMINAL_OPERATION_STATES = frozenset((
    "CONFIRMED", "WRITE_UNVERIFIED", "FAILED", "REJECTED", "UNCERTAIN", "CANCELLED"))
NODE_EVENT_TYPES = ("node.heartbeat", "node.registration", "node.admission", "node.desired_state")


# =============================================================================
# HELP FUNCTIONS
# =============================================================================

def _is_dict(value):
    return isinstance(value, dict)


def parse_iso(text, default=None):
    """Parse ISO-8601 (``Z`` or offset) into epoch seconds."""
    if not text:
        return default
    try:
        value = str(text).strip()
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        if " " in value and "T" not in value:
            value = value.replace(" ", "T", 1)
        parsed = datetime.datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=datetime.timezone.utc)
        return parsed.timestamp()
    except (ValueError, TypeError):
        return default


def _sensor_label(entry):
    alias = entry.get("alias")
    if alias:
        return str(alias)
    group = entry.get("sensor_group") or ""
    return "{} S{}".format(entry.get("controller_key") or "", entry.get("sensor_id")).strip() + \
        (" ({})".format(group) if group else "")


def _actuator_label(entry):
    alias = entry.get("alias")
    if alias:
        return str(alias)
    group = entry.get("actuator_group") or ""
    return "{} A{}".format(entry.get("controller_key") or "", entry.get("actuator_id")).strip() + \
        (" ({})".format(group) if group else "")


def _engineering(entry, raw):
    if raw is None:
        return None
    if entry.get("value_kind") == "bool":
        try:
            return 1 if float(raw) > 0.5 else 0
        except (TypeError, ValueError):
            return 1 if raw else 0
    if entry.get("raw_max") is not None:
        return round(float(scale_raw_value(entry, raw)), 4)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return raw


# =============================================================================
# ENTITY SEEDING FROM CONFIGURATION
# =============================================================================

def _entity_meta(entry, fields):
    return {field: copy.deepcopy(entry.get(field)) for field in fields if field in entry}


def seed_entities(context, model, **kwargs):
    """Create/refresh register entities from an ``afc.entities.v1`` model."""
    register = context["register"]
    origin = kwargs.get("origin") or "config"
    counts = {"controllers": 0, "sensors": 0, "actuators": 0, "states": 0, "processes": 0, "nodes": 0}
    controllers = model.get("controllers") or {}
    for node_id, node in (model.get("nodes") or {}).items():
        existing = register_get_value(register, "node", node_id) or {}
        value = dict(existing)
        value.update({
            "node_id": node_id, "site_id": node.get("site_id"), "node_role": node.get("node_role"),
            "enabled": node.get("enabled", True) is not False,
            "description": node.get("description") or "",
            "controller_uuids": sorted(uuid for uuid, ctrl in controllers.items() if ctrl.get("node_id") == node_id),
        })
        value.setdefault("online", None)
        value.setdefault("observed_state", None)
        register_put(register, "node", node_id, value, meta={"origin": origin})
        counts["nodes"] += 1
    for controller_uuid, controller in controllers.items():
        existing = register_get_value(register, "controller", controller_uuid) or {}
        value = dict(existing)
        value.update({key: copy.deepcopy(val) for key, val in controller.items()})
        value.setdefault("connection", "unknown")
        register_put(register, "controller", controller_uuid, value, meta={"origin": origin})
        counts["controllers"] += 1
    for key, sensor in (model.get("sensors") or {}).items():
        controller = controllers.get(sensor["controller_uuid"]) or {}
        entry = dict(sensor)
        entry["controller_key"] = controller.get("controller_key") or sensor.get("controller_key") or ""
        entry["node_id"] = sensor.get("node_id") or controller.get("node_id")
        existing = register_get_value(register, "sensor", key) or {}
        value = {
            "controller_uuid": sensor["controller_uuid"], "sensor_id": sensor["sensor_id"],
            "controller_id": sensor.get("controller_id"), "node_id": entry["node_id"],
            "label": _sensor_label(entry), "unit": sensor.get("unit") or "",
            "raw": existing.get("raw"), "value": existing.get("value"),
            "quality": existing.get("quality") or "unknown", "ts": existing.get("ts"),
            "sequence": existing.get("sequence"),
        }
        meta = _entity_meta(entry, ("sensor_group", "profile_id", "profile_name", "function_type",
                                    "address", "bus_type", "eng_min", "eng_max", "raw_min", "raw_max",
                                    "value_kind", "enabled", "sensor_type", "alias", "controller_key",
                                    "local_controller_id", "site_id"))
        meta["origin"] = origin
        register_put(register, "sensor", key, value, meta=meta, history=False)
        counts["sensors"] += 1
    for key, actuator in (model.get("actuators") or {}).items():
        controller = controllers.get(actuator["controller_uuid"]) or {}
        entry = dict(actuator)
        entry["controller_key"] = controller.get("controller_key") or ""
        entry["node_id"] = actuator.get("node_id") or controller.get("node_id")
        existing = register_get_value(register, "actuator", key) or {}
        value = {
            "controller_uuid": actuator["controller_uuid"], "actuator_id": actuator["actuator_id"],
            "controller_id": actuator.get("controller_id"), "node_id": entry["node_id"],
            "label": _actuator_label(entry), "unit": actuator.get("unit") or "",
            "command_value": existing.get("command_value"), "readback": existing.get("readback"),
            "value": existing.get("value"), "success": existing.get("success"),
            "quality": existing.get("quality") or "unknown",
            "last_operation_id": existing.get("last_operation_id"), "ts": existing.get("ts"),
            "pending_operation_id": existing.get("pending_operation_id"),
        }
        meta = _entity_meta(entry, ("actuator_group", "profile_id", "profile_name", "function_type",
                                    "address", "bus_type", "eng_min", "eng_max", "raw_min", "raw_max",
                                    "value_kind", "enabled", "actuator_type", "alias", "controller_key",
                                    "local_controller_id", "site_id"))
        meta["origin"] = origin
        register_put(register, "actuator", key, value, meta=meta, history=False)
        counts["actuators"] += 1
    for p_id, process in (model.get("processes") or {}).items():
        register_put(register, "process", p_id, copy.deepcopy(process), meta={"origin": origin})
        counts["processes"] += 1
    for state_id, state in (model.get("process_states") or {}).items():
        existing = register_get_value(register, "state", state_id) or {}
        value = copy.deepcopy(state)
        value["mode"] = (model.get("process_modes") or {}).get(state["mode_id"], str(state["mode_id"]))
        value["state_value"] = (model.get("process_values") or {}).get(state["value_id"], str(state["value_id"]))
        value["active"] = state["value_id"] == 1
        value["process_name"] = (model.get("processes") or {}).get(state.get("p_id"), {}).get("process_name", "")
        value["scope"] = "node:{}".format(state.get("owner_node_id") or "") if state.get("owner_node_id") else existing.get("scope")
        value["pending"] = existing.get("pending")
        register_put(register, "state", state_id, value, meta={"origin": origin})
        counts["states"] += 1
    register_set_document(register, "entities", {
        "process_modes": model.get("process_modes") or {},
        "process_values": model.get("process_values") or {},
        "scaling_profiles": model.get("scaling_profiles") or {},
        "state_types": model.get("state_types") or {},
        "sensor_types": model.get("sensor_types") or {},
        "actuator_types": model.get("actuator_types") or {},
        "rules": model.get("rules") or [],
        "timers": model.get("timers") or [],
        "filters": model.get("filters") or [],
        "controller_id_map": model.get("controller_id_map") or {},
        "source": model.get("source") or {},
    }, meta={"origin": origin, "counts": counts})
    context["statistics"]["seeded"] = counts
    return counts


# =============================================================================
# CONFIGURATION MIRRORS
# =============================================================================

def ingest_config_mirror(context, mirror, **kwargs):
    """Store a ``config.get`` mirror: entity ``config:<scope>`` + document."""
    if not _is_dict(mirror) or not mirror.get("scope"):
        return None
    register = context["register"]
    scope = str(mirror["scope"])
    snapshot = mirror.get("snapshot") if _is_dict(mirror.get("snapshot")) else {}
    document = snapshot.get("config") if _is_dict(snapshot.get("config")) else None
    value = {
        "scope": scope, "scope_kind": mirror.get("scope_kind"),
        "owner_node_id": mirror.get("owner_node_id"), "source_node_id": mirror.get("source_node_id"),
        "authority_epoch": mirror.get("authority_epoch"), "scope_revision": mirror.get("scope_revision"),
        "execution_epoch": mirror.get("execution_epoch"), "fingerprint": mirror.get("fingerprint"),
        "contracts_version": mirror.get("contracts_version"),
        "updated_at": mirror.get("updated_at"), "has_document": document is not None,
        "sections": {key: len(val) for key, val in document.items() if isinstance(val, list)} if document else {},
        "origin": kwargs.get("origin") or "upstream",
    }
    register_put(register, "config", scope, value, meta={"origin": kwargs.get("origin") or "upstream"})
    if document is not None:
        register_set_document(register, "config:" + scope, document, meta={
            "scope": scope, "scope_revision": mirror.get("scope_revision"),
            "fingerprint": mirror.get("fingerprint"), "authority_epoch": mirror.get("authority_epoch")})
    return value


# =============================================================================
# EVENT INGEST
# =============================================================================

def _sensor_entry(context, controller_uuid, sensor_id):
    model = context.get("entity_model") or {}
    return (model.get("sensors") or {}).get("{}:{}".format(controller_uuid, sensor_id))


def _actuator_entry(context, controller_uuid, actuator_id):
    model = context.get("entity_model") or {}
    return (model.get("actuators") or {}).get("{}:{}".format(controller_uuid, actuator_id))


def _ingest_sensor_value(context, envelope, payload, timestamp):
    register = context["register"]
    controller_uuid = str(payload.get("controller_uuid") or "")
    sensor_id = payload.get("sensor_id")
    if not controller_uuid or sensor_id is None:
        return None
    key = "{}:{}".format(controller_uuid, sensor_id)
    entry = _sensor_entry(context, controller_uuid, sensor_id) or {}
    raw = payload.get("value")
    quality = str(payload.get("quality") or ("good" if raw is not None else "unavailable"))
    existing = register_get(register, "sensor", key)
    value = dict(existing["value"]) if existing and _is_dict(existing["value"]) else {
        "controller_uuid": controller_uuid, "sensor_id": sensor_id,
        "controller_id": entry.get("controller_id"), "node_id": payload.get("source_node_id"),
        "label": _sensor_label(dict(entry, controller_key=entry.get("controller_key", ""))) if entry else "{} S{}".format(controller_uuid[:8], sensor_id),
        "unit": entry.get("unit") or "",
    }
    value.update({
        "raw": raw,
        "value": _engineering(entry, raw) if entry else (raw if raw is None or isinstance(raw, (int, float)) else raw),
        "quality": quality,
        "ts": timestamp,
        "sequence": (envelope.get("extensions") or {}).get("live_sequence") or (envelope.get("extensions") or {}).get("replay_sequence"),
        "source_node_id": payload.get("source_node_id"),
        "config_revision": envelope.get("config_revision"),
    })
    meta = {}
    if not existing:
        meta = {"origin": "event", "unit": entry.get("unit"), "eng_min": entry.get("eng_min"),
                "eng_max": entry.get("eng_max"), "value_kind": entry.get("value_kind") or "number"}
    register_put(register, "sensor", key, value, meta=meta, ts=timestamp,
                 history=quality == "good")
    return key


def _ingest_operation(context, envelope, payload, timestamp, event_type):
    register = context["register"]
    operation_id = str(payload.get("operation_id") or "")
    if not operation_id:
        return None
    existing = register_get_value(register, "operation", operation_id) or {}
    value = dict(existing)
    value.setdefault("operation_id", operation_id)
    value.setdefault("created_ts", timestamp)
    value.setdefault("action", "actuator.request")
    value["updated_ts"] = timestamp
    value["correlation_id"] = envelope.get("correlation_id") or value.get("correlation_id")
    value["principal"] = (envelope.get("principal") or {}).get("subject") if _is_dict(envelope.get("principal")) else value.get("principal")
    if event_type == "operation.accepted":
        value["state"] = str(payload.get("state") or "ROUTED")
        value["owner_node_id"] = payload.get("owner_node_id") or value.get("owner_node_id")
        value["duplicate"] = bool(payload.get("duplicate"))
    elif event_type == "operation.result":
        terminal = str(payload.get("terminal_state") or "FAILED").upper()
        value["state"] = terminal
        value["terminal_state"] = terminal
        value["result"] = copy.deepcopy(payload.get("result")) if _is_dict(payload.get("result")) else {}
        _apply_actuator_result(context, value, timestamp)
    else:
        value["state"] = str(payload.get("state") or value.get("state") or "UNKNOWN")
        value["detail"] = copy.deepcopy(payload)
    register_put(register, "operation", operation_id, value, ts=timestamp)
    return operation_id


def _apply_actuator_result(context, operation, timestamp):
    """Derive the actuator entity from a terminal operation result."""
    register = context["register"]
    result = operation.get("result") or {}
    controller_uuid = str(result.get("controller_uuid") or operation.get("controller_uuid") or "")
    actuator_id = result.get("actuator_id")
    if actuator_id is None:
        actuator_id = operation.get("actuator_id")
    if not controller_uuid or actuator_id is None:
        return
    key = "{}:{}".format(controller_uuid, actuator_id)
    entry = _actuator_entry(context, controller_uuid, actuator_id) or {}
    existing = register_get_value(register, "actuator", key) or {
        "controller_uuid": controller_uuid, "actuator_id": actuator_id,
        "label": _actuator_label(dict(entry, controller_key=entry.get("controller_key", ""))) if entry else "{} A{}".format(controller_uuid[:8], actuator_id),
        "unit": entry.get("unit") or "",
    }
    value = dict(existing)
    readback = result.get("readback")
    verified = bool(result.get("readback_verified")) and bool(result.get("success"))
    command_value = result.get("command_value")
    effective = readback if readback is not None else command_value
    value.update({
        "command_value": command_value,
        "readback": readback,
        "raw": effective,
        "value": _engineering(entry, effective) if entry else effective,
        "success": bool(result.get("success")),
        "quality": "good" if verified else "failed",
        "last_operation_id": operation.get("operation_id"),
        "terminal_state": operation.get("state"),
        "pending_operation_id": None if value.get("pending_operation_id") == operation.get("operation_id") else value.get("pending_operation_id"),
        "ts": timestamp,
        "code": result.get("code"),
    })
    register_put(register, "actuator", key, value, ts=timestamp, history=verified)


def _ingest_actuator_state(context, envelope, payload, timestamp):
    """AFC extension event ``actuator.state``: a readback/state stream for actuators.

    The current Proxy contract only reports actuator values through operation
    results.  Runtimes (or the simulator) that publish periodic actuator
    readbacks use this event; it never creates operations and never overrides
    a pending write.
    """
    register = context["register"]
    controller_uuid = str(payload.get("controller_uuid") or "")
    actuator_id = payload.get("actuator_id")
    if not controller_uuid or actuator_id is None:
        return None
    key = "{}:{}".format(controller_uuid, actuator_id)
    entry = _actuator_entry(context, controller_uuid, actuator_id) or {}
    existing = register_get_value(register, "actuator", key) or {
        "controller_uuid": controller_uuid, "actuator_id": actuator_id,
        "label": _actuator_label(dict(entry, controller_key=entry.get("controller_key", ""))) if entry else "{} A{}".format(controller_uuid[:8], actuator_id),
        "unit": entry.get("unit") or "",
    }
    if existing.get("pending_operation_id"):
        return key
    raw = payload.get("value")
    value = dict(existing)
    value.update({
        "raw": raw,
        "readback": raw,
        "command_value": existing.get("command_value") if existing.get("command_value") is not None else raw,
        "value": _engineering(entry, raw) if entry else raw,
        "quality": str(payload.get("quality") or "good"),
        "state_source": payload.get("source") or "readback",
        "ts": timestamp,
    })
    register_put(register, "actuator", key, value, ts=timestamp, history=raw is not None)
    return key


def _ingest_node_event(context, envelope, payload, timestamp, event_type):
    register = context["register"]
    node_id = str(payload.get("node_id") or "")
    if not node_id:
        return None
    patch = {"node_id": node_id, "last_event": event_type, "last_seen_ts": timestamp, "online": True}
    if event_type == "node.heartbeat":
        patch["observed_state"] = payload.get("observed_state")
    elif event_type == "node.registration":
        patch["registration_accepted"] = bool(payload.get("accepted"))
        patch["registration_code"] = payload.get("code")
    elif event_type == "node.admission":
        patch["admission_state"] = payload.get("decision")
    elif event_type == "node.desired_state":
        patch["desired_state"] = payload.get("desired_state")
    register_patch(register, "node", node_id, patch, ts=timestamp)
    return node_id


def _ingest_proposal_result(context, envelope, payload, timestamp):
    register = context["register"]
    proposal_id = str(payload.get("proposal_id") or payload.get("operation_id") or envelope.get("message_id"))
    value = {
        "proposal_id": proposal_id, "operation_id": payload.get("operation_id"),
        "node_id": payload.get("node_id"), "scope": payload.get("scope"),
        "accepted": bool(payload.get("accepted")), "code": payload.get("code"),
        "authority_epoch": payload.get("authority_epoch"), "scope_revision": payload.get("scope_revision"),
        "fingerprint": payload.get("fingerprint"), "ts": timestamp,
        "correlation_id": envelope.get("correlation_id"),
        "result": copy.deepcopy(payload.get("result")) if _is_dict(payload.get("result")) else None,
    }
    register_put(register, "proposal", proposal_id, value, ts=timestamp)
    scope = str(payload.get("scope") or "")
    if scope and payload.get("accepted"):
        register_patch(register, "config", scope, {
            "scope": scope, "scope_revision": payload.get("scope_revision"),
            "fingerprint": payload.get("fingerprint"), "authority_epoch": payload.get("authority_epoch"),
            "stale": True, "updated_at": envelope.get("issued_at"),
        }, ts=timestamp)
    return proposal_id


def ingest_envelope(context, envelope):
    """Map one ``automation.control.v1`` envelope onto register entities.

    Returns ``{event_type, handled, target}`` for logging/statistics.
    """
    if not _is_dict(envelope):
        return {"event_type": None, "handled": False, "target": None}
    register = context["register"]
    event_type = str(envelope.get("event_type") or "")
    payload = envelope.get("payload") if _is_dict(envelope.get("payload")) else {}
    timestamp = parse_iso(envelope.get("issued_at"), time.time())
    statistics = context["statistics"]
    statistics["events"] = statistics.get("events", 0) + 1
    statistics.setdefault("by_type", {})
    statistics["by_type"][event_type] = statistics["by_type"].get(event_type, 0) + 1
    target = None
    handled = True
    if event_type == "sensor.value":
        target = _ingest_sensor_value(context, envelope, payload, timestamp)
    elif event_type == "actuator.state":
        target = _ingest_actuator_state(context, envelope, payload, timestamp)
    elif event_type.startswith("operation."):
        target = _ingest_operation(context, envelope, payload, timestamp, event_type)
    elif event_type in NODE_EVENT_TYPES:
        target = _ingest_node_event(context, envelope, payload, timestamp, event_type)
    elif event_type == "config.proposal.result":
        target = _ingest_proposal_result(context, envelope, payload, timestamp)
    elif event_type == "command.ack":
        key = str(envelope.get("causation_id") or envelope.get("message_id"))
        register_put(register, "ack", key, {
            "request_id": key, "command": payload.get("command"),
            "result": copy.deepcopy(payload.get("result")), "ts": timestamp,
            "idempotency_key": envelope.get("idempotency_key"),
        }, ts=timestamp)
        target = key
    else:
        handled = False
        previous = register_get_value(register, "event", event_type) or {"count": 0}
        register_put(register, "event", event_type, {
            "event_type": event_type, "count": int(previous.get("count") or 0) + 1,
            "last_payload": copy.deepcopy(payload), "ts": timestamp,
            "source": copy.deepcopy(envelope.get("source")),
        }, ts=timestamp)
        target = event_type
    sequence = (envelope.get("extensions") or {}).get("live_sequence") or \
        (envelope.get("extensions") or {}).get("replay_sequence")
    if sequence is not None:
        try:
            statistics["last_event_sequence"] = max(int(sequence), int(statistics.get("last_event_sequence") or 0))
        except (TypeError, ValueError):
            pass
    return {"event_type": event_type, "handled": handled, "target": target}


# =============================================================================
# REPLY INGEST (READ ACTIONS)
# =============================================================================

def ingest_nodes_reply(context, reply):
    register = context["register"]
    count = 0
    for node in (reply or {}).get("nodes") or []:
        if not _is_dict(node) or not node.get("node_id"):
            continue
        node_id = str(node["node_id"])
        patch = copy.deepcopy(node)
        patch["last_seen_ts"] = parse_iso(node.get("last_seen_at"))
        patch.setdefault("online", None)
        register_patch(register, "node", node_id, patch)
        count += 1
    return count


def ingest_runtime_status(context, reply):
    register = context["register"]
    register_put(register, "runtime", "status", {
        "runtime": copy.deepcopy((reply or {}).get("runtime")),
        "proxy": copy.deepcopy((reply or {}).get("proxy")),
        "ts": time.time(),
    })
    return True


def ingest_operation_reply(context, reply):
    operation = (reply or {}).get("operation")
    if not _is_dict(operation) or not operation.get("operation_id"):
        return None
    register = context["register"]
    operation_id = str(operation["operation_id"])
    existing = register_get_value(register, "operation", operation_id) or {}
    value = dict(existing)
    value.update({
        "operation_id": operation_id, "state": operation.get("state"),
        "controller_uuid": operation.get("controller_uuid"), "actuator_id": operation.get("actuator_id"),
        "requested_value": operation.get("requested_value"), "owner_node_id": operation.get("owner_node_id"),
        "result": copy.deepcopy(operation.get("result")), "events": copy.deepcopy(operation.get("events")),
        "updated_ts": parse_iso(operation.get("updated_at"), time.time()),
    })
    value.setdefault("created_ts", parse_iso(operation.get("created_at"), time.time()))
    if str(operation.get("state") or "").upper() in TERMINAL_OPERATION_STATES and _is_dict(operation.get("result")):
        value["terminal_state"] = str(operation.get("state")).upper()
        _apply_actuator_result(context, value, value["updated_ts"])
    register_put(register, "operation", operation_id, value)
    return operation_id
