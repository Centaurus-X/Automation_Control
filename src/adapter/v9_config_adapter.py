# -*- coding: utf-8 -*-

# src/adapter/v9_config_adapter.py

"""Adapter: device_state_norm V9 node shards, V8 cross shards and PF projections.

What it is:
    Functions that turn any supported configuration document into the
    canonical AFC entity model ``afc.entities.v1`` (controllers, sensors,
    actuators, process states, processes, profiles, catalogs).

Why it is needed:
    The runtime identity is ``controller_uuid + local sensor_id/actuator_id``
    while Plant Factory exports and legacy projections use the numeric editor
    ``controller_id``.  The HMI must resolve both without code changes when a
    new shard version arrives.  Version detection and normalisation live here
    and nowhere else.

How it works:
    ``detect_config_format`` inspects ``meta``, ``schema_version`` and section
    shapes.  ``adapt_config`` dispatches to the per-format normaliser.  All
    normalisers produce the same dictionary shape; ``merge_entities`` combines
    several shards (fn-01, fn-02, cross) into one site-wide model.

Backward compatibility contract:
    * V9 node shard (``meta[0].version == 9``, flat rows)        -> ``v9_node``
    * V8 cross shard (``meta[0].version == 8``, UUID-only rows)   -> ``v8_cross``
    * Grouped runtime heap (rows nested under ``rows``)           -> ``v9_grouped``
    * PF export projection (``schema_version``/``__v9``/``hmi_ui``) -> ``pf_projection``
    * V5/V7 legacy documents (``controller_id`` only, no UUIDs)   -> ``legacy``
    Unknown documents are accepted on a best-effort basis and reported.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import copy
import uuid


# =============================================================================
# CONSTANTS
# =============================================================================

ENTITY_SCHEMA = "afc.entities.v1"
ADAPTER_VERSION = "1.0.0"
WRITE_REGISTER_TYPES = ("write_register", "write_holding_register", "write_single_register")
WRITE_COIL_TYPES = ("write_coil",)
READ_COIL_TYPES = ("read_coil", "read_discrete_inputs")
UUID_NAMESPACE = uuid.NAMESPACE_DNS
DEFAULT_SITE_ID = "site_main"
DEFAULT_NODE_ID = "fn-01"
DEFAULT_PROCESS_MODES = {1: "manual", 2: "automatic", 3: "AI"}
DEFAULT_PROCESS_VALUES = {1: "activated", 2: "deactivated", 3: "error", 4: "maintenance"}
DEFAULT_STATE_TYPES = {
    1: "heating", 2: "pressure", 3: "cooling", 4: "flow", 5: "valve",
    6: "stirring", 7: "inflow", 8: "pump", 9: "reaction", 10: "receiving",
}


# =============================================================================
# HELP FUNCTIONS
# =============================================================================

def _rows(document, section):
    value = document.get(section) if isinstance(document, dict) else None
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _as_int(value, default=None):
    try:
        if isinstance(value, bool):
            return int(value)
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default


def _as_float(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _text(value):
    return "" if value is None else str(value)


def derive_controller_uuid(site_id, node_id, device_name):
    """Deterministic UUID5 exactly like Plant Factory ``v9_uuid.js``."""
    name = "{}.{}.{}".format(site_id or DEFAULT_SITE_ID, node_id or DEFAULT_NODE_ID,
                             device_name or "controller")
    return str(uuid.uuid5(UUID_NAMESPACE, name))


def _meta_row(document):
    rows = _rows(document, "meta")
    return rows[0] if rows else {}


# =============================================================================
# FORMAT DETECTION
# =============================================================================

def detect_config_format(document):
    """Return ``{format, version, scope, node_id, owner_node_id, reasons}``."""
    result = {"format": "unknown", "version": None, "scope": None,
              "node_id": None, "owner_node_id": None, "site_id": None, "reasons": []}
    if not isinstance(document, dict):
        result["reasons"].append("document is not an object")
        return result
    meta = _meta_row(document)
    version = _as_int(meta.get("version"))
    scope = _text(meta.get("scope")) or None
    result["version"] = version
    result["scope"] = scope
    result["node_id"] = meta.get("node_id")
    result["owner_node_id"] = meta.get("owner_node_id")
    sites = _rows(document, "sites")
    result["site_id"] = _text(meta.get("site_id")) or (_text(sites[0].get("site_id")) if sites else None)
    sensors = _rows(document, "sensors")
    grouped = any("rows" in row for row in sensors + _rows(document, "actuators"))
    if "hmi_ui" in document or "__v9" in document or "schema_version" in document:
        result["format"] = "pf_projection"
        result["version"] = _as_int(document.get("schema_version"), version)
        result["reasons"].append("Plant Factory export projection detected")
        return result
    if grouped:
        result["format"] = "v9_grouped"
        result["reasons"].append("grouped runtime heap rows detected")
        return result
    if version == 8 or scope in ("cross", "cross_controller", "cross_worker"):
        result["format"] = "v8_cross"
        return result
    if version == 9 or scope in ("node_local", "master_global"):
        result["format"] = "v9_node"
        return result
    has_uuid = any(row.get("controller_uuid") for row in sensors + _rows(document, "controllers"))
    if has_uuid:
        result["format"] = "v9_node"
        result["reasons"].append("controller_uuid rows without meta version; treated as V9")
        return result
    if sensors or _rows(document, "controllers"):
        result["format"] = "legacy"
        result["reasons"].append("controller_id-only rows detected (V5/V7 style)")
        return result
    result["reasons"].append("no recognisable sections")
    return result


# =============================================================================
# CANONICAL MODEL CONSTRUCTION
# =============================================================================

def create_entity_model(source=None):
    return {
        "schema": ENTITY_SCHEMA,
        "adapter_version": ADAPTER_VERSION,
        "source": copy.deepcopy(source or {}),
        "sites": {}, "nodes": {}, "controllers": {}, "controller_id_map": {},
        "sensors": {}, "actuators": {}, "process_states": {}, "processes": {},
        "scaling_profiles": {}, "process_modes": {}, "process_values": {},
        "state_types": {}, "rules": [], "timers": [], "filters": [],
        "sensor_types": {}, "actuator_types": {},
        "report": {"warnings": [], "derived_uuids": []},
    }


def _profile_fields(profile):
    if not isinstance(profile, dict):
        return {"unit": "", "raw_min": None, "raw_max": None, "eng_min": None, "eng_max": None}
    return {
        "profile_name": _text(profile.get("name")),
        "unit": _text(profile.get("unit")),
        "raw_min": _as_float(profile.get("raw_min")),
        "raw_max": _as_float(profile.get("raw_max")),
        "eng_min": _as_float(profile.get("eng_min")),
        "eng_max": _as_float(profile.get("eng_max")),
    }


def _value_kind(function_type):
    lowered = _text(function_type).lower()
    if lowered in WRITE_COIL_TYPES or lowered in READ_COIL_TYPES:
        return "bool"
    return "number"


def _collect_catalogs(document, model):
    for row in _rows(document, "scaling_profiles"):
        profile_id = _as_int(row.get("profile_id"))
        if profile_id is not None:
            model["scaling_profiles"][profile_id] = copy.deepcopy(row)
    for row in _rows(document, "process_modes"):
        mode_id = _as_int(row.get("mode_id"))
        if mode_id is not None:
            model["process_modes"][mode_id] = _text(row.get("mode"))
    for row in _rows(document, "process_values"):
        value_id = _as_int(row.get("value_id"))
        if value_id is not None:
            model["process_values"][value_id] = _text(row.get("state_value"))
    schema_types = {}
    for row in _rows(document, "parameter_generic_templates"):
        schema_id = _as_int(row.get("schema_id"))
        if schema_id is not None:
            schema_types[schema_id] = _text(row.get("state_type"))
    for row in _rows(document, "schema_mappings"):
        mapping_id = _as_int(row.get("mapping_id"))
        schema_id = _as_int(row.get("schema_id"))
        if mapping_id is not None and schema_id in schema_types:
            model["state_types"][mapping_id] = schema_types[schema_id]
    for row in _rows(document, "sensor_types"):
        type_id = _as_int(row.get("sensor_types_id"))
        if type_id is not None:
            model["sensor_types"][type_id] = _text(row.get("sensor_type"))
    for row in _rows(document, "actuator_types"):
        type_id = _as_int(row.get("actuator_types_id"))
        if type_id is not None:
            model["actuator_types"][type_id] = _text(row.get("actuator_type"))
    for row in _rows(document, "sites"):
        site_id = _text(row.get("site_id"))
        if site_id:
            model["sites"][site_id] = copy.deepcopy(row)
    for row in _rows(document, "nodes"):
        node_id = _text(row.get("node_id"))
        if node_id:
            model["nodes"][node_id] = copy.deepcopy(row)
    model["rules"].extend(copy.deepcopy(_rows(document, "rules")))
    model["timers"].extend(copy.deepcopy(_rows(document, "timers")))
    model["filters"].extend(copy.deepcopy(_rows(document, "filters")))
    if not model["process_modes"]:
        model["process_modes"] = dict(DEFAULT_PROCESS_MODES)
    if not model["process_values"]:
        model["process_values"] = dict(DEFAULT_PROCESS_VALUES)


def _collect_controllers(document, model, detected):
    site_id = detected.get("site_id")
    node_id = _text(detected.get("node_id") or detected.get("owner_node_id")) or None
    route_by_uuid = {}
    for row in _rows(document, "site_controller_map"):
        controller_uuid = _text(row.get("controller_uuid"))
        if controller_uuid:
            route_by_uuid[controller_uuid] = row
    for row in _rows(document, "controllers"):
        controller_uuid = _text(row.get("controller_uuid"))
        controller_id = _as_int(row.get("controller_id"))
        if not controller_uuid:
            controller_uuid = derive_controller_uuid(
                site_id, node_id, row.get("device_name") or row.get("controller_key"))
            model["report"]["derived_uuids"].append(
                {"controller_id": controller_id, "controller_uuid": controller_uuid})
        route = route_by_uuid.get(controller_uuid, {})
        entry = model["controllers"].get(controller_uuid) or {}
        entry.update({
            "controller_uuid": controller_uuid,
            "controller_id": controller_id if controller_id is not None else entry.get("controller_id"),
            "controller_key": _text(row.get("controller_key")) or entry.get("controller_key", ""),
            "device_name": _text(row.get("device_name")) or entry.get("device_name", ""),
            "bus_type": _text(row.get("bus_type")) or entry.get("bus_type", ""),
            "host": _text(row.get("host")) or entry.get("host", ""),
            "port": _as_int(row.get("port"), entry.get("port")),
            "unit": _text(row.get("unit")) or entry.get("unit", ""),
            "tags": list(row.get("tags") or entry.get("tags") or []),
            "node_id": _text(route.get("node_id") or row.get("owner_node_id")) or entry.get("node_id") or node_id,
            "site_id": _text(route.get("site_id")) or entry.get("site_id") or site_id,
            "local_controller_id": _as_int(route.get("local_controller_id"), entry.get("local_controller_id")),
            "routing_role": _text(route.get("routing_role")) or entry.get("routing_role", "owner"),
            "enabled": route.get("enabled", entry.get("enabled", True)) is not False,
        })
        model["controllers"][controller_uuid] = entry
        if entry.get("controller_id") is not None:
            model["controller_id_map"][int(entry["controller_id"])] = controller_uuid
    for controller_uuid, route in route_by_uuid.items():
        if controller_uuid not in model["controllers"]:
            model["controllers"][controller_uuid] = {
                "controller_uuid": controller_uuid,
                "controller_id": None,
                "controller_key": _text(route.get("controller_key")),
                "device_name": _text(route.get("controller_key")),
                "bus_type": "", "host": "", "port": None, "unit": "", "tags": [],
                "node_id": _text(route.get("node_id")) or node_id,
                "site_id": _text(route.get("site_id")) or site_id,
                "local_controller_id": _as_int(route.get("local_controller_id")),
                "routing_role": _text(route.get("routing_role")) or "owner",
                "enabled": route.get("enabled") is not False,
            }
    for row in _rows(document, "virtual_controllers"):
        controller_uuid = _text(row.get("controller_uuid"))
        if controller_uuid in model["controllers"]:
            model["controllers"][controller_uuid]["virtual"] = {
                "active": bool(row.get("virt_active")),
                "host": _text(row.get("host")), "port": _as_int(row.get("port")),
            }


def _flatten_io_rows(document, section):
    """Yield flat rows for both flat storage and grouped runtime heaps."""
    for row in _rows(document, section):
        if isinstance(row.get("rows"), list):
            header = {key: value for key, value in row.items() if key != "rows"}
            for inner in row["rows"]:
                if isinstance(inner, dict):
                    merged = dict(header)
                    merged.update(inner)
                    yield merged
        else:
            yield row


def _resolve_row_controller(row, model, detected):
    controller_uuid = _text(row.get("controller_uuid"))
    controller_id = _as_int(row.get("controller_id"))
    if not controller_uuid and controller_id is not None:
        controller_uuid = model["controller_id_map"].get(controller_id, "")
    if not controller_uuid and controller_id is not None:
        controller_uuid = derive_controller_uuid(
            detected.get("site_id"), detected.get("node_id"),
            "controller_{}".format(controller_id))
        model["report"]["warnings"].append(
            "derived controller_uuid for controller_id {} in {}".format(controller_id, row))
        model["controller_id_map"][controller_id] = controller_uuid
        model["controllers"].setdefault(controller_uuid, {
            "controller_uuid": controller_uuid, "controller_id": controller_id,
            "controller_key": "ctrl_{}".format(controller_id),
            "device_name": "controller_{}".format(controller_id), "bus_type": "",
            "host": "", "port": None, "unit": "", "tags": [],
            "node_id": detected.get("node_id"), "site_id": None,
            "local_controller_id": None, "routing_role": "owner", "enabled": True,
        })
    if controller_uuid and controller_id is None:
        controller = model["controllers"].get(controller_uuid) or {}
        controller_id = controller.get("controller_id")
    return controller_uuid, controller_id


def _collect_io(document, model, detected):
    for row in _flatten_io_rows(document, "sensors"):
        sensor_id = _as_int(row.get("sensor_id"))
        if sensor_id is None:
            continue
        controller_uuid, controller_id = _resolve_row_controller(row, model, detected)
        if not controller_uuid:
            model["report"]["warnings"].append("sensor without controller identity: {}".format(row))
            continue
        profile_id = _as_int(row.get("profile_id"))
        profile = model["scaling_profiles"].get(profile_id)
        key = "{}:{}".format(controller_uuid, sensor_id)
        existing = model["sensors"].get(key) or {}
        entry = dict(existing)
        entry.update({
            "key": key, "controller_uuid": controller_uuid, "sensor_id": sensor_id,
            "controller_id": controller_id,
            "node_id": _text(row.get("node_id")) or existing.get("node_id") or (model["controllers"].get(controller_uuid) or {}).get("node_id"),
            "site_id": _text(row.get("site_id")) or existing.get("site_id"),
            "local_controller_id": _as_int(row.get("local_controller_id"), existing.get("local_controller_id")),
            "enabled": row.get("enabled", existing.get("enabled", True)) is not False,
            "sensor_group": _text(row.get("sensor_group")) or existing.get("sensor_group", ""),
            "profile_id": profile_id if profile_id is not None else existing.get("profile_id"),
            "function_type": _text(row.get("function_type")) or existing.get("function_type", ""),
            "address": _as_int(row.get("address"), existing.get("address")),
            "bus_type": _text(row.get("bus_type")) or existing.get("bus_type", ""),
            "sensor_type": _text(row.get("sensor_type")) or existing.get("sensor_type", ""),
            "alias": _text(row.get("alias")) or existing.get("alias", ""),
        })
        entry["value_kind"] = _value_kind(entry["function_type"])
        entry.update(_profile_fields(profile) if profile else
                     {k: existing.get(k) for k in ("profile_name", "unit", "raw_min", "raw_max", "eng_min", "eng_max")})
        model["sensors"][key] = entry
    for row in _flatten_io_rows(document, "actuators"):
        actuator_id = _as_int(row.get("actuator_id"))
        if actuator_id is None:
            continue
        controller_uuid, controller_id = _resolve_row_controller(row, model, detected)
        if not controller_uuid:
            model["report"]["warnings"].append("actuator without controller identity: {}".format(row))
            continue
        profile_id = _as_int(row.get("profile_id"))
        profile = model["scaling_profiles"].get(profile_id)
        key = "{}:{}".format(controller_uuid, actuator_id)
        existing = model["actuators"].get(key) or {}
        entry = dict(existing)
        entry.update({
            "key": key, "controller_uuid": controller_uuid, "actuator_id": actuator_id,
            "controller_id": controller_id,
            "node_id": _text(row.get("node_id")) or existing.get("node_id") or (model["controllers"].get(controller_uuid) or {}).get("node_id"),
            "site_id": _text(row.get("site_id")) or existing.get("site_id"),
            "local_controller_id": _as_int(row.get("local_controller_id"), existing.get("local_controller_id")),
            "enabled": row.get("enabled", existing.get("enabled", True)) is not False,
            "actuator_group": _text(row.get("actuator_group")) or existing.get("actuator_group", ""),
            "profile_id": profile_id if profile_id is not None else existing.get("profile_id"),
            "function_type": _text(row.get("function_type")) or existing.get("function_type", ""),
            "address": _as_int(row.get("address"), existing.get("address")),
            "bus_type": _text(row.get("bus_type")) or existing.get("bus_type", ""),
            "actuator_type": _text(row.get("actuator_type")) or existing.get("actuator_type", ""),
            "alias": _text(row.get("alias")) or existing.get("alias", ""),
        })
        entry["value_kind"] = _value_kind(entry["function_type"])
        entry.update(_profile_fields(profile) if profile else
                     {k: existing.get(k) for k in ("profile_name", "unit", "raw_min", "raw_max", "eng_min", "eng_max")})
        model["actuators"][key] = entry


def _normalise_io_refs(row, model):
    """Return ``{sensors:[{controller_uuid,sensor_id}], actuators:[...]}``."""
    refs = row.get("io_refs") if isinstance(row.get("io_refs"), dict) else None
    result = {"sensors": [], "actuators": []}
    if refs:
        for item in refs.get("sensors") or []:
            if isinstance(item, dict) and item.get("controller_uuid") is not None:
                result["sensors"].append({
                    "controller_uuid": _text(item.get("controller_uuid")),
                    "sensor_id": _as_int(item.get("sensor_id"))})
        for item in refs.get("actuators") or []:
            if isinstance(item, dict) and item.get("controller_uuid") is not None:
                result["actuators"].append({
                    "controller_uuid": _text(item.get("controller_uuid")),
                    "actuator_id": _as_int(item.get("actuator_id"))})
        return result
    # Legacy / PF projection: sensor_ids / actuator_ids (or sensor_id lists)
    for field, target, id_name in (("sensor_ids", "sensors", "sensor_id"),
                                   ("sensor_id", "sensors", "sensor_id"),
                                   ("actuator_ids", "actuators", "actuator_id"),
                                   ("actuator_id", "actuators", "actuator_id")):
        values = row.get(field)
        if values is None:
            continue
        if not isinstance(values, list):
            values = [values]
        for identifier in values:
            local_id = _as_int(identifier)
            if local_id is None:
                continue
            matches = [entry for entry in model[target].values() if entry[id_name] == local_id]
            controller_uuid = matches[0]["controller_uuid"] if len(matches) == 1 else ""
            result[target].append({"controller_uuid": controller_uuid, id_name: local_id})
    return result


def _collect_process_states(document, model):
    for row in _rows(document, "processes"):
        p_id = _as_int(row.get("p_id"))
        if p_id is not None:
            model["processes"][p_id] = {
                "p_id": p_id, "process_name": _text(row.get("process_name")),
                "process_location": _text(row.get("process_location")),
                "owner_node_id": _text(row.get("owner_node_id")),
            }
    for row in _rows(document, "process_states"):
        state_id = _as_int(row.get("state_id"))
        if state_id is None:
            continue
        mapping_id = _as_int(row.get("mapping_id"))
        state_type = model["state_types"].get(mapping_id) or _text(
            row.get("state_type") or row.get("p__type"))
        if not state_type and mapping_id is not None:
            state_type = DEFAULT_STATE_TYPES.get(mapping_id // 100 if mapping_id >= 100 else mapping_id, "")
        parameters = row.get("parameters")
        if not isinstance(parameters, dict):
            parameters = row.get("automation_parameters") if isinstance(row.get("automation_parameters"), dict) else {}
        model["process_states"][state_id] = {
            "state_id": state_id,
            "p_id": _as_int(row.get("p_id")),
            "value_id": _as_int(row.get("value_id"), 2),
            "mode_id": _as_int(row.get("mode_id"), 1),
            "mapping_id": mapping_id,
            "state_type": state_type,
            "io_refs": _normalise_io_refs(row, model),
            "control_strategy": copy.deepcopy(row.get("control_strategy")),
            "setpoint_source": copy.deepcopy(row.get("setpoint_source")),
            "parameters": copy.deepcopy(parameters),
            "owner_node_id": _text((model["processes"].get(_as_int(row.get("p_id"))) or {}).get("owner_node_id")),
        }


# =============================================================================
# PUBLIC INTERFACE
# =============================================================================

def _assignment_rows(document):
    """Synthesize sensor/actuator rows from Plant Factory ``devices.assignments``."""
    devices = document.get("devices") if isinstance(document, dict) else None
    assignments = devices.get("assignments") if isinstance(devices, dict) else None
    rows = {"sensors": [], "actuators": []}
    if not isinstance(assignments, dict):
        return rows
    for element_id, assignment in assignments.items():
        if not isinstance(assignment, dict):
            continue
        role = _text(assignment.get("role")).lower()
        common = {
            "controller_id": _as_int(assignment.get("controller_id")),
            "bus_type": _text(assignment.get("bus_type")),
            "function_type": _text(assignment.get("function_type")),
            "address": _as_int(assignment.get("address")),
            "alias": _text(assignment.get("alias")) or _text(element_id),
            "element_id": _text(element_id),
        }
        if role == "sensor" and _as_int(assignment.get("sensor_id")) is not None:
            row = dict(common)
            row.update({"sensor_id": _as_int(assignment.get("sensor_id")),
                        "sensor_type": _text(assignment.get("sensor_type"))})
            rows["sensors"].append(row)
        elif role == "actuator" and _as_int(assignment.get("actuator_id")) is not None:
            row = dict(common)
            row.update({"actuator_id": _as_int(assignment.get("actuator_id")),
                        "actuator_type": _text(assignment.get("actuator_type"))})
            rows["actuators"].append(row)
    return rows


def adapt_config(document, **kwargs):
    """Normalise one configuration document into ``afc.entities.v1``.

    Keyword arguments:
        origin            -- free text stored in ``source.origin``
        controller_id_map -- ``{controller_id: controller_uuid}`` seed used to
                             resolve rows that only carry the editor id
        base_controllers  -- controller entries used for the seeded ids
    """
    detected = detect_config_format(document)
    source = {"format": detected["format"], "version": detected["version"],
              "scope": detected["scope"], "node_id": detected.get("node_id"),
              "owner_node_id": detected.get("owner_node_id"),
              "origin": kwargs.get("origin") or "", "reasons": detected["reasons"]}
    model = create_entity_model(source)
    if not isinstance(document, dict):
        model["report"]["warnings"].append("document is not an object")
        return model
    seed_map = kwargs.get("controller_id_map") or {}
    for controller_id, controller_uuid in seed_map.items():
        try:
            model["controller_id_map"][int(controller_id)] = str(controller_uuid)
        except (TypeError, ValueError):
            continue
    for controller_uuid, controller in (kwargs.get("base_controllers") or {}).items():
        if isinstance(controller, dict):
            model["controllers"][str(controller_uuid)] = copy.deepcopy(controller)
    _collect_catalogs(document, model)
    _collect_controllers(document, model, detected)
    extra = _assignment_rows(document)
    if extra["sensors"] or extra["actuators"]:
        augmented = dict(document)
        augmented["sensors"] = list(_rows(document, "sensors")) + extra["sensors"]
        augmented["actuators"] = list(_rows(document, "actuators")) + extra["actuators"]
        model["report"]["warnings"].append(
            "{} sensor and {} actuator rows synthesised from devices.assignments".format(
                len(extra["sensors"]), len(extra["actuators"])))
        _collect_io(augmented, model, detected)
    else:
        _collect_io(document, model, detected)
    _collect_process_states(document, model)
    return model


def merge_entities(models):
    """Merge several entity models; later models win on conflicts."""
    merged = create_entity_model({"format": "merged", "members": []})
    for model in models:
        if not isinstance(model, dict):
            continue
        merged["source"]["members"].append(copy.deepcopy(model.get("source") or {}))
        for section in ("sites", "nodes", "controllers", "controller_id_map", "sensors",
                        "actuators", "process_states", "processes", "scaling_profiles",
                        "process_modes", "process_values", "state_types", "sensor_types",
                        "actuator_types"):
            for key, value in (model.get(section) or {}).items():
                existing = merged[section].get(key)
                if isinstance(existing, dict) and isinstance(value, dict):
                    combined = dict(existing)
                    for field, field_value in value.items():
                        if field_value not in (None, "", []) or field not in combined:
                            combined[field] = copy.deepcopy(field_value)
                    merged[section][key] = combined
                else:
                    merged[section][key] = copy.deepcopy(value)
        for section in ("rules", "timers", "filters"):
            merged[section].extend(copy.deepcopy(model.get(section) or []))
        merged["report"]["warnings"].extend(model.get("report", {}).get("warnings") or [])
        merged["report"]["derived_uuids"].extend(model.get("report", {}).get("derived_uuids") or [])
    return merged


def scale_raw_value(profile_or_entry, raw):
    """Convert a raw fieldbus value to an engineering value (runtime formula)."""
    if raw is None or isinstance(raw, bool):
        return raw
    try:
        numeric = float(raw)
    except (TypeError, ValueError):
        return raw
    raw_min = _as_float((profile_or_entry or {}).get("raw_min"))
    raw_max = _as_float((profile_or_entry or {}).get("raw_max"))
    eng_min = _as_float((profile_or_entry or {}).get("eng_min"))
    eng_max = _as_float((profile_or_entry or {}).get("eng_max"))
    if None in (raw_min, raw_max, eng_min, eng_max) or raw_max == raw_min:
        return numeric
    clamped = min(max(numeric, min(raw_min, raw_max)), max(raw_min, raw_max))
    return eng_min + (clamped - raw_min) * (eng_max - eng_min) / (raw_max - raw_min)


def unscale_engineering_value(profile_or_entry, engineering):
    """Convert an engineering value to the raw register value (clamped)."""
    try:
        numeric = float(engineering)
    except (TypeError, ValueError):
        return engineering
    raw_min = _as_float((profile_or_entry or {}).get("raw_min"))
    raw_max = _as_float((profile_or_entry or {}).get("raw_max"))
    eng_min = _as_float((profile_or_entry or {}).get("eng_min"))
    eng_max = _as_float((profile_or_entry or {}).get("eng_max"))
    if None in (raw_min, raw_max, eng_min, eng_max) or eng_max == eng_min:
        return numeric
    clamped = min(max(numeric, min(eng_min, eng_max)), max(eng_min, eng_max))
    return raw_min + (clamped - eng_min) * (raw_max - raw_min) / (eng_max - eng_min)


def entity_summary(model):
    return {
        "format": (model.get("source") or {}).get("format"),
        "controllers": len(model.get("controllers") or {}),
        "sensors": len(model.get("sensors") or {}),
        "actuators": len(model.get("actuators") or {}),
        "process_states": len(model.get("process_states") or {}),
        "processes": len(model.get("processes") or {}),
        "rules": len(model.get("rules") or []),
        "warnings": len((model.get("report") or {}).get("warnings") or []),
    }
