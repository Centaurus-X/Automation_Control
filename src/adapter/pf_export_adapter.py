# -*- coding: utf-8 -*-

# src/adapter/pf_export_adapter.py

"""Adapter: Plant Factory HMI/SCADA exports -> canonical plant model ``afc.plant.v1``.

What it is:
    Functions that read what Plant Factory (Automated_SVG_Integration V6x)
    exports for HMI/SCADA - the SVG, the bundle JSON (``<base>.json``), the
    project JSON (``projekte/<name>.json``) and ``signals.json`` - and produce
    one canonical, version-independent plant model.

Why it is needed:
    The HMI must stay 100 % compatible with current and future exports without
    code changes in the renderer.  All export-format knowledge (hmi_ui v1/v2,
    three interaction shapes, object-map bindings, style/alarm/animation
    contracts, SVG data attributes, identity resolution to controller_uuid)
    is isolated here and documented in ``docs/ADAPTER_GUIDE_DE.md``.

How it works:
    ``adapt_plant(sources, entity_model)``:
      1. sanitises the SVG and extracts metadata/snapshot/data attributes;
      2. locates the hmi_ui model (bundle -> project -> SVG attributes);
      3. normalises views, widgets, bindings, styles, alarms, animations;
      4. resolves every binding source to a register identity using
         assignments -> SVG attributes -> bundle rows -> entity model -> uuid5;
      5. returns the plant model plus a report (warnings, unresolved, dropped).

Version markers honoured:
    hmi_ui.version (1|2), export schema_version (1|5|8|9), ``__v9`` marker,
    object_standard.release, automation_cfg.contract, snapshot producer and
    ``configs[].version`` (8|9), metadata ``data-schema-version``.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import copy
import json
import re

from src.adapter.v9_config_adapter import (
    adapt_config, derive_controller_uuid, merge_entities)
from src.library.svg_sanitizer import sanitize_svg


# =============================================================================
# CONSTANTS
# =============================================================================

PLANT_SCHEMA = "afc.plant.v1"
ADAPTER_NAME = "pf_export"
ADAPTER_VERSION = "1.0.0"
SUPPORTED_HMI_VERSIONS = (1, 2)
WIDGET_TYPES = ("text", "indicator", "button", "toggle", "slider")
SOURCE_KINDS = ("sensor", "actuator", "state", "key")
SOURCE_ID_FIELDS = {"sensor": "sensor_id", "actuator": "actuator_id", "state": "state_id"}
DEFAULT_FIELDS = {"sensor": "value", "actuator": "value", "state": "value_id"}
ANCHORS = ("center", "top", "bottom", "left", "right")
SEVERITIES = ("info", "warn", "critical")
ANIMATION_PRESETS = ("color_fill", "color_stroke", "temperature", "flow", "level",
                     "rotate", "pulse", "blink", "opacity", "glow")
EFFECT_TYPE_TO_PRESET = {
    "fill": "color_fill", "color": "color_fill", "stroke": "color_stroke",
    "temperature": "temperature", "flow": "flow", "level": "level",
    "rotate": "rotate", "rotation": "rotate", "pulse": "pulse", "blink": "blink",
    "opacity": "opacity", "glow": "glow",
}
OPERATOR_ALIASES = {
    "eq": "==", "equals": "==", "neq": "!=", "not_equals": "!=", "gt": ">",
    "gte": ">=", "lt": "<", "lte": "<=",
}
OPERATORS = ("==", "!=", ">", ">=", "<", "<=", "truthy", "falsy", "contains", "between")


# =============================================================================
# HELP FUNCTIONS
# =============================================================================

def _as_int(value, default=None):
    try:
        if isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default


def _as_float(value, default=None):
    try:
        if isinstance(value, bool):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _text(value):
    return "" if value is None else str(value)


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return [item for item in value]
    if isinstance(value, str):
        return [part for part in re.split(r"[\s,]+", value) if part]
    return [value]


def _is_dict(value):
    return isinstance(value, dict)


def _loads(text, report, label):
    if text is None:
        return None
    if isinstance(text, (dict, list)):
        return text
    try:
        return json.loads(text)
    except ValueError as exc:
        report["warnings"].append("{}: invalid JSON ({})".format(label, exc))
        return None


def signal_key(kind, identifier, field):
    return "{}:{}:{}".format(kind, identifier, field)


# =============================================================================
# SOURCE DETECTION
# =============================================================================

def detect_export_version(bundle, project, svg_info, report):
    """Collect every version marker the exports carry."""
    detected = {
        "hmi_version": None, "schema_version": None, "v9_marker": False,
        "object_standard": None, "automation_contract": None,
        "snapshot_producer": None, "snapshot_versions": [],
        "animation_schema_version": None, "svg_kind": "unknown",
        "sources": [],
    }
    hmi = locate_hmi_model(bundle, project)
    if _is_dict(hmi):
        detected["hmi_version"] = _as_int(hmi.get("version"), 1)
    if _is_dict(bundle):
        detected["sources"].append("bundle")
        detected["schema_version"] = _as_int(bundle.get("schema_version"))
        detected["v9_marker"] = "__v9" in bundle
    if _is_dict(project):
        detected["sources"].append("project")
        standard = project.get("object_standard")
        if _is_dict(standard):
            detected["object_standard"] = {
                "id": _text(standard.get("id")), "version": _text(standard.get("version")),
                "release": _text(standard.get("release"))}
        automation = project.get("automation_cfg")
        if _is_dict(automation) and _is_dict(automation.get("contract")):
            detected["automation_contract"] = {
                "id": _text(automation["contract"].get("id")),
                "version": _text(automation["contract"].get("version")),
                "release": _text(automation["contract"].get("release"))}
    if svg_info:
        detected["sources"].append("svg")
        ids = set(svg_info.get("ids") or [])
        if "main-canvas" in ids or "elements-layer" in ids:
            detected["svg_kind"] = "canvas_save"
        elif svg_info.get("animations_text") is not None or svg_info.get("snapshot_text"):
            detected["svg_kind"] = "bundle_export"
        else:
            detected["svg_kind"] = "plain"
        snapshot = _loads(svg_info.get("snapshot_text"), report, "svg snapshot")
        if _is_dict(snapshot):
            detected["snapshot_producer"] = _text(snapshot.get("producer"))
            for entry in snapshot.get("configs") or []:
                if _is_dict(entry):
                    detected["snapshot_versions"].append(_as_int(entry.get("version")))
    if detected["hmi_version"] is not None and detected["hmi_version"] not in SUPPORTED_HMI_VERSIONS:
        report["warnings"].append(
            "hmi_ui version {} is newer than the supported versions {}; best-effort mode".format(
                detected["hmi_version"], SUPPORTED_HMI_VERSIONS))
    return detected


def locate_hmi_model(bundle, project):
    for document in (bundle, project):
        if not _is_dict(document):
            continue
        for key in ("hmi_ui", "hmi"):
            if _is_dict(document.get(key)):
                return document[key]
    return None


# =============================================================================
# HMI MODEL NORMALISATION
# =============================================================================

def normalize_hmi_model(raw):
    """Mirror of Plant Factory ``normalizeHmiUi`` with defensive coercion."""
    base = copy.deepcopy(raw) if _is_dict(raw) else {}
    base["version"] = _as_int(base.get("version"), 1) or 1
    base["active_view_id"] = _text(base.get("active_view_id")) or "main"
    views = base.get("views")
    if not isinstance(views, list) or not views:
        views = [{"view_id": "main", "name": "Main", "svg_ref": "main", "tags": ["default"]}]
    base["views"] = [view for view in views if _is_dict(view)]
    bindings = base.get("bindings")
    if _is_dict(bindings):
        bindings = [item for item in bindings.values() if _is_dict(item)]
    base["bindings"] = [item for item in (bindings or []) if _is_dict(item)]
    for key in ("widgets", "styles", "alarms", "event_animations"):
        value = base.get(key)
        base[key] = [item for item in value if _is_dict(item)] if isinstance(value, list) else []
    policy = base.get("policy") if _is_dict(base.get("policy")) else {}
    base["policy"] = {
        "auto_create_widgets": bool(policy.get("auto_create_widgets", False)),
        "button_policy": _text(policy.get("button_policy")) or "optional_explicit_only",
        "process_symbol_drop_policy": _text(policy.get("process_symbol_drop_policy")) or "never_create_control",
    }
    return base


def normalize_view(view):
    config = view.get("config") if _is_dict(view.get("config")) else {}
    background = config.get("background") if _is_dict(config.get("background")) else {}
    return {
        "view_id": _text(view.get("view_id")) or "main",
        "name": _text(view.get("name")) or _text(view.get("view_id")) or "Main",
        "svg_ref": _text(view.get("svg_ref")) or "main",
        "tags": [_text(tag) for tag in _as_list(view.get("tags"))],
        "background": {
            "mode": _text(background.get("mode")) or "auto",
            "color": _text(background.get("color")),
        },
    }


def normalize_widget(widget, report):
    widget_type = _text(widget.get("type")).lower()
    if widget_type not in WIDGET_TYPES:
        report["warnings"].append("unknown widget type '{}' for {}".format(
            widget_type, widget.get("widget_id")))
    config = copy.deepcopy(widget.get("config")) if _is_dict(widget.get("config")) else {}
    confirm = config.get("confirm") if _is_dict(config.get("confirm")) else {}
    states = []
    for state in config.get("states") or []:
        if _is_dict(state):
            states.append({"name": _text(state.get("name")), "class": _text(state.get("class"))})
    normalized = {
        "widget_id": _text(widget.get("widget_id")),
        "type": widget_type or "text",
        "name": _text(widget.get("name")) or _text(widget.get("widget_id")),
        "view_id": _text(widget.get("view_id")) or "main",
        "origin": _text(widget.get("origin")) or "explicit",
        "auto_created": bool(widget.get("auto_created", False)),
        "config": {
            "label": _text(config.get("label")),
            "label_on": _text(config.get("label_on")) or "ON",
            "label_off": _text(config.get("label_off")) or "OFF",
            "prefix": _text(config.get("prefix")),
            "suffix": _text(config.get("suffix")),
            "fallback": _text(config.get("fallback")) or "--",
            "mode": _text(config.get("mode")),
            "default_state": _text(config.get("default_state")) or "ok",
            "states": states,
            "sync_mode": _text(config.get("sync_mode")) or "follow_source",
            "min": _as_float(config.get("min"), 0.0),
            "max": _as_float(config.get("max"), 100.0),
            "step": _as_float(config.get("step"), 1.0),
            "unit": _text(config.get("unit")),
            "confirm": {"enabled": bool(confirm.get("enabled", False)), "text": _text(confirm.get("text"))},
            "debounce_ms": _as_int(config.get("debounce_ms"), 200),
            "variant": _text(config.get("variant")) or "default",
            "size": _text(config.get("size")) or "md",
            "shape": _text(config.get("shape")) or "rounded",
            "classes": [_text(item) for item in _as_list(config.get("classes"))],
            "svg_target_classes": [_text(item) for item in _as_list(config.get("svg_target_classes"))],
            "bg_color": _text(config.get("bg_color")),
            "text_color": _text(config.get("text_color")),
            "border_color": _text(config.get("border_color")),
            "border_width": _as_float(config.get("border_width"), 1.0),
            "font_size": _as_float(config.get("font_size")),
        },
        "raw_config_keys": sorted(config.keys()),
    }
    return normalized


def normalize_source(source, report, label):
    """Return ``{kind, id, field, key}`` or ``None`` (accepts ``id`` alias and ``key`` kind)."""
    if not _is_dict(source):
        return None
    kind = _text(source.get("kind") or source.get("type")).lower()
    if kind == "key":
        key_name = _text(source.get("key"))
        if not key_name:
            report["warnings"].append("{}: key source without key".format(label))
            return None
        return {"kind": "key", "id": key_name, "field": _text(source.get("field")) or "value",
                "key": "key:" + key_name}
    if kind not in SOURCE_ID_FIELDS:
        report["warnings"].append("{}: unsupported source kind '{}'".format(label, kind))
        return None
    identifier = source.get(SOURCE_ID_FIELDS[kind])
    if identifier is None:
        identifier = source.get("id")
    identifier = _as_int(identifier)
    if identifier is None:
        report["warnings"].append("{}: source without numeric id".format(label))
        return None
    field = _text(source.get("field")) or DEFAULT_FIELDS[kind]
    return {"kind": kind, "id": identifier, "field": field,
            "key": signal_key(kind, identifier, field)}


def normalize_interaction(interaction, report, label):
    """Map the three Plant Factory interaction shapes to one canonical form."""
    if not _is_dict(interaction):
        return None
    action = _text(interaction.get("action")).lower()
    target = interaction.get("target") if _is_dict(interaction.get("target")) else {}
    mode = _text(interaction.get("mode")).lower() or "toggle"
    if action in ("actuator_set", "set", "write", "write_on_click"):
        actuator_id = _as_int(target.get("actuator_id"))
        if actuator_id is None:
            actuator_id = _as_int(interaction.get("actuator_id"))
        if actuator_id is None:
            report["warnings"].append("{}: actuator interaction without actuator_id".format(label))
            return {"op": "unknown", "raw": copy.deepcopy(interaction)}
        if action in ("set", "write", "write_on_click") and "mode" not in interaction:
            mode = "set_value"
        return {
            "op": "actuator.write", "actuator_id": actuator_id, "mode": mode,
            "value": interaction.get("value", 1), "kind": "actuator",
            "raw_action": action,
        }
    if action == "setpoint_override":
        state_id = _as_int(target.get("state_id"))
        if state_id is None:
            state_id = _as_int(interaction.get("state_id"))
        return {
            "op": "state.parameter", "state_id": state_id,
            "field": _text(interaction.get("field")) or "target_temp_c",
            "mode": mode, "raw_action": action,
        }
    if action == "process_set_active":
        return {
            "op": "process.active", "p_id": _as_int(interaction.get("p_id")),
            "state_type": _text(interaction.get("state_type")),
            "active": bool(interaction.get("active", True)), "mode": mode,
            "raw_action": action,
        }
    if action in ("", "none"):
        return None
    report["warnings"].append("{}: unknown interaction action '{}'".format(label, action))
    return {"op": "unknown", "raw": copy.deepcopy(interaction), "raw_action": action}


def normalize_binding(binding, widgets_by_id, report):
    binding_id = _text(binding.get("binding_id")) or _text(binding.get("element_id"))
    label = "binding " + binding_id
    placement = binding.get("placement") if _is_dict(binding.get("placement")) else {}
    fmt = binding.get("format") if _is_dict(binding.get("format")) else {}
    transform = binding.get("transform") if _is_dict(binding.get("transform")) else {}
    clamp = transform.get("clamp") if isinstance(transform.get("clamp"), list) else [None, None]
    anchor = _text(placement.get("anchor")).lower() or "top"
    if anchor not in ANCHORS:
        anchor = "top"
    source = normalize_source(binding.get("source"), report, label)
    interaction = normalize_interaction(binding.get("interaction"), report, label)
    widget_id = _text(binding.get("widget_id"))
    normalized = {
        "binding_id": binding_id,
        "view_id": _text(binding.get("view_id")) or "main",
        "widget_id": widget_id,
        "element_id": _text(binding.get("element_id")),
        "source": source,
        "interaction": interaction,
        "format": {
            "unit": _text(fmt.get("unit")),
            "decimals": max(0, min(6, _as_int(fmt.get("decimals"), 0) or 0)),
        },
        "transform": {
            "scale": _as_float(transform.get("scale"), 1.0),
            "offset": _as_float(transform.get("offset"), 0.0),
            "clamp": [_as_float(clamp[0]) if len(clamp) > 0 else None,
                      _as_float(clamp[1]) if len(clamp) > 1 else None],
            "mapping": copy.deepcopy(transform.get("mapping")) if _is_dict(transform.get("mapping")) else None,
        },
        "placement": {
            "anchor": anchor,
            "dx": _as_float(placement.get("dx"), 0.0),
            "dy": _as_float(placement.get("dy"), 0.0),
        },
    }
    reasons = []
    if not normalized["element_id"]:
        reasons.append("element_id missing")
    if widget_id and widget_id not in widgets_by_id:
        reasons.append("widget {} does not exist".format(widget_id))
    if source is None and interaction is None:
        reasons.append("neither source nor interaction")
    if reasons:
        report["dropped"].append({"binding_id": binding_id, "reasons": reasons})
        return None
    return normalized


def normalize_condition(condition, report, label):
    """Normalise style/alarm conditions (sensor_cmp, actuator_cmp, state_cmp, signal_cmp)."""
    if not _is_dict(condition):
        return None
    kind_by_type = {"sensor_cmp": "sensor", "actuator_cmp": "actuator", "state_cmp": "state"}
    ctype = _text(condition.get("type")).lower()
    source = None
    if ctype in kind_by_type:
        kind = kind_by_type[ctype]
        source = normalize_source({
            "kind": kind, SOURCE_ID_FIELDS[kind]: condition.get(SOURCE_ID_FIELDS[kind], condition.get("id")),
            "field": condition.get("field"),
        }, report, label)
    elif ctype == "signal_cmp":
        source = normalize_source(condition.get("ref"), report, label)
    elif _is_dict(condition.get("source")):
        source = normalize_source(condition.get("source"), report, label)
    if source is None:
        report["warnings"].append("{}: condition without resolvable source".format(label))
        return None
    operator = _text(condition.get("op") or condition.get("operator")).lower()
    operator = OPERATOR_ALIASES.get(operator, operator)
    if operator not in OPERATORS:
        operator = ">="
    return {"source": source, "op": operator, "value": copy.deepcopy(condition.get("value"))}


def _apply_classes(apply):
    apply = apply if _is_dict(apply) else {}
    add_all = [_text(c) for c in _as_list(apply.get("classes_add"))]
    remove_all = [_text(c) for c in _as_list(apply.get("classes_remove"))]
    add_widget = [_text(c) for c in _as_list(apply.get("classes_add_widget"))] or list(add_all)
    remove_widget = [_text(c) for c in _as_list(apply.get("classes_remove_widget"))] or list(remove_all)
    add_svg = [_text(c) for c in _as_list(apply.get("classes_add_svg"))] or list(add_all)
    remove_svg = [_text(c) for c in _as_list(apply.get("classes_remove_svg"))] or list(remove_all)
    return {"add_widget": add_widget, "remove_widget": remove_widget,
            "add_svg": add_svg, "remove_svg": remove_svg}


def normalize_style(style, report):
    style_id = _text(style.get("style_id")) or "style_{}".format(id(style))
    target = style.get("target") if _is_dict(style.get("target")) else {}
    return {
        "style_id": style_id,
        "view_id": _text(style.get("view_id")) or "main",
        "target_binding_id": _text(target.get("binding_id")),
        "when": normalize_condition(style.get("when"), report, "style " + style_id),
        "apply": _apply_classes(style.get("apply")),
        "priority": _as_int(style.get("priority"), 50),
        "meta": copy.deepcopy(style.get("meta")) if _is_dict(style.get("meta")) else {},
    }


def normalize_alarm(alarm, report):
    alarm_id = _text(alarm.get("alarm_id")) or "alarm_{}".format(id(alarm))
    target = alarm.get("target") if _is_dict(alarm.get("target")) else {}
    visual = alarm.get("visual") if _is_dict(alarm.get("visual")) else {}
    severity = _text(alarm.get("severity")).lower() or "warn"
    if severity == "warning":
        severity = "warn"
    if severity not in SEVERITIES:
        report["warnings"].append("alarm {}: unknown severity '{}'".format(alarm_id, severity))
        severity = "warn"
    condition = normalize_condition(alarm.get("condition"), report, "alarm " + alarm_id)
    source = normalize_source(alarm.get("source"), report, "alarm " + alarm_id)
    if condition is None and source is not None:
        condition = {"source": source, "op": "truthy", "value": None}
    blink = bool(visual.get("blink")) if "blink" in visual else severity in ("warn", "critical")
    return {
        "alarm_id": alarm_id,
        "view_id": _text(alarm.get("view_id")) or "main",
        "source": source or (condition or {}).get("source"),
        "condition": condition,
        "severity": severity,
        "latching": bool(alarm.get("latching", False)),
        "ack_required": bool(alarm.get("ack_required", False)),
        "message": _text(alarm.get("message")) or alarm_id,
        "target_binding_id": _text(target.get("binding_id")),
        "apply": _apply_classes(alarm.get("apply")),
        "visual": {"blink": blink, "blink_class": _text(visual.get("blink_class")) or "hmi-anim-blink"},
        "meta": copy.deepcopy(alarm.get("meta")) if _is_dict(alarm.get("meta")) else {},
    }


def _clamp(value, low, high, default):
    number = _as_float(value, default)
    return max(low, min(high, number))


def normalize_animation(animation, report):
    """Normalise ``plant-factory.svg-event-animation`` v1 rules with all aliases."""
    animation_id = _text(animation.get("animation_id") or animation.get("id")) or "anim_{}".format(id(animation))
    label = "animation " + animation_id
    trigger = animation.get("trigger") if _is_dict(animation.get("trigger")) else {}
    source_raw = trigger.get("source")
    for alias in ("source", "when", "condition"):
        if source_raw is None and _is_dict(animation.get(alias)):
            source_raw = animation.get(alias)
    condition = trigger.get("condition") if _is_dict(trigger.get("condition")) else {}
    trigger_type = _text(trigger.get("type")).lower() or "signal"
    source = None
    if _is_dict(source_raw):
        if _text(source_raw.get("type")).endswith("_cmp"):
            normalized_condition = normalize_condition(source_raw, report, label)
            source = normalized_condition["source"] if normalized_condition else None
            if normalized_condition and "operator" not in trigger and "op" not in trigger:
                trigger = dict(trigger)
                trigger["operator"] = normalized_condition["op"]
                trigger["value"] = normalized_condition["value"]
        else:
            source = normalize_source(source_raw, report, label)
    operator = _text(trigger.get("operator") or trigger.get("op") or condition.get("operator") or condition.get("op")).lower()
    operator = OPERATOR_ALIASES.get(operator, operator) or ">="
    if operator not in OPERATORS:
        operator = ">="
    value = trigger.get("value", condition.get("value", 1))
    effect = animation.get("effect") if _is_dict(animation.get("effect")) else {}
    preset = _text(effect.get("preset")).lower()
    if preset not in ANIMATION_PRESETS:
        preset = EFFECT_TYPE_TO_PRESET.get(_text(effect.get("type")).lower(), "")
    if preset not in ANIMATION_PRESETS:
        report["warnings"].append("{}: unknown effect preset; defaulting to color_fill".format(label))
        preset = "color_fill"
    target = animation.get("target") if _is_dict(animation.get("target")) else {}
    element_id = _text(target.get("element_id") or animation.get("element_id"))
    if not element_id:
        report["warnings"].append("{}: target.element_id missing".format(label))
    part_selector = _text(target.get("part_selector"))[:240]
    mode = _text(trigger.get("mode")).lower() or "while_true"
    if mode not in ("while_true", "pulse"):
        mode = "while_true"
    return {
        "animation_id": animation_id,
        "name": _text(animation.get("name")) or animation_id,
        "enabled": animation.get("enabled", True) is not False,
        "view_id": _text(animation.get("view_id")) or "main",
        "trigger": {
            "type": trigger_type if trigger_type in ("signal", "alarm", "interaction", "event") else "signal",
            "source": source,
            "operator": operator,
            "value": copy.deepcopy(value),
            "event_name": _text(trigger.get("event_name")),
            "alarm_id": _text(trigger.get("alarm_id")),
            "mode": mode,
            "hold_ms": int(_clamp(trigger.get("hold_ms"), 100, 30000, 1600)),
        },
        "target": {"element_id": element_id, "part_selector": part_selector},
        "effect": {
            "preset": preset,
            "color": _text(effect.get("color") or effect.get("active_color")) or "#22c55e",
            "secondary_color": _text(effect.get("secondary_color") or effect.get("inactive_color")) or "#f59e0b",
            "duration_ms": int(_clamp(effect.get("duration_ms", effect.get("duration")), 80, 60000, 1000)),
            "intensity": _clamp(effect.get("intensity"), 1.0, 2.0, 1.08),
            "level": _clamp(effect.get("level"), 0.0, 1.0, 0.72),
            "opacity": _clamp(effect.get("opacity"), 0.0, 1.0, 0.55),
        },
    }


# =============================================================================
# SVG-ONLY MODEL SYNTHESIS
# =============================================================================

def synthesize_from_svg(svg_info, report):
    """Build widgets/bindings from ``data-hmi-ui-*`` attributes when JSON is absent."""
    widgets = []
    bindings = []
    for element in svg_info.get("elements") or []:
        data = element.get("data") or {}
        kind = _text(data.get("data-hmi-ui-source-kind")).lower()
        widget_type = _text(data.get("data-hmi-ui-widget-type")).lower()
        if not kind and not widget_type:
            continue
        widget_id = _text(data.get("data-hmi-ui-widget-id")) or "w_svg_" + element["id"]
        binding_id = _text(data.get("data-hmi-ui-binding-id")) or "b_svg_" + element["id"]
        widgets.append({
            "widget_id": widget_id, "type": widget_type or ("text" if kind else "button"),
            "name": _text(data.get("data-hmi-ui-widget-label")) or element["id"],
            "view_id": _text(data.get("data-hmi-ui-view-id")) or "main",
            "config": {"label": _text(data.get("data-hmi-ui-widget-label"))},
            "origin": "svg_attributes",
        })
        source = None
        if kind in SOURCE_ID_FIELDS:
            source = {"kind": kind, SOURCE_ID_FIELDS[kind]: data.get("data-hmi-ui-" + kind + "-id"),
                      "field": data.get("data-hmi-ui-source-field")}
        bindings.append({
            "binding_id": binding_id, "widget_id": widget_id, "element_id": element["id"],
            "view_id": _text(data.get("data-hmi-ui-view-id")) or "main",
            "source": source,
            "placement": {"anchor": data.get("data-hmi-ui-anchor"), "dx": data.get("data-hmi-ui-dx"),
                          "dy": data.get("data-hmi-ui-dy")},
        })
    if widgets:
        report["warnings"].append("hmi model synthesised from SVG data attributes ({} widgets)".format(len(widgets)))
    return {"widgets": widgets, "bindings": bindings}


# =============================================================================
# IDENTITY RESOLUTION
# =============================================================================

def _assignment_index(project, bundle, svg_info):
    """Element -> assignment (project devices, bundle hmi_bindings, SVG attributes)."""
    index = {}
    devices = (project or {}).get("devices") if _is_dict(project) else None
    if _is_dict(devices) and _is_dict(devices.get("assignments")):
        for element_id, assignment in devices["assignments"].items():
            if _is_dict(assignment):
                index[_text(element_id)] = dict(assignment)
    for element in (svg_info or {}).get("elements") or []:
        data = element.get("data") or {}
        entry = index.get(element["id"], {})
        for attribute, field in (("data-controller-id", "controller_id"), ("data-sensor-id", "sensor_id"),
                                 ("data-actuator-id", "actuator_id"), ("data-hmi-role", "role"),
                                 ("data-address", "address"), ("data-function-type", "function_type"),
                                 ("data-alias", "alias"), ("data-bus-type", "bus_type")):
            if attribute in data and field not in entry:
                entry[field] = data[attribute]
        if entry:
            index[element["id"]] = entry
    for binding in (bundle or {}).get("hmi_bindings") or [] if _is_dict(bundle) else []:
        if _is_dict(binding) and binding.get("element_id"):
            entry = index.setdefault(_text(binding["element_id"]), {})
            source = binding.get("source") if _is_dict(binding.get("source")) else {}
            for field in ("sensor_id", "actuator_id"):
                if source.get(field) is not None and field not in entry:
                    entry[field] = source[field]
    return index


def _bundle_io_index(bundle):
    """Local io id -> list of candidate rows from bundle sensors[]/actuators[]."""
    index = {"sensor": {}, "actuator": {}}
    if not _is_dict(bundle):
        return index
    for section, kind, field in (("sensors", "sensor", "sensor_id"), ("actuators", "actuator", "actuator_id")):
        for row in bundle.get(section) or []:
            if _is_dict(row) and _as_int(row.get(field)) is not None:
                index[kind].setdefault(_as_int(row.get(field)), []).append(row)
    return index


def _controller_uuid_for_id(controller_id, bundle, entity_model, snapshot_models, report):
    if controller_id is None:
        return None
    for model in [entity_model] + list(snapshot_models):
        if _is_dict(model) and controller_id in (model.get("controller_id_map") or {}):
            return model["controller_id_map"][controller_id]
    if _is_dict(bundle):
        for row in bundle.get("controllers") or []:
            if _is_dict(row) and _as_int(row.get("controller_id")) == controller_id:
                if row.get("controller_uuid"):
                    return _text(row["controller_uuid"])
                derived = derive_controller_uuid(None, None, row.get("device_name") or row.get("controller_key"))
                report["warnings"].append(
                    "controller_uuid for controller_id {} derived via uuid5 ({})".format(controller_id, derived))
                return derived
    return None


def resolve_binding_identity(source, element_id, context):
    """Resolve a normalised source to ``{register_id, controller_uuid, resolution}``."""
    if source is None:
        return None
    kind = source["kind"]
    if kind == "state":
        return {"register_id": "state:{}".format(source["id"]), "controller_uuid": None,
                "resolution": "state_id", "field": source["field"]}
    if kind == "key":
        return {"register_id": "key:" + _text(source["id"]), "controller_uuid": None,
                "resolution": "key", "field": source["field"]}
    io_id = source["id"]
    id_field = SOURCE_ID_FIELDS[kind]
    assignment = context["assignments"].get(element_id) or {}
    controller_id = _as_int(assignment.get("controller_id"))
    controller_uuid = _text(assignment.get("controller_uuid")) or None
    resolution = None
    if controller_uuid:
        resolution = "assignment_uuid"
    if not controller_uuid and controller_id is not None:
        controller_uuid = _controller_uuid_for_id(
            controller_id, context["bundle"], context["entity_model"],
            context["snapshot_models"], context["report"])
        resolution = "assignment_controller_id" if controller_uuid else None
    if not controller_uuid:
        rows = context["bundle_io"][kind].get(io_id) or []
        with_uuid = [row for row in rows if row.get("controller_uuid")]
        if len(with_uuid) == 1:
            controller_uuid = _text(with_uuid[0]["controller_uuid"])
            resolution = "bundle_row_uuid"
        elif len(rows) == 1 and _as_int(rows[0].get("controller_id")) is not None:
            controller_uuid = _controller_uuid_for_id(
                _as_int(rows[0].get("controller_id")), context["bundle"], context["entity_model"],
                context["snapshot_models"], context["report"])
            resolution = "bundle_row_controller_id" if controller_uuid else None
    if not controller_uuid:
        candidates = []
        for model in [context["entity_model"]] + list(context["snapshot_models"]):
            if not _is_dict(model):
                continue
            section = "sensors" if kind == "sensor" else "actuators"
            for entry in (model.get(section) or {}).values():
                if entry.get(id_field) == io_id and entry["controller_uuid"] not in candidates:
                    candidates.append(entry["controller_uuid"])
        if len(candidates) == 1:
            controller_uuid = candidates[0]
            resolution = "entity_model_unique"
        elif len(candidates) > 1:
            context["report"]["warnings"].append(
                "{} {} on element {} is ambiguous across controllers {}; first candidate used".format(
                    kind, io_id, element_id, candidates))
            controller_uuid = candidates[0]
            resolution = "entity_model_ambiguous"
    if not controller_uuid:
        context["report"]["unresolved"].append({
            "element_id": element_id, "kind": kind, "id": io_id,
            "reason": "no controller identity found"})
        return {"register_id": None, "controller_uuid": None, "resolution": "unresolved",
                "field": source["field"]}
    return {"register_id": "{}:{}:{}".format(kind, controller_uuid, io_id),
            "controller_uuid": controller_uuid, "resolution": resolution,
            "field": source["field"]}


# =============================================================================
# PLANT ASSEMBLY
# =============================================================================

def _snapshot_entity_models(svg_info, report):
    snapshot = _loads(svg_info.get("snapshot_text"), report, "svg snapshot") if svg_info else None
    models = []
    if not _is_dict(snapshot):
        return models, None
    for entry in snapshot.get("configs") or []:
        if not _is_dict(entry):
            continue
        document = _loads(entry.get("text"), report, "snapshot config " + _text(entry.get("role")))
        if _is_dict(document):
            models.append(adapt_config(document, origin="svg-snapshot:" + _text(entry.get("role"))))
    summary = {
        "producer": _text(snapshot.get("producer")), "captured_at": _text(snapshot.get("captured_at")),
        "project": _text(snapshot.get("project")), "configs": len(models),
        "payload_sha256": _text(snapshot.get("payload_sha256")),
    }
    return models, summary


def _plant_entities(bundle, project, report, entity_model=None):
    """Entities described by the export itself (may exceed the runtime shards)."""
    seed = {
        "controller_id_map": (entity_model or {}).get("controller_id_map") or {},
        "base_controllers": (entity_model or {}).get("controllers") or {},
    }
    models = []
    if _is_dict(bundle):
        models.append(adapt_config(bundle, origin="bundle", **seed))
    if _is_dict(project):
        projection = {}
        if _is_dict(project.get("processes")):
            projection["process_states"] = project["processes"].get("process_states") or []
        if _is_dict(project.get("devices")):
            projection["devices"] = project["devices"]
        if projection:
            models.append(adapt_config(projection, origin="project", **seed))
    if not models:
        return None
    merged = merge_entities(models)
    for warning in merged["report"]["warnings"]:
        report["warnings"].append("plant entities: " + _text(warning))
    return merged


def _element_map(bindings, assignments, svg_info):
    mapping = {}
    for binding in bindings:
        entry = mapping.setdefault(binding["element_id"], {"bindings": [], "signals": []})
        entry["bindings"].append(binding["binding_id"])
        identity = binding.get("identity") or {}
        if identity.get("register_id") and identity["register_id"] not in entry["signals"]:
            entry["signals"].append(identity["register_id"])
    for element_id, assignment in assignments.items():
        entry = mapping.setdefault(element_id, {"bindings": [], "signals": []})
        entry["assignment"] = {key: assignment[key] for key in assignment
                               if key in ("role", "controller_id", "sensor_id", "actuator_id",
                                          "alias", "address", "function_type", "bus_type",
                                          "sensor_type", "actuator_type", "module_type")}
    for element in (svg_info or {}).get("elements") or []:
        entry = mapping.setdefault(element["id"], {"bindings": [], "signals": []})
        entry["svg"] = {"classes": element.get("classes"), "data": element.get("data"),
                        "interactive": element.get("interactive")}
    return mapping


def _interactive_elements(svg_info, report):
    """Interface for buttons embedded in the SVG (not yet documented upstream)."""
    result = []
    for element in (svg_info or {}).get("elements") or []:
        if not element.get("interactive"):
            continue
        data = element.get("data") or {}
        action = _text(data.get("data-afc-action"))
        widget_type = _text(data.get("data-hmi-ui-widget-type"))
        result.append({
            "element_id": element["id"],
            "action": action,
            "widget_type": widget_type,
            "label": _text(data.get("data-hmi-ui-widget-label") or data.get("data-afc-label")),
            "payload": _loads(data.get("data-afc-payload"), report, "data-afc-payload " + element["id"]) or {},
            "role": element.get("role"),
            "source": "svg",
        })
    return result


def _register_signal(signal_map, key, register_id, report, ambiguous):
    """Register a PF signal key (``sensor:<id>:<field>``) -> register id.

    PF keys carry the *local* id only; plants spanning several controllers
    can reuse ids.  The first resolution wins, later different resolutions
    are reported once as ambiguous (bindings keep their own exact identity).
    """
    if not key or not register_id:
        return
    existing = signal_map.get(key)
    if existing is None:
        signal_map[key] = register_id
    elif existing != register_id and key not in ambiguous:
        ambiguous.add(key)
        report["notes"].append("signal key {} is ambiguous across controllers ({} vs {}); "
                               "bindings use their exact identity".format(key, existing, register_id))


def _attach_source_identity(source, identity):
    """Expose the resolved identity on the source object (frontend reads ``source.identity``)."""
    if _is_dict(source) and _is_dict(identity):
        source["identity"] = copy.deepcopy(identity)


def _resolve_condition_identity(source, target_binding_id, bindings, signal_map, context):
    """Resolve style/alarm conditions via target binding, same-source binding or signal map."""
    target_binding = next((b for b in bindings if b["binding_id"] == target_binding_id), None)
    if target_binding is None:
        target_binding = next((b for b in bindings if b.get("source") and b["source"]["key"] == source["key"]), None)
    if target_binding is None and source["key"] in signal_map:
        return {"register_id": signal_map[source["key"]], "controller_uuid": None,
                "resolution": "signal_map", "field": source["field"]}
    element_id = target_binding["element_id"] if target_binding else ""
    return resolve_binding_identity(source, element_id, context)


def adapt_plant(sources, entity_model=None, **kwargs):
    """Build ``afc.plant.v1`` from ``{plant_id, name, svg_text, bundle, project, signals}``."""
    report = {"warnings": [], "unresolved": [], "dropped": [], "notes": []}
    bundle = _loads(sources.get("bundle"), report, "bundle")
    project = _loads(sources.get("project"), report, "project")
    signals = _loads(sources.get("signals"), report, "signals")
    svg_text = sources.get("svg_text") or ""
    if not svg_text and _is_dict(project) and project.get("svgContent"):
        svg_text = _text(project.get("svgContent"))
        report["notes"].append("svg taken from project.svgContent")
    svg_info = None
    if svg_text:
        try:
            svg_info = sanitize_svg(svg_text)
        except Exception as exc:
            report["warnings"].append("svg could not be parsed: {}".format(exc))
    detected = detect_export_version(bundle, project, svg_info, report)
    snapshot_models, snapshot_summary = _snapshot_entity_models(svg_info, report) if svg_info else ([], None)
    raw_hmi = locate_hmi_model(bundle, project)
    if raw_hmi is None and svg_info is not None:
        raw_hmi = synthesize_from_svg(svg_info, report)
    hmi = normalize_hmi_model(raw_hmi)
    views = [normalize_view(view) for view in hmi["views"]]
    widgets = [normalize_widget(widget, report) for widget in hmi["widgets"]]
    widgets_by_id = {widget["widget_id"]: widget for widget in widgets if widget["widget_id"]}
    bindings = []
    for binding in hmi["bindings"]:
        normalized = normalize_binding(binding, widgets_by_id, report)
        if normalized:
            bindings.append(normalized)
    styles = [normalize_style(style, report) for style in hmi["styles"]]
    alarms = [normalize_alarm(alarm, report) for alarm in hmi["alarms"]]
    animations_raw = list(hmi["event_animations"])
    if svg_info and svg_info.get("animations_text"):
        embedded = _loads(svg_info["animations_text"], report, "svg animations")
        if isinstance(embedded, list) and not animations_raw:
            animations_raw = [item for item in embedded if _is_dict(item)]
            report["notes"].append("animations taken from SVG metadata")
    animations = [normalize_animation(animation, report) for animation in animations_raw]
    plant_entities = _plant_entities(bundle, project, report, entity_model)
    context = {
        "assignments": _assignment_index(project, bundle, svg_info),
        "bundle": bundle,
        "bundle_io": _bundle_io_index(bundle),
        "entity_model": entity_model,
        "snapshot_models": snapshot_models + ([plant_entities] if plant_entities else []),
        "report": report,
    }
    signal_map = {}
    ambiguous = set()
    signals = []
    for binding in bindings:
        identity = resolve_binding_identity(binding["source"], binding["element_id"], context)
        binding["identity"] = identity
        _attach_source_identity(binding["source"], identity)
        if identity and identity.get("register_id") and binding["source"]:
            _register_signal(signal_map, binding["source"]["key"], identity["register_id"], report, ambiguous)
            if identity["register_id"] not in signals:
                signals.append(identity["register_id"])
        if binding["interaction"] and binding["interaction"].get("op") == "actuator.write":
            write_key = signal_key("actuator", binding["interaction"]["actuator_id"], "value")
            identity_for_write = resolve_binding_identity(
                {"kind": "actuator", "id": binding["interaction"]["actuator_id"], "field": "value", "key": write_key},
                binding["element_id"], context)
            binding["interaction"]["identity"] = identity_for_write
            if identity_for_write and identity_for_write.get("register_id"):
                _register_signal(signal_map, write_key, identity_for_write["register_id"], report, ambiguous)
                if identity_for_write["register_id"] not in signals:
                    signals.append(identity_for_write["register_id"])
    for collection, field in ((styles, "when"), (alarms, "condition")):
        for item in collection:
            condition = item.get(field)
            if condition and condition.get("source"):
                condition["identity"] = _resolve_condition_identity(
                    condition["source"], item.get("target_binding_id"), bindings, signal_map, context)
                _attach_source_identity(condition["source"], condition["identity"])
                if condition["identity"].get("register_id"):
                    _register_signal(signal_map, condition["source"]["key"], condition["identity"]["register_id"],
                                     report, ambiguous)
                    if condition["identity"]["register_id"] not in signals:
                        signals.append(condition["identity"]["register_id"])
    for animation in animations:
        source = animation["trigger"].get("source")
        if source:
            identity = resolve_binding_identity(source, animation["target"]["element_id"], context)
            if not identity.get("register_id") and source["key"] in signal_map:
                context["report"]["unresolved"] = [
                    entry for entry in context["report"]["unresolved"]
                    if not (entry.get("kind") == source["kind"] and entry.get("id") == source["id"]
                            and entry.get("element_id") == animation["target"]["element_id"])]
                identity = {"register_id": signal_map[source["key"]], "controller_uuid": None,
                            "resolution": "signal_map", "field": source["field"]}
            animation["trigger"]["identity"] = identity
            _attach_source_identity(source, identity)
            if identity and identity.get("register_id"):
                _register_signal(signal_map, source["key"], identity["register_id"], report, ambiguous)
                if identity["register_id"] not in signals:
                    signals.append(identity["register_id"])
    if svg_info is not None and not svg_info.get("ids"):
        report["warnings"].append("svg carries no element ids; bindings cannot be anchored")
    if _is_dict(signals) and _is_dict(signals.get("signals")):
        for key in signals["signals"]:
            if key not in signal_map:
                report["notes"].append("signals.json key without binding: " + _text(key))
    svg_ids = set(svg_info.get("ids") or []) if svg_info else set()
    for binding in bindings:
        if svg_ids and binding["element_id"] not in svg_ids:
            report["warnings"].append("binding {} targets unknown SVG element {}".format(
                binding["binding_id"], binding["element_id"]))
    plant_id = _text(sources.get("plant_id")) or "plant"
    name = _text(sources.get("name")) or (_text(project.get("display_name") or project.get("name")) if _is_dict(project) else "") or plant_id
    return {
        "schema": PLANT_SCHEMA,
        "adapter": {"name": ADAPTER_NAME, "version": ADAPTER_VERSION},
        "plant_id": plant_id,
        "name": name,
        "description": _text(sources.get("description")) or (_text(project.get("description")) if _is_dict(project) else ""),
        "source": {
            "svg_file": _text(sources.get("svg_file")),
            "bundle_file": _text(sources.get("bundle_file")),
            "project_file": _text(sources.get("project_file")),
            "signals_file": _text(sources.get("signals_file")),
            "detected": detected,
            "snapshot": snapshot_summary,
        },
        "svg": {
            "text": svg_info["svg"] if svg_info else "",
            "view_box": svg_info["view_box"] if svg_info else [0, 0, 1000, 600],
            "ids": svg_info["ids"] if svg_info else [],
            "layer_changes": svg_info["layer_changes"] if svg_info else [],
            "removed_active_content": svg_info["removed_active_content"] if svg_info else 0,
        },
        "hmi_version": hmi["version"],
        "active_view_id": hmi["active_view_id"],
        "policy": hmi["policy"],
        "views": views,
        "widgets": widgets,
        "bindings": bindings,
        "styles": styles,
        "alarms": alarms,
        "animations": animations,
        "interactive_elements": _interactive_elements(svg_info, report),
        "signal_map": signal_map,
        "signals": signals,
        "element_map": _element_map(bindings, context["assignments"], svg_info),
        "plant_entities": plant_entities,
        "report": report,
    }


def plant_summary(plant):
    return {
        "plant_id": plant.get("plant_id"), "name": plant.get("name"),
        "hmi_version": plant.get("hmi_version"),
        "views": len(plant.get("views") or []), "widgets": len(plant.get("widgets") or []),
        "bindings": len(plant.get("bindings") or []), "styles": len(plant.get("styles") or []),
        "alarms": len(plant.get("alarms") or []), "animations": len(plant.get("animations") or []),
        "interactive_elements": len(plant.get("interactive_elements") or []),
        "unresolved": len((plant.get("report") or {}).get("unresolved") or []),
        "warnings": len((plant.get("report") or {}).get("warnings") or []),
        "detected": (plant.get("source") or {}).get("detected"),
    }
