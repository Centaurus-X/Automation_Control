# -*- coding: utf-8 -*-

# src/core/upstream_manager.py

"""Upstream lifecycle: adapter selection, bootstrap, ingest wiring and status.

What it is:
    The glue between an upstream adapter (Proxy or simulator), the event
    ingest functions and the register.  It owns the ``upstream:<name>`` entity,
    performs the bootstrap reads after every (re)connect and refreshes scope
    mirrors when proposals are accepted.

Why it is needed:
    The register must be complete before browsers render anything: nodes,
    configuration mirrors, entities from the shards and the initial runtime
    status.  That sequence is identical for every transport.

How it works:
    ``create_upstream_manager(config, register, metrics)`` seeds the register
    from local shard files (fallback structure), creates the adapter with an
    ``on_event`` callback bound by ``functools.partial`` and exposes
    ``start``, ``stop``, ``send_command``, ``status`` and ``refresh_scope``.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import asyncio
import copy
import logging
import time

from functools import partial

from src.adapter.upstream_proxy import create_proxy_upstream
from src.adapter.upstream_simulator import create_simulator_upstream, load_documents
from src.adapter.v9_config_adapter import adapt_config, merge_entities
from src.core.event_ingest import (
    ingest_config_mirror, ingest_envelope, ingest_nodes_reply, ingest_runtime_status,
    parse_iso, seed_entities)
from src.core.state_register import register_list, register_put, register_patch
from src.library.metrics import metric_inc, metric_observe, metric_set


LOGGER = logging.getLogger("afc.upstream")


# =============================================================================
# ENTITY MODEL MAINTENANCE
# =============================================================================

def _rebuild_entity_model(manager):
    """Merge entity models by authority: plant exports < local shards < upstream mirrors.

    ``merge_entities`` lets later models win, so plant exports only fill gaps
    (plant-only I/O) and the mirrors received from the control plane are the
    source of truth for everything they contain.
    """
    models = [model for model in (manager.get("plant_models") or []) if isinstance(model, dict)]
    models.extend(manager["local_models"])
    for scope, document in manager["mirror_documents"].items():
        models.append(adapt_config(document, origin="mirror:" + scope))
    merged = merge_entities(models)
    manager["ingest_context"]["entity_model"] = merged
    return merged


def attach_plant_models(manager, plant_models):
    """Allow plant exports to contribute entities unknown to the shards."""
    manager["plant_models"] = [model for model in plant_models if isinstance(model, dict)]
    merged = _rebuild_entity_model(manager)
    seed_entities(manager["ingest_context"], merged, origin="plant")
    return merged


# =============================================================================
# EVENT CALLBACKS
# =============================================================================

def _on_event(manager, envelope):
    register = manager["register"]
    metrics = manager["metrics"]
    started = time.monotonic()
    outcome = ingest_envelope(manager["ingest_context"], envelope)
    issued = parse_iso(envelope.get("issued_at")) if isinstance(envelope, dict) else None
    if metrics is not None:
        metric_inc(metrics, "upstream_events_total", adapter=manager["adapter"]["name"],
                   event_type=str(outcome.get("event_type") or "unknown"))
        if issued is not None:
            metric_observe(metrics, "upstream_event_age_seconds", max(0.0, time.time() - issued),
                           adapter=manager["adapter"]["name"])
        metric_observe(metrics, "ingest_seconds", time.monotonic() - started)
    event_type = outcome.get("event_type")
    if event_type == "config.proposal.result" and isinstance(envelope.get("payload"), dict):
        payload = envelope["payload"]
        if payload.get("accepted") and payload.get("scope"):
            manager["refresh_queue"].append(str(payload["scope"]))
    if event_type == "operation.result" and metrics is not None:
        operation_id = str((envelope.get("payload") or {}).get("operation_id") or "")
        started_at = manager["operation_started"].pop(operation_id, None)
        if started_at is not None:
            metric_observe(metrics, "upstream_operation_latency_seconds", time.time() - started_at,
                           adapter=manager["adapter"]["name"])
    manager["statistics"]["events"] += 1
    manager["last_event_at"] = time.time()
    register_patch(register, "upstream", manager["adapter"]["name"], {
        "events": manager["statistics"]["events"], "last_event_at": manager["last_event_at"],
    }, silent=True)


async def _on_state(manager, state, detail):
    manager["state"] = state
    manager["state_detail"] = dict(detail or {})
    LOGGER.info("upstream %s -> %s %s", manager["adapter"]["name"], state, detail or "")
    _publish_status(manager)
    if state == "connected":
        manager["bootstrap_task"] = asyncio.create_task(_bootstrap(manager), name="AFC-UpstreamBootstrap")


def _publish_status(manager):
    adapter_status = {}
    try:
        adapter_status = manager["adapter"]["status"]()
    except Exception as exc:
        adapter_status = {"error": str(exc)}
    value = {
        "name": manager["adapter"]["name"], "mode": manager["mode"], "state": manager["state"],
        "detail": copy.deepcopy(manager.get("state_detail") or {}),
        "bootstrap": copy.deepcopy(manager["bootstrap"]),
        "events": manager["statistics"]["events"], "commands": manager["statistics"]["commands"],
        "last_event_at": manager.get("last_event_at"), "adapter": adapter_status,
        "scopes": sorted(manager["mirror_documents"].keys()),
        "ts": time.time(),
    }
    register_put(manager["register"], "upstream", manager["adapter"]["name"], value)
    if manager["metrics"] is not None:
        metric_set(manager["metrics"], "upstream_state", 1.0 if manager["state"] == "connected" else 0.0,
                   adapter=manager["adapter"]["name"])
    return value


# =============================================================================
# BOOTSTRAP AFTER CONNECT
# =============================================================================

async def refresh_scope(manager, scope):
    result = await send_command(manager, "config.get", {"scope": scope}, request_id="cfg-" + scope.replace(":", "-"))
    reply = result.get("reply") if result.get("ok") else None
    if isinstance(reply, dict) and isinstance(reply.get("mirror"), dict):
        mirror = reply["mirror"]
        ingest_config_mirror(manager["ingest_context"], mirror, origin=manager["adapter"]["name"])
        config = (mirror.get("snapshot") or {}).get("config")
        if isinstance(config, dict):
            manager["mirror_documents"][scope] = config
            merged = _rebuild_entity_model(manager)
            seed_entities(manager["ingest_context"], merged, origin="mirror")
        return {"ok": True, "scope": scope, "scope_revision": mirror.get("scope_revision")}
    return {"ok": False, "scope": scope, "code": result.get("code"), "message": result.get("message")}


async def _discover_scopes(manager):
    configured = list(manager["config"]["upstream"]["proxy"].get("scopes") or [])
    if manager["mode"] == "simulator":
        configured = []
    result = await send_command(manager, "config.get", {}, request_id="cfg-discover")
    reply = result.get("reply") if result.get("ok") else None
    discovered = []
    if isinstance(reply, dict) and isinstance(reply.get("mirrors"), list):
        for mirror in reply["mirrors"]:
            if isinstance(mirror, dict) and mirror.get("scope"):
                discovered.append(str(mirror["scope"]))
                ingest_config_mirror(manager["ingest_context"], mirror, origin=manager["adapter"]["name"])
                config = (mirror.get("snapshot") or {}).get("config")
                if isinstance(config, dict):
                    manager["mirror_documents"][str(mirror["scope"])] = config
    scopes = discovered or configured
    for scope in configured:
        if scope not in scopes:
            scopes.append(scope)
    return scopes


async def _bootstrap(manager):
    manager["bootstrap"] = {"state": "running", "started_at": time.time(), "steps": []}
    _publish_status(manager)
    steps = manager["bootstrap"]["steps"]
    try:
        status = await send_command(manager, "runtime.status", {}, request_id="bootstrap-status")
        if status.get("ok") and isinstance(status.get("reply"), dict):
            ingest_runtime_status(manager["ingest_context"], status["reply"])
        steps.append({"step": "runtime.status", "ok": bool(status.get("ok")), "code": status.get("code")})
        nodes = await send_command(manager, "nodes.list", {}, request_id="bootstrap-nodes")
        if nodes.get("ok") and isinstance(nodes.get("reply"), dict):
            ingest_nodes_reply(manager["ingest_context"], nodes["reply"])
        steps.append({"step": "nodes.list", "ok": bool(nodes.get("ok")), "code": nodes.get("code")})
        scopes = await _discover_scopes(manager)
        for scope in scopes:
            if scope not in manager["mirror_documents"]:
                outcome = await refresh_scope(manager, scope)
                steps.append({"step": "config.get " + scope, "ok": bool(outcome.get("ok")), "code": outcome.get("code")})
        merged = _rebuild_entity_model(manager)
        seed_entities(manager["ingest_context"], merged, origin="bootstrap")
        steps.append({"step": "seed_entities", "ok": True,
                      "counts": manager["ingest_context"]["statistics"].get("seeded")})
        manager["bootstrap"]["state"] = "complete"
    except Exception as exc:
        LOGGER.exception("bootstrap failed")
        manager["bootstrap"]["state"] = "failed"
        manager["bootstrap"]["error"] = str(exc)
    manager["bootstrap"]["finished_at"] = time.time()
    _publish_status(manager)


async def _refresh_loop(manager):
    poll = float(manager["config"]["upstream"]["proxy"].get("status_poll_s") or 30.0)
    last_poll = 0.0
    while not manager["stop_event"].is_set():
        if manager["refresh_queue"] and manager["state"] == "connected":
            scope = manager["refresh_queue"].pop(0)
            try:
                await refresh_scope(manager, scope)
            except Exception:
                LOGGER.exception("scope refresh failed for %s", scope)
        if manager["state"] == "connected" and time.time() - last_poll >= poll:
            last_poll = time.time()
            try:
                nodes = await send_command(manager, "nodes.list", {}, request_id="poll-nodes")
                if nodes.get("ok") and isinstance(nodes.get("reply"), dict):
                    ingest_nodes_reply(manager["ingest_context"], nodes["reply"])
                _mark_offline_nodes(manager)
            except Exception:
                LOGGER.exception("node poll failed")
            _publish_status(manager)
        try:
            await asyncio.wait_for(manager["stop_event"].wait(), timeout=1.0)
        except asyncio.TimeoutError:
            continue


def _mark_offline_nodes(manager):
    """Flag nodes without heartbeat within the Master's 45 s window."""
    register = manager["register"]
    now = time.time()
    for entity in register_list(register, "node"):
        value = entity["value"] if isinstance(entity["value"], dict) else {}
        last_seen = value.get("last_seen_ts")
        if last_seen is None:
            continue
        online = (now - float(last_seen)) <= 45.0
        if value.get("online") != online:
            register_patch(register, "node", entity["key"], {"online": online})


