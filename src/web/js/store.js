/* store.js - client side mirror of the AFC state register (entities, documents, history) */
'use strict';

import { partial, splitId } from './util.js';

export function createStore(options) {
  var opts = options || {};
  return {
    entities: {},
    kinds: {},
    documents: {},
    history: {},
    historyCap: opts.historyCap || 7200,
    seq: 0,
    snapshotTs: 0,
    lastUpdateTs: 0,
    listeners: { entity: {}, kind: {}, any: [] },
    statistics: { snapshots: 0, updates: 0, entities_applied: 0 }
  };
}

function indexEntity(store, entity) {
  var kind = entity.kind;
  if (!store.kinds[kind]) store.kinds[kind] = {};
  store.kinds[kind][entity.id] = true;
}

function unindexEntity(store, id) {
  var kind = splitId(id)[0];
  if (store.kinds[kind]) delete store.kinds[kind][id];
}

function historySample(value) {
  var candidate = value;
  if (value && typeof value === 'object') {
    candidate = value.value;
    if (candidate === null || candidate === undefined) candidate = value.command_value;
  }
  if (typeof candidate === 'boolean') return candidate ? 1 : 0;
  if (typeof candidate === 'number' && Number.isFinite(candidate)) return candidate;
  return null;
}

export function storeHistoryAppend(store, id, ts, value) {
  var sample = historySample(value);
  if (sample === null) return;
  var series = store.history[id];
  if (!series) { series = []; store.history[id] = series; }
  if (series.length && series[series.length - 1][0] >= ts) return;
  series.push([ts, sample]);
  if (series.length > store.historyCap) series.splice(0, series.length - store.historyCap);
}

export function storeSetHistory(store, id, points) {
  var series = [];
  for (var i = 0; i < points.length; i += 1) {
    var p = points[i];
    if (Array.isArray(p) && p.length >= 2 && typeof p[1] === 'number') series.push([Number(p[0]), p[1]]);
  }
  var existing = store.history[id] || [];
  var lastTs = series.length ? series[series.length - 1][0] : -Infinity;
  for (var j = 0; j < existing.length; j += 1) if (existing[j][0] > lastTs) series.push(existing[j]);
  store.history[id] = series;
  return series;
}

export function storeHistory(store, id) { return store.history[id] || []; }

export function storeApplySnapshot(store, snapshot) {
  store.entities = {};
  store.kinds = {};
  var entities = snapshot.entities || {};
  var ids = Object.keys(entities);
  for (var i = 0; i < ids.length; i += 1) {
    var entity = entities[ids[i]];
    if (!entity || !entity.kind) continue;
    store.entities[entity.id] = entity;
    indexEntity(store, entity);
    if (entity.kind === 'sensor' || entity.kind === 'actuator') storeHistoryAppend(store, entity.id, entity.ts, entity.value);
  }
  store.seq = snapshot.seq || 0;
  store.snapshotTs = snapshot.ts || Date.now() / 1000;
  store.statistics.snapshots += 1;
  if (snapshot.documents) {
    for (var j = 0; j < snapshot.documents.length; j += 1) store.documents[snapshot.documents[j].name] = snapshot.documents[j];
  }
  notify(store, { type: 'snapshot', ids: ids, kinds: Object.keys(store.kinds), entities: ids.map(partial(lookup, store)) });
  return ids.length;
}

function lookup(store, id) { return store.entities[id]; }

export function storeApplyUpdate(store, changes, seq) {
  var ids = [];
  var kinds = {};
  var applied = [];
  for (var i = 0; i < changes.length; i += 1) {
    var change = changes[i];
    if (!change || !change.id) continue;
    if (change.op === 'delete') {
      delete store.entities[change.id];
      unindexEntity(store, change.id);
      ids.push(change.id);
      kinds[change.kind] = true;
      continue;
    }
    var entity = { id: change.id, kind: change.kind, key: change.key, value: change.value, meta: change.meta || {}, ts: change.ts, seq: change.seq };
    var previous = store.entities[change.id];
    if (previous && previous.meta && (!change.meta || !Object.keys(change.meta).length)) entity.meta = previous.meta;
    store.entities[change.id] = entity;
    indexEntity(store, entity);
    if ((entity.kind === 'sensor' || entity.kind === 'actuator') && entity.value && entity.value.quality !== 'unavailable') {
      storeHistoryAppend(store, entity.id, entity.ts, entity.value);
    }
    ids.push(change.id);
    kinds[change.kind] = true;
    applied.push(entity);
  }
  if (seq) store.seq = Math.max(store.seq, seq);
  store.lastUpdateTs = Date.now() / 1000;
  store.statistics.updates += 1;
  store.statistics.entities_applied += applied.length;
  notify(store, { type: 'update', ids: ids, kinds: Object.keys(kinds), entities: applied });
  return applied.length;
}

function notify(store, batch) {
  for (var i = 0; i < batch.ids.length; i += 1) {
    var list = store.listeners.entity[batch.ids[i]];
    if (list) callAll(list, store.entities[batch.ids[i]], batch);
  }
  for (var j = 0; j < batch.kinds.length; j += 1) {
    var kindList = store.listeners.kind[batch.kinds[j]];
    if (kindList) callAll(kindList, batch.kinds[j], batch);
  }
  callAll(store.listeners.any, batch, batch);
}

function callAll(list, payload, batch) {
  var snapshot = list.slice();
  for (var i = 0; i < snapshot.length; i += 1) {
    try { snapshot[i](payload, batch); } catch (error) { console.error('store listener failed', error); }
  }
}

/** selector: {id: 'sensor:...'} | {kind: 'sensor'} | 'any' */
export function storeSubscribe(store, selector, fn) {
  var bucket;
  var key;
  if (selector === 'any') { bucket = store.listeners.any; }
  else if (selector.id) { key = selector.id; if (!store.listeners.entity[key]) store.listeners.entity[key] = []; bucket = store.listeners.entity[key]; }
  else { key = selector.kind; if (!store.listeners.kind[key]) store.listeners.kind[key] = []; bucket = store.listeners.kind[key]; }
  bucket.push(fn);
  return partial(unsubscribe, bucket, fn);
}

function unsubscribe(bucket, fn) {
  var index = bucket.indexOf(fn);
  if (index >= 0) bucket.splice(index, 1);
}

export function storeGet(store, id) { return store.entities[id] || null; }

export function storeValue(store, id) {
  var entity = store.entities[id];
  return entity ? entity.value : null;
}

export function storeList(store, kind) {
  var index = store.kinds[kind] || {};
  var ids = Object.keys(index).sort();
  var result = [];
  for (var i = 0; i < ids.length; i += 1) if (store.entities[ids[i]]) result.push(store.entities[ids[i]]);
  return result;
}

export function storeCount(store, kind) {
  return Object.keys(store.kinds[kind] || {}).length;
}

export function storeKinds(store) { return Object.keys(store.kinds).sort(); }

/** Resolve a PF signal ref through a plant signal_map, or a register id directly. */
export function storeSignal(store, registerId, field) {
  var entity = store.entities[registerId];
  if (!entity || !entity.value || typeof entity.value !== 'object') return undefined;
  var name = field || 'value';
  if (name === 'value') return entity.value.value !== undefined ? entity.value.value : entity.value.command_value;
  if (name === 'last_state' || name === 'command_value') return entity.value.command_value;
  if (name === 'active') return entity.value.active;
  if (name === 'raw') return entity.value.raw;
  return entity.value[name];
}
