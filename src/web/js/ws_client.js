/* ws_client.js - afc.ws.v1 client: reconnect, subscription, command correlation, client metrics */
'use strict';

import { partial, uid } from './util.js';
import { busEmit } from './bus.js';
import { storeApplySnapshot, storeApplyUpdate } from './store.js';

var PROTOCOL = 'afc.ws.v1';

export function createClient(options) {
  return {
    url: options.url,
    token: options.token || '',
    store: options.store,
    bus: options.bus,
    ws: null,
    state: 'idle',
    pending: {},
    sessionId: null,
    welcome: null,
    filters: options.filters || [],
    reconnectMin: 1000,
    reconnectMax: 20000,
    reconnectDelay: 1000,
    reconnectHandle: null,
    stopped: false,
    statistics: { connects: 0, frames_in: 0, frames_out: 0, bytes_in: 0, updates: 0, commands: 0, render_ms_sum: 0, render_ms_count: 0, e2e_ms_sum: 0, e2e_ms_count: 0, roundtrip_ms: null, applied_entities: 0, last_frame_ts: 0 },
    metricsHandle: null,
    clock: { offset_ms: 0, samples: 0 }
  };
}

function setState(client, state, detail) {
  client.state = state;
  busEmit(client.bus, 'ws.state', { state: state, detail: detail || null, client: client });
}

export function clientConnect(client) {
  if (client.ws && (client.ws.readyState === WebSocket.OPEN || client.ws.readyState === WebSocket.CONNECTING)) return;
  client.stopped = false;
  var url = client.url + (client.token ? (client.url.indexOf('?') >= 0 ? '&' : '?') + 'token=' + encodeURIComponent(client.token) : '');
  setState(client, 'connecting');
  var ws;
  try {
    ws = new WebSocket(url);
  } catch (error) {
    setState(client, 'error', String(error));
    scheduleReconnect(client);
    return;
  }
  client.ws = ws;
  ws.onopen = partial(onOpen, client);
  ws.onmessage = partial(onMessage, client);
  ws.onclose = partial(onClose, client);
  ws.onerror = partial(onError, client);
}

export function clientDisconnect(client) {
  client.stopped = true;
  if (client.reconnectHandle) { clearTimeout(client.reconnectHandle); client.reconnectHandle = null; }
  if (client.metricsHandle) { clearInterval(client.metricsHandle); client.metricsHandle = null; }
  if (client.ws) { try { client.ws.close(1000, 'client close'); } catch (error) { /* ignore */ } }
}

function onOpen(client) {
  client.statistics.connects += 1;
  client.reconnectDelay = client.reconnectMin;
  setState(client, 'open');
  clientSend(client, { protocol: PROTOCOL, type: 'hello', client: { lang: document.documentElement.lang, theme: document.documentElement.getAttribute('data-theme'), user_agent: navigator.userAgent.slice(0, 120), version: '0.0.1' }, client_ts: Date.now() / 1000 });
  clientSubscribe(client, client.filters);
  if (client.metricsHandle) clearInterval(client.metricsHandle);
  client.metricsHandle = setInterval(partial(reportMetrics, client), 10000);
  // First self-report shortly after connect so RTT/E2E tiles fill without waiting 10 s.
  setTimeout(partial(reportMetricsIfOpen, client), 2500);
}

function reportMetricsIfOpen(client) {
  if (client.ws && client.ws.readyState === WebSocket.OPEN && client.state === 'ready') reportMetrics(client);
}

function onClose(client, event) {
  var code = event && event.code;
  failPending(client, 'connection_closed');
  setState(client, 'closed', { code: code, reason: event && event.reason });
  if (client.metricsHandle) { clearInterval(client.metricsHandle); client.metricsHandle = null; }
  if (!client.stopped) scheduleReconnect(client);
}

function onError(client) {
  setState(client, 'error');
}

