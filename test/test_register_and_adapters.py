# -*- coding: utf-8 -*-

# test/test_register_and_adapters.py

"""State register, V9/V8 configuration adapter, Plant Factory export adapter and simulation core."""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import json
import os
import time
from functools import partial

from src.adapter.adapter_registry import adapt_plant_sources, describe_adapters
from src.adapter.pf_export_adapter import adapt_plant, plant_summary
from src.adapter.simulation_core import create_simulation, simulation_tick, simulation_command
from src.adapter.v9_config_adapter import (adapt_config, detect_config_format, merge_entities, scale_raw_value,
                                           unscale_engineering_value, derive_controller_uuid)
from src.core.event_ingest import seed_entities, ingest_envelope, ingest_config_mirror
from src.core.state_register import (create_register, register_put, register_patch, register_delete, register_get,
                                     register_get_value, register_list, register_snapshot, register_changes_since,
                                     register_history, register_subscribe, register_to_persistable, register_restore,
                                     register_set_document, register_get_document, register_statistics)
from src.library.json_canon import fingerprint

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHARDS = os.path.join(ROOT, "cfg", "shards")
PLANTS = os.path.join(ROOT, "cfg", "plants")


def _load(name):
    with open(os.path.join(SHARDS, name), "r", encoding="utf-8") as handle:
        return json.load(handle)


def _read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


# =============================================================================
# STATE REGISTER
# =============================================================================

def _collect(changes, change):
    changes.append(change)


def test_register_put_patch_delete_history_and_listeners():
    register = create_register({"history_points": 4})
    changes = []
    unsubscribe = register_subscribe(register, partial(_collect, changes))
    register_put(register, "sensor", "c1:1", {"value": 1.0, "quality": "good"}, meta={"unit": "C"}, ts=10.0)
    register_patch(register, "sensor", "c1:1", {"value": 2.0}, ts=11.0)
    register_put(register, "sensor", "c1:1", {"value": 3.0, "quality": "good"}, ts=12.0)
    entity = register_get(register, "sensor", "c1:1")
    assert entity["value"]["value"] == 3.0 and entity["meta"]["unit"] == "C" and entity["updates"] == 3
    assert [p[1] for p in register_history(register, "sensor:c1:1")] == [1.0, 2.0, 3.0]
    assert register_get_value(register, "sensor", "missing", default="x") == "x"
    assert [e["id"] for e in register_list(register, "sensor")] == ["sensor:c1:1"]
    assert len(changes) == 3 and all(change["op"] == "put" for change in changes)
    unsubscribe()
    register_delete(register, "sensor", "c1:1")
    assert register_get(register, "sensor", "c1:1") is None and len(changes) == 3
    for index in range(10):
        register_put(register, "sensor", "c1:2", {"value": index}, ts=100 + index)
    assert len(register_history(register, "sensor:c1:2")) == 4


def test_register_snapshot_changes_since_documents_and_persistence_roundtrip():
    register = create_register({})
    register_put(register, "node", "fn-01", {"online": True})
    sequence = register["seq"]
    register_put(register, "sensor", "c1:1", {"value": 5})
    register_set_document(register, "entities", {"sensors": {"a": 1}}, meta={"origin": "test"})
    snapshot = register_snapshot(register, kinds=["sensor"])
    assert list(snapshot["entities"].keys()) == ["sensor:c1:1"]
    assert [e["id"] for e in register_changes_since(register, sequence)] == ["sensor:c1:1"]
    assert register_get_document(register, "entities")["document"]["sensors"]["a"] == 1
    payload = register_to_persistable(register)
    restored = create_register({})
    outcome = register_restore(restored, json.loads(json.dumps(payload)))
    assert outcome["ok"] and outcome["restored"]["entities"] == 2 and outcome["restored"]["documents"] == 1
    assert register_get_value(restored, "sensor", "c1:1")["value"] == 5
    assert register_history(restored, "sensor:c1:1")[0][1] == 5
    statistics = register_statistics(restored)
    assert statistics["entities"] == 2 and statistics["kinds"]["sensor"] == 1


# =============================================================================
# V9 / V8 CONFIGURATION ADAPTER
# =============================================================================

def test_detects_v9_node_and_v8_cross_formats():
    node = detect_config_format(_load("device_state_data_v9_node_fn-01.json"))
    cross = detect_config_format(_load("device_state_data_v8_cross_fn-01.json"))
    assert node["format"] == "v9_node" and node["node_id"] == "fn-01" and node["site_id"] == "site-main"
    assert cross["format"] == "v8_cross"
    assert detect_config_format({"hello": 1})["format"] in ("legacy", "unknown")


