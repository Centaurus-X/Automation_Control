# -*- coding: utf-8 -*-

# src/library/metrics.py

"""In-heap metrics registry with Prometheus text exposition.

What it is:
    Counters, gauges and fixed-bucket histograms stored in one dictionary,
    rendered in the Prometheus text format and exported as JSON for the UI.

Why it is needed:
    WS/WSS observability end to end: browser fan-out, upstream Proxy events,
    command latency, replay lag, queue depths and drops must be measurable in
    production without external libraries.

How it works:
    ``create_metrics()`` returns the registry.  ``metric_inc``, ``metric_set``
    and ``metric_observe`` mutate it under a lock.  Labels are encoded as a
    sorted tuple of ``(name, value)`` pairs.  Histograms keep cumulative
    bucket counts, ``_sum`` and ``_count`` exactly like Prometheus clients.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import copy
import math
import threading
import time


# =============================================================================
# CONSTANTS
# =============================================================================

DEFAULT_BUCKETS = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5,
                   1.0, 2.5, 5.0, 10.0, 30.0)


# =============================================================================
# CONSTRUCTION
# =============================================================================

def create_metrics(namespace="afc"):
    return {
        "namespace": str(namespace),
        "lock": threading.RLock(),
        "counters": {},
        "gauges": {},
        "histograms": {},
        "help": {},
        "created_at": time.time(),
    }


def _label_key(labels):
    if not labels:
        return ()
    return tuple(sorted((str(key), str(value)) for key, value in labels.items()))


def metric_describe(metrics, name, help_text):
    with metrics["lock"]:
        metrics["help"][str(name)] = str(help_text)


# =============================================================================
# MUTATION
# =============================================================================

def metric_inc(metrics, name, amount=1.0, **labels):
    with metrics["lock"]:
        series = metrics["counters"].setdefault(str(name), {})
        key = _label_key(labels)
        series[key] = float(series.get(key, 0.0)) + float(amount)
        return series[key]


def metric_set(metrics, name, value, **labels):
    with metrics["lock"]:
        series = metrics["gauges"].setdefault(str(name), {})
        series[_label_key(labels)] = float(value)


def metric_observe(metrics, name, value, **labels):
    """Record one observation (seconds or any unit) in a histogram."""
    buckets = labels.pop("_buckets", None) or DEFAULT_BUCKETS
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return
    if not math.isfinite(numeric):
        return
    with metrics["lock"]:
        series = metrics["histograms"].setdefault(str(name), {})
        key = _label_key(labels)
        entry = series.get(key)
        if entry is None:
            entry = {"buckets": tuple(buckets), "counts": [0] * len(buckets),
                     "sum": 0.0, "count": 0, "last": None, "max": None}
            series[key] = entry
        for index, limit in enumerate(entry["buckets"]):
            if numeric <= limit:
                entry["counts"][index] += 1
        entry["sum"] += numeric
        entry["count"] += 1
        entry["last"] = numeric
        entry["max"] = numeric if entry["max"] is None else max(entry["max"], numeric)


# =============================================================================
# READ ACCESS
# =============================================================================

def metric_value(metrics, name, **labels):
    with metrics["lock"]:
        key = _label_key(labels)
        if name in metrics["counters"]:
            return metrics["counters"][name].get(key, 0.0)
        if name in metrics["gauges"]:
            return metrics["gauges"][name].get(key)
        return None


def _histogram_summary(entry):
    count = entry["count"]
    mean = entry["sum"] / count if count else None
    return {"count": count, "sum": entry["sum"], "mean": mean,
            "last": entry["last"], "max": entry["max"],
            "buckets": dict(zip([str(b) for b in entry["buckets"]], entry["counts"]))}


def metrics_snapshot(metrics):
    """JSON-safe view used by the UI metrics panel and the register."""
    with metrics["lock"]:
        result = {"counters": {}, "gauges": {}, "histograms": {},
                  "uptime_s": round(time.time() - metrics["created_at"], 3)}
        for name, series in metrics["counters"].items():
            result["counters"][name] = [{"labels": dict(key), "value": value}
                                        for key, value in series.items()]
        for name, series in metrics["gauges"].items():
            result["gauges"][name] = [{"labels": dict(key), "value": value}
                                      for key, value in series.items()]
        for name, series in metrics["histograms"].items():
            result["histograms"][name] = [{"labels": dict(key), **_histogram_summary(entry)}
                                          for key, entry in series.items()]
        return result


def _render_labels(key, extra=None):
    pairs = list(key)
    if extra:
        pairs.append(extra)
    if not pairs:
        return ""
    rendered = ",".join('{}="{}"'.format(name, str(value).replace('"', '\\"')) for name, value in pairs)
    return "{" + rendered + "}"


def _format_number(value):
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return repr(float(value))


def render_prometheus(metrics):
    """Render the registry in the Prometheus text exposition format."""
    namespace = metrics["namespace"]
    lines = []
    with metrics["lock"]:
        for name, series in sorted(metrics["counters"].items()):
            full = "{}_{}".format(namespace, name)
            lines.append("# HELP {} {}".format(full, metrics["help"].get(name, name)))
            lines.append("# TYPE {} counter".format(full))
            for key, value in sorted(series.items()):
                lines.append("{}{} {}".format(full, _render_labels(key), _format_number(value)))
        for name, series in sorted(metrics["gauges"].items()):
            full = "{}_{}".format(namespace, name)
            lines.append("# HELP {} {}".format(full, metrics["help"].get(name, name)))
            lines.append("# TYPE {} gauge".format(full))
            for key, value in sorted(series.items()):
                lines.append("{}{} {}".format(full, _render_labels(key), _format_number(value)))
        for name, series in sorted(metrics["histograms"].items()):
            full = "{}_{}".format(namespace, name)
            lines.append("# HELP {} {}".format(full, metrics["help"].get(name, name)))
            lines.append("# TYPE {} histogram".format(full))
            for key, entry in sorted(series.items()):
                for index, limit in enumerate(entry["buckets"]):
                    lines.append("{}_bucket{} {}".format(
                        full, _render_labels(key, ("le", _format_number(limit))), entry["counts"][index]))
                lines.append("{}_bucket{} {}".format(full, _render_labels(key, ("le", "+Inf")), entry["count"]))
                lines.append("{}_sum{} {}".format(full, _render_labels(key), _format_number(entry["sum"])))
                lines.append("{}_count{} {}".format(full, _render_labels(key), entry["count"]))
    lines.append("")
    return "\n".join(lines)


def describe_standard_metrics(metrics):
    """Register help texts for every metric the AFC emits."""
    descriptions = {
        "ws_connections_total": "Browser WebSocket connections accepted",
        "ws_connections_active": "Browser WebSocket connections currently open",
        "ws_messages_total": "WebSocket messages by direction and type",
        "ws_bytes_total": "WebSocket payload bytes by direction",
        "ws_queue_depth": "Per-client outbound queue depth (max over clients)",
        "ws_drops_total": "Messages dropped because of client backpressure",
        "ws_delta_batch_size": "Entities per delta batch sent to browsers",
        "ws_fanout_latency_seconds": "Register change -> browser frame enqueued",
        "ws_client_render_latency_seconds": "Frame received -> applied in the browser store (client reported)",
        "ws_client_roundtrip_seconds": "Browser ping -> pong round trip",
        "upstream_state": "Upstream adapter state (1 = connected)",
        "upstream_reconnects_total": "Upstream reconnect attempts",
        "upstream_events_total": "Upstream envelopes received by event type",
        "upstream_event_age_seconds": "Envelope issued_at -> AFC ingest",
        "upstream_replay_lag_events": "Replay events pending at subscription",
        "upstream_commands_total": "Upstream commands by action and outcome",
        "upstream_command_latency_seconds": "Command request -> accepted/rejected",
        "upstream_operation_latency_seconds": "Operation accepted -> terminal result",
        "ws_rejections_total": "Browser WebSocket connections rejected by reason",
        "ws_client_applied_entities_total": "Entities applied in browsers (client reported)",
        "ingest_seconds": "Upstream envelope ingest duration",
        "command_handler_seconds": "Browser command handler duration by action",
        "cluster_sync_total": "Standby snapshot synchronisations by outcome",
        "register_entities": "Register entities by kind",
        "register_seq": "Register sequence number",
        "commands_total": "Browser commands by action and outcome",
        "e2e_sensor_latency_seconds": "sensor issued_at -> browser applied (client reported)",
        "persistence_total": "Snapshot persistence operations",
        "http_requests_total": "HTTP requests by route and status",
        "cluster_role": "Cluster role of this instance (1 = active)",
    }
    for name, text in descriptions.items():
        metric_describe(metrics, name, text)
    return metrics


def metrics_copy(metrics):
    with metrics["lock"]:
        return copy.deepcopy({key: value for key, value in metrics.items() if key != "lock"})
