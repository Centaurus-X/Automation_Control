# -*- coding: utf-8 -*-

# src/core/cluster.py

"""HA/Cluster preparation: roles, peers, snapshot replication and health.

What it is:
    A *prepared, non-production* high-availability layer.  Every AFC
    instance knows its role (``active`` or ``standby``), its peers and can
    replicate the register snapshot from the active peer over the existing
    ``/api/v1/snapshot`` route.  Health endpoints report role and readiness
    for Kubernetes probes and load balancers.

Why it is needed:
    The Web Control Center must be able to run as a cluster later.  The
    concepts (role, fencing of writes on standby, snapshot sync, probes) are
    wired now so the production implementation (lease election, shared
    storage, session hand-over) can be added without changing the rest.

How it works:
    ``create_cluster(config, register, metrics, persistence)`` publishes the
    ``cluster:<instance>`` entity.  In ``active-standby`` mode a standby
    instance pulls the active snapshot every ``sync.interval_s`` seconds and
    imports it; standby sessions are read-only.  A static role is used in
    V0.001; the optional file lease is a placeholder for election.

Not production-ready (documented limits):
    no automatic fail-over, no leader election, no session migration, no
    conflict resolution for concurrent writes.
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

import aiohttp

from src.core.state_register import register_put
from src.library.metrics import metric_inc, metric_set


LOGGER = logging.getLogger("afc.cluster")

DEFAULT_CLUSTER = {
    "enabled": False,
    "mode": "single",
    "role": "active",
    "peers": [],
    "lease": {"path": "cluster_lease.json", "ttl_s": 15},
    "sync": {"enabled": False, "interval_s": 30, "include_history": True, "verify_tls": True},
}


# =============================================================================
# STATUS
# =============================================================================

def cluster_status(cluster):
    return {
        "enabled": cluster["enabled"], "mode": cluster["mode"], "role": cluster["role"],
        "instance_id": cluster["instance_id"], "peers": cluster["peers"],
        "writable": cluster["role"] == "active",
        "production_ready": False,
        "sync": {"enabled": cluster["sync"]["enabled"], "interval_s": cluster["sync"]["interval_s"],
                 "last_sync": cluster.get("last_sync"), "last_error": cluster.get("last_error"),
                 "count": cluster["statistics"]["syncs"]},
        "lease": cluster.get("lease_state"),
        "ts": time.time(),
    }


def publish_status(cluster):
    status = cluster_status(cluster)
    register_put(cluster["register"], "cluster", cluster["instance_id"], status)
    metric_set(cluster["metrics"], "cluster_role", 1.0 if cluster["role"] == "active" else 0.0,
               instance=cluster["instance_id"], mode=cluster["mode"])
    return status


def is_writable(cluster):
    return cluster["role"] == "active"


# =============================================================================
# FILE LEASE (PLACEHOLDER FOR ELECTION)
# =============================================================================

def _write_lease(cluster):
    path = cluster["lease"]["path"]
    try:
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        payload = {"instance_id": cluster["instance_id"], "role": cluster["role"],
                   "ts": time.time(), "ttl_s": cluster["lease"]["ttl_s"]}
        with open(path + ".tmp", "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.replace(path + ".tmp", path)
        cluster["lease_state"] = payload
    except OSError as exc:
        cluster["lease_state"] = {"error": str(exc)}


# =============================================================================
# STANDBY SNAPSHOT SYNC
# =============================================================================

async def _sync_once(cluster):
    active_peers = [peer for peer in cluster["peers"] if peer.get("role", "active") == "active" and peer.get("url")]
    if not active_peers:
        cluster["last_error"] = "no active peer configured"
        return False
    peer = active_peers[0]
    url = str(peer["url"]).rstrip("/") + "/api/v1/snapshot"
    if not cluster["sync"].get("include_history", True):
        url += "?history=0"
    timeout = aiohttp.ClientTimeout(total=30.0)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, ssl=bool(cluster["sync"].get("verify_tls", True))) as response:
                if response.status != 200:
                    raise RuntimeError("peer returned HTTP {}".format(response.status))
                payload = await response.json()
        outcome = cluster["persistence"]["import"](payload)
        cluster["last_sync"] = {"ts": time.time(), "peer": peer.get("instance_id"), "restored": outcome.get("restored")}
        cluster["statistics"]["syncs"] += 1
        cluster["last_error"] = None
        metric_inc(cluster["metrics"], "cluster_sync_total", outcome="ok")
        return True
    except Exception as exc:
        cluster["last_error"] = str(exc)
        cluster["statistics"]["errors"] += 1
        metric_inc(cluster["metrics"], "cluster_sync_total", outcome="error")
        LOGGER.warning("standby sync failed: %s", exc)
        return False


async def _loop(cluster):
    interval = float(cluster["sync"]["interval_s"] or 30)
    while not cluster["stop_event"].is_set():
        if cluster["enabled"]:
            _write_lease(cluster)
            if cluster["role"] == "standby" and cluster["sync"]["enabled"] and cluster.get("persistence"):
                await _sync_once(cluster)
            publish_status(cluster)
        try:
            await asyncio.wait_for(cluster["stop_event"].wait(), timeout=min(interval, float(cluster["lease"]["ttl_s"])))
            break
        except asyncio.TimeoutError:
            continue


async def start_cluster(cluster):
    cluster["stop_event"] = asyncio.Event()
    publish_status(cluster)
    if cluster["enabled"]:
        cluster["task"] = asyncio.create_task(_loop(cluster), name="AFC-Cluster")
    return True


async def stop_cluster(cluster):
    if cluster.get("stop_event") is not None:
        cluster["stop_event"].set()
    task = cluster.get("task")
    if task is not None:
        await asyncio.gather(task, return_exceptions=True)
    return True


# =============================================================================
# CONSTRUCTION
# =============================================================================

def create_cluster(config, register, metrics, persistence=None):
    supplied = dict((config.get("cluster") or {}))
    settings = json.loads(json.dumps(DEFAULT_CLUSTER))
    for key, value in supplied.items():
        if isinstance(value, dict) and isinstance(settings.get(key), dict):
            settings[key].update(value)
        else:
            settings[key] = value
    # Relative lease paths live in the data directory (writable volume in containers).
    data_dir = (config.get("afc") or {}).get("data_dir") or os.path.join(config.get("_root") or ".", "data")
    lease_path = settings["lease"].get("path") or "cluster_lease.json"
    if not os.path.isabs(lease_path):
        lease_path = os.path.normpath(os.path.join(data_dir, os.path.basename(lease_path)))
    settings["lease"]["path"] = lease_path
    cluster = {
        "enabled": bool(settings.get("enabled")), "mode": str(settings.get("mode") or "single"),
        "role": str(settings.get("role") or "active").lower(),
        "peers": [dict(peer) for peer in settings.get("peers") or [] if isinstance(peer, dict)],
        "lease": settings["lease"], "sync": settings["sync"],
        "instance_id": (config.get("afc") or {}).get("instance_id") or "afc-01",
        "register": register, "metrics": metrics, "persistence": persistence,
        "stop_event": None, "task": None, "last_sync": None, "last_error": None, "lease_state": None,
        "statistics": {"syncs": 0, "errors": 0},
    }
    if cluster["role"] not in ("active", "standby"):
        cluster["role"] = "active"
    if cluster["mode"] == "single":
        cluster["role"] = "active"
    cluster["status"] = partial(cluster_status, cluster)
    cluster["publish"] = partial(publish_status, cluster)
    cluster["is_writable"] = partial(is_writable, cluster)
    cluster["start"] = partial(start_cluster, cluster)
    cluster["stop"] = partial(stop_cluster, cluster)
    cluster["sync_once"] = partial(_sync_once, cluster)
    return cluster
