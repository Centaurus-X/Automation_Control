# -*- coding: utf-8 -*-

# src/library/json_canon.py

"""Canonical JSON, fingerprints and bounded JSON preparation.

What it is:
    Pure helper functions that render deterministic JSON exactly the way the
    control plane does (sorted keys, compact separators, UTF-8, no NaN) and
    compute SHA-256 fingerprints over that rendering.

Why it is needed:
    The Worker, Master and Proxy compare scope fingerprints and value hashes
    byte by byte.  A browser cannot reproduce Python float rendering
    (``554.0`` vs ``554``), therefore every hash is computed on the server
    with these functions only.

How it works:
    ``canonical_text`` serialises with ``json.dumps(sort_keys=True,
    separators=(",", ":"), ensure_ascii=False, allow_nan=False)``.
    ``fingerprint`` hashes the UTF-8 bytes.  ``json_ready`` detaches a value
    into a JSON-safe tree with depth/size limits before it leaves the server.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import copy
import datetime
import decimal
import hashlib
import json
import math
import uuid


# =============================================================================
# CONSTANTS
# =============================================================================

DEFAULT_MAX_DEPTH = 32
DEFAULT_MAX_ITEMS = 20000
DEFAULT_MAX_STRING = 4 * 1024 * 1024


# =============================================================================
# CANONICAL RENDERING
# =============================================================================

def canonical_text(value):
    """Render one JSON value exactly like the control plane canonical form."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False)


def canonical_bytes(value):
    return canonical_text(value).encode("utf-8")


def fingerprint(value):
    """Return the lowercase SHA-256 hex digest of the canonical rendering."""
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def text_sha256(text):
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


# =============================================================================
# JSON PREPARATION (DETACH + LIMITS)
# =============================================================================

def _reject_constant(value):
    raise ValueError("non-finite JSON number is forbidden: " + str(value))


def loads_strict(text):
    """Parse JSON text and reject NaN/Infinity constants."""
    return json.loads(text, parse_constant=_reject_constant)


def json_ready(value, **kwargs):
    """Detach ``value`` into a bounded, plain JSON tree.

    Supported scalars: ``None``, ``bool``, ``int``, finite ``float``, ``str``.
    Decimals, datetimes, UUIDs and bytes are rendered as strings, sets are
    sorted into lists.  Depth, item and string limits raise ``ValueError``.
    """
    depth = int(kwargs.get("depth", 1))
    max_depth = int(kwargs.get("max_depth", DEFAULT_MAX_DEPTH))
    max_items = int(kwargs.get("max_items", DEFAULT_MAX_ITEMS))
    max_string = int(kwargs.get("max_string", DEFAULT_MAX_STRING))
    if depth > max_depth:
        raise ValueError("JSON nesting exceeds its limit")
    child = {
        "depth": depth + 1, "max_depth": max_depth,
        "max_items": max_items, "max_string": max_string,
    }
    if isinstance(value, dict):
        if len(value) > max_items:
            raise ValueError("JSON object exceeds its item limit")
        result = {}
        for key, item in value.items():
            result[str(key)] = json_ready(item, **child)
        return result
    if isinstance(value, (list, tuple)):
        if len(value) > max_items:
            raise ValueError("JSON array exceeds its item limit")
        return [json_ready(item, **child) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(json_ready(item, **child) for item in value)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite JSON number is forbidden")
        return value
    if isinstance(value, str):
        if len(value) > max_string:
            raise ValueError("JSON string exceeds its limit")
        return value
    if isinstance(value, decimal.Decimal):
        if not value.is_finite():
            raise ValueError("non-finite JSON number is forbidden")
        return str(value)
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time,
                          datetime.timedelta, uuid.UUID)):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    raise ValueError("unsupported JSON value type: " + type(value).__name__)


def dump_compact(value):
    """Compact, non-sorted JSON for transport (keeps insertion order)."""
    return json.dumps(json_ready(value), separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def dump_pretty(value):
    return json.dumps(json_ready(value), indent=2, ensure_ascii=False,
                      allow_nan=False, sort_keys=True) + "\n"


def detach(value):
    """Deep copy that tolerates non-JSON leaves (used for heap snapshots)."""
    try:
        return copy.deepcopy(value)
    except Exception:
        return json_ready(value)