def test_adapt_config_builds_entities_with_identity_and_scaling():
    model = adapt_config(_load("device_state_data_v9_node_fn-01.json"), origin="test")
    assert model["schema"] == "afc.entities.v1"
    assert len(model["sensors"]) >= 10 and len(model["actuators"]) >= 10
    sensor = model["sensors"]["62671112-766c-59ed-b0ff-30a49d48f747:1"]
    assert sensor["controller_uuid"] == "62671112-766c-59ed-b0ff-30a49d48f747" and sensor["sensor_id"] == 1
    assert sensor["value_kind"] == "number"
    engineering = scale_raw_value(sensor, 32768)
    assert engineering is not None and abs(unscale_engineering_value(sensor, engineering) - 32768) < 1.0
    coil = [a for a in model["actuators"].values() if a["function_type"] == "write_coil"][0]
    assert coil["value_kind"] == "bool"
    assert model["process_states"] and all("parameters" in state for state in model["process_states"].values())
    assert model["process_modes"][1] == "manual" and model["process_values"][2] == "deactivated"
    uuid_a = derive_controller_uuid("site-main", "fn-01", "ctrl_wago_1")
    assert uuid_a == derive_controller_uuid("site-main", "fn-01", "ctrl_wago_1") and len(uuid_a) == 36


def test_merge_entities_across_node_and_cross_shards():
    models = [adapt_config(_load(name)) for name in ("device_state_data_v9_node_fn-01.json",
                                                     "device_state_data_v9_node_fn-02.json",
                                                     "device_state_data_v8_cross_fn-01.json")]
    merged = merge_entities(models)
    assert len(merged["controllers"]) >= len(models[0]["controllers"])
    assert set(merged["nodes"].keys()) >= {"fn-01", "fn-02"}
    assert merged["report"]["sources"] == 3 if "sources" in merged["report"] else True


# =============================================================================
# PLANT FACTORY EXPORT ADAPTER
# =============================================================================

def _demo_sources():
    folder = os.path.join(PLANTS, "demo_reactor")
    return {"plant_id": "demo_reactor", "name": "Demo", "svg_text": _read(os.path.join(folder, "demo_reactor.svg")),
            "bundle": _read(os.path.join(folder, "demo_reactor.json")), "signals": _read(os.path.join(folder, "signals.json"))}


def _entity_model():
    return merge_entities([adapt_config(_load("device_state_data_v9_node_fn-01.json"))])


def test_pf_adapter_resolves_demo_plant_completely():
    plant = adapt_plant(_demo_sources(), _entity_model())
    summary = plant_summary(plant)
    assert plant["schema"] == "afc.plant.v1" and plant["hmi_version"] == 2
    assert summary["bindings"] == 16 and summary["unresolved"] == 0
    assert summary["styles"] >= 4 and summary["alarms"] == 3 and summary["animations"] == 7
    for binding in plant["bindings"]:
        assert binding["identity"]["register_id"], binding["binding_id"]
        assert binding["source"]["identity"]["register_id"] == binding["identity"]["register_id"]
    registers = {b["identity"]["register_id"] for b in plant["bindings"]}
    assert len(registers) == len(plant["bindings"]), "every binding resolves to a distinct register"
    assert any("ambiguous" in note for note in plant["report"]["notes"]), "local ids shared across controllers are reported"
    assert set(plant["signals"]) >= registers
    assert "<script" not in plant["svg"]["text"]
    ops = {b["interaction"]["op"] for b in plant["bindings"] if b["interaction"]}
    assert ops == {"actuator.write"}
    buttons = {item["element_id"]: item for item in plant["interactive_elements"]}
    assert set(buttons) == {"btn_vent_open", "btn_trends"}
    assert buttons["btn_vent_open"]["action"] == "actuator.write" and buttons["btn_vent_open"]["payload"]["actuator_id"] == 2
    assert plant["animations"][0]["effect"]["preset"]


def test_pf_adapter_handles_original_plant_factory_project():
    folder = os.path.join(PLANTS, "plant_factory_test4")
    sources = {"plant_id": "test4", "svg_text": _read(os.path.join(folder, "test4.svg")),
               "project": _read(os.path.join(folder, "test4.project.json"))}
    plant = adapt_plant(sources, _entity_model())
    summary = plant_summary(plant)
    assert summary["bindings"] == 3 and summary["unresolved"] == 0 and summary["alarms"] == 3
    assert plant["source"]["detected"]["hmi_version"] in (1, 2)
    assert plant["styles"] and all(style["when"]["identity"]["register_id"] for style in plant["styles"])
    assert plant["plant_entities"] and plant["plant_entities"]["controllers"]


