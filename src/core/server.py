# -*- coding: utf-8 -*-

# src/core/server.py

"""aiohttp application assembly: HTTPS control web, WSS listener, routes, lifecycle.

What it is:
    The composition root of the AFC server.  It creates register, metrics,
    persistence, plant registry, upstream manager, command router, hub and
    cluster layer, wires the aiohttp routes and runs two listeners: the
    Control-Web listener (static UI + REST + WS) and the dedicated WSS
    listener (WS only) - each with its own TLS certificate store.

Why it is needed:
    One entry point with explicit start/stop order keeps deployment simple
    (``python3 afc.py``) and guarantees that the register is seeded before
    the first browser connects.

How it works:
    ``build_runtime(config)`` creates all components as plain dictionaries.
    ``create_web_app``/``create_ws_app`` register routes through
    ``app.router.add_*`` with ``functools.partial`` handlers (no decorators).
    ``run_server`` starts the sites and blocks until a stop signal.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import asyncio
import logging
import os
import signal
import time

from functools import partial

from aiohttp import web

from src.adapter.upstream_simulator import load_documents
from src.adapter.v9_config_adapter import adapt_config, merge_entities
from src.core.cluster import create_cluster
from src.core.command_router import create_command_router, list_actions
from src.core.persistence import create_persistence
from src.core.plant_registry import create_plant_registry
from src.core.state_register import create_register, register_statistics, register_snapshot
from src.core.upstream_manager import create_upstream_manager
from src.core.ws_hub import create_hub
from src.library.config_loader import config_summary
from src.library.json_canon import dump_compact
from src.library.log_setup import attach_ring_handler, create_log_ring, ring_entries
from src.library.metrics import (
    create_metrics, describe_standard_metrics, metric_inc, metric_set, metrics_snapshot,
    render_prometheus)
from src.library.tls_context import build_server_context, describe_store


LOGGER = logging.getLogger("afc.server")
WEB_ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "web"))


# =============================================================================
# HTTP HANDLERS
# =============================================================================

async def handle_index(runtime, request):
    metric_inc(runtime["metrics"], "http_requests_total", route="/", status="200")
    return web.FileResponse(os.path.join(WEB_ROOT, "index.html"),
                            headers={"Cache-Control": "no-store"})


def _ws_public_url(runtime, request):
    """Public WebSocket URL for browsers: explicit ``public_url`` (ingress/reverse proxy) or derived."""
    config = runtime["config"]["server"]
    wss = config["wss"]
    public_url = str(wss.get("public_url") or "").strip()
    if public_url:
        if "/ws/" in public_url or public_url.rstrip("/").endswith(wss["path"].rstrip("/")):
            return public_url
        return public_url.rstrip("/") + wss["path"]
    host = request.host.split(":")[0] if request.host else "127.0.0.1"
    if wss.get("enabled"):
        scheme = "wss" if wss["tls"]["enabled"] else "ws"
        return "{}://{}:{}{}".format(scheme, host, wss["port"], wss["path"])
    scheme = "wss" if request.secure else "ws"
    return "{}://{}{}".format(scheme, request.host, wss["path"])


async def handle_bootstrap(runtime, request):
    """Tell the browser where the WebSocket lives and which defaults apply."""
    config = runtime["config"]
    metric_inc(runtime["metrics"], "http_requests_total", route="/api/v1/bootstrap", status="200")
    return web.json_response({
        "ok": True,
        "ws_url": _ws_public_url(runtime, request),
        "ws_path": config["server"]["wss"]["path"],
        "instance_id": config["afc"]["instance_id"],
        "site_id": config["afc"]["site_id"],
        "default_language": config["afc"].get("default_language", "de"),
        "default_theme": config["afc"].get("default_theme", "dark"),
        "upstream_mode": runtime["upstream"]["mode"],
        "access_token_required": bool(config["server"].get("access_token")),
        "cluster": runtime["cluster"]["status"](),
        "version": "0.0.1",
        "languages": runtime["languages"],
        "server_ts": time.time(),
    })


async def handle_health_live(runtime, request):
    return web.json_response({"ok": True, "state": "live", "instance_id": runtime["config"]["afc"]["instance_id"]})


async def handle_health_ready(runtime, request):
    """Readiness for load balancers/Kubernetes; ``?role=active`` additionally requires the active role."""
    upstream = runtime["upstream"]
    cluster = runtime["cluster"]["status"]()
    ready = runtime["started"] and upstream["state"] in ("connected", "connecting", "disconnected")
    wanted_role = request.query.get("role")
    if wanted_role and cluster["role"] != wanted_role:
        ready = False
    status = 200 if ready else 503
    return web.json_response({
        "ok": ready, "state": "ready" if ready else "starting",
        "upstream": upstream["state"], "cluster": cluster["role"], "writable": cluster["writable"],
        "sessions": len(runtime["hub"]["sessions"]),
    }, status=status)


async def handle_status(runtime, request):
    metric_inc(runtime["metrics"], "http_requests_total", route="/api/v1/status", status="200")
    return web.json_response({
        "ok": True, "config": config_summary(runtime["config"]),
        "register": register_statistics(runtime["register"]),
        "upstream": runtime["upstream"]["status"](),
        "hub": runtime["hub"]["status"](),
        "persistence": runtime["persistence"]["status"](),
        "cluster": runtime["cluster"]["status"](),
        "plants": runtime["plants"]["list"](),
        "tls": {
            "control_web": describe_store(runtime["config"]["server"]["web"]["tls"]),
            "wss": describe_store(runtime["config"]["server"]["wss"]["tls"]),
            "upstream_cafile": runtime["config"]["upstream"]["proxy"]["tls"].get("cafile"),
        },
        "actions": list_actions(runtime["router"]),
        "started_at": runtime["started_at"],
        "uptime_s": round(time.time() - runtime["started_at"], 1),
    })


async def handle_metrics(runtime, request):
    _refresh_gauges(runtime)
    return web.Response(text=render_prometheus(runtime["metrics"]),
                        content_type="text/plain", charset="utf-8")


async def handle_metrics_json(runtime, request):
    _refresh_gauges(runtime)
    return web.json_response({"ok": True, "metrics": metrics_snapshot(runtime["metrics"])})


def _refresh_gauges(runtime):
    statistics = register_statistics(runtime["register"])
    for kind, count in statistics["kinds"].items():
        metric_set(runtime["metrics"], "register_entities", count, kind=kind)
    metric_set(runtime["metrics"], "register_seq", statistics["seq"])
    metric_set(runtime["metrics"], "ws_connections_active", len(runtime["hub"]["sessions"]))


async def handle_plants(runtime, request):
    return web.json_response({"ok": True, "plants": runtime["plants"]["list"]()})


async def handle_plant(runtime, request):
    plant = runtime["plants"]["get"](request.match_info.get("plant_id", ""))
    if plant is None:
        return web.json_response({"ok": False, "code": "not_found"}, status=404)
    return web.Response(text=dump_compact({"ok": True, "plant": plant}), content_type="application/json")


async def handle_plant_svg(runtime, request):
    plant = runtime["plants"]["get"](request.match_info.get("plant_id", ""))
    if plant is None:
        return web.json_response({"ok": False, "code": "not_found"}, status=404)
    return web.Response(text=plant["svg"]["text"], content_type="image/svg+xml", charset="utf-8")


async def handle_register_snapshot(runtime, request):
    kinds = request.query.get("kinds")
    snapshot = register_snapshot(runtime["register"], kinds=kinds.split(",") if kinds else None)
    return web.Response(text=dump_compact({"ok": True, "snapshot": snapshot}), content_type="application/json")


async def handle_logs(runtime, request):
    return web.json_response({"ok": True, "entries": ring_entries(runtime["log_ring"], 300)})


async def handle_i18n_list(runtime, request):
    return web.json_response({"ok": True, "languages": runtime["languages"]})


# =============================================================================
# MIDDLEWARE (SECURITY HEADERS)
# =============================================================================

async def security_headers_middleware(request, handler):
    response = await handler(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
        "font-src 'self' data:; connect-src 'self' ws: wss:; script-src 'self'; frame-ancestors 'self'")
    if request.secure:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


# =============================================================================
# APPLICATION FACTORIES
# =============================================================================

def _discover_languages():
    directory = os.path.join(WEB_ROOT, "i18n")
    languages = []
    if os.path.isdir(directory):
        for entry in sorted(os.listdir(directory)):
            if entry.endswith(".json"):
                languages.append(entry[:-5])
    return languages


def create_web_app(runtime):
    # ``web.middleware`` is applied as a plain function call (no decorator syntax).
    middleware = web.middleware(security_headers_middleware)
    app = web.Application(middlewares=[middleware], client_max_size=16 * 1024 * 1024)
    router = app.router
    router.add_get("/", partial(handle_index, runtime))
    router.add_get("/index.html", partial(handle_index, runtime))
    router.add_get("/api/v1/bootstrap", partial(handle_bootstrap, runtime))
    router.add_get("/api/v1/health/live", partial(handle_health_live, runtime))
    router.add_get("/api/v1/health/ready", partial(handle_health_ready, runtime))
    router.add_get("/api/v1/status", partial(handle_status, runtime))
    router.add_get("/api/v1/metrics", partial(handle_metrics_json, runtime))
    router.add_get("/metrics", partial(handle_metrics, runtime))
    router.add_get("/api/v1/plants", partial(handle_plants, runtime))
    router.add_get("/api/v1/plants/{plant_id}", partial(handle_plant, runtime))
    router.add_get("/api/v1/plants/{plant_id}/svg", partial(handle_plant_svg, runtime))
    router.add_get("/api/v1/register", partial(handle_register_snapshot, runtime))
    router.add_get("/api/v1/logs", partial(handle_logs, runtime))
    router.add_get("/api/v1/i18n", partial(handle_i18n_list, runtime))
    persistence_routes = runtime["persistence"]["routes"]
    router.add_get("/api/v1/snapshot", persistence_routes["snapshot_get"])
    router.add_post("/api/v1/snapshot", persistence_routes["snapshot_save"])
    router.add_post("/api/v1/snapshot/load", persistence_routes["snapshot_load"])
    router.add_post("/api/v1/snapshot/import", persistence_routes["snapshot_import"])
    router.add_get("/api/v1/snapshot/status", persistence_routes["snapshot_status"])
    router.add_get(runtime["config"]["server"]["wss"]["path"], runtime["hub"]["handler"])
    for folder in ("css", "js", "i18n", "assets"):
        path = os.path.join(WEB_ROOT, folder)
        if os.path.isdir(path):
            router.add_static("/" + folder + "/", path, show_index=False)
    return app


def create_ws_app(runtime):
    app = web.Application()
    app.router.add_get(runtime["config"]["server"]["wss"]["path"], runtime["hub"]["handler"])
    app.router.add_get("/api/v1/health/live", partial(handle_health_live, runtime))
    app.router.add_get("/api/v1/health/ready", partial(handle_health_ready, runtime))
    app.router.add_get("/metrics", partial(handle_metrics, runtime))
    return app


# =============================================================================
# RUNTIME ASSEMBLY
# =============================================================================

def _current_entity_model(runtime):
    return runtime["upstream"]["ingest_context"].get("entity_model") if runtime.get("upstream") else runtime.get("bootstrap_entity_model")


def build_runtime(config):
    """Create every component; nothing is started yet."""
    register = create_register(config.get("register") or {})
    metrics = describe_standard_metrics(create_metrics("afc"))
    log_ring = create_log_ring(1000)
    runtime = {
        "config": config, "register": register, "metrics": metrics, "log_ring": log_ring,
        "log_listeners": [], "started": False, "started_at": time.time(),
        "languages": _discover_languages(), "stop_event": None,
    }
    attach_ring_handler(log_ring, runtime["log_listeners"])
    runtime["persistence"] = create_persistence(config, register, metrics)
    if runtime["persistence"]["context"]["enabled"] and runtime["persistence"]["context"]["restore_on_start"]:
        outcome = runtime["persistence"]["load"]()
        LOGGER.info("persistence restore: %s", outcome.get("restored") or outcome.get("code"))
    # Plants need the shard entity model for identity resolution; the upstream
    # manager seeds that model, so build a provisional manager-independent model first.
    documents = load_documents((config.get("config_sources") or {}).get("shards") or [])
    runtime["bootstrap_entity_model"] = merge_entities([adapt_config(doc, origin="local-shard") for doc in documents])
    runtime["plants"] = create_plant_registry(config, partial(_current_entity_model, runtime))
    runtime["upstream"] = create_upstream_manager(config, register, metrics,
                                                  plant_models=runtime["plants"]["models"]())
    runtime["cluster"] = create_cluster(config, register, metrics, runtime["persistence"])
    hub_context = {"config": config, "register": register, "metrics": metrics,
                   "upstream": runtime["upstream"], "plants": runtime["plants"],
                   "cluster_status": runtime["cluster"]["status"], "cluster_writable": runtime["cluster"]["is_writable"]}
    runtime["hub"] = create_hub(hub_context)
    runtime["router"] = create_command_router({
        "register": register, "upstream": runtime["upstream"], "metrics": metrics,
        "plants": runtime["plants"], "persistence": runtime["persistence"],
        "hub_status": runtime["hub"]["status"], "cluster_writable": runtime["cluster"]["is_writable"],
    })
    runtime["hub"]["router"] = runtime["router"]
    runtime["log_listeners"].append(partial(_forward_log, runtime))
    return runtime


def _forward_log(runtime, entry):
    hub = runtime.get("hub")
    if hub is None or not hub["sessions"]:
        return
    hub["broadcast"]({"protocol": "afc.ws.v1", "type": "log", "entry": entry})


async def start_runtime(runtime):
    await runtime["persistence"]["start"]()
    await runtime["cluster"]["start"]()
    await runtime["hub"]["start"]()
    await runtime["upstream"]["start"]()
    runtime["started"] = True
    runtime["started_at"] = time.time()
    LOGGER.info("AFC runtime started (upstream=%s, plants=%s)", runtime["upstream"]["mode"],
                [plant["plant_id"] for plant in runtime["plants"]["list"]()])


async def stop_runtime(runtime):
    runtime["started"] = False
    await runtime["upstream"]["stop"]()
    await runtime["hub"]["stop"]()
    await runtime["cluster"]["stop"]()
    await runtime["persistence"]["stop"]()
    LOGGER.info("AFC runtime stopped")


# =============================================================================
# SERVER EXECUTION
# =============================================================================

async def serve(config, **kwargs):
    runtime = build_runtime(config)
    server_config = config["server"]
    web_app = create_web_app(runtime)
    runners = [web.AppRunner(web_app, access_log=None)]
    await runners[0].setup()
    sites = []
    web_ssl = build_server_context(server_config["web"]["tls"])
    sites.append(web.TCPSite(runners[0], server_config["web"]["host"], int(server_config["web"]["port"]),
                             ssl_context=web_ssl, reuse_address=True))
    if server_config["wss"].get("enabled"):
        ws_app = create_ws_app(runtime)
        runner = web.AppRunner(ws_app, access_log=None)
        await runner.setup()
        runners.append(runner)
        wss_ssl = build_server_context(server_config["wss"]["tls"])
        sites.append(web.TCPSite(runner, server_config["wss"]["host"], int(server_config["wss"]["port"]),
                                 ssl_context=wss_ssl, reuse_address=True))
    await start_runtime(runtime)
    for site in sites:
        await site.start()
    LOGGER.info("Control-Web listening on %s://%s:%s", "https" if web_ssl else "http",
                server_config["web"]["host"], server_config["web"]["port"])
    if server_config["wss"].get("enabled"):
        LOGGER.info("WSS listener on %s://%s:%s%s", "wss" if server_config["wss"]["tls"]["enabled"] else "ws",
                    server_config["wss"]["host"], server_config["wss"]["port"], server_config["wss"]["path"])
    stop_event = asyncio.Event()
    runtime["stop_event"] = stop_event
    loop = asyncio.get_running_loop()
    for signame in ("SIGINT", "SIGTERM"):
        try:
            loop.add_signal_handler(getattr(signal, signame), stop_event.set)
        except (NotImplementedError, RuntimeError, AttributeError):
            pass
    ready_callback = kwargs.get("on_ready")
    if callable(ready_callback):
        ready_callback(runtime)
    try:
        await stop_event.wait()
    finally:
        await stop_runtime(runtime)
        for runner in runners:
            await runner.cleanup()
    return runtime
