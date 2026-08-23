# -*- coding: utf-8 -*-

# test/test_library.py

"""Library tests: canonical JSON / fingerprints, ring buffers, metrics, SVG sanitizer, config loader."""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import hashlib
import json
import os
import tempfile

from src.library.config_loader import load_config, config_summary, DEFAULT_CONFIG
from src.library.json_canon import canonical_text, fingerprint, loads_strict, dump_compact, json_ready
from src.library.metrics import (create_metrics, metric_inc, metric_set, metric_observe, metrics_snapshot,
                                 render_prometheus, describe_standard_metrics)
from src.library.ring_buffer import create_ring, ring_append, ring_points, ring_to_list, ring_from_list, thin_points
from src.library.svg_sanitizer import sanitize_svg


# =============================================================================
# JSON CANONICALISATION
# =============================================================================

def test_canonical_fingerprint_matches_control_plane_rule():
    """sha256 over sort_keys + compact separators + ensure_ascii=False (as used by Master/Proxy)."""
    document = {"b": [1, 2, {"z": "ü", "a": None}], "a": 1.5}
    expected_text = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert canonical_text(document) == expected_text
    assert fingerprint(document) == hashlib.sha256(expected_text.encode("utf-8")).hexdigest()
    assert fingerprint({"a": 1.5, "b": [1, 2, {"a": None, "z": "ü"}]}) == fingerprint(document)


def test_loads_strict_rejects_nan_and_non_objects():
    assert loads_strict('{"x": 1}') == {"x": 1}
    for text in ("NaN", '{"x": NaN}', "Infinity"):
        try:
            loads_strict(text)
            raise AssertionError("strict loader accepted " + text)
        except ValueError:
            pass


def test_json_ready_and_compact_dump():
    payload = json_ready({"t": (1, 2), "s": {"b", "a"}})
    text = dump_compact(payload)
    assert json.loads(text) == {"t": [1, 2], "s": ["a", "b"]}
    try:
        json_ready({"n": float("nan")})
        raise AssertionError("NaN must be rejected")
    except ValueError:
        pass


# =============================================================================
# RING BUFFER
# =============================================================================

def test_ring_buffer_overwrites_oldest_and_filters():
    ring = create_ring(5)
    for index in range(8):
        ring_append(ring, 100 + index, index * 10)
    points = ring_points(ring)
    assert [p[0] for p in points] == [103, 104, 105, 106, 107]
    assert ring_points(ring, since=105)[0][0] == 105
    assert ring_points(ring, until=104)[-1][0] == 104
    assert len(ring_points(ring, limit=3)) == 3
    restored = ring_from_list(5, ring_to_list(ring))
    assert ring_points(restored) == points


def test_thin_points_keeps_first_and_last():
    points = [[float(i), i] for i in range(100)]
    thinned = thin_points(points, 10)
    assert len(thinned) == 10
    assert thinned[0] == points[0] and thinned[-1] == points[-1]


# =============================================================================
# METRICS
# =============================================================================

def test_metrics_registry_and_prometheus_rendering():
    metrics = describe_standard_metrics(create_metrics("afc"))
    metric_inc(metrics, "ws_messages_total", direction="out", frame_type="update")
    metric_inc(metrics, "ws_messages_total", 2, direction="out", frame_type="update")
    metric_set(metrics, "ws_connections_active", 3)
    metric_observe(metrics, "ws_fanout_latency_seconds", 0.004)
    metric_observe(metrics, "ws_fanout_latency_seconds", 0.2)
    snapshot = metrics_snapshot(metrics)
    assert snapshot["counters"]["ws_messages_total"][0]["value"] == 3
    histogram = snapshot["histograms"]["ws_fanout_latency_seconds"][0]
    assert histogram["count"] == 2 and histogram["max"] == 0.2
    assert histogram["buckets"]["0.005"] == 1 and histogram["buckets"]["0.25"] == 2
    text = render_prometheus(metrics)
    assert 'afc_ws_messages_total{direction="out",frame_type="update"} 3' in text
    assert "afc_ws_fanout_latency_seconds_bucket{le=\"+Inf\"} 2" in text
    assert "# TYPE afc_ws_connections_active gauge" in text


# =============================================================================
# SVG SANITIZER
# =============================================================================

def test_svg_sanitizer_strips_active_content_and_extracts_snapshot():
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50">'
           '<script>alert(1)</script>'
           '<g id="grid-background"><rect/></g>'
           '<g id="elements-layer" transform="translate(10,10)">'
           '<g id="pump1" class="svg-element" onclick="x()" data-hmi-ui-widget-type="toggle"><a href="javascript:void(0)">x</a></g>'
           '<g id="btn1" data-afc-action="process.active"><rect/></g>'
           '</g>'
           '<metadata id="pf-svg-event-animations"><plantfactory:snapshot xmlns:plantfactory="urn:pf">{"devices":{}}</plantfactory:snapshot>'
           '<plantfactory:animations xmlns:plantfactory="urn:pf">[{"animation_id":"a1"}]</plantfactory:animations></metadata>'
           '</svg>')
    info = sanitize_svg(svg)
    assert "<script" not in info["svg"] and "onclick" not in info["svg"] and "javascript:" not in info["svg"]
    assert "grid-background" not in info["svg"]
    assert "viewBox" in info["svg"]
    assert info["removed_active_content"] >= 3
    ids = {element["id"]: element for element in info["elements"]}
    assert "pump1" in ids and ids["pump1"]["data"]["data-hmi-ui-widget-type"] == "toggle"
    assert ids["btn1"]["interactive"] is True
    assert info["snapshot_text"] and json.loads(info["snapshot_text"]) == {"devices": {}}


# =============================================================================
# CONFIG LOADER
# =============================================================================

def test_config_loader_layers_defaults_yaml_and_environment():
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "afc.yaml")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("server:\n  web:\n    port: 9090\nupstream:\n  mode: simulator\n")
        os.environ["AFC_SERVER__WSS__PORT"] = "9091"
        os.environ["AFC_AFC__INSTANCE_ID"] = "afc-test"
        try:
            config = load_config(path)
        finally:
            os.environ.pop("AFC_SERVER__WSS__PORT", None)
            os.environ.pop("AFC_AFC__INSTANCE_ID", None)
    assert config["server"]["web"]["port"] == 9090
    assert config["server"]["wss"]["port"] == 9091
    assert config["afc"]["instance_id"] == "afc-test"
    assert config["server"]["web"]["tls"]["certfile"].endswith(DEFAULT_CONFIG["server"]["web"]["tls"]["certfile"])
    assert os.path.isabs(config["server"]["web"]["tls"]["certfile"])
    summary = config_summary(config)
    assert summary["web"]["port"] == 9090 and "password" not in json.dumps(summary).lower()
