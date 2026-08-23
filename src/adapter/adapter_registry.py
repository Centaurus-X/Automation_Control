# -*- coding: utf-8 -*-

# src/adapter/adapter_registry.py

"""Adapter registry: version detection and dispatch for plant and config sources.

What it is:
    The table that maps detected artefact families to adapter functions.
    Today it contains the Plant Factory export adapter (``pf_export``, hmi_ui
    v1/v2, schema 1/5/8/9) and the device_state_norm adapter (V9 node, V8
    cross, grouped heap, PF projection, legacy).

Why it is needed:
    When a future Plant Factory release changes the export (new hmi_ui
    version, new data attributes) a new adapter entry is added here and
    documented in ``docs/ADAPTER_GUIDE_DE.md``; the renderer and the register
    stay untouched.

How it works:
    ``adapt_plant_sources(sources, entity_model)`` asks every registered
    plant adapter whether it accepts the sources (``detect``) and uses the
    first match with the highest priority.  ``describe_adapters`` exposes the
    table to the UI settings view.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import json

from src.adapter import pf_export_adapter
from src.adapter import v9_config_adapter


# =============================================================================
# DETECTION FUNCTIONS
# =============================================================================

def _detect_pf_export(sources):
    """Accept anything that looks like a Plant Factory artefact set."""
    score = 0
    for key in ("bundle", "project"):
        document = sources.get(key)
        if isinstance(document, str):
            try:
                document = json.loads(document)
            except ValueError:
                document = None
        if isinstance(document, dict):
            if "hmi_ui" in document or "hmi" in document:
                score += 50
            if "elements" in document or "devices" in document:
                score += 20
    svg_text = sources.get("svg_text") or ""
    if "data-hmi-ui-" in svg_text or "data-pf-" in svg_text or "svg-element" in svg_text:
        score += 30
    if svg_text and score == 0:
        score = 5  # plain SVG: still rendered, bindings synthesised from attributes
    return score


PLANT_ADAPTERS = [
    {
        "name": "pf_export",
        "version": pf_export_adapter.ADAPTER_VERSION,
        "description": "Plant Factory V6x HMI/SCADA export (hmi_ui v1/v2, bundle/project/SVG)",
        "supports": {"hmi_versions": list(pf_export_adapter.SUPPORTED_HMI_VERSIONS),
                     "schema_versions": [1, 5, 8, 9], "svg_kinds": ["bundle_export", "canvas_save", "plain"]},
        "detect": _detect_pf_export,
        "adapt": pf_export_adapter.adapt_plant,
        "priority": 100,
    },
]

CONFIG_ADAPTERS = [
    {
        "name": "device_state_norm",
        "version": v9_config_adapter.ADAPTER_VERSION,
        "description": "device_state_norm V9 node / V8 cross / grouped / PF projection / legacy",
        "supports": {"formats": ["v9_node", "v8_cross", "v9_grouped", "pf_projection", "legacy"]},
        "detect": v9_config_adapter.detect_config_format,
        "adapt": v9_config_adapter.adapt_config,
        "priority": 100,
    },
]


# =============================================================================
# DISPATCH
# =============================================================================

def select_plant_adapter(sources):
    best = None
    best_score = 0
    for adapter in sorted(PLANT_ADAPTERS, key=_priority_key, reverse=True):
        score = adapter["detect"](sources)
        if score > best_score:
            best, best_score = adapter, score
    return best, best_score


def _priority_key(adapter):
    return int(adapter.get("priority") or 0)


def adapt_plant_sources(sources, entity_model=None):
    adapter, score = select_plant_adapter(sources)
    if adapter is None:
        return {
            "schema": pf_export_adapter.PLANT_SCHEMA, "adapter": {"name": "none", "version": "0"},
            "plant_id": sources.get("plant_id") or "plant", "name": sources.get("name") or "plant",
            "svg": {"text": "", "view_box": [0, 0, 1000, 600], "ids": []},
            "views": [], "widgets": [], "bindings": [], "styles": [], "alarms": [], "animations": [],
            "interactive_elements": [], "signal_map": {}, "element_map": {}, "plant_entities": None,
            "report": {"warnings": ["no adapter accepted the plant sources"], "unresolved": [], "dropped": []},
        }
    plant = adapter["adapt"](sources, entity_model)
    plant["adapter"]["detection_score"] = score
    return plant


def adapt_config_document(document, **kwargs):
    adapter = CONFIG_ADAPTERS[0]
    return adapter["adapt"](document, **kwargs)


def describe_adapters():
    return {
        "plant": [{key: value for key, value in adapter.items() if key not in ("detect", "adapt")}
                  for adapter in PLANT_ADAPTERS],
        "config": [{key: value for key, value in adapter.items() if key not in ("detect", "adapt")}
                   for adapter in CONFIG_ADAPTERS],
    }