function scheduleReconnect(client) {
  if (client.reconnectHandle || client.stopped) return;
  var delay = client.reconnectDelay;
  client.reconnectDelay = Math.min(client.reconnectMax, Math.round(client.reconnectDelay * 1.8));
  setState(client, 'reconnecting', { delay_ms: delay });
  client.reconnectHandle = setTimeout(partial(reconnectNow, client), delay);
}

function reconnectNow(client) {
  client.reconnectHandle = null;
  clientConnect(client);
}

export function clientSend(client, frame) {
  if (!client.ws || client.ws.readyState !== WebSocket.OPEN) return false;
  if (!frame.protocol) frame.protocol = PROTOCOL;
  client.ws.send(JSON.stringify(frame));
  client.statistics.frames_out += 1;
  return true;
}

export function clientSubscribe(client, filters) {
  client.filters = filters || [];
  return clientSend(client, { protocol: PROTOCOL, type: 'subscribe', request_id: uid('sub'), filters: client.filters, snapshot: true });
}

/** Send a command; resolves with {accepted, result} or rejects with {code, message, details}. */
export function clientCommand(client, action, payload, options) {
  var opts = options || {};
  var requestId = opts.request_id || uid('c');
  var frame = { protocol: PROTOCOL, type: 'command', request_id: requestId, action: action, payload: payload || {} };
  client.statistics.commands += 1;
  return new Promise(partial(registerPending, client, frame, opts.timeout_ms || 30000));
}

function registerPending(client, frame, timeoutMs, resolve, reject) {
  var entry = { resolve: resolve, reject: reject, accepted: null, result: null, action: frame.action, started: performance.now(), timer: null };
  entry.timer = setTimeout(partial(timeoutPending, client, frame.request_id), timeoutMs);
  client.pending[frame.request_id] = entry;
  if (!clientSend(client, frame)) {
    clearTimeout(entry.timer);
    delete client.pending[frame.request_id];
    reject({ code: 'not_connected', message: 'WebSocket is not open', action: frame.action });
  }
}

function timeoutPending(client, requestId) {
  var entry = client.pending[requestId];
  if (!entry) return;
  delete client.pending[requestId];
  entry.reject({ code: 'timeout', message: 'no reply from server', action: entry.action });
}

function failPending(client, code) {
  var ids = Object.keys(client.pending);
  for (var i = 0; i < ids.length; i += 1) {
    var entry = client.pending[ids[i]];
    clearTimeout(entry.timer);
    entry.reject({ code: code, message: 'connection lost', action: entry.action });
  }
  client.pending = {};
}

function settlePending(client, frame) {
  var entry = client.pending[frame.request_id];
  if (!entry) return false;
  if (frame.type === 'command.accepted') {
    entry.accepted = frame;
    // Reads deliver command.result immediately after; give it a short grace period.
    clearTimeout(entry.timer);
    entry.timer = setTimeout(partial(resolvePending, client, frame.request_id), 120);
    return true;
  }
  if (frame.type === 'command.result') {
    entry.result = frame.result;
    resolvePending(client, frame.request_id);
    return true;
  }
  if (frame.type === 'command.rejected') {
    clearTimeout(entry.timer);
    delete client.pending[frame.request_id];
    entry.reject({ code: frame.code, message: frame.message, details: frame.details, action: frame.action, request_id: frame.request_id });
    return true;
  }
  return false;
}

function resolvePending(client, requestId) {
  var entry = client.pending[requestId];
  if (!entry) return;
  clearTimeout(entry.timer);
  delete client.pending[requestId];
  entry.resolve({ accepted: entry.accepted, result: entry.result, latency_ms: performance.now() - entry.started, action: entry.action });
}

