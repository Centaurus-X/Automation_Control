#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# tools/build_standalone.py

"""Build the single-file interactive test version of the AFC web UI.

What it is:
    Produces ``demo/afc_standalone.html``: the complete frontend (CSS, all ES
    modules, icon sprite, five dictionaries), a captured register snapshot with
    history, the plant packages and an in-browser fake server
    (``tools/standalone/afc_standalone_shim.js``) - no backend required.

Why it is needed:
    Reviewers need to click through the real UI (same JavaScript as the
    server version) without installing anything; the file also serves as the
    published artifact of the release.

How it works:
    1. Starts the AFC runtime in-process with the simulator for a few seconds
       to capture entities, history, documents, plants, status and logs.
    2. Bundles ``src/web/js/*.js``: each module becomes an IIFE registered in
       ``__afc_modules`` (imports rewritten to lookups, exports returned) in
       topological order - no module loader, no build tooling.
    3. Inlines CSS/HTML/assets and writes one HTML file.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import argparse
import asyncio
import json
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.core.command_router import list_actions  # noqa: E402
from src.core.server import build_runtime, start_runtime, stop_runtime  # noqa: E402
from src.core.state_register import register_snapshot, register_to_persistable  # noqa: E402
from src.library.config_loader import load_config, config_summary  # noqa: E402
from src.library.log_setup import configure_logging, ring_entries  # noqa: E402
from src.library.tls_context import describe_store  # noqa: E402

WEB = os.path.join(ROOT, "src", "web")
CSS_ORDER = ("tokens.css", "themes.css", "base.css", "layout.css", "components.css", "hmi.css", "charts.css")
IMPORT_RE = re.compile(r"^import \{([^}]*)\} from '\./([a-z0-9_]+\.js)';[ \t]*$", re.MULTILINE)
EXPORT_FUNCTION_RE = re.compile(r"^export function ([A-Za-z_$][\w$]*)\(", re.MULTILINE)
EXPORT_VAR_RE = re.compile(r"^export var ([A-Za-z_$][\w$]*)\b", re.MULTILINE)


# =============================================================================
# DATA CAPTURE
# =============================================================================

async def capture(seconds):
    configure_logging("INFO")
    config = load_config(os.path.join(ROOT, "cfg", "afc_config.yaml"))
    config["register"]["persistence"]["enabled"] = False
    config["upstream"]["simulator"]["tick_ms"] = 250
    config["upstream"]["simulator"]["operation_latency_ms"] = 200
    config["upstream"]["simulator"]["fault_injection"] = False
    runtime = build_runtime(config)
    await start_runtime(runtime)
    try:
        await asyncio.sleep(seconds)
        register = runtime["register"]
        persistable = register_to_persistable(register)
        snapshot = register_snapshot(register)
        plants = {}
        for entry in runtime["plants"]["list"]():
            plants[entry["plant_id"]] = runtime["plants"]["get"](entry["plant_id"])
        runtime_reply = await runtime["upstream"]["send_command"]("runtime.status", {})
        status = {
            "ok": True, "config": config_summary(config),
            "cluster": runtime["cluster"]["status"](), "persistence": {"enabled": False, "path": "browser-memory"},
            "plants": runtime["plants"]["list"](),
            "tls": {"control_web": describe_store(config["server"]["web"]["tls"]),
                    "wss": describe_store(config["server"]["wss"]["tls"]),
                    "upstream_cafile": config["upstream"]["proxy"]["tls"].get("cafile")},
            "actions": list_actions(runtime["router"]), "started_at": time.time(),
            "runtime_reply": runtime_reply.get("reply") if runtime_reply.get("ok") else None,
        }
        languages = {}
        for name in sorted(os.listdir(os.path.join(WEB, "i18n"))):
            if name.endswith(".json"):
                with open(os.path.join(WEB, "i18n", name), "r", encoding="utf-8") as handle:
                    languages[name[:-5]] = json.load(handle)
        return {
            "bootstrap": {"ok": True, "ws_path": "/ws/afc/v1", "instance_id": "afc-standalone", "site_id": config["afc"]["site_id"],
                          "default_language": config["afc"].get("default_language", "de"),
                          "default_theme": config["afc"].get("default_theme", "dark"), "upstream_mode": "standalone",
                          "access_token_required": False, "cluster": runtime["cluster"]["status"](), "version": "0.0.1",
                          "languages": sorted(languages.keys())},
            "languages": languages,
            "snapshot": {"seq": snapshot["seq"], "entities": snapshot["entities"]},
            "history": persistable["history"],
            "documents": persistable["documents"],
            "plants": plants,
            "plant_list": runtime["plants"]["list"](),
            "status": status,
            "logs": ring_entries(runtime["log_ring"], 200),
            "actions": list_actions(runtime["router"]),
        }
    finally:
        await stop_runtime(runtime)


# =============================================================================
# MODULE BUNDLER
# =============================================================================

def _read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def _module_sources():
    folder = os.path.join(WEB, "js")
    return {name: _read(os.path.join(folder, name)) for name in sorted(os.listdir(folder)) if name.endswith(".js")}


def _dependencies(source):
    return [match.group(2) for match in IMPORT_RE.finditer(source)]


def _topological(sources):
    ordered = []
    visited = {}

    def visit(name, chain):
        if visited.get(name) == "done":
            return
        if visited.get(name) == "visiting":
            raise RuntimeError("circular import: " + " -> ".join(chain + [name]))
        visited[name] = "visiting"
        for dependency in _dependencies(sources[name]):
            visit(dependency, chain + [name])
        visited[name] = "done"
        ordered.append(name)

    for module_name in sources:
        visit(module_name, [])
    return ordered


def _rewrite_imports(match):
    names = [item.strip() for item in match.group(1).split(",") if item.strip()]
    module = match.group(2)
    lines = []
    for item in names:
        parts = item.split(" as ")
        source_name = parts[0].strip()
        local_name = parts[1].strip() if len(parts) > 1 else source_name
        lines.append("var {} = __afc_modules[{}].{};".format(local_name, json.dumps(module), source_name))
    return "\n".join(lines)


def bundle_module(name, source):
    exported = EXPORT_FUNCTION_RE.findall(source) + EXPORT_VAR_RE.findall(source)
    body = IMPORT_RE.sub(_rewrite_imports, source)
    body = EXPORT_FUNCTION_RE.sub(r"function \1(", body)
    body = EXPORT_VAR_RE.sub(r"var \1", body)
    body = body.replace("'use strict';", "")
    body = body.replace("'/assets/icons.svg#'", "'#'")
    returned = ", ".join("{0}: {0}".format(item) for item in sorted(set(exported)))
    return "__afc_modules[{}] = (function () {{\n'use strict';\n{}\nreturn {{ {} }};\n}})();\n".format(
        json.dumps(name), body, returned)


def bundle_frontend():
    sources = _module_sources()
    order = _topological(sources)
    parts = ["var __afc_modules = {};"]
    for name in order:
        parts.append(bundle_module(name, sources[name]))
    return "\n".join(parts), order


# =============================================================================
# HTML ASSEMBLY
# =============================================================================

def _script_safe(text):
    return text.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def assemble(data, bundle, out_path):
    css = "\n".join("/* {} */\n{}".format(name, _read(os.path.join(WEB, "css", name))) for name in CSS_ORDER)
    index = _read(os.path.join(WEB, "index.html"))
    body = index.split("<body>", 1)[1].split("</body>", 1)[0]
    body = body.replace('<script type="module" src="/js/app.js"></script>', "")
    body = body.replace('href="/assets/icons.svg#', 'href="#')
    sprite = _read(os.path.join(WEB, "assets", "icons.svg")).replace('style="display:none"', 'style="display:none" aria-hidden="true"')
    shim = _read(os.path.join(ROOT, "tools", "standalone", "afc_standalone_shim.js"))
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    html = [
        "<title>AFC Virtual Web Controller</title>",
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<style>\n" + css + "\n</style>",
        '<style>html, body { margin: 0; padding: 0; } body { background: var(--bg); color: var(--text); }</style>',
        sprite,
        body,
        "<script>window.AFC_STANDALONE_DATA = " + _script_safe(payload) + ";</script>",
        "<script>\n" + _script_safe(shim) + "\n</script>",
        "<script>\n" + _script_safe(bundle) + "\n</script>",
    ]
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(html))
    return os.path.getsize(out_path)


def main(argv):
    parser = argparse.ArgumentParser(description="Build the standalone AFC test version")
    parser.add_argument("--out", default=os.path.join(ROOT, "demo", "afc_standalone.html"))
    parser.add_argument("--seconds", type=float, default=8.0, help="simulation warm-up for history capture")
    args = parser.parse_args(argv[1:])
    data = asyncio.run(capture(args.seconds))
    bundle, order = bundle_frontend()
    size = assemble(data, bundle, args.out)
    print("standalone: {} ({} bytes), modules: {}, entities: {}, plants: {}".format(
        args.out, size, len(order), len(data["snapshot"]["entities"]), list(data["plants"].keys())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
