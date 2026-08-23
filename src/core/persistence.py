# -*- coding: utf-8 -*-

# src/core/persistence.py

"""Optional register persistence: atomic JSON snapshots, autosave and HTTP routes.

What it is:
    Functions that write the register (entities, history, documents) to one
    JSON file atomically, restore it at start-up and expose the snapshot over
    aiohttp routes for backup, HA replication and diagnostics.

Why it is needed:
    The requirement asks for heap-first state with *optional* persistence via
    a web application route.  Restarts keep history and last known actuator
    states; a standby instance can import the active instance's snapshot.

How it works:
    ``create_persistence(config, register, metrics)`` returns capability
    functions (``save``, ``load``, ``status``, ``start``, ``stop``) and route
    handlers.  Saving writes ``<path>.tmp`` then renames it.  Autosave runs
    as an asyncio task with the configured interval.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import asyncio
import json
import logging
import os
import time

from functools import partial

from aiohttp import web

from src.core.state_register import register_restore, register_to_persistable
from src.library.json_canon import dump_compact, json_ready
from src.library.metrics import metric_inc


LOGGER = logging.getLogger("afc.persistence")


# =============================================================================
# SAVE / LOAD
# =============================================================================

def save_snapshot(context, **kwargs):
    path = context["path"]
    reason = kwargs.get("reason") or "manual"
    started = time.time()
    try:
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        payload = register_to_persistable(context["register"], include_history=context["include_history"])
        payload["reason"] = reason
        payload["instance_id"] = context["instance_id"]
        text = json.dumps(json_ready(payload), separators=(",", ":"), ensure_ascii=False)
        temporary = path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, path)
        context["last_save"] = {"ts": time.time(), "bytes": len(text.encode("utf-8")), "reason": reason,
                                "entities": len(payload["entities"]), "duration_s": round(time.time() - started, 4)}
        context["statistics"]["saves"] += 1
        metric_inc(context["metrics"], "persistence_total", operation="save", outcome="ok")
        return {"ok": True, "path": path, "saved": context["last_save"]}
    except Exception as exc:
        context["statistics"]["errors"] += 1
        context["last_error"] = str(exc)
        metric_inc(context["metrics"], "persistence_total", operation="save", outcome="error")
        LOGGER.error("snapshot save failed: %s", exc)
        return {"ok": False, "code": "persistence_error", "message": str(exc)}


def load_snapshot(context, **kwargs):
    path = kwargs.get("path") or context["path"]
    if not os.path.isfile(path):
        return {"ok": False, "code": "not_found", "message": "snapshot file does not exist", "path": path}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        outcome = register_restore(context["register"], payload)
        context["last_load"] = {"ts": time.time(), "path": path, "restored": outcome.get("restored")}
        context["statistics"]["loads"] += 1
        metric_inc(context["metrics"], "persistence_total", operation="load", outcome="ok")
        return {"ok": True, "path": path, "restored": outcome.get("restored"),
                "saved_at": payload.get("saved_at"), "instance_id": payload.get("instance_id")}
    except Exception as exc:
        context["statistics"]["errors"] += 1
        context["last_error"] = str(exc)
        metric_inc(context["metrics"], "persistence_total", operation="load", outcome="error")
        return {"ok": False, "code": "persistence_error", "message": str(exc)}


def import_payload(context, payload):
    outcome = register_restore(context["register"], payload)
    if outcome.get("ok"):
        context["statistics"]["imports"] += 1
        metric_inc(context["metrics"], "persistence_total", operation="import", outcome="ok")
    return outcome


def persistence_status(context):
    return {
        "enabled": context["enabled"], "path": context["path"], "autosave_s": context["autosave_s"],
        "include_history": context["include_history"], "last_save": context.get("last_save"),
        "last_load": context.get("last_load"), "last_error": context.get("last_error"),
        "statistics": dict(context["statistics"]),
        "file_present": os.path.isfile(context["path"]),
        "file_bytes": os.path.getsize(context["path"]) if os.path.isfile(context["path"]) else 0,
    }


# =============================================================================
# AUTOSAVE
# =============================================================================

async def _autosave_loop(context):
    interval = float(context["autosave_s"])
    while not context["stop_event"].is_set():
        try:
            await asyncio.wait_for(context["stop_event"].wait(), timeout=interval)
            break
        except asyncio.TimeoutError:
            pass
        await asyncio.get_running_loop().run_in_executor(None, partial(save_snapshot, context, reason="autosave"))


async def start_persistence(context):
    if not context["enabled"]:
        return False
    context["stop_event"] = asyncio.Event()
    if context["autosave_s"] > 0:
        context["task"] = asyncio.create_task(_autosave_loop(context), name="AFC-Autosave")
    return True


async def stop_persistence(context):
    if context.get("stop_event") is not None:
        context["stop_event"].set()
    task = context.get("task")
    if task is not None:
        await asyncio.gather(task, return_exceptions=True)
    if context["enabled"] and context.get("save_on_stop", True):
        save_snapshot(context, reason="shutdown")
    return True


# =============================================================================
# HTTP ROUTES
# =============================================================================

async def handle_snapshot_get(context, request):
    payload = register_to_persistable(context["register"], include_history=request.query.get("history", "1") != "0")
    payload["instance_id"] = context["instance_id"]
    return web.Response(text=dump_compact(payload), content_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="afc_state_snapshot.json"'})


async def handle_snapshot_save(context, request):
    if not context["enabled"]:
        return web.json_response({"ok": False, "code": "not_ready", "message": "persistence disabled"}, status=503)
    return web.json_response(save_snapshot(context, reason="http"))


async def handle_snapshot_load(context, request):
    if not context["enabled"]:
        return web.json_response({"ok": False, "code": "not_ready", "message": "persistence disabled"}, status=503)
    result = load_snapshot(context)
    return web.json_response(result, status=200 if result.get("ok") else 404)


async def handle_snapshot_import(context, request):
    try:
        payload = await request.json()
    except ValueError:
        return web.json_response({"ok": False, "code": "invalid_payload"}, status=400)
    outcome = import_payload(context, payload)
    return web.json_response(outcome, status=200 if outcome.get("ok") else 400)


async def handle_snapshot_status(context, request):
    return web.json_response(persistence_status(context))


# =============================================================================
# CONSTRUCTION
# =============================================================================

def create_persistence(config, register, metrics):
    settings = (config.get("register") or {}).get("persistence") or {}
    context = {
        "register": register, "metrics": metrics,
        "enabled": bool(settings.get("enabled", True)),
        "path": str(settings.get("path") or "data/afc_state_snapshot.json"),
        "autosave_s": float(settings.get("autosave_s") or 0),
        "include_history": bool(settings.get("include_history", True)),
        "restore_on_start": bool(settings.get("restore_on_start", True)),
        "save_on_stop": bool(settings.get("save_on_stop", True)),
        "instance_id": (config.get("afc") or {}).get("instance_id") or "afc",
        "stop_event": None, "task": None, "last_save": None, "last_load": None, "last_error": None,
        "statistics": {"saves": 0, "loads": 0, "imports": 0, "errors": 0},
    }
    return {
        "context": context,
        "save": partial(save_snapshot, context),
        "load": partial(load_snapshot, context),
        "import": partial(import_payload, context),
        "status": partial(persistence_status, context),
        "start": partial(start_persistence, context),
        "stop": partial(stop_persistence, context),
        "routes": {
            "snapshot_get": partial(handle_snapshot_get, context),
            "snapshot_save": partial(handle_snapshot_save, context),
            "snapshot_load": partial(handle_snapshot_load, context),
            "snapshot_import": partial(handle_snapshot_import, context),
            "snapshot_status": partial(handle_snapshot_status, context),
        },
    }
