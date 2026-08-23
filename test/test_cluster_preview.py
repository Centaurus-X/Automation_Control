# -*- coding: utf-8 -*-

# test/test_cluster_preview.py

"""HA/Cluster preview: active + standby runtimes, snapshot replication, write fencing, role-aware readiness.

The cluster layer is explicitly *not* production ready (no election, no fail-over);
these tests pin the prepared behaviour so the later implementation can build on it.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import asyncio
import os
import tempfile
import time

from aiohttp.test_utils import TestClient, TestServer

from src.core.server import build_runtime, create_web_app, start_runtime, stop_runtime
from src.core.state_register import register_get_value
from test.test_server_e2e import _test_config, _connect, _command


# =============================================================================
# HELPERS
# =============================================================================

async def _start_runtime(config):
    runtime = build_runtime(config)
    client = TestClient(TestServer(create_web_app(runtime)))
    await start_runtime(runtime)
    await client.start_server()
    return runtime, client


def _active_config(folder):
    config = _test_config(os.path.join(folder, "active"))
    config["afc"]["instance_id"] = "afc-active"
    config["cluster"] = {"enabled": True, "mode": "active-standby", "role": "active", "peers": [],
                         "lease": {"path": os.path.join(folder, "active", "lease.json"), "ttl_s": 5},
                         "sync": {"enabled": False, "interval_s": 1, "include_history": True, "verify_tls": False}}
    return config


def _standby_config(folder, active_url):
    config = _test_config(os.path.join(folder, "standby"))
    config["afc"]["instance_id"] = "afc-standby"
    config["register"]["persistence"]["path"] = os.path.join(folder, "standby", "snapshot.json")
    config["cluster"] = {"enabled": True, "mode": "active-standby", "role": "standby",
                         "peers": [{"instance_id": "afc-active", "url": active_url, "role": "active"}],
                         "lease": {"path": os.path.join(folder, "standby", "lease.json"), "ttl_s": 5},
                         "sync": {"enabled": True, "interval_s": 0.5, "include_history": True, "verify_tls": False}}
    return config


# =============================================================================
# TESTS
# =============================================================================

def test_active_standby_replication_and_write_fencing():
    asyncio.run(_run_active_standby())


async def _run_active_standby():
    with tempfile.TemporaryDirectory() as folder:
        os.makedirs(os.path.join(folder, "active"))
        os.makedirs(os.path.join(folder, "standby"))
        active, active_client = await _start_runtime(_active_config(folder))
        active_url = "http://{}:{}".format(active_client.host, active_client.port)
        standby, standby_client = await _start_runtime(_standby_config(folder, active_url))
        try:
            # shared settings written on the active instance replicate to the standby
            ws, welcome, _snapshot = await _connect(active_client)
            assert welcome["read_only"] is False and welcome["server"]["cluster"]["role"] == "active"
            reply, _ = await _command(ws, "a1", "settings.set", {"settings": {"replicated": "yes"}})
            assert reply["type"] == "command.result"
            await ws.close()
            deadline = time.time() + 8.0
            replicated = None
            while time.time() < deadline and replicated is None:
                document = standby["register"]["documents"].get("settings")
                if document and document.get("document", {}).get("replicated") == "yes":
                    replicated = document
                await asyncio.sleep(0.2)
            assert replicated is not None, standby["cluster"]["status"]()
            status = standby["cluster"]["status"]()
            assert status["role"] == "standby" and status["writable"] is False and status["sync"]["count"] >= 1
            assert status["production_ready"] is False
            # the standby fences writes but serves reads
            ws, welcome, _snapshot = await _connect(standby_client)
            assert welcome["read_only"] is True and welcome["server"]["cluster"]["role"] == "standby"
            reply, _ = await _command(ws, "s1", "actuator.write", {"controller_uuid": "cded47f3-4dc5-5439-9aa6-73f0fff5e335", "actuator_id": 1, "value": True})
            assert reply["type"] == "command.rejected" and reply["code"] == "standby_read_only"
            reply, _ = await _command(ws, "s2", "snapshot.get", {})
            assert reply["type"] == "command.result" and reply["result"]["snapshot"]["entities"]
            await ws.close()
            # role-aware readiness for load balancers / Kubernetes services
            response = await standby_client.get("/api/v1/health/ready?role=active")
            assert response.status == 503
            response = await standby_client.get("/api/v1/health/ready")
            assert response.status == 200 and (await response.json())["writable"] is False
            response = await active_client.get("/api/v1/health/ready?role=active")
            assert response.status == 200
            assert register_get_value(standby["register"], "cluster", "afc-standby")["role"] == "standby"
            metrics = await (await active_client.get("/metrics")).text()
            assert 'afc_cluster_role{instance="afc-active",mode="active-standby"} 1' in metrics
        finally:
            await standby_client.close()
            await stop_runtime(standby)
            await active_client.close()
            await stop_runtime(active)
