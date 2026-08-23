# -*- coding: utf-8 -*-

# src/adapter/simulation_core.py

"""Deterministic plant simulation that speaks the control-plane event contract.

What it is:
    A fake Worker/Master pair in one dictionary: it owns copies of the V9/V8
    shard documents, simulates sensor physics per process state, executes
    actuator operations with the Master state machine and answers the
    read/mutate actions of the Proxy action registry.

Why it is needed:
    The requirement demands testing with fake data communication.  Both the
    in-process simulator adapter and the standalone fake Proxy (``tools/
    fake_proxy.py``) reuse this core, so the AFC is exercised against the
    exact ``automation.control.v1`` envelopes and ``automation.proxy.websocket.v1``
    reply shapes it will meet in production.

How it works:
    ``create_simulation(documents, options)`` builds the world from shard
    documents.  ``simulation_tick(sim, now)`` advances physics and returns new
    event envelopes.  ``simulation_command(sim, action, payload, principal)``
    returns the dispatcher result plus follow-up envelopes (operation results,
    proposal results) that become due later.  Randomness is seeded so test
    runs are reproducible.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import copy
import datetime
import math
import random
import time
import uuid

from functools import partial

from src.adapter.v9_config_adapter import adapt_config, merge_entities, unscale_engineering_value
from src.library.json_canon import fingerprint


# =============================================================================
# CONSTANTS
# =============================================================================

PROTOCOL = "automation.control.v1"
MASTER_INSTANCE = "master-01"
AMBIENT_TEMPERATURE_C = 22.0
TERMINAL_STATES = ("CONFIRMED", "WRITE_UNVERIFIED", "FAILED", "REJECTED", "UNCERTAIN", "CANCELLED")
ACTIVE_VALUE_ID = 1


# =============================================================================
# HELP FUNCTIONS
# =============================================================================

def _iso(timestamp):
    return datetime.datetime.fromtimestamp(
        timestamp, tz=datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def _envelope(sim, event_type, payload, **kwargs):
    now = kwargs.get("now") or time.time()
    message_id = str(uuid.uuid4())
    return {
        "protocol": PROTOCOL,
        "schema_version": 1,
        "message_id": message_id,
        "correlation_id": kwargs.get("correlation_id") or message_id,
        "causation_id": kwargs.get("causation_id"),
        "idempotency_key": kwargs.get("idempotency_key"),
        "event_type": event_type,
        "source": {"service": "master", "instance_id": MASTER_INSTANCE},
        "target": {"service": "proxy", "instance_id": "broadcast"},
        "site_id": sim["site_id"],
        "principal": kwargs.get("principal") or {"subject": "worker:simulator"},
        "issued_at": _iso(now),
        "expires_at": _iso(now + 60.0),
        "authority_term": sim["authority_term"],
        "config_revision": sim["config_revision"],
        "payload": payload,
        "extensions": {},
    }


def _scope_for_document(document):
    meta = (document.get("meta") or [{}])[0] if isinstance(document.get("meta"), list) else {}
    scope_kind = "cross" if str(meta.get("scope") or "").startswith("cross") else "node"
    node_id = meta.get("node_id") or meta.get("owner_node_id") or "fn-01"
    if scope_kind == "cross":
        return "cross:{}".format(node_id), scope_kind, node_id
    return "node:{}".format(node_id), scope_kind, node_id


# =============================================================================
# WORLD CONSTRUCTION
# =============================================================================

def create_simulation(documents, options=None, extra_models=None):
    supplied = dict(options or {})
    seed = int(supplied.get("seed", 20260822))
    entity_models = [adapt_config(copy.deepcopy(doc), origin="simulator") for doc in documents]
    entity_models.extend(model for model in (extra_models or []) if isinstance(model, dict))
    entities = merge_entities(entity_models)
    sim = {
        "site_id": str(supplied.get("site_id") or "site-main"),
        "random": random.Random(seed),
        "options": {
            "sensor_jitter": float(supplied.get("sensor_jitter", 0.35)),
            "operation_latency_ms": int(supplied.get("operation_latency_ms", 350)),
            "heartbeat_s": float(supplied.get("heartbeat_s", 5.0)),
            "fault_injection": bool(supplied.get("fault_injection", True)),
            "emit_unchanged": bool(supplied.get("emit_unchanged", False)),
            "actuator_readback_s": float(supplied.get("actuator_readback_s", 10.0)),
        },
        "authority_term": 1,
        "config_revision": 1,
        "entities": entities,
        "extra_models": [model for model in (extra_models or []) if isinstance(model, dict)],
        "documents": {},
        "scopes": {},
        "sensors": {},
        "actuators": {},
        "operations": {},
        "pending": [],
        "nodes": {},
        "last_heartbeat": 0.0,
        "last_readback": 0.0,
        "started_at": time.time(),
        "statistics": {"ticks": 0, "events": 0, "commands": 0, "operations": 0, "proposals": 0},
    }
    for document in documents:
        scope, scope_kind, node_id = _scope_for_document(document)
        stored = copy.deepcopy(document)
        sim["documents"][scope] = stored
        sim["scopes"][scope] = {
            "scope": scope, "scope_kind": scope_kind, "owner_node_id": node_id,
            "source_node_id": node_id, "authority_epoch": 1, "scope_revision": 1,
            "execution_epoch": 1, "fingerprint": fingerprint(stored),
            "updated_at": _iso(time.time()),
        }
    for node_id, node in entities["nodes"].items():
        sim["nodes"][node_id] = _node_row(sim, node_id, node)
    for key, sensor in entities["sensors"].items():
        sim["sensors"][key] = _initial_sensor_state(sim, sensor)
    for key, actuator in entities["actuators"].items():
        initial = _initial_actuator_raw(sim, actuator)
        sim["actuators"][key] = {
            "command_value": initial, "readback": initial, "success": True,
            "last_operation_id": None, "updated_at": None,
        }
    return sim


def _initial_actuator_raw(sim, actuator):
    """Plausible power-on state: coils off, registers at a moderate setting."""
    if actuator.get("value_kind") == "bool":
        return 0
    raw_max = actuator.get("raw_max")
    if raw_max is None:
        return 0
    fraction = 0.25 if "heat" in str(actuator.get("actuator_type") or "") else 0.4
    return int(round(float(raw_max) * fraction))


def _actuator_readback_events(sim, now):
    """AFC extension event ``actuator.state``: periodic readback of every actuator."""
    events = []
    for key, actuator in sim["entities"]["actuators"].items():
        state = sim["actuators"].get(key) or {}
        events.append(_envelope(sim, "actuator.state", {
            "controller_uuid": actuator["controller_uuid"],
            "actuator_id": actuator["actuator_id"],
            "value": state.get("readback"),
            "quality": "good" if state.get("success", True) else "failed",
            "source": "simulator-readback",
            "source_node_id": actuator.get("node_id") or "fn-01",
        }, now=now, principal={"subject": "worker:" + str(actuator.get("node_id") or "fn-01")}))
    return events


def _node_row(sim, node_id, node):
    now = time.time()
    controller_uuids = [uuid_ for uuid_, controller in sim["entities"]["controllers"].items()
                        if controller.get("node_id") == node_id]
    return {
        "site_id": sim["site_id"], "node_id": node_id,
        "certificate_identity": "urn:automation:{}:worker:{}".format(sim["site_id"], node_id),
        "admission_state": "APPROVED", "desired_state": "ACTIVE", "observed_state": "ACTIVE",
        "software_version": "automation_system_v0101", "protocol_version": "automation.distributed.v2",
        "authority_term": 1, "config_revision": 1, "config_fingerprint": "",
        "capabilities": {"features": {"config_read": True, "config_patch": True},
                         "controller_uuids": controller_uuids},
        "runtime_nonce": str(uuid.uuid4()), "first_seen_at": _iso(now), "last_seen_at": _iso(now),
        "updated_at": _iso(now), "contracts_version": "2.0",
        "node_replica_scope": "node:" + node_id, "node_replica_revision": 1,
        "live_config_revision": 1, "pending_proposal_count": 0, "online": True,
        "enabled": node.get("enabled", True) is not False,
        "description": node.get("description") or "",
    }


def _initial_sensor_state(sim, sensor):
    unit = str(sensor.get("unit") or "")
    kind = sensor.get("value_kind")
    profile = "raw"
    if kind == "bool":
        profile = "coil"
    elif unit == "C":
        profile = "temperature"
    elif unit == "%":
        profile = "level"
    elif unit in ("mA", "bar"):
        profile = "pressure"
    elif unit == "V":
        profile = "voltage"
    base = {
        "temperature": AMBIENT_TEMPERATURE_C, "level": 45.0, "pressure": 9.0,
        "voltage": 5.0, "coil": 0, "raw": 12000.0,
    }[profile]
    return {
        "profile": profile, "engineering": base, "raw": None, "last_raw": None,
        "quality": "good", "phase": sim["random"].random() * math.pi * 2,
        "drift": 0.0, "unit": unit,
    }


# =============================================================================
# PROCESS COUPLING
# =============================================================================

def _active_states_for_sensor(sim, sensor_key):
    controller_uuid, sensor_id = sensor_key.split(":")
    states = []
    for state in sim["entities"]["process_states"].values():
        for ref in state["io_refs"]["sensors"]:
            if ref.get("controller_uuid") == controller_uuid and int(ref.get("sensor_id") or -1) == int(sensor_id):
                states.append(state)
    return states


def _heating_demand(sim, sensor_key):
    """Return (setpoint, active) for temperature sensors bound to heating states."""
    for state in _active_states_for_sensor(sim, sensor_key):
        if state["state_type"] in ("heating", "reaction", "inflow") and state["value_id"] == ACTIVE_VALUE_ID:
            target = state["parameters"].get("target_temp_c")
            try:
                return float(target), True
            except (TypeError, ValueError):
                return 120.0, True
    return AMBIENT_TEMPERATURE_C, False


def _actuator_effect(sim, sensor_key):
    """Return a pump/valve influence factor from actuators of the same states."""
    effect = 0.0
    for state in _active_states_for_sensor(sim, sensor_key):
        for ref in state["io_refs"]["actuators"]:
            key = "{}:{}".format(ref.get("controller_uuid"), ref.get("actuator_id"))
            actuator = sim["actuators"].get(key)
            if not actuator:
                continue
            try:
                effect += float(actuator["readback"] or 0)
            except (TypeError, ValueError):
                continue
    return effect


# =============================================================================
# PHYSICS TICK
# =============================================================================

def _advance_sensor(sim, key, sensor, state, dt, now):
    rng = sim["random"]
    jitter = sim["options"]["sensor_jitter"]
    profile = state["profile"]
    if profile == "temperature":
        setpoint, active = _heating_demand(sim, key)
        tau = 25.0 if active else 60.0
        state["engineering"] += (setpoint - state["engineering"]) * (1.0 - math.exp(-dt / tau))
        state["engineering"] += rng.gauss(0.0, jitter)
    elif profile == "level":
        pump = _actuator_effect(sim, key)
        state["engineering"] += (1.8 if pump <= 0 else -3.5) * dt * 0.35
        if state["engineering"] > 96.0:
            state["engineering"] = 96.0
        if state["engineering"] < 3.0:
            state["engineering"] = 3.0
        state["engineering"] += rng.gauss(0.0, jitter * 0.2)
    elif profile == "pressure":
        state["phase"] += dt * 0.15
        target = 9.0 + 2.5 * math.sin(state["phase"]) + 0.5 * _actuator_effect(sim, key)
        state["engineering"] += (target - state["engineering"]) * min(1.0, dt / 8.0)
        state["engineering"] += rng.gauss(0.0, jitter * 0.1)
    elif profile == "voltage":
        state["phase"] += dt * 0.4
        state["engineering"] = 5.0 + 3.0 * math.sin(state["phase"]) + rng.gauss(0.0, jitter * 0.05)
    elif profile == "coil":
        if rng.random() < dt / 45.0:
            state["engineering"] = 0 if state["engineering"] else 1
    else:
        state["drift"] += rng.gauss(0.0, 15.0)
        state["drift"] *= 0.98
        state["engineering"] = max(0.0, min(65535.0, state["engineering"] + state["drift"] * dt))
    if profile == "coil":
        raw = int(state["engineering"])
    elif sensor.get("raw_max") is not None:
        raw = int(round(unscale_engineering_value(sensor, state["engineering"])))
    else:
        raw = int(round(state["engineering"]))
    state["raw"] = raw
    state["quality"] = "good"
    if sim["options"]["fault_injection"] and "n/a" in (sim["entities"]["controllers"].get(key.split(":")[0]) or {}).get("tags", []):
        if rng.random() < dt / 120.0:
            state["quality"] = "unavailable"
    return raw


def simulation_tick(sim, now=None):
    """Advance physics; return the list of new event envelopes."""
    now = now or time.time()
    last = sim.get("last_tick") or now
    dt = max(0.001, min(5.0, now - last))
    sim["last_tick"] = now
    sim["statistics"]["ticks"] += 1
    events = []
    for key, sensor in sim["entities"]["sensors"].items():
        state = sim["sensors"][key]
        raw = _advance_sensor(sim, key, sensor, state, dt, now)
        changed = raw != state["last_raw"] or state["quality"] != "good"
        if changed or sim["options"]["emit_unchanged"]:
            state["last_raw"] = raw
            events.append(_envelope(sim, "sensor.value", {
                "controller_uuid": sensor["controller_uuid"],
                "sensor_id": sensor["sensor_id"],
                "value": None if state["quality"] == "unavailable" else raw,
                "quality": state["quality"],
                "source_node_id": sensor.get("node_id") or "fn-01",
            }, now=now, principal={"subject": "worker:" + str(sensor.get("node_id") or "fn-01")}))
    if now - sim["last_heartbeat"] >= sim["options"]["heartbeat_s"]:
        sim["last_heartbeat"] = now
        for node_id, node in sim["nodes"].items():
            node["last_seen_at"] = _iso(now)
            events.append(_envelope(sim, "node.heartbeat", {
                "node_id": node_id, "observed_state": node["observed_state"],
            }, now=now, principal={"subject": "worker:" + node_id}))
    if now - sim["last_readback"] >= sim["options"]["actuator_readback_s"]:
        sim["last_readback"] = now
        events.extend(_actuator_readback_events(sim, now))
    events.extend(_release_pending(sim, now))
    sim["statistics"]["events"] += len(events)
    return events


def _release_pending(sim, now):
    due = [item for item in sim["pending"] if item["due"] <= now]
    sim["pending"] = [item for item in sim["pending"] if item["due"] > now]
    released = []
    for item in due:
        produced = item["callback"](sim, now)
        if produced:
            released.extend(produced)
    return released


# =============================================================================
# ACTUATOR OPERATIONS (MASTER STATE MACHINE)
# =============================================================================

def _operation_row(sim, operation_id, payload, principal, now):
    return {
        "operation_id": operation_id, "site_id": sim["site_id"],
        "idempotency_key": payload.get("idempotency_key"),
        "source_service": "proxy", "source_instance_id": "proxy-01",
        "principal_subject": (principal or {}).get("subject"),
        "controller_uuid": payload.get("controller_uuid"),
        "actuator_id": str(payload.get("actuator_id")),
        "requested_value": payload.get("value"),
        "owner_node_id": None, "authority_term": sim["authority_term"],
        "config_revision": sim["config_revision"], "state": "RECEIVED",
        "request_payload": copy.deepcopy(payload), "result": None,
        "expires_at": _iso(now + 30.0), "created_at": _iso(now), "updated_at": _iso(now),
        "events": [{"state": "RECEIVED", "details": {}, "created_at": _iso(now)}],
    }


def _transition(operation, state, details, now):
    operation["state"] = state
    operation["updated_at"] = _iso(now)
    operation["events"].append({"state": state, "details": details or {}, "created_at": _iso(now)})


def _complete_operation(operation_id, principal, sim, now):
    operation = sim["operations"].get(operation_id)
    if not operation or operation["state"] in TERMINAL_STATES:
        return []
    key = "{}:{}".format(operation["controller_uuid"], operation["actuator_id"])
    actuator = sim["entities"]["actuators"].get(key)
    state = sim["actuators"].setdefault(key, {"command_value": 0, "readback": 0, "success": True,
                                              "last_operation_id": None, "updated_at": None})
    requested = operation["requested_value"]
    if actuator and actuator.get("value_kind") == "bool":
        command_value = 1 if (requested is True or (not isinstance(requested, bool) and _as_number(requested) > 0.5)) else 0
    else:
        command_value = _as_number(requested)
        if actuator and actuator.get("raw_max") is not None and abs(command_value) <= max(abs(actuator.get("eng_max") or 0), abs(actuator.get("eng_min") or 0)):
            command_value = int(round(unscale_engineering_value(actuator, command_value)))
    controller = sim["entities"]["controllers"].get(operation["controller_uuid"]) or {}
    faulty = sim["options"]["fault_injection"] and "n/a" in (controller.get("tags") or []) \
        and sim["random"].random() < 0.25
    readback = command_value if not faulty else (command_value + 1 if isinstance(command_value, int) else command_value)
    verified = readback == command_value
    result = {
        "controller_id": controller.get("controller_id"), "actuator_id": int(operation["actuator_id"]),
        "address": (actuator or {}).get("address"), "function_type": (actuator or {}).get("function_type"),
        "command_value": command_value, "write_succeeded": True, "readback": readback,
        "readback_checked": True, "readback_verified": verified, "success": verified,
        "timestamp": _iso(now), "controller_uuid": operation["controller_uuid"],
        "distributed_operation_id": operation_id, "task_uuid": operation_id,
    }
    if not verified:
        result["code"] = "readback_mismatch"
    terminal = "CONFIRMED" if verified else "FAILED"
    _transition(operation, "DISPATCHED", {"owner_node_id": operation["owner_node_id"]}, now)
    _transition(operation, terminal, result, now)
    operation["result"] = result
    state["command_value"] = command_value
    state["readback"] = readback
    state["success"] = verified
    state["last_operation_id"] = operation_id
    state["updated_at"] = _iso(now)
    sim["statistics"]["operations"] += 1
    return [_envelope(sim, "operation.result", {
        "operation_id": operation_id, "terminal_state": terminal, "result": result,
    }, now=now, principal={"subject": "worker:" + str(operation["owner_node_id"] or "fn-01")},
        correlation_id=operation.get("correlation_id"))]


def _as_number(value):
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _actuator_request(sim, payload, principal, now, request_id):
    key = "{}:{}".format(payload.get("controller_uuid"), payload.get("actuator_id"))
    actuator = sim["entities"]["actuators"].get(key)
    if actuator is None:
        return {"ok": False, "code": "not_found", "message": "actuator is not part of the active configuration"}, []
    controller = sim["entities"]["controllers"].get(payload.get("controller_uuid")) or {}
    owner = controller.get("node_id") or actuator.get("node_id") or "fn-01"
    node = sim["nodes"].get(owner)
    if node and not node.get("online", True):
        return {"ok": False, "code": "worker_not_synchronised", "message": "owner worker is offline"}, []
    requested = payload.get("value")
    if actuator.get("value_kind") == "bool" and not isinstance(requested, (bool, int, float)):
        return {"ok": False, "code": "invalid_payload", "message": "coil value must be boolean or numeric"}, []
    for operation in sim["operations"].values():
        if payload.get("idempotency_key") and operation.get("idempotency_key") == payload.get("idempotency_key"):
            if operation["request_payload"].get("value") != requested:
                return {"ok": False, "code": "conflict", "message": "idempotency key reused with a different payload"}, []
            return {"ok": True, "state": operation["state"], "operation_id": operation["operation_id"], "duplicate": True}, []
    operation_id = str(uuid.uuid4())
    operation = _operation_row(sim, operation_id, payload, principal, now)
    operation["owner_node_id"] = owner
    operation["correlation_id"] = request_id
    _transition(operation, "ROUTED", {"owner_node_id": owner}, now)
    sim["operations"][operation_id] = operation
    latency = sim["options"]["operation_latency_ms"] / 1000.0
    latency += sim["random"].random() * latency
    sim["pending"].append({"due": now + latency, "callback": _make_completion(operation_id, principal)})
    accepted = _envelope(sim, "operation.accepted", {
        "ok": True, "accepted": True, "operation_id": operation_id, "state": "ROUTED",
        "owner_node_id": owner, "duplicate": False,
    }, now=now, principal=principal, correlation_id=request_id, causation_id=request_id)
    return {"ok": True, "state": "ROUTED", "operation_id": operation_id}, [accepted]


def _make_completion(operation_id, principal):
    """Bind the completion callback without closures or lambdas."""
    return partial(_complete_operation, operation_id, principal)


# =============================================================================
# CONFIGURATION (MIRRORS AND PROPOSALS)
# =============================================================================

def _mirror(sim, scope):
    entry = sim["scopes"].get(scope)
    if not entry:
        return None
    document = sim["documents"][scope]
    return {
        "scope": scope, "scope_kind": entry["scope_kind"], "owner_node_id": entry["owner_node_id"],
        "source_node_id": entry["source_node_id"], "authority_epoch": entry["authority_epoch"],
        "scope_revision": entry["scope_revision"], "execution_epoch": entry["execution_epoch"],
        "fingerprint": entry["fingerprint"], "contracts_version": "2.0",
        "type_schema_version": "2.0.0",
        "config_norm_version": {"node": 9, "cross": 8, "legacy_import": 5},
        "updated_at": entry["updated_at"],
        "snapshot": {
            "format": "authority_snapshot_v1", "scope": scope,
            "authority_epoch": entry["authority_epoch"], "scope_revision": entry["scope_revision"],
            "execution_epoch": entry["execution_epoch"], "fingerprint": entry["fingerprint"],
            "config": copy.deepcopy(document),
        },
    }


def _entity_rows(document, section, entity_key):
    prefix, _sep, identifier = str(entity_key).partition(":")
    field_by_prefix = {"state": "state_id", "process": "p_id", "rule": "rule_id",
                       "timer": "timer_id", "filter": "filter_id"}
    field = field_by_prefix.get(prefix)
    if not field:
        return None
    for row in document.get(section) or []:
        if isinstance(row, dict) and str(row.get(field)) == identifier:
            return row
    return None


def _apply_pointer(row, pointer, value):
    parts = [part for part in str(pointer).split("/") if part]
    if parts and parts[0] == "payload":
        parts = parts[1:]
    if not parts:
        raise KeyError("empty json pointer")
    cursor = row
    for part in parts[:-1]:
        if not isinstance(cursor.get(part), dict):
            cursor[part] = {}
        cursor = cursor[part]
    cursor[parts[-1]] = copy.deepcopy(value)


def _apply_proposal(sim, payload, now):
    scope = payload.get("scope")
    entry = sim["scopes"].get(scope)
    if not entry:
        return {"accepted": False, "code": "not_found", "message": "unknown scope"}
    if int(payload.get("base_authority_epoch", -1)) != entry["authority_epoch"]:
        return {"accepted": False, "code": "authority_epoch_stale"}
    if int(payload.get("base_scope_revision", -1)) != entry["scope_revision"]:
        return {"accepted": False, "code": "stale_revision"}
    if str(payload.get("base_scope_fingerprint") or "") != entry["fingerprint"]:
        return {"accepted": False, "code": "stale_revision", "message": "fingerprint mismatch"}
    document = copy.deepcopy(sim["documents"][scope])
    for operation in payload.get("operations") or []:
        op = operation.get("op")
        if op != "replace_field":
            return {"accepted": False, "code": "unsupported_operation_format",
                    "message": "simulator supports replace_field only"}
        row = _entity_rows(document, operation.get("section"), operation.get("entity_key"))
        if row is None:
            return {"accepted": False, "code": "not_found", "message": "entity not found: " + str(operation.get("entity_key"))}
        try:
            _apply_pointer(row, operation.get("json_pointer"), operation.get("value"))
        except KeyError as exc:
            return {"accepted": False, "code": "invalid_payload", "message": str(exc)}
    sim["documents"][scope] = document
    entry["scope_revision"] += 1
    entry["fingerprint"] = fingerprint(document)
    entry["updated_at"] = _iso(now)
    sim["config_revision"] += 1
    sim["entities"] = merge_entities([
        adapt_config(copy.deepcopy(doc), origin="simulator") for doc in sim["documents"].values()]
        + list(sim.get("extra_models") or []))
    for node_id, node in sim["nodes"].items():
        node["config_revision"] = sim["config_revision"]
        node["node_replica_revision"] = entry["scope_revision"] if node_id == entry["owner_node_id"] else node["node_replica_revision"]
    sim["statistics"]["proposals"] += 1
    return {"accepted": True, "code": "accepted", "authority_epoch": entry["authority_epoch"],
            "scope_revision": entry["scope_revision"], "fingerprint": entry["fingerprint"]}


def _config_propose(sim, payload, principal, now, request_id):
    scope = payload.get("scope")
    if scope not in sim["scopes"]:
        return {"ok": False, "code": "not_found", "message": "unknown scope " + str(scope)}, []
    proposal_id = str(uuid.uuid4())
    operation_id = str(uuid.uuid4())
    outcome = _apply_proposal(sim, payload, now)
    result_event = _envelope(sim, "config.proposal.result", {
        "node_id": payload.get("target_node_id"), "scope": scope,
        "relay_message_id": "relay:" + operation_id, "proposal_id": proposal_id,
        "operation_id": operation_id, "accepted": bool(outcome.get("accepted")),
        "code": outcome.get("code"), "authority_epoch": outcome.get("authority_epoch"),
        "scope_revision": outcome.get("scope_revision"), "fingerprint": outcome.get("fingerprint"),
        "result": outcome,
    }, now=now, principal=principal, correlation_id=request_id, causation_id=request_id)
    return {"ok": True, "state": "relayed", "operation_id": operation_id,
            "reply": {"ok": True, "accepted": True, "state": "relayed", "proposal_id": proposal_id,
                      "operation_id": operation_id, "target_node_id": payload.get("target_node_id"),
                      "scope": scope}}, [result_event]


# =============================================================================
# COMMAND DISPATCH (PROXY ACTION REGISTRY SUBSET)
# =============================================================================

def _runtime_status(sim):
    return {
        "ok": True,
        "runtime": {
            "service": "master-node", "site_id": sim["site_id"], "instance_id": MASTER_INSTANCE,
            "authority_mode": "node_local", "config_authority": "worker", "state": "running",
            "ready": True, "database_ready": True, "config_ready": True,
            "registry": {"role": "registry", "mirror_count": len(sim["scopes"]),
                         "mirror_scopes": sorted(sim["scopes"].keys())},
            "master_automation_execution": False,
            "mqtt": {"connected": True, "legacy": True, "control": True},
            "simulator": {"uptime_s": round(time.time() - sim["started_at"], 1),
                          "statistics": copy.deepcopy(sim["statistics"])},
            "last_error": None,
        },
        "proxy": {
            "service": "proxy-gateway", "site_id": sim["site_id"], "instance_id": "proxy-01",
            "state": "running", "ready": True, "database_ready": True,
            "wss": {"ready": True, "clients": 1}, "https": {"enabled": True, "port": 8444, "ready": True},
            "last_error": None,
        },
    }


def simulation_command(sim, action, payload, **kwargs):
    """Dispatch one action; return ``(result, events)``."""
    now = kwargs.get("now") or time.time()
    principal = kwargs.get("principal") or {"subject": "afc-simulator"}
    request_id = kwargs.get("request_id") or str(uuid.uuid4())
    payload = payload if isinstance(payload, dict) else {}
    sim["statistics"]["commands"] += 1
    if action == "runtime.status":
        return {"ok": True, "state": "COMPLETED", "reply": _runtime_status(sim)}, []
    if action == "nodes.list":
        return {"ok": True, "state": "COMPLETED", "reply": {"ok": True, "nodes": copy.deepcopy(list(sim["nodes"].values()))}}, []
    if action == "node.get":
        node = sim["nodes"].get(str(payload.get("node_id")))
        if not node:
            return {"ok": False, "code": "not_found", "message": "unknown node"}, []
        return {"ok": True, "state": "COMPLETED", "reply": {"ok": True, "node": copy.deepcopy(node)}}, []
    if action == "sites.list":
        return {"ok": True, "state": "COMPLETED", "reply": {"ok": True, "sites": [sim["site_id"]]}}, []
    if action == "config.get":
        scope = payload.get("scope")
        if scope:
            mirror = _mirror(sim, scope)
            if mirror is None:
                return {"ok": False, "code": "not_found", "message": "unknown scope " + str(scope)}, []
            return {"ok": True, "state": "COMPLETED", "reply": {"ok": True, "mirror": mirror}}, []
        return {"ok": True, "state": "COMPLETED",
                "reply": {"ok": True, "mirrors": [_mirror(sim, name) for name in sorted(sim["scopes"])]}}, []
    if action == "config.history":
        limit = int(payload.get("limit") or 50)
        return {"ok": True, "state": "COMPLETED",
                "reply": {"ok": True, "history": [_mirror(sim, name) for name in sorted(sim["scopes"])][:limit]}}, []
    if action == "operation.get":
        operation = sim["operations"].get(str(payload.get("operation_id")))
        if not operation:
            return {"ok": False, "code": "not_found", "message": "unknown operation"}, []
        return {"ok": True, "state": "COMPLETED", "reply": {"ok": True, "operation": copy.deepcopy(operation)}}, []
    if action == "actuator.request":
        return _actuator_request(sim, payload, principal, now, request_id)
    if action == "config.propose":
        return _config_propose(sim, payload, principal, now, request_id)
    if action == "node.state.set":
        node = sim["nodes"].get(str(payload.get("node_id")))
        if not node:
            return {"ok": False, "code": "not_found", "message": "unknown node"}, []
        desired = str(payload.get("desired_state") or "ACTIVE").upper()
        node["desired_state"] = desired
        node["observed_state"] = desired if desired != "ACTIVE" else "ACTIVE"
        node["updated_at"] = _iso(now)
        event = _envelope(sim, "node.desired_state", {"node_id": node["node_id"], "desired_state": desired},
                          now=now, principal=principal, correlation_id=request_id, causation_id=request_id)
        return {"ok": True, "state": "COMPLETED", "reply": {"ok": True, "node": copy.deepcopy(node)}}, [event]
    if action == "node.drain":
        node = sim["nodes"].get(str(payload.get("node_id")))
        if not node:
            return {"ok": False, "code": "not_found", "message": "unknown node"}, []
        node["desired_state"] = "DRAINING"
        node["observed_state"] = "DRAINING"
        event = _envelope(sim, "node.desired_state", {"node_id": node["node_id"], "desired_state": "DRAINING"},
                          now=now, principal=principal, correlation_id=request_id, causation_id=request_id)
        return {"ok": True, "state": "COMPLETED", "reply": {"ok": True, "node": copy.deepcopy(node)}}, [event]
    if action == "audit.list":
        return {"ok": True, "state": "COMPLETED", "reply": {"ok": True, "audit": []}}, []
    if action in ("users.list", "roles.list", "permissions.list", "api_tokens.list"):
        key = action.split(".")[0]
        return {"ok": True, "state": "COMPLETED", "reply": {"ok": True, key: []}}, []
    return {"ok": False, "code": "invalid_payload", "message": "unknown action " + str(action)}, []


# =============================================================================
# SNAPSHOT FOR DIAGNOSTICS
# =============================================================================

def simulation_snapshot(sim):
    return {
        "site_id": sim["site_id"],
        "sensors": len(sim["sensors"]), "actuators": len(sim["actuators"]),
        "operations": len(sim["operations"]), "pending": len(sim["pending"]),
        "scopes": {name: {"scope_revision": entry["scope_revision"], "fingerprint": entry["fingerprint"]}
                   for name, entry in sim["scopes"].items()},
        "statistics": copy.deepcopy(sim["statistics"]),
    }