function onMessage(client, event) {
  var received = performance.now();
  var frame;
  client.statistics.frames_in += 1;
  client.statistics.bytes_in += (event.data && event.data.length) || 0;
  client.statistics.last_frame_ts = Date.now() / 1000;
  try { frame = JSON.parse(event.data); } catch (error) { console.warn('invalid frame', error); return; }
  var type = frame.type;
  if (type === 'welcome') {
    client.welcome = frame;
    client.sessionId = frame.session_id;
    busEmit(client.bus, 'ws.welcome', frame);
    return;
  }
  if (type === 'hello.ack') {
    if (typeof frame.client_ts === 'number' && typeof frame.server_ts === 'number') {
      var rtt = Date.now() / 1000 - frame.client_ts;
      client.clock.offset_ms = Math.round((frame.server_ts - (frame.client_ts + rtt / 2)) * 1000);
      client.clock.samples += 1;
    }
    return;
  }
  if (type === 'snapshot') {
    storeApplySnapshot(client.store, frame);
    client.statistics.applied_entities += Object.keys(frame.entities || {}).length;
    busEmit(client.bus, 'ws.snapshot', frame);
    setState(client, 'ready');
    return;
  }
  if (type === 'update') {
    var now = Date.now() / 1000;
    var entities = frame.entities || [];
    for (var i = 0; i < entities.length; i += 1) {
      if (entities[i].kind === 'sensor' && entities[i].ts) {
        var e2e = (now - entities[i].ts) * 1000 - client.clock.offset_ms;
        if (e2e >= 0 && e2e < 120000) { client.statistics.e2e_ms_sum += e2e; client.statistics.e2e_ms_count += 1; }
      }
    }
    storeApplyUpdate(client.store, entities, frame.seq);
    client.statistics.updates += 1;
    client.statistics.applied_entities += entities.length;
    var render = performance.now() - received;
    client.statistics.render_ms_sum += render;
    client.statistics.render_ms_count += 1;
    return;
  }
  if (type === 'documents') { busEmit(client.bus, 'ws.documents', frame); return; }
  if (type === 'subscription.accepted') { busEmit(client.bus, 'ws.subscribed', frame); return; }
  if (type === 'subscription.rejected') { busEmit(client.bus, 'ws.error', frame); return; }
  if (type === 'ping') { clientSend(client, { protocol: PROTOCOL, type: 'pong', server_ts: frame.server_ts }); return; }
  if (type === 'log') { busEmit(client.bus, 'ws.log', frame.entry); return; }
  if (type === 'error') { busEmit(client.bus, 'ws.error', frame); return; }
  if (type === 'command.accepted' || type === 'command.result' || type === 'command.rejected') {
    if (!settlePending(client, frame)) busEmit(client.bus, 'ws.command.orphan', frame);
    busEmit(client.bus, 'ws.command', frame);
    return;
  }
  busEmit(client.bus, 'ws.unknown', frame);
}

function reportMetrics(client) {
  var stats = client.statistics;
  var started = performance.now();
  clientCommand(client, 'ping', { client_ts: Date.now() / 1000 }, { timeout_ms: 5000 }).then(partial(recordRoundtrip, client, started)).catch(ignore);
  var payload = {
    render_latency_ms: stats.render_ms_count ? stats.render_ms_sum / stats.render_ms_count : null,
    sensor_e2e_ms: stats.e2e_ms_count ? stats.e2e_ms_sum / stats.e2e_ms_count : null,
    roundtrip_ms: stats.roundtrip_ms,
    applied_entities: stats.applied_entities,
    frames_in: stats.frames_in
  };
  stats.render_ms_sum = 0; stats.render_ms_count = 0; stats.e2e_ms_sum = 0; stats.e2e_ms_count = 0; stats.applied_entities = 0;
  clientCommand(client, 'client.metrics', payload, { timeout_ms: 5000 }).catch(ignore);
  busEmit(client.bus, 'ws.metrics', payload);
}

function recordRoundtrip(client, started) {
  client.statistics.roundtrip_ms = performance.now() - started;
}

function ignore() { return null; }

export function clientStatus(client) {
  return {
    state: client.state, url: client.url, session_id: client.sessionId,
    pending: Object.keys(client.pending).length, statistics: client.statistics, clock: client.clock
  };
}
