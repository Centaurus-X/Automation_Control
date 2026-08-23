# -*- coding: utf-8 -*-

# src/core/state_register.py

"""Generic, dynamic in-heap state register with history and change fan-out.

What it is:
    The single source of truth of the AFC process image.  Every runtime fact
    (sensor value, actuator state, process state, node, operation, upstream
    status, alarm, plant) is an *entity* addressed by ``kind:key``.  The
    register is schema-less: kinds and keys are created on demand from
    configuration and events, never from hard-coded tables.

Why it is needed:
    Browsers need a consistent snapshot plus ordered deltas; charts need
    bounded history; persistence needs a serialisable heap; the command router
    needs optimistic state for pending operations.  One structure serves all.

How it works:
    ``create_register(options)`` returns a plain dictionary.  ``register_put``
    replaces an entity value, assigns a monotonically increasing sequence,
    appends numeric samples to a per-entity ring buffer (for configured kinds)
    and notifies listeners with a compact change record.  Reads return deep
    copies so callers can never mutate the heap by accident.  Access is guarded
    by an ``RLock`` because upstream adapters may deliver from threads.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import copy
import threading
import time

from functools import partial

from src.library.ring_buffer import (
    create_ring, ring_append, ring_from_list, ring_points, ring_to_list)


# =============================================================================
# CONSTANTS
# =============================================================================

REGISTER_VERSION = 1
TERMINAL_OPERATION_STATES = frozenset((
    "CONFIRMED", "WRITE_UNVERIFIED", "FAILED", "REJECTED", "UNCERTAIN",
    "CANCELLED", "COMPLETED", "EXPIRED",
))


# =============================================================================
# CONSTRUCTION
# =============================================================================

def create_register(options=None):
    supplied = dict(options or {})
    return {
        "version": REGISTER_VERSION,
        "options": {
            "history_points": int(supplied.get("history_points", 7200)),
            "history_kinds": tuple(supplied.get("history_kinds") or ("sensor", "actuator")),
            "operation_retention": int(supplied.get("operation_retention", 500)),
        },
        "lock": threading.RLock(),
        "seq": 0,
        "entities": {},
        "kinds": {},
        "history": {},
        "documents": {},
        "listeners": [],
        "created_at": time.time(),
        "statistics": {"puts": 0, "patches": 0, "deletes": 0, "history_samples": 0},
    }


def entity_id(kind, key):
    return "{}:{}".format(kind, key)


def split_entity_id(identifier):
    kind, _sep, key = str(identifier).partition(":")
    return kind, key


# =============================================================================
# LISTENERS
# =============================================================================

def _remove_listener(register, callback):
    with register["lock"]:
        if callback in register["listeners"]:
            register["listeners"].remove(callback)


def register_subscribe(register, callback):
    """Register a change listener and return an unsubscribe function."""
    with register["lock"]:
        register["listeners"].append(callback)
    return partial(_remove_listener, register, callback)


def _notify(register, change):
    for listener in list(register["listeners"]):
        try:
            listener(change)
        except Exception:
            # A failing listener must never corrupt the register.
            continue


# =============================================================================
# HISTORY
# =============================================================================

def _history_sample(value):
    """Return a numeric sample from a value dictionary or scalar."""
    candidate = value
    if isinstance(value, dict):
        candidate = value.get("value")
        if candidate is None:
            candidate = value.get("command_value")
    if isinstance(candidate, bool):
        return 1.0 if candidate else 0.0
    if isinstance(candidate, (int, float)):
        return float(candidate)
    return None


def _append_history(register, identifier, timestamp, value):
    sample = _history_sample(value)
    if sample is None:
        return
    ring = register["history"].get(identifier)
    if ring is None:
        ring = create_ring(register["options"]["history_points"])
        register["history"][identifier] = ring
    ring_append(ring, timestamp, sample)
    register["statistics"]["history_samples"] += 1


def register_history(register, identifier, **kwargs):
    with register["lock"]:
        ring = register["history"].get(identifier)
        if ring is None:
            return []
        return ring_points(ring, **kwargs)


def register_history_ids(register):
    with register["lock"]:
        return sorted(register["history"].keys())


# =============================================================================
# WRITE ACCESS
# =============================================================================

def register_put(register, kind, key, value, **kwargs):
    """Replace the value of ``kind:key`` and broadcast one change record.

    Keyword arguments:
        meta      -- dictionary merged into the entity meta data
        ts        -- sample timestamp (epoch seconds); defaults to now
        history   -- override history recording (``True``/``False``)
        silent    -- do not notify listeners (bulk restore)
    """
    identifier = entity_id(kind, key)
    timestamp = float(kwargs.get("ts") or time.time())
    with register["lock"]:
        register["seq"] += 1
        sequence = register["seq"]
        entity = register["entities"].get(identifier)
        if entity is None:
            entity = {
                "id": identifier, "kind": str(kind), "key": str(key),
                "value": None, "meta": {}, "ts": timestamp, "seq": sequence,
                "created_seq": sequence, "updates": 0,
            }
            register["entities"][identifier] = entity
            register["kinds"].setdefault(str(kind), set()).add(identifier)
        entity["value"] = copy.deepcopy(value)
        if isinstance(kwargs.get("meta"), dict):
            entity["meta"].update(copy.deepcopy(kwargs["meta"]))
        entity["ts"] = timestamp
        entity["seq"] = sequence
        entity["updates"] += 1
        register["statistics"]["puts"] += 1
        record_history = kwargs.get("history")
        if record_history is None:
            record_history = str(kind) in register["options"]["history_kinds"]
        if record_history:
            _append_history(register, identifier, timestamp, entity["value"])
        if str(kind) == "operation":
            _prune_operations(register)
        change = {
            "op": "put", "id": identifier, "kind": entity["kind"], "key": entity["key"],
            "value": copy.deepcopy(entity["value"]), "meta": copy.deepcopy(entity["meta"]),
            "ts": timestamp, "seq": sequence,
        }
    if not kwargs.get("silent"):
        _notify(register, change)
    return change


def register_patch(register, kind, key, patch, **kwargs):
    """Shallow-merge ``patch`` into the dictionary value of ``kind:key``."""
    identifier = entity_id(kind, key)
    with register["lock"]:
        entity = register["entities"].get(identifier)
        current = copy.deepcopy(entity["value"]) if entity and isinstance(entity["value"], dict) else {}
        current.update(copy.deepcopy(patch or {}))
        register["statistics"]["patches"] += 1
    return register_put(register, kind, key, current, **kwargs)


def register_delete(register, kind, key, **kwargs):
    identifier = entity_id(kind, key)
    with register["lock"]:
        entity = register["entities"].pop(identifier, None)
        if entity is None:
            return None
        register["kinds"].get(str(kind), set()).discard(identifier)
        register["history"].pop(identifier, None)
        register["seq"] += 1
        register["statistics"]["deletes"] += 1
        change = {
            "op": "delete", "id": identifier, "kind": str(kind), "key": str(key),
            "value": None, "meta": {}, "ts": time.time(), "seq": register["seq"],
        }
    if not kwargs.get("silent"):
        _notify(register, change)
    return change


def _prune_operations(register):
    retention = register["options"]["operation_retention"]
    identifiers = register["kinds"].get("operation") or set()
    if len(identifiers) <= retention:
        return
    terminal = []
    for identifier in identifiers:
        entity = register["entities"].get(identifier)
        value = entity["value"] if entity and isinstance(entity["value"], dict) else {}
        if str(value.get("state") or "").upper() in TERMINAL_OPERATION_STATES:
            terminal.append((entity["seq"], identifier))
    terminal.sort()
    for _seq, identifier in terminal[:max(0, len(identifiers) - retention)]:
        register["entities"].pop(identifier, None)
        identifiers.discard(identifier)


# =============================================================================
# READ ACCESS
# =============================================================================

def register_get(register, kind, key):
    with register["lock"]:
        entity = register["entities"].get(entity_id(kind, key))
        return copy.deepcopy(entity) if entity else None


def register_get_value(register, kind, key, default=None):
    entity = register_get(register, kind, key)
    return entity["value"] if entity else default


def register_list(register, kind):
    with register["lock"]:
        identifiers = sorted(register["kinds"].get(str(kind)) or ())
        return [copy.deepcopy(register["entities"][identifier]) for identifier in identifiers]


def register_kinds(register):
    with register["lock"]:
        return {kind: len(ids) for kind, ids in register["kinds"].items()}


def register_snapshot(register, **kwargs):
    """Return ``{seq, entities:{id: entity}}`` optionally limited to ``kinds``."""
    kinds = kwargs.get("kinds")
    with register["lock"]:
        entities = {}
        for identifier, entity in register["entities"].items():
            if kinds and entity["kind"] not in kinds:
                continue
            entities[identifier] = copy.deepcopy(entity)
        return {"seq": register["seq"], "entities": entities, "ts": time.time()}


def register_changes_since(register, sequence):
    """Return entities updated after ``sequence`` (used for cheap resyncs)."""
    with register["lock"]:
        return [copy.deepcopy(entity) for entity in register["entities"].values()
                if entity["seq"] > int(sequence)]


# =============================================================================
# DOCUMENTS (LARGE CONFIGURATION OBJECTS)
# =============================================================================

def register_set_document(register, name, document, **kwargs):
    with register["lock"]:
        register["seq"] += 1
        entry = {
            "name": str(name), "document": copy.deepcopy(document),
            "meta": copy.deepcopy(kwargs.get("meta") or {}),
            "ts": time.time(), "seq": register["seq"],
        }
        register["documents"][str(name)] = entry
        change = {
            "op": "document", "id": "document:" + str(name), "kind": "document",
            "key": str(name), "value": None, "meta": copy.deepcopy(entry["meta"]),
            "ts": entry["ts"], "seq": entry["seq"],
        }
    if not kwargs.get("silent"):
        _notify(register, change)
    return entry


def register_get_document(register, name):
    with register["lock"]:
        entry = register["documents"].get(str(name))
        return copy.deepcopy(entry) if entry else None


def register_list_documents(register):
    with register["lock"]:
        return [{"name": entry["name"], "meta": copy.deepcopy(entry["meta"]),
                 "ts": entry["ts"], "seq": entry["seq"]}
                for entry in register["documents"].values()]


# =============================================================================
# PERSISTENCE
# =============================================================================

def register_to_persistable(register, **kwargs):
    """Serialise entities, history and documents for JSON persistence."""
    include_history = kwargs.get("include_history", True)
    include_documents = kwargs.get("include_documents", True)
    with register["lock"]:
        payload = {
            "version": REGISTER_VERSION,
            "saved_at": time.time(),
            "seq": register["seq"],
            "entities": copy.deepcopy(register["entities"]),
            "history": {},
            "documents": {},
            "statistics": copy.deepcopy(register["statistics"]),
        }
        if include_history:
            for identifier, ring in register["history"].items():
                payload["history"][identifier] = ring_to_list(ring)
        if include_documents:
            payload["documents"] = copy.deepcopy(register["documents"])
    return payload


def register_restore(register, payload, **kwargs):
    """Restore a persisted payload; existing entities are overwritten."""
    if not isinstance(payload, dict):
        return {"ok": False, "error": "payload must be an object"}
    restored = {"entities": 0, "history": 0, "documents": 0}
    skip_kinds = set(kwargs.get("skip_kinds") or ("upstream", "log"))
    with register["lock"]:
        for identifier, entity in (payload.get("entities") or {}).items():
            if not isinstance(entity, dict) or entity.get("kind") in skip_kinds:
                continue
            kind = str(entity.get("kind") or split_entity_id(identifier)[0])
            key = str(entity.get("key") or split_entity_id(identifier)[1])
            register_put(register, kind, key, entity.get("value"),
                         meta=entity.get("meta") or {}, ts=entity.get("ts"),
                         history=False, silent=True)
            restored["entities"] += 1
        for identifier, samples in (payload.get("history") or {}).items():
            register["history"][identifier] = ring_from_list(
                register["options"]["history_points"], samples)
            restored["history"] += 1
        for name, entry in (payload.get("documents") or {}).items():
            if isinstance(entry, dict) and "document" in entry:
                register_set_document(register, name, entry["document"],
                                      meta=entry.get("meta") or {}, silent=True)
                restored["documents"] += 1
        register["seq"] = max(register["seq"], int(payload.get("seq") or 0))
    return {"ok": True, "restored": restored}


def register_statistics(register):
    with register["lock"]:
        return {
            "seq": register["seq"],
            "entities": len(register["entities"]),
            "kinds": {kind: len(ids) for kind, ids in register["kinds"].items()},
            "history_series": len(register["history"]),
            "documents": len(register["documents"]),
            "listeners": len(register["listeners"]),
            "statistics": copy.deepcopy(register["statistics"]),
            "created_at": register["created_at"],
        }
