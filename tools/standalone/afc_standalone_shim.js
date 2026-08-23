/* afc_standalone_shim.js - in-browser fake AFC server for the interactive test version.
 *
 * What it is:   a WebSocket + fetch replacement that speaks afc.ws.v1 entirely inside the page,
 *               driven by a captured register snapshot, plant packages and dictionaries
 *               (window.AFC_STANDALONE_DATA, embedded by tools/build_standalone.py).
 * Why:          the interactive test version must run from a single HTML file without any server.
 * How:          window.WebSocket / window.fetch are replaced before app.js boots.  A tick loop
 *               animates sensors, completes actuator operations and answers every command the
 *               real command_router knows.  Project rules: no classes, no arrow functions,
 *               no method shorthand; bindings via partial(). */
'use strict';

(function installStandalone() {
  var DATA = window.AFC_STANDALONE_DATA || {};
  var PROTOCOL = 'afc.ws.v1';
  var BUCKETS = [0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0];
  var WRITE_ACTIONS = ['actuator.write', 'state.set', 'process.active', 'node.state.set', 'node.drain', 'persist.load', 'upstream.reconnect', 'settings.set', 'plant.reload'];

  function partial(fn) {
    var bound = Array.prototype.slice.call(arguments, 1);
    return function partialApplied() { return fn.apply(this, bound.concat(Array.prototype.slice.call(arguments))); };
  }

  function clone(value) { return value === undefined ? undefined : JSON.parse(JSON.stringify(value)); }
  function now() { return Date.now() / 1000; }
  function uuid() { return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, uuidChar); }
  function uuidChar(c) { var r = Math.random() * 16 | 0; return (c === 'x' ? r : (r & 0x3 | 0x8)).toString(16); }
  function clamp(value, low, high) { return Math.min(high, Math.max(low, value)); }
  function rand(scale) { return (Math.random() - 0.5) * 2 * scale; }

  // ===========================================================================
  // SIMULATION STATE
  // ===========================================================================

  var sim = {
    seq: (DATA.snapshot && DATA.snapshot.seq) || 0,
    entities: clone((DATA.snapshot && DATA.snapshot.entities) || {}),
    documents: clone(DATA.documents || {}),
    history: clone(DATA.history || {}),
    plants: clone(DATA.plants || {}),
    plantList: clone(DATA.plant_list || []),
    logs: clone(DATA.logs || []),
    logSeq: 0,
    sockets: [],
    settings: {},
    startedAt: now(),
    ticks: 0,
    scopeRevision: {},
    counters: {},
    gauges: {},
    histograms: {},
    timer: null,
    lastHeartbeat: 0,
    lastReadback: 0
  };

  for (var l = 0; l < sim.logs.length; l += 1) sim.logSeq = Math.max(sim.logSeq, sim.logs[l].seq || 0);

  // ===========================================================================
  // METRICS (same shapes as src/library/metrics.py)
  // ===========================================================================

  function labelKey(labels) {
    var keys = Object.keys(labels || {}).sort();
    var parts = [];
    for (var i = 0; i < keys.length; i += 1) parts.push(keys[i] + '=' + labels[keys[i]]);
    return parts.join(',');
  }

  function inc(name, amount, labels) {
    var series = sim.counters[name] || (sim.counters[name] = {});
    var key = labelKey(labels);
    series[key] = { labels: labels || {}, value: (series[key] ? series[key].value : 0) + (amount == null ? 1 : amount) };
  }

  function setGauge(name, value, labels) {
    var series = sim.gauges[name] || (sim.gauges[name] = {});
    series[labelKey(labels)] = { labels: labels || {}, value: value };
  }

  function observe(name, seconds, labels) {
    var series = sim.histograms[name] || (sim.histograms[name] = {});
    var key = labelKey(labels);
    var entry = series[key];
    if (!entry) {
      entry = { labels: labels || {}, counts: BUCKETS.map(partial(zero)), sum: 0, count: 0, last: null, max: null };
      series[key] = entry;
    }
    for (var i = 0; i < BUCKETS.length; i += 1) if (seconds <= BUCKETS[i]) entry.counts[i] += 1;
    entry.sum += seconds; entry.count += 1; entry.last = seconds; entry.max = entry.max == null ? seconds : Math.max(entry.max, seconds);
  }

  function zero() { return 0; }

  function metricsSnapshot() {
    var result = { counters: {}, gauges: {}, histograms: {}, uptime_s: Math.round((now() - sim.startedAt) * 1000) / 1000 };
    var names = Object.keys(sim.counters);
    for (var i = 0; i < names.length; i += 1) result.counters[names[i]] = Object.keys(sim.counters[names[i]]).map(partial(pick, sim.counters[names[i]]));
    names = Object.keys(sim.gauges);
    for (var j = 0; j < names.length; j += 1) result.gauges[names[j]] = Object.keys(sim.gauges[names[j]]).map(partial(pick, sim.gauges[names[j]]));
    names = Object.keys(sim.histograms);
    for (var k = 0; k < names.length; k += 1) result.histograms[names[k]] = Object.keys(sim.histograms[names[k]]).map(partial(histogramEntry, sim.histograms[names[k]]));
    return result;
  }

  function pick(series, key) { return series[key]; }

  function histogramEntry(series, key) {
    var entry = series[key];
    var buckets = {};
    for (var i = 0; i < BUCKETS.length; i += 1) buckets[String(BUCKETS[i])] = entry.counts[i];
    return { labels: entry.labels, count: entry.count, sum: entry.sum, mean: entry.count ? entry.sum / entry.count : null, last: entry.last, max: entry.max, buckets: buckets };
  }

  function prometheusText() {
    var lines = [];
    var snapshot = metricsSnapshot();
    var groups = ['counters', 'gauges'];
    for (var g = 0; g < groups.length; g += 1) {
      var names = Object.keys(snapshot[groups[g]]).sort();
      for (var i = 0; i < names.length; i += 1) {
        lines.push('# TYPE afc_' + names[i] + ' ' + (groups[g] === 'counters' ? 'counter' : 'gauge'));
        var list = snapshot[groups[g]][names[i]];
        for (var j = 0; j < list.length; j += 1) lines.push('afc_' + names[i] + renderLabels(list[j].labels) + ' ' + list[j].value);
      }
    }
    return lines.join('\n') + '\n';
  }

  function renderLabels(labels) {
    var keys = Object.keys(labels || {}).sort();
    if (!keys.length) return '';
    var parts = [];
    for (var i = 0; i < keys.length; i += 1) parts.push(keys[i] + '="' + labels[keys[i]] + '"');
    return '{' + parts.join(',') + '}';
  }

  // ===========================================================================
  // REGISTER OPERATIONS
  // ===========================================================================

  function put(kind, key, value, meta, ts) {
    var id = kind + ':' + key;
    var stamp = ts || now();
    sim.seq += 1;
    var entity = sim.entities[id];
    if (!entity) {
      entity = { id: id, kind: kind, key: String(key), value: null, meta: {}, ts: stamp, seq: sim.seq, created_seq: sim.seq, updates: 0 };
      sim.entities[id] = entity;
    }
    entity.value = clone(value);
    if (meta) Object.assign(entity.meta, clone(meta));
    entity.ts = stamp; entity.seq = sim.seq; entity.updates += 1;
    if (kind === 'sensor' || kind === 'actuator') appendHistory(id, stamp, value);
    return { op: 'put', id: id, kind: kind, key: String(key), value: clone(entity.value), meta: clone(entity.meta), ts: stamp, seq: sim.seq };
  }

  function patch(kind, key, fields, ts) {
    var entity = sim.entities[kind + ':' + key];
    var merged = Object.assign({}, entity ? entity.value : {}, fields);
    return put(kind, key, merged, null, ts);
  }

  function get(kind, key) { return sim.entities[kind + ':' + key] || null; }

  function list(kind) {
    var ids = Object.keys(sim.entities).sort();
    var result = [];
    for (var i = 0; i < ids.length; i += 1) if (sim.entities[ids[i]].kind === kind) result.push(sim.entities[ids[i]]);
    return result;
  }

  function appendHistory(id, ts, value) {
    var sample = value && typeof value === 'object' ? (value.value !== undefined && value.value !== null ? value.value : value.command_value) : value;
    if (typeof sample === 'boolean') sample = sample ? 1 : 0;
    if (typeof sample !== 'number' || !isFinite(sample)) return;
    var series = sim.history[id] || (sim.history[id] = []);
    series.push([ts, sample]);
    if (series.length > 7200) series.splice(0, series.length - 7200);
  }

  function log(level, logger, message) {
    sim.logSeq += 1;
    var entry = { seq: sim.logSeq, ts: now(), level: level, logger: logger, message: message };
    sim.logs.push(entry);
    if (sim.logs.length > 1000) sim.logs.shift();
    broadcast({ protocol: PROTOCOL, type: 'log', entry: entry }, true);
  }

  // ===========================================================================
  // SOCKET FAN-OUT
  // ===========================================================================

  function broadcast(frame, subscribedOnly) {
    for (var i = 0; i < sim.sockets.length; i += 1) {
      var socket = sim.sockets[i];
      if (socket.readyState !== 1) continue;
      if (subscribedOnly && !socket.afcSubscribed) continue;
      deliver(socket, frame);
    }
  }

  function deliver(socket, frame) {
    setTimeout(partial(dispatch, socket, frame), 0);
  }

  function dispatch(socket, frame) {
    if (socket.readyState !== 1 || typeof socket.onmessage !== 'function') return;
    inc('ws_messages_total', 1, { direction: 'out', frame_type: frame.type });
    var text = JSON.stringify(frame);
    inc('ws_bytes_total', text.length, { direction: 'out' });
    socket.onmessage({ data: text });
  }

  function flushChanges(changes) {
    if (!changes.length) return;
    observe('ws_fanout_latency_seconds', 0.0005 + Math.random() * 0.003);
    observe('ws_delta_batch_size', changes.length);
    broadcast({ protocol: PROTOCOL, type: 'update', seq: sim.seq, ts: now(), entities: changes }, true);
  }

  // ===========================================================================
  // PHYSICS TICK
  // ===========================================================================

  function sensorRange(entity) {
    var meta = entity.meta || {};
    var low = typeof meta.eng_min === 'number' ? meta.eng_min : 0;
    var high = typeof meta.eng_max === 'number' ? meta.eng_max : (entity.value.unit === '%' ? 100 : 1000);
    if (high <= low) high = low + 100;
    return [low, high];
  }

  function tick() {
    sim.ticks += 1;
    var stamp = now();
    var changes = [];
    var sensors = list('sensor');
    for (var i = 0; i < sensors.length; i += 1) {
      var entity = sensors[i];
      var value = entity.value || {};
      var meta = entity.meta || {};
      if (meta.value_kind === 'bool') {
        if (sim.ticks % 40 === 0) changes.push(put('sensor', entity.key, Object.assign({}, value, { value: value.value ? 0 : 1, raw: value.value ? 0 : 1, quality: 'good', ts: stamp }), null, stamp));
        continue;
      }
      var range = sensorRange(entity);
      var span = range[1] - range[0];
      var current = typeof value.value === 'number' ? value.value : range[0] + span * 0.5;
      var next = clamp(current + rand(span * 0.006) + Math.sin(sim.ticks / 60 + i) * span * 0.0015, range[0], range[1]);
      var raw = meta.raw_max != null && meta.raw_min != null ? Math.round(meta.raw_min + (next - range[0]) / span * (meta.raw_max - meta.raw_min)) : next;
      changes.push(put('sensor', entity.key, Object.assign({}, value, { value: Math.round(next * 1000) / 1000, raw: raw, quality: 'good', ts: stamp }), null, stamp));
      observe('upstream_event_age_seconds', 0.001 + Math.random() * 0.004, { adapter: 'standalone' });
      inc('upstream_events_total', 1, { adapter: 'standalone', event_type: 'sensor.value' });
    }
    if (stamp - sim.lastHeartbeat >= 5) {
      sim.lastHeartbeat = stamp;
      var nodes = list('node');
      for (var n = 0; n < nodes.length; n += 1) changes.push(patch('node', nodes[n].key, { last_seen_ts: stamp, online: true, last_event: 'node.heartbeat' }, stamp));
    }
    if (stamp - sim.lastReadback >= 10) {
      sim.lastReadback = stamp;
      var actuators = list('actuator');
      for (var a = 0; a < actuators.length; a += 1) {
        if (actuators[a].value && actuators[a].value.pending_operation_id) continue;
        changes.push(patch('actuator', actuators[a].key, { ts: stamp, quality: actuators[a].value.quality === 'failed' ? 'failed' : 'good', state_source: 'standalone-readback' }, stamp));
      }
    }
    setGauge('register_seq', sim.seq);
    setGauge('register_entities', Object.keys(sim.entities).length);
    setGauge('ws_connections_active', sim.sockets.length);
    setGauge('upstream_state', 1, { adapter: 'standalone', mode: 'standalone' });
    flushChanges(changes);
  }

  // ===========================================================================
  // COMMANDS
  // ===========================================================================

  function accepted(requestId, action, state, operationId, result) {
    var frames = [{ protocol: PROTOCOL, type: 'command.accepted', request_id: requestId, action: action, state: state, operation_id: operationId || null }];
    if (result !== undefined) frames.push({ protocol: PROTOCOL, type: 'command.result', request_id: requestId, action: action, result: result });
    return frames;
  }

  function rejected(requestId, action, code, message) {
    return [{ protocol: PROTOCOL, type: 'command.rejected', request_id: requestId, action: action, code: code, message: message }];
  }

  function completeOperation(operationId, actuatorKey, requestedValue) {
    var operation = get('operation', operationId);
    if (!operation) return;
    var stamp = now();
    var actuator = get('actuator', actuatorKey);
    var meta = actuator ? actuator.meta : {};
    var raw = typeof requestedValue === 'boolean' ? (requestedValue ? 1 : 0) : requestedValue;
    if (meta && meta.raw_max != null && meta.eng_max != null && typeof requestedValue === 'number') {
      raw = Math.round(meta.raw_min + (requestedValue - meta.eng_min) / (meta.eng_max - meta.eng_min) * (meta.raw_max - meta.raw_min));
    }
    var result = { command_value: raw, readback: raw, readback_checked: true, readback_verified: true, success: true, write_succeeded: true, timestamp: new Date(stamp * 1000).toISOString() };
    var changes = [put('operation', operationId, Object.assign({}, operation.value, { state: 'CONFIRMED', terminal_state: 'CONFIRMED', result: result, updated_ts: stamp }), null, stamp)];
    if (actuator) {
      changes.push(put('actuator', actuatorKey, Object.assign({}, actuator.value, {
        value: typeof requestedValue === 'boolean' ? (requestedValue ? 1 : 0) : requestedValue, raw: raw, command_value: raw, readback: raw,
        quality: 'good', success: true, pending_operation_id: null, pending_value: null, last_operation_id: operationId, terminal_state: 'CONFIRMED', ts: stamp
      }), null, stamp));
    }
    observe('upstream_operation_latency_seconds', stamp - operation.value.created_ts, { adapter: 'standalone' });
    log('INFO', 'afc.standalone', 'operation ' + operationId.slice(0, 8) + ' CONFIRMED readback ' + raw);
    flushChanges(changes);
  }

  function commandActuatorWrite(session, requestId, payload) {
    var key = payload.controller_uuid + ':' + payload.actuator_id;
    var actuator = get('actuator', key);
    if (!actuator) return rejected(requestId, 'actuator.write', 'not_found', 'actuator is unknown to the register');
    var value = payload.value;
    if (actuator.meta.value_kind === 'bool') {
      if (typeof value === 'string') value = ['1', 'true', 'on', 'yes'].indexOf(value.toLowerCase()) >= 0;
      else value = Number(value) > 0.5;
    } else {
      value = Number(value);
      if (!isFinite(value)) return rejected(requestId, 'actuator.write', 'invalid_payload', 'register value must be numeric');
      if (actuator.meta.eng_min != null && (value < actuator.meta.eng_min || value > actuator.meta.eng_max)) return rejected(requestId, 'actuator.write', 'invalid_payload', 'value outside engineering range');
    }
    var operationId = uuid();
    var stamp = now();
    var changes = [
      put('operation', operationId, { operation_id: operationId, state: 'ROUTED', terminal_state: null, requested_value: value, controller_uuid: payload.controller_uuid, actuator_id: payload.actuator_id, label: actuator.value.label, created_ts: stamp, updated_ts: stamp, principal: session.subject || 'browser', origin: 'standalone' }, null, stamp),
      patch('actuator', key, { pending_operation_id: operationId, pending_value: value, pending_ts: stamp }, stamp)
    ];
    flushChanges(changes);
    inc('upstream_commands_total', 1, { adapter: 'standalone', action: 'actuator.request', outcome: 'ok' });
    observe('upstream_command_latency_seconds', 0.001 + Math.random() * 0.004, { adapter: 'standalone', action: 'actuator.request' });
    setTimeout(partial(completeOperation, operationId, key, value), 350 + Math.random() * 300);
    return accepted(requestId, 'actuator.write', 'ROUTED', operationId);
  }

  function commandStateSet(session, requestId, payload) {
    var entity = get('state', payload.state_id);
    if (!entity) return rejected(requestId, 'state.set', 'not_found', 'process state is unknown');
    var stamp = now();
    var value = Object.assign({}, entity.value);
    var modes = (sim.documents.entities && sim.documents.entities.document && sim.documents.entities.document.process_modes) || { 1: 'manual', 2: 'automatic', 3: 'AI' };
    var values = (sim.documents.entities && sim.documents.entities.document && sim.documents.entities.document.process_values) || { 1: 'activated', 2: 'deactivated', 3: 'error', 4: 'maintenance' };
    if (payload.mode_id !== undefined) { value.mode_id = Number(payload.mode_id); value.mode = modes[value.mode_id] || String(value.mode_id); }
    if (payload.value_id !== undefined) { value.value_id = Number(payload.value_id); value.state_value = values[value.value_id] || String(value.value_id); value.active = value.value_id === 1; }
    if (payload.parameters) value.parameters = Object.assign({}, value.parameters || {}, payload.parameters);
    var scope = 'node:' + (value.owner_node_id || 'fn-01');
    sim.scopeRevision[scope] = (sim.scopeRevision[scope] || ((get('config', scope) || { value: { scope_revision: 1 } }).value.scope_revision || 1)) + 1;
    var proposalId = uuid();
    var operationId = uuid();
    var changes = [
      put('state', payload.state_id, value, null, stamp),
      put('proposal', proposalId, { proposal_id: proposalId, operation_id: operationId, node_id: value.owner_node_id || 'fn-01', scope: scope, accepted: true, code: 'accepted', authority_epoch: 1, scope_revision: sim.scopeRevision[scope], fingerprint: uuid().replace(/-/g, ''), ts: stamp }, null, stamp)
    ];
    if (get('config', scope)) changes.push(patch('config', scope, { scope_revision: sim.scopeRevision[scope], stale: false, updated_at: new Date(stamp * 1000).toISOString() }, stamp));
    flushChanges(changes);
    log('INFO', 'afc.standalone', 'config proposal accepted for ' + scope + ' (revision ' + sim.scopeRevision[scope] + ')');
    return accepted(requestId, 'state.set', 'relayed', operationId, { ok: true, accepted: true, state: 'relayed', proposal_id: proposalId, operation_id: operationId, scope: scope });
  }

  function commandProcessActive(session, requestId, payload) {
    var states = list('state');
    var changes = [];
    var stamp = now();
    for (var i = 0; i < states.length; i += 1) {
      var value = states[i].value || {};
      if (Number(value.p_id) !== Number(payload.p_id)) continue;
      if (payload.state_type && value.state_type && payload.state_type !== value.state_type) continue;
      changes.push(put('state', states[i].key, Object.assign({}, value, { value_id: payload.active ? 1 : 2, state_value: payload.active ? 'activated' : 'deactivated', active: !!payload.active }), null, stamp));
    }
    if (!changes.length) return rejected(requestId, 'process.active', 'not_found', 'no process states for p_id ' + payload.p_id);
    var process = get('process', payload.p_id);
    if (process) changes.push(patch('process', payload.p_id, { active: !!payload.active }, stamp));
    flushChanges(changes);
    return accepted(requestId, 'process.active', 'relayed', uuid(), { ok: true, states: changes.length });
  }

  function thin(points, limit) {
    if (!limit || points.length <= limit) return points;
    var result = [];
    var step = (points.length - 1) / (limit - 1);
    for (var i = 0; i < limit; i += 1) result.push(points[Math.round(i * step)]);
    return result;
  }

  function commandHistory(requestId, payload) {
    var ids = payload.ids || (payload.id ? [payload.id] : []);
    var series = {};
    for (var i = 0; i < ids.length; i += 1) {
      var points = (sim.history[ids[i]] || []).filter(partial(within, payload.since, payload.until));
      series[ids[i]] = thin(points, payload.limit || 2000);
    }
    return accepted(requestId, 'history.get', 'COMPLETED', null, { ok: true, series: series, ts: now() });
  }

  function within(since, until, point) {
    if (since != null && point[0] < since) return false;
    if (until != null && point[0] > until) return false;
    return true;
  }

  function mirrorFor(scope) {
    var document = sim.documents['config:' + scope];
    var config = get('config', scope);
    if (!document || !config) return null;
    return { scope: scope, scope_kind: config.value.scope_kind, owner_node_id: config.value.owner_node_id, authority_epoch: config.value.authority_epoch, scope_revision: config.value.scope_revision, fingerprint: config.value.fingerprint, snapshot: { format: 'authority_snapshot_v1', scope: scope, config: document.document } };
  }

  function commandPassthrough(requestId, action, payload) {
    var stamp = now();
    if (action === 'runtime.status') return accepted(requestId, action, 'COMPLETED', null, (DATA.status && DATA.status.runtime_reply) || { ok: true, runtime: { state: 'running', ready: true, service: 'standalone' }, proxy: { state: 'running', ready: true } });
    if (action === 'nodes.list') return accepted(requestId, action, 'COMPLETED', null, { ok: true, nodes: list('node').map(partial(valueOf)) });
    if (action === 'node.get') { var node = get('node', payload.node_id); return node ? accepted(requestId, action, 'COMPLETED', null, { ok: true, node: node.value }) : rejected(requestId, action, 'not_found', 'unknown node'); }
    if (action === 'sites.list') return accepted(requestId, action, 'COMPLETED', null, { ok: true, sites: ['site-main'] });
    if (action === 'config.get') {
      if (payload.scope) { var mirror = mirrorFor(payload.scope); return mirror ? accepted(requestId, action, 'COMPLETED', null, { ok: true, mirror: mirror }) : rejected(requestId, action, 'not_found', 'unknown scope'); }
      return accepted(requestId, action, 'COMPLETED', null, { ok: true, mirrors: list('config').map(partial(mirrorOf)).filter(Boolean) });
    }
    if (action === 'config.history') return accepted(requestId, action, 'COMPLETED', null, { ok: true, history: list('config').map(partial(mirrorOf)).filter(Boolean) });
    if (action === 'operation.get') { var operation = get('operation', payload.operation_id); return operation ? accepted(requestId, action, 'COMPLETED', null, { ok: true, operation: operation.value }) : rejected(requestId, action, 'not_found', 'unknown operation'); }
    if (action === 'audit.list') return accepted(requestId, action, 'COMPLETED', null, { ok: true, audit: [] });
    if (action === 'node.state.set' || action === 'node.drain') {
      var target = get('node', payload.node_id);
      if (!target) return rejected(requestId, action, 'not_found', 'unknown node');
      var desired = action === 'node.drain' ? 'DRAINING' : String(payload.desired_state || 'ACTIVE').toUpperCase();
      flushChanges([patch('node', payload.node_id, { desired_state: desired, observed_state: desired, last_seen_ts: stamp }, stamp)]);
      return accepted(requestId, action, 'COMPLETED', null, { ok: true, node: get('node', payload.node_id).value });
    }
    return rejected(requestId, action, 'invalid_payload', 'unknown action ' + action);
  }

  function valueOf(entity) { return entity.value; }
  function mirrorOf(entity) { return mirrorFor(entity.key); }

  function routeCommand(socket, frame) {
    var requestId = frame.request_id;
    var action = frame.action;
    var payload = frame.payload || {};
    var started = performance.now();
    var frames;
    if (typeof requestId !== 'string' || !requestId) frames = rejected(requestId, action, 'invalid_payload', 'request_id is invalid');
    else if (socket.afcReadOnly && WRITE_ACTIONS.indexOf(action) >= 0) frames = rejected(requestId, action, 'authorization_denied', 'session is read-only');
    else if (action === 'actuator.write') frames = commandActuatorWrite(socket.afcSession, requestId, payload);
    else if (action === 'state.set') frames = commandStateSet(socket.afcSession, requestId, payload);
    else if (action === 'process.active') frames = commandProcessActive(socket.afcSession, requestId, payload);
    else if (action === 'history.get') frames = commandHistory(requestId, payload);
    else if (action === 'snapshot.get') frames = accepted(requestId, action, 'COMPLETED', null, { ok: true, snapshot: { seq: sim.seq, ts: now(), entities: clone(sim.entities) } });
    else if (action === 'document.get') { var doc = sim.documents[payload.name]; frames = doc ? accepted(requestId, action, 'COMPLETED', null, { ok: true, document: doc }) : rejected(requestId, action, 'not_found', 'unknown document ' + payload.name); }
    else if (action === 'plant.list') frames = accepted(requestId, action, 'COMPLETED', null, { ok: true, plants: sim.plantList });
    else if (action === 'plant.get') { var plant = sim.plants[payload.plant_id]; frames = plant ? accepted(requestId, action, 'COMPLETED', null, { ok: true, plant: plant }) : rejected(requestId, action, 'not_found', 'unknown plant ' + payload.plant_id); }
    else if (action === 'plant.reload') frames = accepted(requestId, action, 'COMPLETED', null, { ok: true, plants: sim.plantList });
    else if (action === 'persist.save') { inc('persistence_total', 1, { operation: 'save', outcome: 'ok' }); frames = accepted(requestId, action, 'COMPLETED', null, { ok: true, path: 'browser-memory', bytes: JSON.stringify(sim.entities).length, entities: Object.keys(sim.entities).length }); }
    else if (action === 'persist.load') frames = accepted(requestId, action, 'COMPLETED', null, { ok: true, restored: { entities: Object.keys(sim.entities).length, history: Object.keys(sim.history).length, documents: Object.keys(sim.documents).length } });
    else if (action === 'upstream.status') frames = accepted(requestId, action, 'COMPLETED', null, { ok: true, upstream: upstreamStatus() });
    else if (action === 'upstream.reconnect') { log('INFO', 'afc.standalone', 'upstream reconnect requested'); frames = accepted(requestId, action, 'COMPLETED', null, { ok: true }); }
    else if (action === 'alarm.ack') { flushChanges([patch('alarm', payload.alarm_id, { alarm_id: payload.alarm_id, acked: true, acked_by: socket.afcSession.subject || socket.afcSession.session_id, acked_ts: now(), plant_id: payload.plant_id })]); frames = accepted(requestId, action, 'COMPLETED', null, { ok: true, alarm_id: payload.alarm_id, ts: now() }); }
    else if (action === 'alarm.state') frames = alarmState(requestId, payload);
    else if (action === 'settings.get') frames = accepted(requestId, action, 'COMPLETED', null, { ok: true, settings: sim.settings });
    else if (action === 'settings.set') { Object.assign(sim.settings, payload.settings || {}); sim.documents.settings = { name: 'settings', document: clone(sim.settings), meta: {}, seq: sim.seq }; broadcast({ protocol: PROTOCOL, type: 'documents', documents: [{ name: 'settings', meta: {}, seq: sim.seq }], ts: now() }, true); frames = accepted(requestId, action, 'COMPLETED', null, { ok: true, settings: sim.settings }); }
    else if (action === 'metrics.get') frames = accepted(requestId, action, 'COMPLETED', null, { ok: true, metrics: metricsSnapshot(), register: { seq: sim.seq, entities: Object.keys(sim.entities).length, history_series: Object.keys(sim.history).length }, hub: { count: sim.sockets.length, sessions: [], pending_changes: 0 }, upstream: upstreamStatus() });
    else if (action === 'client.metrics') frames = clientMetrics(requestId, payload);
    else if (action === 'ping') frames = accepted(requestId, action, 'COMPLETED', null, { ok: true, server_ts: now(), client_ts: payload.client_ts });
    else frames = commandPassthrough(requestId, action, payload);
    inc('commands_total', 1, { action: action, outcome: frames[0].type === 'command.rejected' ? frames[0].code : 'ok' });
    observe('command_handler_seconds', (performance.now() - started) / 1000, { action: action });
    return frames;
  }

  function alarmState(requestId, payload) {
    var existing = get('alarm', payload.alarm_id);
    var previous = existing ? existing.value : {};
    var stamp = now();
    var value = Object.assign({}, previous, { alarm_id: payload.alarm_id, plant_id: payload.plant_id, active: !!payload.active, severity: payload.severity || previous.severity || 'warn', message: payload.message || previous.message || payload.alarm_id, value: payload.value, register_id: payload.register_id, latching: !!payload.latching, ack_required: !!payload.ack_required, ts: stamp });
    if (payload.active && !previous.active) { value.raised_ts = stamp; value.acked = false; value.count = (previous.count || 0) + 1; }
    if (!payload.active && previous.active) value.cleared_ts = stamp;
    flushChanges([put('alarm', payload.alarm_id, value, null, stamp)]);
    return accepted(requestId, 'alarm.state', 'COMPLETED', null, { ok: true });
  }

  function clientMetrics(requestId, payload) {
    if (typeof payload.render_latency_ms === 'number' && payload.render_latency_ms >= 0) observe('ws_client_render_latency_seconds', payload.render_latency_ms / 1000);
    if (typeof payload.roundtrip_ms === 'number' && payload.roundtrip_ms >= 0) observe('ws_client_roundtrip_seconds', payload.roundtrip_ms / 1000);
    if (typeof payload.sensor_e2e_ms === 'number' && payload.sensor_e2e_ms >= 0) observe('e2e_sensor_latency_seconds', payload.sensor_e2e_ms / 1000);
    if (typeof payload.applied_entities === 'number') inc('ws_client_applied_entities_total', payload.applied_entities);
    return accepted(requestId, 'client.metrics', 'COMPLETED', null, { ok: true });
  }

  function upstreamStatus() {
    return { name: 'standalone', mode: 'standalone', state: 'connected', state_detail: { mode: 'in-browser simulator' }, bootstrap: { state: 'complete', steps: [] }, statistics: { ticks: sim.ticks, events: sim.ticks * list('sensor').length, commands: 0 } };
  }

  // ===========================================================================
  // FAKE WEBSOCKET
  // ===========================================================================

  function createFakeSocket(url) {
    var socket = { url: url, readyState: 0, onopen: null, onmessage: null, onclose: null, onerror: null, afcSubscribed: false, afcReadOnly: false, afcSession: { session_id: uuid(), subject: null } };
    socket.send = partial(socketSend, socket);
    socket.close = partial(socketClose, socket);
    sim.sockets.push(socket);
    inc('ws_connections_total');
    setTimeout(partial(socketOpen, socket), 30);
    return socket;
  }

  function socketOpen(socket) {
    socket.readyState = 1;
    if (typeof socket.onopen === 'function') socket.onopen({});
    log('INFO', 'afc.hub', 'browser session ' + socket.afcSession.session_id.slice(0, 8) + ' connected (standalone)');
    deliver(socket, {
      protocol: PROTOCOL, type: 'welcome', session_id: socket.afcSession.session_id,
      server: Object.assign({ instance_id: 'afc-standalone', site_id: 'site-main', version: '0.0.1', protocol: PROTOCOL, upstream_mode: 'standalone', delta_flush_ms: 50, default_language: (DATA.bootstrap || {}).default_language || 'de', default_theme: (DATA.bootstrap || {}).default_theme || 'dark', cluster: { enabled: false, mode: 'single', role: 'active', writable: true, production_ready: false }, features: ['snapshot', 'delta', 'history', 'commands', 'alarms', 'metrics', 'persistence'] }),
      plants: sim.plantList, actions: DATA.actions || [], ts: now(), read_only: false
    });
  }

  function socketSend(socket, text) {
    if (socket.readyState !== 1) return;
    inc('ws_messages_total', 1, { direction: 'in', frame_type: 'frame' });
    inc('ws_bytes_total', String(text).length, { direction: 'in' });
    var frame;
    try { frame = JSON.parse(text); } catch (error) { deliver(socket, { protocol: PROTOCOL, type: 'error', code: 'invalid_payload', message: String(error) }); return; }
    if (frame.type === 'hello') {
      if (frame.subject) socket.afcSession.subject = String(frame.subject);
      deliver(socket, { protocol: PROTOCOL, type: 'hello.ack', session_id: socket.afcSession.session_id, server_ts: now(), client_ts: frame.client_ts });
      return;
    }
    if (frame.type === 'subscribe') {
      socket.afcSubscribed = true;
      deliver(socket, { protocol: PROTOCOL, type: 'subscription.accepted', request_id: frame.request_id, filters: frame.filters || [], seq: sim.seq });
      if (frame.snapshot !== false) deliver(socket, { protocol: PROTOCOL, type: 'snapshot', seq: sim.seq, ts: now(), entities: clone(sim.entities), documents: Object.keys(sim.documents).map(partial(documentSummary)) });
      return;
    }
    if (frame.type === 'command') {
      var frames = routeCommand(socket, frame);
      for (var i = 0; i < frames.length; i += 1) deliver(socket, frames[i]);
      return;
    }
    if (frame.type === 'pong') { if (typeof frame.server_ts === 'number') observe('ws_client_roundtrip_seconds', Math.max(0, now() - frame.server_ts)); return; }
    deliver(socket, { protocol: PROTOCOL, type: 'error', code: 'invalid_payload', message: 'unknown frame type ' + frame.type });
  }

  function documentSummary(name) { var doc = sim.documents[name]; return { name: name, meta: doc.meta || {}, seq: doc.seq || 0 }; }

  function socketClose(socket, code, reason) {
    if (socket.readyState === 3) return;
    socket.readyState = 3;
    var index = sim.sockets.indexOf(socket);
    if (index >= 0) sim.sockets.splice(index, 1);
    if (typeof socket.onclose === 'function') setTimeout(partial(socket.onclose, { code: code || 1000, reason: reason || '' }), 0);
  }

  function pingLoop() {
    broadcast({ protocol: PROTOCOL, type: 'ping', server_ts: now() }, false);
  }

  // ===========================================================================
  // FAKE FETCH
  // ===========================================================================

  function jsonResponse(body, status) {
    return new Response(JSON.stringify(body), { status: status || 200, headers: { 'Content-Type': 'application/json' } });
  }

  function fakeFetch(input, init) {
    var url = typeof input === 'string' ? input : (input && input.url) || '';
    var path = url.replace(/^[a-z]+:\/\/[^/]+/, '').split('?')[0];
    var match = path.match(/^\/i18n\/([a-z]{2})\.json$/);
    if (match) return Promise.resolve(DATA.languages && DATA.languages[match[1]] ? jsonResponse(DATA.languages[match[1]]) : jsonResponse({ ok: false }, 404));
    if (path === '/api/v1/bootstrap') return Promise.resolve(jsonResponse(Object.assign({ ok: true }, DATA.bootstrap || {}, { ws_url: 'ws://standalone.local/ws/afc/v1', server_ts: now() })));
    if (path === '/api/v1/logs') return Promise.resolve(jsonResponse({ ok: true, entries: sim.logs.slice(-300) }));
    if (path === '/api/v1/status') return Promise.resolve(jsonResponse(Object.assign({}, DATA.status || {}, { ok: true, uptime_s: Math.round(now() - sim.startedAt), upstream: upstreamStatus(), hub: { count: sim.sockets.length, sessions: [], pending_changes: 0 }, register: { seq: sim.seq, entities: Object.keys(sim.entities).length, history_series: Object.keys(sim.history).length } })));
    if (path === '/api/v1/snapshot/status') return Promise.resolve(jsonResponse({ enabled: true, path: 'browser-memory', autosave_s: 60, last_save: now() - 30, last_load: null, last_error: null, statistics: { saves: 1, loads: 0 }, file_present: true, file_bytes: JSON.stringify(sim.entities).length }));
    if (path === '/api/v1/snapshot') return Promise.resolve(jsonResponse({ version: 1, seq: sim.seq, entities: sim.entities, history: sim.history, documents: sim.documents }));
    if (path === '/api/v1/metrics') return Promise.resolve(jsonResponse({ ok: true, metrics: metricsSnapshot() }));
    if (path === '/metrics') return Promise.resolve(new Response(prometheusText(), { status: 200, headers: { 'Content-Type': 'text/plain' } }));
    if (path === '/api/v1/register') return Promise.resolve(jsonResponse({ ok: true, seq: sim.seq, entities: sim.entities }));
    if (path === '/api/v1/health/ready' || path === '/api/v1/health/live') return Promise.resolve(jsonResponse({ ok: true, state: 'ready', upstream: 'connected', cluster: 'active', writable: true }));
    if (path === '/api/v1/plants') return Promise.resolve(jsonResponse({ ok: true, plants: sim.plantList }));
    return Promise.resolve(jsonResponse({ ok: false, code: 'not_found', path: path }, 404));
  }

  // ===========================================================================
  // INSTALL
  // ===========================================================================

  function fakeWebSocketConstructor(url) { return createFakeSocket(url); }
  fakeWebSocketConstructor.CONNECTING = 0;
  fakeWebSocketConstructor.OPEN = 1;
  fakeWebSocketConstructor.CLOSING = 2;
  fakeWebSocketConstructor.CLOSED = 3;
  window.WebSocket = fakeWebSocketConstructor;
  window.fetch = fakeFetch;
  window.AFC_STANDALONE = { sim: sim, tick: tick, metrics: metricsSnapshot };
  sim.timer = setInterval(tick, 500);
  setInterval(pingLoop, 20000);
  log('INFO', 'afc.standalone', 'standalone simulator started with ' + Object.keys(sim.entities).length + ' entities');
})();
