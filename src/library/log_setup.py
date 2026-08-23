# -*- coding: utf-8 -*-

# src/library/log_setup.py

"""Logging setup and an in-memory log ring for the UI diagnostics view.

What it is:
    ``configure_logging`` installs a concise console format; ``create_log_ring``
    returns a bounded list of recent records that the server exposes to the
    browser over the WebSocket as ``log`` entities.

Why it is needed:
    Operators need to see recent server events (upstream reconnects, rejected
    commands) inside the HMI without shell access.

How it works:
    A ``logging.Handler`` subclass would be the usual approach, but classes
    are forbidden by the project rules.  Instead ``attach_ring_handler`` wires
    a ``logging.Handler`` instance whose ``emit`` attribute is replaced by a
    bound partial function that appends to the ring.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import collections
import logging
import time

from functools import partial


# =============================================================================
# CONSOLE LOGGING
# =============================================================================

def configure_logging(level_name):
    level = getattr(logging, str(level_name or "INFO").upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    logging.getLogger("websockets").setLevel(logging.WARNING)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    return logging.getLogger("afc")


# =============================================================================
# IN-MEMORY LOG RING
# =============================================================================

def create_log_ring(capacity):
    return {"records": collections.deque(maxlen=max(10, int(capacity or 500))), "seq": 0}


def _ring_emit(ring, listeners, record):
    ring["seq"] += 1
    entry = {
        "seq": ring["seq"],
        "ts": time.time(),
        "level": record.levelname,
        "logger": record.name,
        "message": record.getMessage(),
    }
    ring["records"].append(entry)
    for listener in list(listeners):
        try:
            listener(entry)
        except Exception:
            pass


def attach_ring_handler(ring, listeners, level=logging.INFO):
    handler = logging.Handler(level)
    handler.emit = partial(_ring_emit, ring, listeners)
    logging.getLogger().addHandler(handler)
    return handler


def ring_entries(ring, limit=200):
    records = list(ring["records"])
    return records[-int(limit):] if limit else records