def test_adapter_registry_detects_pf_export():
    plant = adapt_plant_sources(_demo_sources(), _entity_model())
    assert plant["adapter"]["name"] == "pf_export"
    assert any(item["name"] == "pf_export" for item in describe_adapters()["plant"])


# =============================================================================
# SIMULATION CORE + INGEST
# =============================================================================

def test_simulation_lifecycle_sensor_operation_and_config_proposal():
    document = _load("device_state_data_v9_node_fn-01.json")
    sim = create_simulation([document], {"operation_latency_ms": 10, "fault_injection": False, "seed": 1})
    register = create_register({})
    context = {"register": register, "statistics": {}, "entity_model": adapt_config(document)}
    seed_entities(context, context["entity_model"])
    now = time.time()
    for envelope in simulation_tick(sim, now):
        ingest_envelope(context, envelope)
    assert register_list(register, "sensor") and all(e["value"]["quality"] == "good" for e in register_list(register, "sensor")[:3])
    result, events = simulation_command(sim, "actuator.request", {
        "controller_uuid": "62671112-766c-59ed-b0ff-30a49d48f747", "actuator_id": 4, "value": True}, request_id="r1")
    assert result["ok"] and result["state"] == "ROUTED"
    for envelope in events:
        ingest_envelope(context, envelope)
    assert register_get_value(register, "operation", result["operation_id"])["state"] == "ROUTED"
    for envelope in simulation_tick(sim, now + 1.0):
        ingest_envelope(context, envelope)
    operation = register_get_value(register, "operation", result["operation_id"])
    assert operation["terminal_state"] == "CONFIRMED" and operation["result"]["readback_verified"] is True
    actuator = register_get_value(register, "actuator", "62671112-766c-59ed-b0ff-30a49d48f747:4")
    assert actuator["value"] == 1 and actuator["quality"] == "good"
    # configuration proposal with compare-and-set
    mirror = simulation_command(sim, "config.get", {"scope": "node:fn-01"})[0]["reply"]["mirror"]
    ingest_config_mirror(context, mirror)
    assert mirror["fingerprint"] == fingerprint(mirror["snapshot"]["config"])
    state_row = [row for row in mirror["snapshot"]["config"]["process_states"] if str(row.get("state_id")) == "1"][0]
    old_value = state_row["parameters"]["target_temp_c"]  # rows are wrapped as {payload: row} by the Master
    proposal = {
        "target_node_id": "fn-01", "operation": "scope_operations", "operation_format": "config_scope_operations_v1",
        "scope": "node:fn-01", "base_authority_epoch": mirror["authority_epoch"],
        "base_scope_revision": mirror["scope_revision"], "base_scope_fingerprint": mirror["fingerprint"],
        "operations": [{"op": "replace_field", "section": "process_states", "entity_key": "state:1",
                        "json_pointer": "/payload/parameters/target_temp_c", "value": old_value + 5,
                        "expected_value_hash": fingerprint(old_value)}],
    }
    accepted, events = simulation_command(sim, "config.propose", proposal, request_id="p1")
    assert accepted["ok"] and accepted["reply"]["accepted"] is True
    for envelope in events:
        ingest_envelope(context, envelope)
    proposals = register_list(register, "proposal")
    assert proposals and proposals[0]["value"]["accepted"] is True and proposals[0]["value"]["scope_revision"] == 2
    # A second proposal on the old base is relayed (command ok) but rejected by the authority (event).
    relayed, stale_events = simulation_command(sim, "config.propose", proposal, request_id="p2")
    assert relayed["ok"] and relayed["state"] == "relayed"
    outcome = [e for e in stale_events if e["event_type"] == "config.proposal.result"][0]["payload"]
    assert outcome["accepted"] is False and outcome["code"] == "stale_revision"


def test_actuator_state_extension_event_updates_register_without_operation():
    document = _load("device_state_data_v9_node_fn-01.json")
    register = create_register({})
    context = {"register": register, "statistics": {}, "entity_model": adapt_config(document)}
    seed_entities(context, context["entity_model"])
    sim = create_simulation([document], {"seed": 2})
    events = simulation_tick(sim, time.time())
    readbacks = [e for e in events if e["event_type"] == "actuator.state"]
    assert readbacks, "first tick publishes actuator readbacks"
    for envelope in readbacks:
        ingest_envelope(context, envelope)
    actuator = register_get_value(register, "actuator", "62671112-766c-59ed-b0ff-30a49d48f747:3")
    assert actuator["quality"] == "good" and actuator["raw"] is not None and actuator["state_source"] == "simulator-readback"
    assert not register_list(register, "operation")
