# -*- coding: utf-8 -*-

# src/library/ring_buffer.py

"""Fixed-capacity time series ring buffer.

What it is:
    A tiny functional ring buffer for ``(timestamp, value)`` samples stored in
    a pre-allocated list, with O(1) append and ordered iteration.

Why it is needed:
    Sensor history for charts must be bounded, allocation-free in steady state
    and cheap to snapshot; ``collections.deque`` would be fine but a plain
    dictionary keeps the structure JSON-friendly for persistence.

How it works:
    ``create_ring(capacity)`` returns a dict with ``items`` (list), ``head``
    (next write index) and ``size``.  ``ring_append`` overwrites the oldest
    sample once the ring is full.  ``ring_points`` returns samples in
    chronological order, optionally windowed and thinned.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import math


# =============================================================================
# CONSTRUCTION AND MUTATION
# =============================================================================

def create_ring(capacity):
    size = max(2, int(capacity or 2))
    return {"capacity": size, "items": [None] * size, "head": 0, "size": 0}


def ring_append(ring, timestamp, value):
    ring["items"][ring["head"]] = (float(timestamp), value)
    ring["head"] = (ring["head"] + 1) % ring["capacity"]
    if ring["size"] < ring["capacity"]:
        ring["size"] += 1
    return ring


def ring_clear(ring):
    ring["items"] = [None] * ring["capacity"]
    ring["head"] = 0
    ring["size"] = 0
    return ring


def ring_resize(ring, capacity):
    """Return a new ring with ``capacity`` keeping the newest samples."""
    fresh = create_ring(capacity)
    for timestamp, value in ring_points(ring):
        ring_append(fresh, timestamp, value)
    return fresh


# =============================================================================
# READ ACCESS
# =============================================================================

def ring_iter(ring):
    size = ring["size"]
    capacity = ring["capacity"]
    start = (ring["head"] - size) % capacity
    for offset in range(size):
        yield ring["items"][(start + offset) % capacity]


def ring_last(ring):
    if ring["size"] == 0:
        return None
    return ring["items"][(ring["head"] - 1) % ring["capacity"]]


def ring_points(ring, **kwargs):
    """Return ``[[timestamp, value], ...]`` in chronological order.

    Keyword arguments:
        since -- inclusive lower timestamp bound
        until -- inclusive upper timestamp bound
        limit -- maximum number of points; older points are thinned evenly
    """
    since = kwargs.get("since")
    until = kwargs.get("until")
    limit = kwargs.get("limit")
    points = []
    for sample in ring_iter(ring):
        if sample is None:
            continue
        timestamp, value = sample
        if since is not None and timestamp < float(since):
            continue
        if until is not None and timestamp > float(until):
            continue
        points.append([timestamp, value])
    if limit is not None and len(points) > int(limit) > 0:
        points = thin_points(points, int(limit))
    return points


def thin_points(points, limit):
    """Evenly thin ``points`` to at most ``limit`` entries keeping first/last."""
    count = len(points)
    if count <= limit:
        return list(points)
    step = count / float(limit)
    selected = []
    for index in range(limit):
        selected.append(points[min(count - 1, int(math.floor(index * step)))])
    selected[-1] = points[-1]
    return selected


def ring_to_list(ring):
    return [list(sample) for sample in ring_iter(ring) if sample is not None]


def ring_from_list(capacity, samples):
    ring = create_ring(capacity)
    for sample in samples or []:
        try:
            ring_append(ring, sample[0], sample[1])
        except (TypeError, IndexError, ValueError):
            continue
    return ring
