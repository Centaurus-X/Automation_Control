# -*- coding: utf-8 -*-

# src/core/plant_registry.py

"""Plant registry: discovery of Plant Factory exports and adapter dispatch.

What it is:
    Functions that scan ``cfg/plants``, detect the export artefacts of every
    plant (SVG, bundle JSON, project JSON, signals.json, optional
    ``plant.yaml``), run the matching adapter and cache the canonical
    ``afc.plant.v1`` models.

Why it is needed:
    New plants must be added by dropping an export into a folder - no code
    changes.  The registry is the single place that decides which adapter
    handles which artefact version.

How it works:
    ``create_plant_registry(config, entity_model_provider)`` returns
    ``list``, ``get``, ``reload`` and ``models``.  Detection order for JSON
    files: ``plant.yaml`` overrides; otherwise a file containing ``hmi_ui`` and
    ``sensors`` is a bundle, a file containing ``elements``/``devices`` is a
    project, ``signals.json`` is the signal template.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import json
import logging
import os
import time

from functools import partial

from src.adapter.adapter_registry import adapt_plant_sources, describe_adapters
from src.adapter.pf_export_adapter import plant_summary
from src.library.config_loader import read_yaml_file


LOGGER = logging.getLogger("afc.plants")


# =============================================================================
# DISCOVERY
# =============================================================================

def _read_text(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def _classify_json(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError):
        return None, None
    if not isinstance(document, dict):
        return None, None
    if "signals" in document and len(document) <= 2:
        return "signals", document
    if "hmi_ui" in document and ("sensors" in document or "schema_version" in document):
        return "bundle", document
    if "elements" in document or "devices" in document or "svgContent" in document:
        return "project", document
    if "hmi_ui" in document or "hmi" in document:
        return "bundle", document
    return None, document


def discover_plants(directory):
    """Return ``[{plant_id, name, path, svg, bundle, project, signals, manifest}]``."""
    plants = []
    if not directory or not os.path.isdir(directory):
        return plants
    entries = sorted(os.listdir(directory))
    loose_svgs = {}
    for entry in entries:
        full = os.path.join(directory, entry)
        if os.path.isdir(full):
            plants.append(_discover_folder(full, entry))
        elif entry.lower().endswith(".svg"):
            loose_svgs[os.path.splitext(entry)[0]] = full
    for stem, svg_path in loose_svgs.items():
        candidate = {"plant_id": stem, "name": stem, "path": directory, "svg": svg_path,
                     "bundle": None, "project": None, "signals": None, "manifest": {}, "enabled": True}
        json_path = os.path.join(directory, stem + ".json")
        if os.path.isfile(json_path):
            kind, _document = _classify_json(json_path)
            if kind in ("bundle", "project"):
                candidate[kind] = json_path
        plants.append(candidate)
    return [plant for plant in plants if plant.get("svg") or plant.get("bundle") or plant.get("project")]


def _discover_folder(folder, name):
    manifest = {}
    for manifest_name in ("plant.yaml", "plant.yml", "plant.json"):
        manifest_path = os.path.join(folder, manifest_name)
        if os.path.isfile(manifest_path):
            manifest = read_yaml_file(manifest_path) or {}
            break
    candidate = {"plant_id": str(manifest.get("plant_id") or name), "name": str(manifest.get("name") or name),
                 "description": str(manifest.get("description") or ""), "path": folder,
                 "svg": None, "bundle": None, "project": None, "signals": None,
                 "manifest": manifest, "enabled": manifest.get("enabled", True) is not False,
                 "node_ids": list(manifest.get("node_ids") or []), "order": int(manifest.get("order") or 100)}
    for key in ("svg", "bundle", "project", "signals"):
        if manifest.get(key):
            candidate[key] = os.path.join(folder, str(manifest[key]))
    for entry in sorted(os.listdir(folder)):
        full = os.path.join(folder, entry)
        lowered = entry.lower()
        if lowered.endswith(".svg") and not candidate["svg"]:
            candidate["svg"] = full
        elif lowered.endswith(".json") and lowered not in ("plant.json",):
            kind, _document = _classify_json(full)
            if kind and not candidate.get(kind):
                candidate[kind] = full
    return candidate


# =============================================================================
# LOADING
# =============================================================================

def _load_plant(registry, candidate):
    sources = {
        "plant_id": candidate["plant_id"], "name": candidate.get("name"),
        "description": candidate.get("description"),
        "svg_file": candidate.get("svg"), "bundle_file": candidate.get("bundle"),
        "project_file": candidate.get("project"), "signals_file": candidate.get("signals"),
        "manifest": candidate.get("manifest") or {},
    }
    try:
        sources["svg_text"] = _read_text(candidate["svg"]) if candidate.get("svg") else ""
        sources["bundle"] = _read_text(candidate["bundle"]) if candidate.get("bundle") else None
        sources["project"] = _read_text(candidate["project"]) if candidate.get("project") else None
        sources["signals"] = _read_text(candidate["signals"]) if candidate.get("signals") else None
    except OSError as exc:
        LOGGER.error("plant %s could not be read: %s", candidate["plant_id"], exc)
        return None
    entity_model = registry["entity_model_provider"]() if callable(registry["entity_model_provider"]) else None
    plant = adapt_plant_sources(sources, entity_model)
    plant["loaded_at"] = time.time()
    plant["enabled"] = candidate.get("enabled", True)
    plant["order"] = candidate.get("order", 100)
    plant["node_ids"] = candidate.get("node_ids") or []
    plant["path"] = candidate.get("path")
    return plant


def reload_plants(registry):
    registry["plants"] = {}
    candidates = discover_plants(registry["directory"])
    for candidate in candidates:
        plant = _load_plant(registry, candidate)
        if plant is not None:
            registry["plants"][plant["plant_id"]] = plant
            summary = plant_summary(plant)
            LOGGER.info("plant %s loaded: %s bindings, %s alarms, %s animations, %s unresolved, %s warnings",
                        plant["plant_id"], summary["bindings"], summary["alarms"], summary["animations"],
                        summary["unresolved"], summary["warnings"])
    registry["loaded_at"] = time.time()
    return list_plants(registry)


def list_plants(registry):
    result = []
    for plant in sorted(registry["plants"].values(), key=partial(_plant_sort_key)):
        summary = plant_summary(plant)
        summary.update({"description": plant.get("description"), "enabled": plant.get("enabled", True),
                        "order": plant.get("order", 100), "node_ids": plant.get("node_ids"),
                        "adapter": plant.get("adapter"), "loaded_at": plant.get("loaded_at"),
                        "default": plant["plant_id"] == registry["default"]})
        result.append(summary)
    return result


def _plant_sort_key(plant):
    return (int(plant.get("order") or 100), str(plant.get("name") or ""))


def get_plant(registry, plant_id):
    plant = registry["plants"].get(str(plant_id))
    if plant is None and not plant_id and registry["plants"]:
        plant = registry["plants"].get(registry["default"]) or next(iter(registry["plants"].values()))
    return plant


def plant_entity_models(registry):
    return [plant.get("plant_entities") for plant in registry["plants"].values()
            if isinstance(plant.get("plant_entities"), dict)]


def create_plant_registry(config, entity_model_provider):
    registry = {
        "directory": (config.get("plants") or {}).get("directory"),
        "default": str((config.get("plants") or {}).get("default") or ""),
        "entity_model_provider": entity_model_provider,
        "plants": {}, "loaded_at": None,
        "adapters": describe_adapters(),
    }
    registry["list"] = partial(list_plants, registry)
    registry["get"] = partial(get_plant, registry)
    registry["reload"] = partial(reload_plants, registry)
    registry["models"] = partial(plant_entity_models, registry)
    reload_plants(registry)
    return registry