# =============================================================================
# COMMANDS
# =============================================================================

async def send_command(manager, action, payload, **kwargs):
    manager["statistics"]["commands"] += 1
    started = time.time()
    result = await manager["adapter"]["send_command"](action, payload, **kwargs)
    if manager["metrics"] is not None:
        outcome = "ok" if result.get("ok") else str(result.get("code") or "error")
        metric_inc(manager["metrics"], "upstream_commands_total", adapter=manager["adapter"]["name"],
                   action=str(action), outcome=outcome)
        metric_observe(manager["metrics"], "upstream_command_latency_seconds", time.time() - started,
                       adapter=manager["adapter"]["name"], action=str(action))
    if action == "actuator.request" and result.get("ok") and result.get("operation_id"):
        manager["operation_started"][str(result["operation_id"])] = started
    return result


# =============================================================================
# LIFECYCLE
# =============================================================================

async def start_upstream(manager):
    manager["stop_event"] = asyncio.Event()
    manager["refresh_task"] = asyncio.create_task(_refresh_loop(manager), name="AFC-UpstreamRefresh")
    return await manager["adapter"]["start"]()


async def stop_upstream(manager):
    if manager.get("stop_event") is not None:
        manager["stop_event"].set()
    task = manager.get("refresh_task")
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    bootstrap = manager.get("bootstrap_task")
    if bootstrap is not None and not bootstrap.done():
        bootstrap.cancel()
        await asyncio.gather(bootstrap, return_exceptions=True)
    return await manager["adapter"]["stop"]()


