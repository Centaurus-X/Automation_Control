/* alarms.js - plant alarm engine: condition evaluation, latching, acknowledgement, shared state */
'use strict';

import { partial, toNumber } from './util.js';
import { busEmit } from './bus.js';
import { storeGet, storeSubscribe, storeList } from './store.js';
import { clientCommand } from './ws_client.js';
import { compare } from './svg_binder.js';
import { sourceRegisterId } from './plant_model.js';

export function createAlarmEngine(store, client, bus) {
  var engine = { store: store, client: client, bus: bus, plants: {}, states: {}, unsubscribe: null, suppressed: false };
  engine.unsubscribe = storeSubscribe(store, 'any', partial(onBatch, engine));
  return engine;
}

export function alarmEngineSetPlants(engine, plants) {
  engine.plants = {};
  for (var i = 0; i < plants.length; i += 1) engine.plants[plants[i].plant_id] = plants[i];
  alarmEngineEvaluate(engine);
}

function onBatch(engine, batch) {
  var relevant = batch.type === 'snapshot';
  for (var i = 0; i < batch.ids.length && !relevant; i += 1) {
    var id = batch.ids[i];
    if (id.indexOf('sensor:') === 0 || id.indexOf('actuator:') === 0 || id.indexOf('state:') === 0 || id.indexOf('alarm:') === 0) relevant = true;
  }
  if (relevant) alarmEngineEvaluate(engine);
}

function sourceValue(engine, plant, source) {
  if (!source) return undefined;
  var registerId = sourceRegisterId(plant, source);
  if (!registerId) return undefined;
  var entity = storeGet(engine.store, registerId);
  if (!entity || !entity.value || typeof entity.value !== 'object') return undefined;
  if (entity.value.quality === 'unavailable') return undefined;
  var field = source.field || 'value';
  if (source.kind === 'state') return field === 'active' ? entity.value.active : entity.value[field];
  if (field === 'value') return entity.value.value !== undefined ? entity.value.value : entity.value.command_value;
  if (field === 'last_state') return entity.value.command_value;
  return entity.value[field];
}

function serverState(engine, alarmId) {
  var entity = storeGet(engine.store, 'alarm:' + alarmId);
  return entity && entity.value ? entity.value : null;
}

/** Evaluate every alarm of every loaded plant; returns the list of alarms whose activity changed. */
export function alarmEngineEvaluate(engine) {
  var changed = [];
  var now = Date.now() / 1000;
  var plantIds = Object.keys(engine.plants);
  for (var p = 0; p < plantIds.length; p += 1) {
    var plant = engine.plants[plantIds[p]];
    for (var i = 0; i < plant.alarms.length; i += 1) {
      var alarm = plant.alarms[i];
      var condition = alarm.condition;
      var value = condition ? sourceValue(engine, plant, condition.source) : undefined;
      var conditionActive = condition && value !== undefined ? compare(condition.op, value, condition.value) : false;
      var previous = engine.states[alarm.alarm_id] || { active: false, condition_active: false, acked: false, raised_ts: null, count: 0 };
      var shared = serverState(engine, alarm.alarm_id);
      var acked = previous.acked;
      if (shared && shared.acked && shared.acked_ts && (!previous.raised_ts || shared.acked_ts >= previous.raised_ts - 1)) acked = true;
      var active;
      if (conditionActive) {
        active = true;
        if (!previous.condition_active) acked = false;
      } else if (alarm.latching || alarm.ack_required) {
        active = previous.active && !acked;
      } else {
        active = false;
      }
      var state = {
        alarm_id: alarm.alarm_id, plant_id: plant.plant_id, active: active, condition_active: conditionActive,
        acked: acked, severity: alarm.severity, message: alarm.message, value: value,
        register_id: condition && condition.identity ? condition.identity.register_id : null,
        latching: alarm.latching, ack_required: alarm.ack_required,
        raised_ts: active ? (previous.active ? previous.raised_ts : now) : previous.raised_ts,
        cleared_ts: !active && previous.active ? now : previous.cleared_ts,
        count: active && !previous.active ? (previous.count || 0) + 1 : (previous.count || 0),
        element_id: targetElement(plant, alarm)
      };
      engine.states[alarm.alarm_id] = state;
      if (state.active !== previous.active || (state.acked !== previous.acked && state.active)) {
        changed.push(state);
        publishState(engine, state);
      }
    }
  }
  if (changed.length) busEmit(engine.bus, 'alarms.changed', { changed: changed, states: engine.states });
  busEmit(engine.bus, 'alarms.evaluated', engine.states);
  return changed;
}

function targetElement(plant, alarm) {
  for (var i = 0; i < plant.bindings.length; i += 1) {
    var binding = plant.bindings[i];
    if (alarm.target_binding_id && binding.binding_id === alarm.target_binding_id) return binding.element_id;
    if (!alarm.target_binding_id && alarm.source && binding.source && binding.source.key === alarm.source.key) return binding.element_id;
  }
  return null;
}

function publishState(engine, state) {
  if (!engine.client || engine.suppressed) return;
  clientCommand(engine.client, 'alarm.state', {
    alarm_id: state.alarm_id, plant_id: state.plant_id, active: state.active, severity: state.severity,
    message: state.message, value: typeof state.value === 'number' ? state.value : null,
    register_id: state.register_id, latching: state.latching, ack_required: state.ack_required
  }, { timeout_ms: 5000 }).catch(ignore);
}

function ignore() { return null; }

export function alarmEngineAck(engine, alarmId) {
  var state = engine.states[alarmId];
  if (state) {
    state.acked = true;
    if (!state.condition_active) state.active = false;
    engine.states[alarmId] = state;
  }
  busEmit(engine.bus, 'alarms.changed', { changed: state ? [state] : [], states: engine.states });
  if (!engine.client) return Promise.resolve(null);
  return clientCommand(engine.client, 'alarm.ack', { alarm_id: alarmId, plant_id: state ? state.plant_id : null }, { timeout_ms: 5000 }).catch(ignore);
}

export function alarmEngineStates(engine) { return engine.states; }

export function alarmSummary(engine) {
  var ids = Object.keys(engine.states);
  var summary = { active: 0, unacked: 0, critical: 0, warn: 0, info: 0, highest: null };
  var rank = { critical: 3, warn: 2, info: 1 };
  for (var i = 0; i < ids.length; i += 1) {
    var state = engine.states[ids[i]];
    if (!state.active) continue;
    summary.active += 1;
    if (!state.acked) summary.unacked += 1;
    summary[state.severity] = (summary[state.severity] || 0) + 1;
    if (!summary.highest || rank[state.severity] > rank[summary.highest]) summary.highest = state.severity;
  }
  return summary;
}

/** Alarm entities known to the server (history across browsers). */
export function sharedAlarms(engine) {
  return storeList(engine.store, 'alarm');
}

export function alarmValueText(state, locale) {
  var n = toNumber(state.value);
  if (n === null) return state.value == null ? '' : String(state.value);
  try { return new Intl.NumberFormat(locale, { maximumFractionDigits: 2 }).format(n); } catch (error) { return String(n); }
}
