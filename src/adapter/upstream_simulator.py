# -*- coding: utf-8 -*-

# src/adapter/upstream_simulator.py

"""Upstream adapter: in-process plant simulator.

What it is:
    The capability map every upstream adapter exposes (``start``, ``stop``,
    ``send_command``, ``status``, ``name``) backed by ``simulation_core``.

Why it is needed:
    Development, demos, UI tests and the interactive test version run without
    a control plane.  Because the simulator emits real ``automation.control.v1``
    envelopes, the ingest path is identical to production.

How it works:
    ``create_simulator_upstream(config, on_event, ...)`` loads the shard
    documents, builds the simulation and runs an asyncio tick loop that hands
    envelopes to ``on_event``.  Commands are answered synchronously through
    ``simulation_command``; follow-up envelopes (operation results, proposal
    results) are emitted by the tick loop when they become due.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import asyncio
import copy
import json
import logging
import time

from functools import partial

from src.adapter.simulation_core import (
    create_simulation, simulation_command, simulation_snapshot, simulation_tick)


LOGGER = logging.getLogger("afc.upstream.simulator")


# =============================================================================
# HELP FUNCTIONS
# =============================================================================

def load_documents(paths):
    documents = []
    for path in paths or []:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                documents.append(json.load(handle))
        except (OSError, ValueError) as exc:
            LOGGER.warning("shard %s could not be loaded: %s", path, exc)
    return documents


async def _tick_loop(context):
    interval = max(0.05, context["tick_ms"] / 1000.0)
    while not context["stop_event"].is_set():
        now = time.time()
        try:
            events = simulation_tick(context["sim"], now)
        except Exception:
            LOGGER.exception("simulator tick failed")
            events = []
        for envelope in events:
            await _deliver(context, envelope)
        context["last_tick"] = now
        try:
            await asyncio.wait_for(context["stop_event"].wait(), timeout=interval)
        except asyncio.TimeoutError:
            continue


async def _deliver(context, envelope):
    context["statistics"]["delivered"] += 1
    try:
        result = context["on_event"](envelope)
        if asyncio.iscoroutine(result):
            await result
    except Exception:
        LOGGER.exception("event delivery failed")


# =============================================================================
# CAPABILITIES
# =============================================================================

async def _start(context):
    if context["task"] is not None:
        return {"ok": True, "state": "running"}
    context["stop_event"] = asyncio.Event()
    context["state"] = "connected"
    context["connected_at"] = time.time()
    context["task"] = asyncio.create_task(_tick_loop(context), name="AFC-Simulator")
    if callable(context.get("on_state")):
        await _maybe_await(context["on_state"]("connected", {"mode": "simulator"}))
    LOGGER.info("simulator upstream started (tick %s ms)", context["tick_ms"])
    return {"ok": True, "state": "running"}


async def _stop(context):
    if context["task"] is None:
        return {"ok": True, "state": "stopped"}
    context["stop_event"].set()
    task = context["task"]
    context["task"] = None
    try:
        await asyncio.wait_for(task, timeout=5.0)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        task.cancel()
    context["state"] = "stopped"
    if callable(context.get("on_state")):
        await _maybe_await(context["on_state"]("stopped", {"mode": "simulator"}))
    return {"ok": True, "state": "stopped"}


async def _maybe_await(value):
    if asyncio.iscoroutine(value):
        return await value
    return value


async def _send_command(context, action, payload, **kwargs):
    started = time.monotonic()
    context["statistics"]["commands"] += 1
    try:
        result, events = simulation_command(
            context["sim"], action, copy.deepcopy(payload),
            principal=kwargs.get("principal"), request_id=kwargs.get("request_id"))
    except Exception as exc:
        LOGGER.exception("simulator command failed")
        return {"ok": False, "code": "internal_error", "message": str(exc)}
    for envelope in events:
        await _deliver(context, envelope)
    result = dict(result)
    result["latency_s"] = round(time.monotonic() - started, 6)
    result.setdefault("transport", "simulator")
    return result


def _status(context):
    return {
        "name": "simulator", "state": context["state"], "connected_at": context.get("connected_at"),
        "tick_ms": context["tick_ms"], "last_tick": context.get("last_tick"),
        "statistics": copy.deepcopy(context["statistics"]),
        "simulation": simulation_snapshot(context["sim"]),
    }


def _inject(context, envelope):
    """Test hook: deliver one arbitrary envelope through the normal path."""
    return _deliver(context, envelope)


# =============================================================================
# PUBLIC INTERFACE
# =============================================================================

def create_simulator_upstream(config, on_event, **kwargs):
    """Build the simulator upstream capability map."""
    simulator_config = dict((config.get("upstream") or {}).get("simulator") or {})
    shard_paths = (config.get("config_sources") or {}).get("shards") or []
    documents = kwargs.get("documents")
    if documents is None:
        documents = load_documents(shard_paths)
    options = {
        "site_id": (config.get("afc") or {}).get("site_id") or "site-main",
        "sensor_jitter": simulator_config.get("sensor_jitter", 0.35),
        "operation_latency_ms": simulator_config.get("operation_latency_ms", 350),
        "heartbeat_s": simulator_config.get("heartbeat_s", 5.0),
        "fault_injection": simulator_config.get("fault_injection", True),
        "seed": simulator_config.get("seed", 20260822),
    }
    context = {
        "sim": create_simulation(documents, options, kwargs.get("extra_models")),
        "documents": documents,
        "tick_ms": int(simulator_config.get("tick_ms", 500)),
        "on_event": on_event,
        "on_state": kwargs.get("on_state"),
        "task": None,
        "stop_event": None,
        "state": "created",
        "statistics": {"delivered": 0, "commands": 0},
    }
    return {
        "name": "simulator",
        "context": context,
        "start": partial(_start, context),
        "stop": partial(_stop, context),
        "send_command": partial(_send_command, context),
        "status": partial(_status, context),
        "inject": partial(_inject, context),
        "documents": documents,
    }
