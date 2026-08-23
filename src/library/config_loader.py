# -*- coding: utf-8 -*-

# src/library/config_loader.py

"""Configuration loading with defaults, YAML overlay and environment overrides.

What it is:
    Functions that build the complete AFC configuration dictionary from the
    built-in defaults, an optional YAML file and ``AFC_*`` environment
    variables.

Why it is needed:
    Deployment must be simple: one YAML file, a few environment variables for
    secrets, and every missing key falls back to a safe default so the server
    starts in simulator mode out of the box.

How it works:
    ``load_config(path)`` deep-merges ``DEFAULT_CONFIG`` with the YAML content
    and then applies environment overrides of the form
    ``AFC_SERVER__WEB__PORT=8443`` (double underscore separates levels).
    Relative paths are resolved against the project root.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import copy
import json
import os

try:
    import yaml
except ImportError:  # pragma: no cover - yaml is a declared requirement
    yaml = None


# =============================================================================
# DEFAULTS
# =============================================================================

ENV_PREFIX = "AFC_"

DEFAULT_CONFIG = {
    "afc": {
        "instance_id": "afc-01",
        "site_id": "site-main",
        "data_dir": "data",
        "log_level": "INFO",
        "default_language": "de",
        "default_theme": "dark",
    },
    "server": {
        "web": {
            "host": "0.0.0.0",
            "port": 8080,
            "tls": {
                "enabled": False,
                "certfile": "cfg/certs/control_web/server.crt",
                "keyfile": "cfg/certs/control_web/server.key",
                "cafile": "cfg/certs/control_web/ca.crt",
                "require_client_cert": False,
                "minimum_tls_version": "TLSv1_2",
            },
        },
        "wss": {
            "enabled": True,
            "host": "0.0.0.0",
            "port": 8081,
            "path": "/ws/afc/v1",
            "public_url": "",
            "tls": {
                "enabled": False,
                "certfile": "cfg/certs/wss/server.crt",
                "keyfile": "cfg/certs/wss/server.key",
                "cafile": "cfg/certs/wss/ca.crt",
                "require_client_cert": False,
                "minimum_tls_version": "TLSv1_2",
            },
        },
        "access_token": "",
        "origin_allowlist": [],
        "max_clients": 256,
        "max_message_bytes": 1048576,
        "delta_flush_ms": 50,
        "ping_interval_s": 20.0,
        "client_queue_maxsize": 512,
    },
    "upstream": {
        "mode": "simulator",
        "proxy": {
            "wss_url": "wss://127.0.0.1:8443",
            "https_url": "https://127.0.0.1:8444",
            "origin": "https://127.0.0.1:8444",
            "site_id": "site-main",
            "auth": {
                "mode": "session",
                "username": "admin",
                "password_env": "AFC_PROXY_PASSWORD",
                "bearer_env": "AFC_PROXY_BEARER",
            },
            "tls": {
                "cafile": "cfg/certs/upstream/ca.crt",
                "verify": True,
                "server_hostname": "",
            },
            "filters": [
                {"resource_type": "sensor", "resource_pattern": "*"},
                {"resource_type": "operation", "resource_pattern": "*"},
                {"resource_type": "node", "resource_pattern": "*"},
                {"resource_type": "config", "resource_pattern": "*"},
                {"resource_type": "command", "resource_pattern": "*"},
                {"resource_type": "controller", "resource_pattern": "*"},
                {"resource_type": "event", "resource_pattern": "*"},
            ],
            "scopes": ["node:fn-01", "node:fn-02"],
            "reconnect_min_s": 1.0,
            "reconnect_max_s": 30.0,
            "command_timeout_s": 30.0,
            "session_refresh_s": 600.0,
            "status_poll_s": 30.0,
        },
        "simulator": {
            "tick_ms": 500,
            "sensor_jitter": 0.35,
            "operation_latency_ms": 350,
            "heartbeat_s": 5.0,
            "fault_injection": True,
        },
    },
    "register": {
        "history_points": 7200,
        "history_kinds": ["sensor", "actuator"],
        "operation_retention": 500,
        "persistence": {
            "enabled": True,
            "path": "data/afc_state_snapshot.json",
            "autosave_s": 60,
            "restore_on_start": True,
        },
    },
    "plants": {
        "directory": "cfg/plants",
        "default": "demo_reactor",
    },
    "config_sources": {
        "shards": [
            "cfg/shards/device_state_data_v9_node_fn-01.json",
            "cfg/shards/device_state_data_v9_node_fn-02.json",
            "cfg/shards/device_state_data_v8_cross_fn-01.json",
        ],
    },
}


# =============================================================================
# HELP FUNCTIONS
# =============================================================================

def deep_merge(base, overlay):
    """Return a new dict where ``overlay`` values replace ``base`` values."""
    result = copy.deepcopy(base)
    if not isinstance(overlay, dict):
        return result
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def coerce_scalar(text):
    """Turn an environment string into bool/int/float/json when obvious."""
    lowered = str(text).strip()
    if lowered.lower() in ("true", "yes", "on"):
        return True
    if lowered.lower() in ("false", "no", "off"):
        return False
    try:
        if "." in lowered:
            return float(lowered)
        return int(lowered)
    except ValueError:
        pass
    if lowered[:1] in ("[", "{"):
        try:
            return json.loads(lowered)
        except ValueError:
            return lowered
    return lowered


def apply_env_overrides(config, environ):
    for name, raw in environ.items():
        if not name.startswith(ENV_PREFIX) or "__" not in name:
            continue
        path = [part.lower() for part in name[len(ENV_PREFIX):].split("__") if part]
        if not path:
            continue
        cursor = config
        for part in path[:-1]:
            if not isinstance(cursor.get(part), dict):
                cursor[part] = {}
            cursor = cursor[part]
        cursor[path[-1]] = coerce_scalar(raw)
    return config


def resolve_path(root, value):
    if value is None or value == "":
        return value
    text = str(value)
    if os.path.isabs(text):
        return text
    return os.path.normpath(os.path.join(root, text))


def resolve_paths(config, root):
    """Resolve every known relative file/directory path against ``root``."""
    for listener in ("web", "wss"):
        tls = config["server"][listener]["tls"]
        for key in ("certfile", "keyfile", "cafile"):
            tls[key] = resolve_path(root, tls.get(key))
    config["upstream"]["proxy"]["tls"]["cafile"] = resolve_path(
        root, config["upstream"]["proxy"]["tls"].get("cafile"))
    config["register"]["persistence"]["path"] = resolve_path(
        root, config["register"]["persistence"].get("path"))
    config["plants"]["directory"] = resolve_path(root, config["plants"].get("directory"))
    config["afc"]["data_dir"] = resolve_path(root, config["afc"].get("data_dir"))
    config["config_sources"]["shards"] = [
        resolve_path(root, item) for item in config["config_sources"].get("shards") or []]
    return config


# =============================================================================
# PUBLIC INTERFACE
# =============================================================================

def project_root():
    return os.path.normpath(os.path.join(os.path.dirname(__file__), "..", ".."))


def read_yaml_file(path):
    if not path or not os.path.isfile(path):
        return {}
    with open(path, "r", encoding="utf-8") as handle:
        text = handle.read()
    if yaml is not None:
        loaded = yaml.safe_load(text)
    else:
        loaded = json.loads(text)
    return loaded if isinstance(loaded, dict) else {}


def load_config(path=None, **kwargs):
    """Build the effective configuration (defaults < YAML < environment)."""
    root = kwargs.get("root") or project_root()
    environ = kwargs.get("environ")
    if environ is None:
        environ = os.environ
    overlay = read_yaml_file(resolve_path(root, path) if path else None)
    config = deep_merge(DEFAULT_CONFIG, overlay)
    config = apply_env_overrides(config, environ)
    config = resolve_paths(config, root)
    config["_root"] = root
    config["_config_path"] = resolve_path(root, path) if path else None
    return config


def config_summary(config):
    """Redacted summary for logs and the UI (never includes secrets)."""
    proxy = config["upstream"]["proxy"]
    return {
        "instance_id": config["afc"]["instance_id"],
        "site_id": config["afc"]["site_id"],
        "web": {
            "host": config["server"]["web"]["host"],
            "port": config["server"]["web"]["port"],
            "tls": bool(config["server"]["web"]["tls"]["enabled"]),
        },
        "wss": {
            "enabled": bool(config["server"]["wss"]["enabled"]),
            "public_url": config["server"]["wss"].get("public_url") or "",
            "host": config["server"]["wss"]["host"],
            "port": config["server"]["wss"]["port"],
            "path": config["server"]["wss"]["path"],
            "tls": bool(config["server"]["wss"]["tls"]["enabled"]),
        },
        "upstream_mode": config["upstream"]["mode"],
        "proxy": {
            "wss_url": proxy["wss_url"],
            "https_url": proxy["https_url"],
            "auth_mode": proxy["auth"]["mode"],
            "site_id": proxy["site_id"],
        },
        "register": {
            "history_points": config["register"]["history_points"],
            "persistence": bool(config["register"]["persistence"]["enabled"]),
        },
        "plants_directory": config["plants"]["directory"],
        "default_plant": config["plants"]["default"],
    }