def upstream_status(manager):
    return _publish_status(manager)


# =============================================================================
# CONSTRUCTION
# =============================================================================

def create_upstream_manager(config, register, metrics=None, **kwargs):
    mode = str((config.get("upstream") or {}).get("mode") or "simulator").lower()
    documents = load_documents((config.get("config_sources") or {}).get("shards") or [])
    local_models = [adapt_config(document, origin="local-shard") for document in documents]
    plant_models = [model for model in (kwargs.get("plant_models") or []) if isinstance(model, dict)]
    manager = {
        "config": config, "register": register, "metrics": metrics, "mode": mode,
        "local_models": local_models, "mirror_documents": {}, "plant_models": plant_models,
        "ingest_context": {"register": register, "entity_model": None, "statistics": {}},
        "state": "created", "state_detail": {}, "bootstrap": {"state": "pending", "steps": []},
        "statistics": {"events": 0, "commands": 0}, "operation_started": {},
        "refresh_queue": [], "stop_event": None, "refresh_task": None, "bootstrap_task": None,
        "last_event_at": None,
    }
    merged = _rebuild_entity_model(manager)
    seed_entities(manager["ingest_context"], merged, origin="local-shard")
    on_event = partial(_on_event, manager)
    on_state = partial(_on_state, manager)
    if mode == "proxy":
        manager["adapter"] = create_proxy_upstream(config, on_event, on_state=on_state, metrics=metrics)
    else:
        manager["mode"] = "simulator"
        manager["adapter"] = create_simulator_upstream(config, on_event, on_state=on_state,
                                                       documents=documents if documents else None,
                                                       extra_models=plant_models)
    manager["start"] = partial(start_upstream, manager)
    manager["stop"] = partial(stop_upstream, manager)
    manager["send_command"] = partial(send_command, manager)
    manager["status"] = partial(upstream_status, manager)
    manager["refresh_scope"] = partial(refresh_scope, manager)
    manager["attach_plant_models"] = partial(attach_plant_models, manager)
    _publish_status(manager)
    return manager
