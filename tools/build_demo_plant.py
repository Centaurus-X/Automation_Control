#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# tools/build_demo_plant.py

"""Generate the demo plant ``cfg/plants/demo_reactor`` in Plant Factory export format.

What it is:
    A reproducible generator for a reactor P&ID (PF-PID-V1 symbol style) with
    the bundle JSON (``hmi_ui`` widgets, bindings, styles, alarms, event
    animations), ``signals.json`` and ``plant.yaml`` - exactly the artefact set
    Plant Factory V64_r5 exports for HMI/SCADA.

Why it is needed:
    The shipped example projects either lack element ids or reference I/O that
    does not exist in the runtime shards.  This demo binds every widget to real
    entities of ``device_state_data_v9_node_fn-01`` so the simulator, the
    adapter and the UI can be verified end to end.

How it works:
    ``python3 tools/build_demo_plant.py`` writes the files; the SVG carries
    the PF data attributes (``data-hmi-ui-*``, ``data-controller-id`` ...),
    the animation metadata block and an embedded configuration snapshot.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import hashlib
import html
import json
import os
import sys

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

from src.library.json_canon import canonical_text  # noqa: E402


# =============================================================================
# CONSTANTS
# =============================================================================

PLANT_DIR = os.path.join(ROOT, "cfg", "plants", "demo_reactor")
SHARD_PATH = os.path.join(ROOT, "cfg", "shards", "device_state_data_v9_node_fn-01.json")
CTRL = {
    1: "cded47f3-4dc5-5439-9aa6-73f0fff5e335",
    2: "62671112-766c-59ed-b0ff-30a49d48f747",
    3: "d11032fa-33db-56de-a4ed-7e16cca3ded7",
    4: "82fb9eb0-3fd9-5db5-a04e-7f06e405cfdf",
}

PID_STYLE = """
.pf-pid-v1 .pid-outline{fill:var(--pid-surface,#ffffff);stroke:var(--pid-outline,#334155);stroke-width:2.2;stroke-linecap:round;stroke-linejoin:round;vector-effect:non-scaling-stroke}
.pf-pid-v1 .pid-detail{fill:none;stroke:var(--pid-detail,#64748b);stroke-width:1.4;stroke-linecap:round;stroke-linejoin:round;vector-effect:non-scaling-stroke}
.pf-pid-v1 .pid-primary{fill:none;stroke:var(--pid-primary,#2563eb);stroke-width:2.2;stroke-linecap:round;stroke-linejoin:round;vector-effect:non-scaling-stroke}
.pf-pid-v1 .pid-flow{fill:none;stroke:var(--pid-flow,#0891b2);stroke-width:2.2;stroke-linecap:round;stroke-linejoin:round;vector-effect:non-scaling-stroke}
.pf-pid-v1 .pid-state-fill{fill:var(--pid-state-soft,#d1fae5);stroke:var(--pid-state,#10b981);stroke-width:2.2;stroke-linecap:round;stroke-linejoin:round;vector-effect:non-scaling-stroke}
.pf-pid-v1 .pid-warning{fill:none;stroke:var(--pid-warning,#f59e0b);stroke-width:2.2;stroke-linecap:round;stroke-linejoin:round;vector-effect:non-scaling-stroke}
.pf-pid-v1 .pid-muted-fill{fill:var(--pid-muted-fill,#e2e8f0);stroke:var(--pid-detail,#64748b);stroke-width:1.4;vector-effect:non-scaling-stroke}
.pf-pid-v1 .pid-terminal{fill:var(--pid-surface,#ffffff);stroke:var(--pid-outline,#334155);stroke-width:1.4;vector-effect:non-scaling-stroke}
.pf-pid-v1 text{font-family:Public Sans,Arial,sans-serif;fill:var(--pid-outline,#334155)}
.pid-pipe{fill:none;stroke:var(--pid-flow,#0891b2);stroke-width:3;stroke-linecap:round;stroke-linejoin:round}
.pid-signal{fill:none;stroke:var(--pid-detail,#64748b);stroke-width:1.4;stroke-dasharray:5 4}
.pid-label{font-family:Public Sans,Arial,sans-serif;font-size:11px;font-weight:700;fill:var(--pid-text,#0f172a)}
.pid-sub{font-family:Public Sans,Arial,sans-serif;font-size:8.5px;fill:var(--pid-detail,#64748b)}
"""


# =============================================================================
# ELEMENT DEFINITIONS
# =============================================================================

def element_definitions():
    """Return the plant equipment with geometry, symbol family and I/O binding."""
    return [
        {"id": "tank_feed", "tag": "T-101", "name": "Feed Tank", "family": "tank", "x": 60, "y": 140, "w": 90, "h": 120,
         "role": "sensor", "controller_id": 4, "sensor_id": 1, "sensor_type": "level", "address": 17,
         "function_type": "read_holding_registers", "alias": "Feed Tank Level"},
        {"id": "pump_feed", "tag": "P-101", "name": "Feed Pump", "family": "centrifugal-pump", "x": 200, "y": 300, "w": 90, "h": 80,
         "role": "actuator", "controller_id": 1, "actuator_id": 2, "actuator_type": "water_pump", "address": 513,
         "function_type": "write_coil", "alias": "Feed Pump"},
        {"id": "valve_feed", "tag": "V-101", "name": "Feed Valve", "family": "valve", "x": 330, "y": 318, "w": 60, "h": 44,
         "role": "actuator", "controller_id": 2, "actuator_id": 1, "actuator_type": "solenoid_valve", "address": 514,
         "function_type": "write_coil", "alias": "Feed Valve"},
        {"id": "reactor", "tag": "R-201", "name": "Main Reactor", "family": "jacketed-reactor", "x": 440, "y": 150, "w": 140, "h": 190,
         "role": "sensor", "controller_id": 2, "sensor_id": 1, "sensor_type": "temperature", "address": 1,
         "function_type": "read_holding_registers", "alias": "Reactor Temperature"},
        {"id": "heater", "tag": "E-201", "name": "Heating Coil", "family": "heater", "x": 600, "y": 250, "w": 80, "h": 70,
         "role": "actuator", "controller_id": 2, "actuator_id": 3, "actuator_type": "heating_coil", "address": 524,
         "function_type": "write_register", "alias": "Heater Output"},
        {"id": "stirrer", "tag": "M-201", "name": "Stirrer Motor", "family": "motor", "x": 470, "y": 70, "w": 80, "h": 60,
         "role": "actuator", "controller_id": 3, "actuator_id": 1, "actuator_type": "stirrer_motor", "address": 526,
         "function_type": "write_register", "alias": "Stirrer Speed"},
        {"id": "pressure_reactor", "tag": "PT-201", "name": "Reactor Pressure", "family": "instrument", "x": 610, "y": 130, "w": 56, "h": 56,
         "role": "sensor", "controller_id": 2, "sensor_id": 2, "sensor_type": "pressure", "address": 2,
         "function_type": "read_holding_registers", "alias": "Reactor Pressure"},
        {"id": "valve_vent", "tag": "V-202", "name": "Vent Valve", "family": "valve", "x": 640, "y": 60, "w": 60, "h": 44,
         "role": "actuator", "controller_id": 2, "actuator_id": 2, "actuator_type": "valve", "address": 515,
         "function_type": "write_coil", "alias": "Vent Valve"},
        {"id": "condenser", "tag": "E-301", "name": "Condenser", "family": "heat-exchanger", "x": 760, "y": 150, "w": 100, "h": 80,
         "role": "sensor", "controller_id": 2, "sensor_id": 5, "sensor_type": "temperature", "address": 13,
         "function_type": "read_holding_registers", "alias": "Condenser Temperature"},
        {"id": "cooling_pump", "tag": "P-301", "name": "Cooling Pump", "family": "centrifugal-pump", "x": 770, "y": 290, "w": 90, "h": 80,
         "role": "actuator", "controller_id": 2, "actuator_id": 4, "actuator_type": "cooling_pump", "address": 516,
         "function_type": "write_coil", "alias": "Cooling Pump"},
        {"id": "flow_product", "tag": "FT-301", "name": "Product Flow", "family": "instrument", "x": 900, "y": 260, "w": 56, "h": 56,
         "role": "sensor", "controller_id": 2, "sensor_id": 6, "sensor_type": "flow", "address": 8,
         "function_type": "read_holding_registers", "alias": "Product Flow"},
        {"id": "valve_product", "tag": "FCV-301", "name": "Product Control Valve", "family": "control-valve", "x": 900, "y": 330, "w": 60, "h": 50,
         "role": "actuator", "controller_id": 2, "actuator_id": 5, "actuator_type": "valve", "address": 546,
         "function_type": "write_register", "alias": "Product Valve Position"},
        {"id": "tank_product", "tag": "T-301", "name": "Product Tank", "family": "tank", "x": 1010, "y": 230, "w": 90, "h": 120,
         "role": "sensor", "controller_id": 2, "sensor_id": 4, "sensor_type": "temperature", "address": 7,
         "function_type": "read_holding_registers", "alias": "Product Temperature"},
        {"id": "valve_out", "tag": "V-302", "name": "Outlet Valve", "family": "valve", "x": 1020, "y": 380, "w": 60, "h": 44,
         "role": "actuator", "controller_id": 1, "actuator_id": 1, "actuator_type": "valve", "address": 512,
         "function_type": "write_coil", "alias": "Outlet Valve"},
        {"id": "sensor_jacket", "tag": "TT-202", "name": "Jacket Temperature", "family": "instrument", "x": 380, "y": 190, "w": 56, "h": 56,
         "role": "sensor", "controller_id": 3, "sensor_id": 3, "sensor_type": "temperature", "address": 12,
         "function_type": "read_holding_registers", "alias": "Jacket Temperature"},
        {"id": "switch_door", "tag": "ZS-201", "name": "Hatch Switch", "family": "switch", "x": 380, "y": 110, "w": 56, "h": 40,
         "role": "sensor", "controller_id": 3, "sensor_id": 2, "sensor_type": "proximity", "address": 5,
         "function_type": "read_coil", "alias": "Hatch Closed"},
    ]


def pipes():
    return [
        "M150 200 H180 V340 H200", "M290 340 H330", "M390 340 H440 V300",
        "M580 245 H600", "M510 130 V150", "M580 190 H620 M638 186 V150",
        "M670 82 H700", "M580 230 H760", "M860 190 H960 V230 H1010",
        "M860 330 H900", "M960 355 H1010", "M1055 350 V380", "M1055 424 V450 H1120",
        "M770 330 H740 V230 M740 230 H760",
    ]


def signals():
    return ["M638 130 V110 H760", "M408 190 V150 H440", "M956 288 H980 V355 H960"]


# =============================================================================
# SYMBOL RENDERING
# =============================================================================

def symbol_body(family, w, h):
    """Return the inner PF-PID-V1 body for a symbol family (viewBox 0 0 w h)."""
    if family == "tank":
        return (
            '<path class="pid-outline" d="M14 14 C14 6 {w1} 6 {w1} 14 L{w1} {h1} C{w1} {h2} 14 {h2} 14 {h1} Z"/>'
            '<path class="pid-state-fill" data-pf-state-target="level" d="M16 {l1} C16 {l0} {w2} {l0} {w2} {l1} L{w2} {h1} C{w2} {h3} 16 {h3} 16 {h1} Z"/>'
            '<path class="pid-detail" d="M14 14 C14 22 {w1} 22 {w1} 14"/>'
        ).format(w1=w - 14, w2=w - 16, h1=h - 18, h2=h - 8, h3=h - 12, l0=h * 0.55 - 4, l1=h * 0.55)
    if family == "centrifugal-pump":
        return (
            '<path class="pid-flow" d="M0 40 H17 M73 40 H90"/>'
            '<circle class="pid-state-fill" data-pf-state-target="body" cx="45" cy="40" r="27"/>'
            '<path class="pid-primary" data-pf-state-target="rotor" d="M34 23 L62 40 L34 57 Z"/>'
        )
    if family == "valve":
        return (
            '<path class="pid-flow" d="M0 22 H10 M50 22 H60"/>'
            '<path class="pid-state-fill" data-pf-state-target="valve" d="M10 6 L30 22 L10 38 Z M50 6 L30 22 L50 38 Z"/>'
            '<path class="pid-detail" d="M30 22 V6 M20 6 H40"/>'
        )
    if family == "control-valve":
        return (
            '<path class="pid-flow" d="M0 32 H10 M50 32 H60"/>'
            '<path class="pid-state-fill" data-pf-state-target="valve" d="M10 16 L30 32 L10 48 Z M50 16 L30 32 L50 48 Z"/>'
            '<path class="pid-detail" d="M30 32 V12"/>'
            '<path class="pid-primary" data-pf-state-target="actuator" d="M18 12 A12 10 0 0 1 42 12 Z"/>'
        )
    if family == "jacketed-reactor":
        return (
            '<path class="pid-outline" d="M20 30 C20 14 120 14 120 30 L120 150 C120 178 20 178 20 150 Z"/>'
            '<path class="pid-detail" data-pf-state-target="heat" d="M12 60 V150 C12 186 128 186 128 150 V60"/>'
            '<path class="pid-state-fill" data-pf-state-target="level" d="M24 96 C24 90 116 90 116 96 L116 150 C116 170 24 170 24 150 Z"/>'
            '<path class="pid-primary" data-pf-state-target="rotor" d="M70 30 V120 M52 110 H88 M58 95 H82"/>'
            '<path class="pid-flow" d="M0 150 H20 M120 95 H140"/>'
        )
    if family == "heater":
        return (
            '<rect class="pid-outline" x="6" y="10" width="68" height="50" rx="6"/>'
            '<path class="pid-warning" data-pf-state-target="heat" d="M14 48 L22 24 L30 48 L38 24 L46 48 L54 24 L62 48"/>'
            '<path class="pid-flow" d="M0 35 H6"/>'
        )
    if family == "motor":
        return (
            '<circle class="pid-outline" cx="40" cy="30" r="24"/>'
            '<text x="40" y="35" text-anchor="middle" font-size="16" font-weight="700">M</text>'
            '<path class="pid-primary" data-pf-state-target="rotor" d="M40 54 V60"/>'
        )
    if family == "instrument":
        return (
            '<circle class="pid-outline" cx="28" cy="28" r="24"/>'
            '<circle class="pid-state-fill" data-pf-state-target="body" cx="28" cy="28" r="17"/>'
            '<path class="pid-detail" d="M8 28 H48"/>'
        )
    if family == "heat-exchanger":
        return (
            '<rect class="pid-outline" x="12" y="14" width="76" height="52" rx="26"/>'
            '<path class="pid-primary" data-pf-state-target="coolant" d="M12 40 L30 26 L50 54 L70 26 L88 40"/>'
            '<path class="pid-flow" d="M0 40 H12 M88 40 H100"/>'
        )
    if family == "switch":
        return (
            '<rect class="pid-outline" x="6" y="8" width="44" height="24" rx="4"/>'
            '<circle class="pid-state-fill" data-pf-state-target="signal" cx="18" cy="20" r="6"/>'
            '<path class="pid-detail" d="M28 20 H44"/>'
        )
    return '<rect class="pid-outline" x="4" y="4" width="{}" height="{}"/>'.format(w - 8, h - 8)


def render_element(element, binding):
    w, h = element["w"], element["h"]
    attributes = [
        'id="{}"'.format(element["id"]), 'class="svg-element pf-pid-v1-entity"', 'role="group"',
        'aria-label="{} {}"'.format(element["tag"], html.escape(element["name"])),
        'data-template-id="{}"'.format(element["family"]), 'data-standard="PF-PID-V1"',
        'data-symbol-type="{}"'.format(element["family"]), 'data-entity-tag="{}"'.format(element["tag"]),
        'data-runtime-state="ready"', 'data-hmi-auto-create="false"',
        'data-hmi-role="{}"'.format(element["role"]), 'data-controller-id="{}"'.format(element["controller_id"]),
        'data-bus-type="modbus"', 'data-address="{}"'.format(element["address"]),
        'data-function-type="{}"'.format(element["function_type"]), 'data-alias="{}"'.format(html.escape(element["alias"])),
        'transform="translate({}, {})"'.format(element["x"], element["y"]),
    ]
    if element["role"] == "sensor":
        attributes.append('data-sensor-id="{}"'.format(element["sensor_id"]))
    else:
        attributes.append('data-actuator-id="{}"'.format(element["actuator_id"]))
    if binding:
        widget = binding["_widget"]
        attributes.extend([
            'data-hmi-binding-id="{}"'.format(binding["binding_id"]), 'data-hmi-view-id="main"',
            'data-hmi-ui-binding-id="{}"'.format(binding["binding_id"]),
            'data-hmi-ui-widget-id="{}"'.format(binding["widget_id"]), 'data-hmi-ui-view-id="main"',
            'data-hmi-ui-anchor="{}"'.format(binding["placement"]["anchor"]),
            'data-hmi-ui-dx="{}"'.format(binding["placement"]["dx"]), 'data-hmi-ui-dy="{}"'.format(binding["placement"]["dy"]),
            'data-hmi-ui-source-kind="{}"'.format(binding["source"]["kind"] if binding.get("source") else ""),
            'data-hmi-ui-source-field="{}"'.format(binding["source"]["field"] if binding.get("source") else ""),
            'data-hmi-ui-widget-type="{}"'.format(widget["type"]),
            'data-hmi-ui-widget-label="{}"'.format(html.escape(widget["config"].get("label") or widget["name"])),
        ])
        if binding.get("source"):
            id_field = {"sensor": "sensor_id", "actuator": "actuator_id", "state": "state_id"}[binding["source"]["kind"]]
            attributes.append('data-hmi-ui-{}="{}"'.format(id_field.replace("_", "-"), binding["source"][id_field]))
    body = symbol_body(element["family"], w, h)
    return (
        '<g {attrs}>\n'
        '  <g class="svg-element-content">\n'
        '    <svg class="symbol-viewport pf-pid-v1" viewBox="0 0 {w} {h}" width="{w}" height="{h}" overflow="visible" '
        'data-pf-standard="PF-PID-V1" data-pf-family="{family}" preserveAspectRatio="xMidYMid meet">\n'
        '      <g data-pf-role="body">{body}</g>\n'
        '    </svg>\n'
        '  </g>\n'
        '  <g class="element-label">\n'
        '    <text class="pid-label element-tag-label" x="{cx}" y="{ly}" text-anchor="middle">{tag}</text>\n'
        '    <text class="pid-sub element-description-label" x="{cx}" y="{ly2}" text-anchor="middle">{name}</text>\n'
        '  </g>\n'
        '</g>'
    ).format(attrs=" ".join(attributes), w=w, h=h, family=element["family"], body=body,
             cx=w / 2.0, ly=h + 14, ly2=h + 26, tag=element["tag"], name=html.escape(element["name"]))


# =============================================================================
# HMI MODEL
# =============================================================================

def widget_for(element):
    base = {"variant": "default", "size": "sm", "shape": "rounded", "classes": [], "bg_color": "",
            "text_color": "", "border_color": "", "border_width": 1, "svg_target_classes": []}
    if element["role"] == "sensor":
        if element["function_type"] == "read_coil":
            config = dict(base, mode="class", default_state="ok",
                          states=[{"name": "ok", "class": "ok-green"}, {"name": "warn", "class": "warn-yellow"},
                                  {"name": "alarm", "class": "alarm-red"}])
            return {"type": "indicator", "name": element["alias"], "config": config}
        config = dict(base, mode="replace_text", prefix="", suffix="", fallback="--")
        return {"type": "text", "name": element["alias"], "config": config}
    if element["function_type"] == "write_coil":
        config = dict(base, label_on="ON", label_off="OFF", sync_mode="follow_source", variant="primary", shape="pill")
        return {"type": "toggle", "name": element["alias"], "config": config}
    unit = "V" if element["actuator_id"] in (3, 5) and element["controller_id"] == 2 else ""
    config = dict(base, min=0, max=10 if unit == "V" else 65535, step=0.1 if unit == "V" else 1,
                  label=element["alias"], unit=unit)
    return {"type": "slider", "name": element["alias"], "config": config}


SLIDER_PLACEMENTS = {
    "stirrer": {"anchor": "top", "dx": 0, "dy": -40},
    "heater": {"anchor": "bottom", "dx": 20, "dy": 48},
    "valve_product": {"anchor": "bottom", "dx": -30, "dy": 48},
}


def build_hmi_model(elements):
    widgets, bindings = [], []
    units = {"temperature": "°C", "pressure": "mA", "flow": "mA", "level": "%", "proximity": ""}
    decimals = {"temperature": 1, "pressure": 2, "flow": 2, "level": 1, "proximity": 0}
    for element in elements:
        widget = widget_for(element)
        widget_id = "w_" + element["id"]
        binding_id = "b_" + element["id"]
        widgets.append({"widget_id": widget_id, "type": widget["type"], "name": widget["name"], "view_id": "main",
                        "origin": "explicit", "auto_created": False, "config": widget["config"]})
        if element["role"] == "sensor":
            source = {"kind": "sensor", "sensor_id": element["sensor_id"], "field": "value"}
            interaction = None
            fmt = {"unit": units.get(element["sensor_type"], ""), "decimals": decimals.get(element["sensor_type"], 1)}
        else:
            source = {"kind": "actuator", "actuator_id": element["actuator_id"], "field": "value"}
            if widget["type"] == "toggle":
                interaction = {"action": "actuator_set", "mode": "toggle", "target": {"actuator_id": element["actuator_id"]}, "value": 1}
            else:
                interaction = {"action": "actuator_set", "mode": "set_value", "target": {"actuator_id": element["actuator_id"]}, "value": 0}
            fmt = {"unit": widget["config"].get("unit", ""), "decimals": 1 if widget["type"] == "slider" else 0}
        anchor = "top" if element["y"] > 120 else "bottom"
        placement = {"anchor": anchor, "dx": 0, "dy": -22 if anchor == "top" else 36}
        if widget["type"] == "slider":
            # Wide widgets get explicit, collision-free placements (PF editors set dx/dy the same way).
            placement = SLIDER_PLACEMENTS.get(element["id"], {"anchor": "bottom", "dx": 0, "dy": 48})
        binding = {"binding_id": binding_id, "view_id": "main", "widget_id": widget_id, "element_id": element["id"],
                   "source": source, "interaction": interaction, "format": fmt,
                   "transform": {"scale": 1, "offset": 0, "clamp": [None, None]},
                   "placement": placement}
        binding["_widget"] = widgets[-1]
        bindings.append(binding)
    styles = [
        {"style_id": "s_temp_ok", "view_id": "main", "target": {"binding_id": "b_reactor"},
         "when": {"type": "sensor_cmp", "sensor_id": 1, "field": "value", "op": "<", "value": 500},
         "apply": {"classes_add_widget": ["ok-green"], "classes_remove_widget": ["warn-yellow", "alarm-red"],
                   "classes_add_svg": ["ok-green"], "classes_remove_svg": ["warn-yellow", "alarm-red"],
                   "classes_add": ["ok-green"], "classes_remove": ["warn-yellow", "alarm-red"]},
         "priority": 50, "meta": {"generator": "threshold_wizard", "level": "ok", "warn": 500, "alarm": 580}},
        {"style_id": "s_temp_warn", "view_id": "main", "target": {"binding_id": "b_reactor"},
         "when": {"type": "sensor_cmp", "sensor_id": 1, "field": "value", "op": ">=", "value": 500},
         "apply": {"classes_add_widget": ["warn-yellow"], "classes_remove_widget": ["ok-green"],
                   "classes_add_svg": ["warn-yellow"], "classes_remove_svg": ["ok-green"],
                   "classes_add": ["warn-yellow"], "classes_remove": ["ok-green"]},
         "priority": 60, "meta": {"generator": "threshold_wizard", "level": "warn", "warn": 500, "alarm": 580}},
        {"style_id": "s_temp_alarm", "view_id": "main", "target": {"binding_id": "b_reactor"},
         "when": {"type": "sensor_cmp", "sensor_id": 1, "field": "value", "op": ">=", "value": 580},
         "apply": {"classes_add_widget": ["alarm-red"], "classes_remove_widget": ["warn-yellow", "ok-green"],
                   "classes_add_svg": ["alarm-red"], "classes_remove_svg": ["warn-yellow", "ok-green"],
                   "classes_add": ["alarm-red"], "classes_remove": ["warn-yellow", "ok-green"]},
         "priority": 70, "meta": {"generator": "threshold_wizard", "level": "alarm", "warn": 500, "alarm": 580}},
        {"style_id": "s_level_low", "view_id": "main", "target": {"binding_id": "b_tank_feed"},
         "when": {"type": "sensor_cmp", "sensor_id": 1, "field": "value", "op": "<", "value": 15},
         "apply": {"classes_add_widget": ["warn-yellow"], "classes_remove_widget": [],
                   "classes_add_svg": ["warn-yellow"], "classes_remove_svg": [],
                   "classes_add": ["warn-yellow"], "classes_remove": []},
         "priority": 50, "meta": {"generator": "manual"}},
    ]
    alarms = [
        {"alarm_id": "a_reactor_high", "view_id": "main",
         "source": {"kind": "sensor", "sensor_id": 1, "field": "value"},
         "condition": {"type": "sensor_cmp", "sensor_id": 1, "field": "value", "op": ">=", "value": 580},
         "severity": "CRITICAL", "latching": True, "ack_required": True, "message": "Reactor temperature high",
         "target": {"binding_id": "b_reactor"},
         "apply": {"classes_add_widget": ["alarm-red", "hmi-anim-blink"], "classes_remove_widget": [],
                   "classes_add_svg": ["alarm-red", "hmi-anim-blink"], "classes_remove_svg": [],
                   "classes_add": ["alarm-red", "hmi-anim-blink"], "classes_remove": []},
         "visual": {"blink": True, "blink_class": "hmi-anim-blink"}, "meta": {"generator": "threshold_wizard"}},
        {"alarm_id": "a_pressure_high", "view_id": "main",
         "source": {"kind": "sensor", "sensor_id": 2, "field": "value"},
         "condition": {"type": "sensor_cmp", "sensor_id": 2, "field": "value", "op": ">=", "value": 12.5},
         "severity": "WARN", "latching": False, "ack_required": False, "message": "Reactor pressure high",
         "target": {"binding_id": "b_pressure_reactor"},
         "apply": {"classes_add_widget": ["warn-yellow"], "classes_remove_widget": [],
                   "classes_add_svg": ["warn-yellow"], "classes_remove_svg": [],
                   "classes_add": ["warn-yellow"], "classes_remove": []},
         "visual": {"blink": True, "blink_class": "hmi-anim-blink"}, "meta": {"generator": "threshold_wizard"}},
        {"alarm_id": "a_feed_low", "view_id": "main",
         "source": {"kind": "sensor", "sensor_id": 1, "field": "value"},
         "condition": {"type": "sensor_cmp", "sensor_id": 1, "field": "value", "op": "<", "value": 8},
         "severity": "INFO", "latching": False, "ack_required": False, "message": "Feed tank level low",
         "target": {"binding_id": "b_tank_feed"},
         "apply": {"classes_add_widget": ["info-blue"], "classes_remove_widget": [],
                   "classes_add_svg": ["info-blue"], "classes_remove_svg": [],
                   "classes_add": ["info-blue"], "classes_remove": []},
         "visual": {"blink": False, "blink_class": ""}, "meta": {"generator": "manual"}},
    ]
    animations = [
        {"schema": "plant-factory.svg-event-animation", "schema_version": 1, "animation_id": "svg_anim_pump_feed",
         "name": "Feed pump running", "enabled": True, "view_id": "main",
         "trigger": {"type": "signal", "source": {"kind": "actuator", "actuator_id": 2, "field": "value"},
                     "operator": "truthy", "value": 1, "event_name": "", "alarm_id": "", "mode": "while_true", "hold_ms": 1600},
         "target": {"element_id": "pump_feed", "part_selector": "[data-pf-state-target=\"rotor\"]"},
         "effect": {"preset": "rotate", "type": "rotate", "color": "#22c55e", "secondary_color": "#f59e0b",
                    "duration_ms": 1200, "intensity": 1.08, "level": 0.72, "opacity": 0.55}},
        {"schema": "plant-factory.svg-event-animation", "schema_version": 1, "animation_id": "svg_anim_pump_cooling",
         "name": "Cooling pump running", "enabled": True, "view_id": "main",
         "trigger": {"type": "signal", "source": {"kind": "actuator", "actuator_id": 4, "field": "value"},
                     "operator": "truthy", "value": 1, "event_name": "", "alarm_id": "", "mode": "while_true", "hold_ms": 1600},
         "target": {"element_id": "cooling_pump", "part_selector": "[data-pf-state-target=\"rotor\"]"},
         "effect": {"preset": "rotate", "type": "rotate", "color": "#38bdf8", "secondary_color": "#f59e0b",
                    "duration_ms": 1200, "intensity": 1.08, "level": 0.72, "opacity": 0.55}},
        {"schema": "plant-factory.svg-event-animation", "schema_version": 1, "animation_id": "svg_anim_heater",
         "name": "Heater glow", "enabled": True, "view_id": "main",
         "trigger": {"type": "signal", "source": {"kind": "actuator", "actuator_id": 3, "field": "value"},
                     "operator": ">", "value": 0.5, "event_name": "", "alarm_id": "", "mode": "while_true", "hold_ms": 1600},
         "target": {"element_id": "heater", "part_selector": "[data-pf-state-target=\"heat\"]"},
         "effect": {"preset": "temperature", "type": "temperature", "color": "#ef4444", "secondary_color": "#f59e0b",
                    "duration_ms": 1800, "intensity": 1.3, "level": 0.72, "opacity": 0.55}},
        {"schema": "plant-factory.svg-event-animation", "schema_version": 1, "animation_id": "svg_anim_reactor_heat",
         "name": "Reactor jacket heating", "enabled": True, "view_id": "main",
         "trigger": {"type": "signal", "source": {"kind": "state", "state_id": 1, "field": "value_id"},
                     "operator": "==", "value": 1, "event_name": "", "alarm_id": "", "mode": "while_true", "hold_ms": 1600},
         "target": {"element_id": "reactor", "part_selector": "[data-pf-state-target=\"heat\"]"},
         "effect": {"preset": "color_stroke", "type": "stroke", "color": "#ef4444", "secondary_color": "#f59e0b",
                    "duration_ms": 1000, "intensity": 1.2, "level": 0.72, "opacity": 0.55}},
        {"schema": "plant-factory.svg-event-animation", "schema_version": 1, "animation_id": "svg_anim_level",
         "name": "Feed tank level", "enabled": True, "view_id": "main",
         "trigger": {"type": "signal", "source": {"kind": "sensor", "sensor_id": 1, "field": "value"},
                     "operator": ">=", "value": 0, "event_name": "", "alarm_id": "", "mode": "while_true", "hold_ms": 1600},
         "target": {"element_id": "tank_feed", "part_selector": "[data-pf-state-target=\"level\"]"},
         "effect": {"preset": "level", "type": "level", "color": "#0ea5e9", "secondary_color": "#f59e0b",
                    "duration_ms": 800, "intensity": 1.0, "level": 0.5, "opacity": 0.55}},
        {"schema": "plant-factory.svg-event-animation", "schema_version": 1, "animation_id": "svg_anim_valve_out",
         "name": "Outlet valve open", "enabled": True, "view_id": "main",
         "trigger": {"type": "signal", "source": {"kind": "actuator", "actuator_id": 1, "field": "value"},
                     "operator": "truthy", "value": 1, "event_name": "", "alarm_id": "", "mode": "while_true", "hold_ms": 1600},
         "target": {"element_id": "valve_out", "part_selector": "[data-pf-state-target=\"valve\"]"},
         "effect": {"preset": "color_fill", "type": "fill", "color": "#22c55e", "secondary_color": "#ef4444",
                    "duration_ms": 600, "intensity": 1.0, "level": 0.72, "opacity": 0.55}},
        {"schema": "plant-factory.svg-event-animation", "schema_version": 1, "animation_id": "svg_anim_alarm_reactor",
         "name": "Reactor alarm pulse", "enabled": True, "view_id": "main",
         "trigger": {"type": "alarm", "source": None, "operator": ">=", "value": 1, "event_name": "",
                     "alarm_id": "a_reactor_high", "mode": "while_true", "hold_ms": 1600},
         "target": {"element_id": "reactor", "part_selector": ""},
         "effect": {"preset": "pulse", "type": "pulse", "color": "#ef4444", "secondary_color": "#f59e0b",
                    "duration_ms": 900, "intensity": 1.15, "level": 0.72, "opacity": 0.55}},
    ]
    model = {
        "version": 2, "active_view_id": "main",
        "views": [{"view_id": "main", "name": "Reactor Overview", "svg_ref": "main", "tags": ["default", "v64"],
                   "config": {"background": {"mode": "auto", "color": ""}}}],
        "widgets": widgets, "bindings": bindings, "styles": styles, "alarms": alarms,
        "event_animations": animations,
        "policy": {"auto_create_widgets": False, "button_policy": "optional_explicit_only",
                   "process_symbol_drop_policy": "never_create_control"},
    }
    return model


# =============================================================================
# BUNDLE JSON
# =============================================================================

def build_bundle(elements, hmi, shard):
    used = {"sensors": set(), "actuators": set()}
    for element in elements:
        if element["role"] == "sensor":
            used["sensors"].add((CTRL[element["controller_id"]], element["sensor_id"]))
        else:
            used["actuators"].add((CTRL[element["controller_id"]], element["actuator_id"]))
    sensors = [row for row in shard["sensors"] if (row["controller_uuid"], row["sensor_id"]) in used["sensors"]]
    actuators = [row for row in shard["actuators"] if (row["controller_uuid"], row["actuator_id"]) in used["actuators"]]
    controllers = []
    for row in shard["controllers"]:
        entry = dict(row)
        entry["controller_id"] = row["controller_id"]
        controllers.append(entry)
    alias_by_key = {}
    for element in elements:
        key = (element["role"], element["controller_id"], element.get("sensor_id") or element.get("actuator_id"))
        alias_by_key[key] = element["alias"]
    for row in sensors:
        row["alias"] = alias_by_key.get(("sensor", row["local_controller_id"], row["sensor_id"]), "")
        row["sensor_type"] = next((e["sensor_type"] for e in elements if e["role"] == "sensor"
                                   and CTRL[e["controller_id"]] == row["controller_uuid"] and e["sensor_id"] == row["sensor_id"]), "")
    for row in actuators:
        row["alias"] = alias_by_key.get(("actuator", row["local_controller_id"], row["actuator_id"]), "")
        row["actuator_type"] = next((e["actuator_type"] for e in elements if e["role"] == "actuator"
                                     and CTRL[e["controller_id"]] == row["controller_uuid"] and e["actuator_id"] == row["actuator_id"]), "")
    clean_hmi = json.loads(json.dumps({key: value for key, value in hmi.items()}, default=_strip_private))
    hmi_bindings = [{"binding_id": b["binding_id"], "view_id": "main", "element_id": b["element_id"],
                     "role": b["source"]["kind"], "source": {"type": b["source"]["kind"],
                                                             b["source"]["kind"] + "_id": b["source"][b["source"]["kind"] + "_id"]},
                     "widget": {"type": b["_widget"]["type"], "label": b["_widget"]["name"]}} for b in hmi["bindings"]]
    bundle = {
        "meta": [], "sites": [], "nodes": [], "local_node": [], "site_controller_map": [],
        "controllers": controllers, "virtual_controllers": [], "modbus_functions": shard["modbus_functions"],
        "scaling_profiles": shard["scaling_profiles"], "sensor_types": shard["sensor_types"],
        "actuator_types": shard["actuator_types"], "sensors": sensors, "actuators": actuators,
        "process_modes": shard["process_modes"], "process_values": shard["process_values"],
        "parameter_generic_templates": shard["parameter_generic_templates"],
        "schema_mappings": shard["schema_mappings"], "pid_configs": shard["pid_configs"],
        "control_method_templates": shard["control_method_templates"], "control_methods": shard["control_methods"],
        "processes": shard["processes"], "process_states": shard["process_states"], "filters": shard["filters"],
        "timers": shard["timers"], "rule_engine": shard["rule_engine"], "rules": [],
        "__v9": {}, "schema_version": 9,
        "hmi_bindings": hmi_bindings, "hmi_ui": clean_hmi, "hmi": clean_hmi,
        "hmi_ui_report": {"dropped_bindings": [], "kept_bindings": len(hmi["bindings"]),
                          "event_animations": {"valid": True, "count": len(hmi["event_animations"]), "errors": [], "warnings": []},
                          "plant_drawing": {"valid": True, "errors": [], "warnings": [], "counts": {}}},
        "elements": [{"id": e["id"], "templateId": e["family"], "name": e["name"], "tag": e["tag"],
                      "x": e["x"], "y": e["y"], "width": e["w"], "height": e["h"], "standard": "PF-PID-V1"} for e in elements],
        "connections": [], "plant_drawing": {"schema": "plant-factory.plant-drawing", "version": 1, "entities": []},
    }
    return bundle


def _strip_private(value):
    if isinstance(value, dict):
        return {k: v for k, v in value.items() if not str(k).startswith("_")}
    raise TypeError("unsupported")


def clean_json(value):
    if isinstance(value, dict):
        return {k: clean_json(v) for k, v in value.items() if not str(k).startswith("_")}
    if isinstance(value, list):
        return [clean_json(item) for item in value]
    return value


# =============================================================================
# SVG ASSEMBLY
# =============================================================================

def build_svg(elements, hmi, shard):
    bindings_by_element = {b["element_id"]: b for b in hmi["bindings"]}
    animations_json = json.dumps(clean_json(hmi["event_animations"]), ensure_ascii=False)
    config_text = canonical_text(shard)
    snapshot = {
        "snapshot_version": 1, "kind": "plant_factory_config_snapshot", "captured_at": "2026-08-22T12:00:00.000Z",
        "producer": "Automated_SVG_Integration 64_r5", "project": "demo_reactor",
        "notes": "AFC demo export generated by tools/build_demo_plant.py",
        "configs": [{"role": "node_local", "scope": "node_local", "version": 9, "node_id": "fn-01",
                     "owner_node_id": "", "domain_id": "", "source": "GET /api/v9/shard/fn-01",
                     "section_counts": {key: len(val) for key, val in shard.items() if isinstance(val, list)},
                     "fingerprint": hashlib.sha256(config_text.encode("utf-8")).hexdigest(), "fingerprint_source": "local",
                     "text_sha256": hashlib.sha256(config_text.encode("utf-8")).hexdigest(),
                     "text_bytes": len(config_text.encode("utf-8")), "text": config_text,
                     "authority": {"authority_epoch": None, "scope_revision": None, "execution_epoch": None, "source": "meta"}}],
    }
    snapshot["payload_sha256"] = hashlib.sha256(canonical_text(snapshot["configs"]).encode("utf-8")).hexdigest()
    snapshot_text = json.dumps(snapshot, ensure_ascii=False)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        'viewBox="20 20 1140 470" preserveAspectRatio="xMidYMid meet" role="img" '
        'aria-label="Demo Reactor HMI" class="afc-demo-plant" data-pf-standard="PF-PID-V1">',
        '<style data-hmi-animation="1">' + PID_STYLE + '</style>',
        '<metadata id="pf-svg-event-animations" data-schema="plant-factory.svg-event-animation" data-schema-version="1">'
        + html.escape(animations_json)
        + '<plantfactory:snapshot xmlns:plantfactory="urn:plantfactory:snapshot:1" version="1" '
          'captured-at="2026-08-22T12:00:00.000Z" configs="1">' + html.escape(snapshot_text)
        + '</plantfactory:snapshot></metadata>',
        '<title>HMI demo_reactor</title>',
        '<rect x="20" y="20" width="1140" height="470" rx="12" class="pf-sheet" fill="none" stroke="var(--pid-detail,#64748b)" stroke-dasharray="6 6" opacity="0.5"/>',
        '<g id="connections-layer">',
    ]
    for index, path in enumerate(pipes()):
        parts.append('<path id="conn_pipe_{}" class="connection-line pid-pipe" data-type="process" d="{}"/>'.format(index, path))
    for index, path in enumerate(signals()):
        parts.append('<path id="conn_signal_{}" class="connection-line pid-signal" data-type="signal" d="{}"/>'.format(index, path))
    parts.append('</g>')
    parts.append('<g id="elements-layer">')
    for element in elements:
        parts.append(render_element(element, bindings_by_element.get(element["id"])))
    parts.append('</g>')
    parts.append(svg_buttons())
    parts.append('<text x="40" y="470" class="pid-sub">Demo Reactor - PF-PID-V1 export for Automation Frontend Control (fn-01)</text>')
    parts.append('</svg>')
    return "\n".join(parts)


def svg_buttons():
    """Buttons embedded in the SVG (AFC interface: data-afc-action + data-afc-payload)."""
    vent = json.dumps({"controller_uuid": CTRL[2], "actuator_id": 2, "value": True})
    navigate = json.dumps({"view": "trends"})
    return (
        '<g id="svg-buttons" class="afc-svg-buttons" role="group" aria-label="SVG buttons">'
        '<g id="btn_vent_open" class="afc-svg-button" role="button" tabindex="0" data-afc-action="actuator.write" '
        "data-afc-payload='" + vent + "' data-afc-label=\"Open vent valve\">"
        '<rect x="40" y="40" width="150" height="30" rx="6" fill="var(--accent,#0d6efd)" opacity="0.9"/>'
        '<text x="115" y="60" text-anchor="middle" fill="#fff" font-size="13" font-family="sans-serif" font-weight="600">Open vent (SVG)</text>'
        '</g>'
        '<g id="btn_trends" class="afc-svg-button" role="button" tabindex="0" data-afc-action="navigate" '
        "data-afc-payload='" + navigate + "' data-afc-label=\"Open trends\">"
        '<rect x="200" y="40" width="120" height="30" rx="6" fill="none" stroke="var(--accent,#0d6efd)" stroke-width="2"/>'
        '<text x="260" y="60" text-anchor="middle" fill="var(--pid-text,#0f172a)" font-size="13" font-family="sans-serif">Trends</text>'
        '</g>'
        '</g>'
    )


# =============================================================================
# MAIN
# =============================================================================

def main():
    with open(SHARD_PATH, "r", encoding="utf-8") as handle:
        shard = json.load(handle)
    elements = element_definitions()
    hmi = build_hmi_model(elements)
    os.makedirs(PLANT_DIR, exist_ok=True)
    svg_text = build_svg(elements, hmi, shard)
    bundle = build_bundle(elements, hmi, shard)
    signals_template = {"_hinweis": "Signal template exported by Plant Factory; keys are <kind>:<id>:<field>",
                        "signals": {}}
    for binding in hmi["bindings"]:
        source = binding["source"]
        key = "{}:{}:{}".format(source["kind"], source[source["kind"] + "_id"], source["field"])
        signals_template["signals"][key] = 0
    with open(os.path.join(PLANT_DIR, "demo_reactor.svg"), "w", encoding="utf-8") as handle:
        handle.write(svg_text)
    with open(os.path.join(PLANT_DIR, "demo_reactor.json"), "w", encoding="utf-8") as handle:
        json.dump(clean_json(bundle), handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    with open(os.path.join(PLANT_DIR, "signals.json"), "w", encoding="utf-8") as handle:
        json.dump(signals_template, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    with open(os.path.join(PLANT_DIR, "plant.yaml"), "w", encoding="utf-8") as handle:
        handle.write("plant_id: demo_reactor\n"
                     "name: Demo Reactor (fn-01)\n"
                     "description: Ketonic decarboxylation reactor - generated PF-PID-V1 export bound to the fn-01 shard\n"
                     "svg: demo_reactor.svg\n"
                     "bundle: demo_reactor.json\n"
                     "signals: signals.json\n"
                     "node_ids: [fn-01]\n"
                     "order: 10\n"
                     "enabled: true\n")
    for stale in ("demo_reactor.project.json",):
        path = os.path.join(PLANT_DIR, stale)
        if os.path.exists(path):
            os.remove(path)
    print("demo plant written to", PLANT_DIR, "elements", len(elements), "bindings", len(hmi["bindings"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
