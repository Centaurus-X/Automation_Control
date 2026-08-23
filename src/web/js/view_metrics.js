/* view_metrics.js - WS/WSS and end-to-end production chain metrics.
 * Data sources: server registry via the `metrics.get` command (polled), the browser client
 * statistics (`clientStatus`) and the periodic `ws.metrics` self-reports of this browser. */
'use strict';

import { el, clear, partial, formatNumber, formatAge } from './util.js';
import { t, currentLocale } from './i18n.js';
import { clientCommand, clientStatus } from './ws_client.js';
import { busOn } from './bus.js';

var POLL_MS = 3000;
var MAX_CLIENT_SAMPLES = 40;

var state = { root: null, context: null, timer: null, unsubscribe: [], last: null, filter: '', clientSamples: [], inFlight: false };

/** The production chain, in signal order: field -> proxy -> AFC -> browser (and back for commands). */
var CHAIN_STAGES = [
  { key: 'upstream_event_age_seconds', label: 'metrics.stage_upstream_age', hint: 'metrics.stage_upstream_age_hint', group: 'inbound' },
  { key: 'ws_fanout_latency_seconds', label: 'metrics.stage_fanout', hint: 'metrics.stage_fanout_hint', group: 'inbound' },
  { key: 'ws_client_render_latency_seconds', label: 'metrics.stage_render', hint: 'metrics.stage_render_hint', group: 'inbound' },
  { key: 'e2e_sensor_latency_seconds', label: 'metrics.stage_e2e', hint: 'metrics.stage_e2e_hint', group: 'inbound' },
  { key: 'ws_client_roundtrip_seconds', label: 'metrics.stage_roundtrip', hint: 'metrics.stage_roundtrip_hint', group: 'transport' },
  { key: 'command_handler_seconds', label: 'metrics.stage_handler', hint: 'metrics.stage_handler_hint', group: 'outbound' },
  { key: 'upstream_command_latency_seconds', label: 'metrics.stage_command', hint: 'metrics.stage_command_hint', group: 'outbound' },
  { key: 'upstream_operation_latency_seconds', label: 'metrics.stage_operation', hint: 'metrics.stage_operation_hint', group: 'outbound' }
];

// =============================================================================
// SNAPSHOT HELPERS (pure functions over the metrics.get reply)
// =============================================================================

function seriesList(snapshot, group, name) {
  return (snapshot && snapshot[group] && snapshot[group][name]) || [];
}

function labelsMatch(wanted, labels) {
  if (!wanted) return true;
  var keys = Object.keys(wanted);
  for (var i = 0; i < keys.length; i += 1) if (String(labels[keys[i]]) !== String(wanted[keys[i]])) return false;
  return true;
}

function sumSeries(snapshot, group, name, wanted) {
  var list = seriesList(snapshot, group, name);
  var total = 0;
  for (var i = 0; i < list.length; i += 1) if (labelsMatch(wanted, list[i].labels || {})) total += Number(list[i].value) || 0;
  return total;
}

/** Merge all label sets of one histogram into a single cumulative histogram. */
function mergeHistogram(snapshot, name, wanted) {
  var list = seriesList(snapshot, 'histograms', name);
  var merged = null;
  for (var i = 0; i < list.length; i += 1) {
    var entry = list[i];
    if (!labelsMatch(wanted, entry.labels || {})) continue;
    var bounds = Object.keys(entry.buckets || {}).map(Number).sort(numericAsc);
    if (!merged) merged = { bounds: bounds, counts: bounds.map(partial(zero)), sum: 0, count: 0, max: null, last: null };
    for (var b = 0; b < bounds.length; b += 1) merged.counts[b] += Number(entry.buckets[String(bounds[b])]) || 0;
    merged.sum += Number(entry.sum) || 0;
    merged.count += Number(entry.count) || 0;
    if (entry.max != null) merged.max = merged.max == null ? entry.max : Math.max(merged.max, entry.max);
    if (entry.last != null) merged.last = entry.last;
  }
  return merged;
}

function numericAsc(a, b) { return a - b; }
function zero() { return 0; }

/** Prometheus-style quantile estimation from cumulative buckets (linear interpolation). */
function quantile(hist, q) {
  if (!hist || !hist.count) return null;
  var target = q * hist.count;
  var previousBound = 0;
  var previousCount = 0;
  for (var i = 0; i < hist.bounds.length; i += 1) {
    var count = hist.counts[i];
    if (count >= target) {
      var span = count - previousCount;
      var fraction = span > 0 ? (target - previousCount) / span : 0;
      return previousBound + (hist.bounds[i] - previousBound) * fraction;
    }
    previousBound = hist.bounds[i];
    previousCount = count;
  }
  return hist.max != null ? hist.max : previousBound;
}

function seconds(value) {
  if (value == null) return '--';
  var ms = Number(value) * 1000;
  if (ms < 1) return formatNumber(ms * 1000, 0, currentLocale()) + ' µs';
  if (ms < 1000) return formatNumber(ms, ms < 10 ? 2 : 0, currentLocale()) + ' ms';
  return formatNumber(ms / 1000, 2, currentLocale()) + ' s';
}

function bytes(value) {
  var n = Number(value) || 0;
  if (n < 1024) return formatNumber(n, 0, currentLocale()) + ' B';
  if (n < 1048576) return formatNumber(n / 1024, 1, currentLocale()) + ' KiB';
  return formatNumber(n / 1048576, 2, currentLocale()) + ' MiB';
}

function integer(value) { return formatNumber(value, 0, currentLocale()); }

function labelText(labels) {
  var keys = Object.keys(labels || {}).sort();
  var parts = [];
  for (var i = 0; i < keys.length; i += 1) parts.push(keys[i] + '=' + labels[keys[i]]);
  return parts.join(', ');
}

// =============================================================================
// RENDERING
// =============================================================================

function tile(label, value, meta, cls) {
  return el('div', { class: 'tile ' + (cls || '') }, [
    el('div', { class: 'tile-label', text: label }),
    el('div', { class: 'tile-value', text: value }),
    meta ? el('div', { class: 'tile-meta', text: meta }) : null
  ]);
}

function renderKpis(context, reply) {
  var host = state.root.querySelector('#metrics-kpis');
  clear(host);
  var m = reply.metrics || {};
  var hub = reply.hub || {};
  var upstream = reply.upstream || {};
  var register = reply.register || {};
  var status = clientStatus(context.client);
  var active = sumSeries(m, 'gauges', 'ws_connections_active');
  var drops = sumSeries(m, 'counters', 'ws_drops_total');
  var upstreamState = String(upstream.state || 'unknown');
  host.appendChild(tile(t('metrics.ws_clients'), integer(active), t('metrics.ws_total', { n: integer(sumSeries(m, 'counters', 'ws_connections_total')) }), active ? 'ok' : ''));
  host.appendChild(tile(t('metrics.ws_messages'), integer(sumSeries(m, 'counters', 'ws_messages_total', { direction: 'out' })), t('metrics.in_out', { in: integer(sumSeries(m, 'counters', 'ws_messages_total', { direction: 'in' })), out: bytes(sumSeries(m, 'counters', 'ws_bytes_total', { direction: 'out' })) })));
  host.appendChild(tile(t('metrics.ws_queue'), integer(sumSeries(m, 'gauges', 'ws_queue_depth')), t('metrics.ws_drops', { n: integer(drops) }), drops ? 'warn' : ''));
  host.appendChild(tile(t('metrics.upstream'), t('upstream.' + upstreamState) === 'upstream.' + upstreamState ? upstreamState : t('upstream.' + upstreamState), t('metrics.upstream_meta', { events: integer(sumSeries(m, 'counters', 'upstream_events_total')), reconnects: integer(sumSeries(m, 'counters', 'upstream_reconnects_total')) }), upstreamState === 'connected' ? 'ok' : 'warn'));
  host.appendChild(tile(t('metrics.commands'), integer(sumSeries(m, 'counters', 'commands_total')), t('metrics.commands_meta', { ok: integer(sumSeries(m, 'counters', 'commands_total', { outcome: 'ok' })), upstream: integer(sumSeries(m, 'counters', 'upstream_commands_total')) })));
  host.appendChild(tile(t('metrics.register'), integer(register.entities || 0), t('metrics.register_meta', { seq: integer(register.seq || 0), history: integer(register.history_series || 0) })));
  host.appendChild(tile(t('metrics.this_browser'), status.statistics.roundtrip_ms == null ? '--' : formatNumber(status.statistics.roundtrip_ms, 0, currentLocale()) + ' ms', t('metrics.browser_meta', { frames: integer(status.statistics.frames_in), updates: integer(status.statistics.updates) })));
  host.appendChild(tile(t('metrics.uptime'), formatAge(Date.now() / 1000 - (m.uptime_s || 0)), t('metrics.sessions', { n: integer(hub.count || 0) })));
}

function stageCard(context, snapshot, stage) {
  var hist = mergeHistogram(snapshot, stage.key);
  var p50 = quantile(hist, 0.5);
  var p90 = quantile(hist, 0.9);
  var p99 = quantile(hist, 0.99);
  var mean = hist && hist.count ? hist.sum / hist.count : null;
  var bars = [];
  if (hist) {
    // Cumulative bucket counts -> per-bucket counts, scaled to the tallest bucket.
    var deltas = [];
    var previous = 0;
    var peak = 0;
    for (var i = 0; i < hist.counts.length; i += 1) {
      deltas.push(hist.counts[i] - previous);
      previous = hist.counts[i];
      peak = Math.max(peak, deltas[i]);
    }
    for (var k = 0; k < deltas.length; k += 1) {
      var height = peak ? Math.max(deltas[k] ? 4 : 0, Math.round(deltas[k] / peak * 100)) : 0;
      bars.push(el('span', { class: 'hist-bar', title: '≤ ' + seconds(hist.bounds[k]) + ': ' + integer(deltas[k]), style: { height: height + '%' }, attrs: { 'aria-hidden': 'true' } }));
    }
  }
  return el('div', { class: 'card compact stage-card', attrs: { 'data-group': stage.group } }, [
    el('div', { class: 'card-header' }, [el('h3', { text: t(stage.label) }), el('span', { class: 'badge', text: hist ? t('metrics.samples', { n: integer(hist.count) }) : t('metrics.no_samples') })]),
    el('p', { class: 'xs muted', text: t(stage.hint) }),
    el('div', { class: 'stage-stats' }, [
      stat('p50', seconds(p50)), stat('p90', seconds(p90)), stat('p99', seconds(p99)), stat(t('metrics.mean'), seconds(mean)), stat(t('metrics.last'), seconds(hist ? hist.last : null)), stat(t('metrics.max'), seconds(hist ? hist.max : null))
    ]),
    el('div', { class: 'hist', attrs: { role: 'img', 'aria-label': t('metrics.histogram_aria', { name: t(stage.label) }) } }, bars)
  ]);
}

function stat(label, value) {
  return el('div', { class: 'stage-stat' }, [el('span', { class: 'xs muted', text: label }), el('span', { class: 'mono', text: value })]);
}

function renderChain(context, reply) {
  var host = state.root.querySelector('#metrics-chain');
  clear(host);
  var snapshot = reply.metrics || {};
  host.appendChild(el('div', { class: 'chain-flow', attrs: { 'aria-hidden': 'true' } }, [
    chainNode(t('metrics.flow_field')), chainArrow(), chainNode(t('metrics.flow_proxy')), chainArrow(), chainNode('AFC'), chainArrow(), chainNode(t('metrics.flow_browser'))
  ]));
  host.appendChild(el('div', { class: 'grid grid-auto-lg' }, CHAIN_STAGES.map(partial(stageCard, context, snapshot))));
}

function chainNode(text) { return el('span', { class: 'chain-node', text: text }); }
function chainArrow() { return el('span', { class: 'chain-arrow', text: '→' }); }

function renderClientSamples(context) {
  var host = state.root.querySelector('#metrics-client');
  if (!host) return;
  clear(host);
  var samples = state.clientSamples;
  if (!samples.length) { host.appendChild(el('div', { class: 'empty', text: t('metrics.no_client_samples') })); return; }
  var rows = [];
  for (var i = samples.length - 1; i >= 0; i -= 1) {
    var s = samples[i];
    rows.push(el('tr', {}, [
      el('td', { class: 'small', text: formatAge(s.ts) }),
      el('td', { class: 'num', text: s.render_latency_ms == null ? '--' : formatNumber(s.render_latency_ms, 1, currentLocale()) }),
      el('td', { class: 'num', text: s.sensor_e2e_ms == null ? '--' : formatNumber(s.sensor_e2e_ms, 0, currentLocale()) }),
      el('td', { class: 'num', text: s.roundtrip_ms == null ? '--' : formatNumber(s.roundtrip_ms, 0, currentLocale()) }),
      el('td', { class: 'num', text: integer(s.applied_entities || 0) }),
      el('td', { class: 'num', text: integer(s.frames_in || 0) })
    ]));
  }
  host.appendChild(el('div', { class: 'table-wrap' }, el('table', {}, [
    el('thead', {}, el('tr', {}, [el('th', { text: t('metrics.age') }), el('th', { class: 'num', text: t('metrics.render_ms') }), el('th', { class: 'num', text: t('metrics.e2e_ms') }), el('th', { class: 'num', text: t('metrics.rtt_ms') }), el('th', { class: 'num', text: t('metrics.applied') }), el('th', { class: 'num', text: t('metrics.frames') })])),
    el('tbody', {}, rows)
  ])));
}

function counterRows(snapshot, group) {
  var names = Object.keys(snapshot[group] || {}).sort();
  var rows = [];
  for (var i = 0; i < names.length; i += 1) {
    var list = snapshot[group][names[i]];
    for (var j = 0; j < list.length; j += 1) {
      var labels = labelText(list[j].labels);
      var haystack = (names[i] + ' ' + labels).toLowerCase();
      if (state.filter && haystack.indexOf(state.filter) < 0) continue;
      rows.push({ group: group, name: names[i], labels: labels, value: list[j].value, count: list[j].count, mean: list[j].count ? list[j].sum / list[j].count : null });
    }
  }
  return rows;
}

function renderTable(context, reply) {
  var host = state.root.querySelector('#metrics-table');
  if (!host) return;
  clear(host);
  var snapshot = reply.metrics || {};
  var rows = counterRows(snapshot, 'counters').concat(counterRows(snapshot, 'gauges')).concat(counterRows(snapshot, 'histograms'));
  var table = el('table', {}, [
    el('thead', {}, el('tr', {}, [el('th', { text: t('metrics.type') }), el('th', { text: t('metrics.name') }), el('th', { text: t('metrics.labels') }), el('th', { class: 'num', text: t('metrics.value') })])),
    el('tbody', {}, rows.length ? rows.map(metricRow) : el('tr', {}, el('td', { attrs: { colspan: '4' }, class: 'center muted', text: t('metrics.no_match') })))
  ]);
  host.appendChild(table);
}

function metricRow(row) {
  var value = row.group === 'histograms' ? (t('metrics.samples', { n: integer(row.count) }) + ' · ' + t('metrics.mean') + ' ' + seconds(row.mean)) : formatNumber(row.value, Number.isInteger(row.value) ? 0 : 3, currentLocale());
  return el('tr', {}, [
    el('td', {}, el('span', { class: 'badge', text: row.group.replace(/s$/, '') })),
    el('td', { class: 'mono small', text: 'afc_' + row.name }),
    el('td', { class: 'small muted', text: row.labels || '—' }),
    el('td', { class: 'num mono', text: value })
  ]);
}

function renderAll(context, reply) {
  state.last = reply;
  if (!state.root || !state.root.querySelector('#metrics-kpis')) return;
  renderKpis(context, reply);
  renderChain(context, reply);
  renderClientSamples(context);
  renderTable(context, reply);
  var stamp = state.root.querySelector('#metrics-stamp');
  if (stamp) stamp.textContent = t('metrics.updated', { age: formatAge(Date.now() / 1000) });
}

function renderShell(context) {
  var root = state.root;
  clear(root);
  root.appendChild(el('div', { class: 'flex items-center gap-3 mb-3 wrap' }, [
    el('h1', { class: 'grow', text: t('nav.metrics') }),
    el('span', { class: 'xs muted', id: 'metrics-stamp', text: '' }),
    el('a', { class: 'btn sm ghost', href: '/metrics', attrs: { target: '_blank', rel: 'noopener' }, text: t('metrics.prometheus') }),
    el('a', { class: 'btn sm ghost', href: '/api/v1/metrics', attrs: { target: '_blank', rel: 'noopener' }, text: 'JSON' }),
    el('button', { class: 'btn sm', type: 'button', text: t('metrics.refresh'), on: { click: partial(poll, context) } })
  ]));
  root.appendChild(el('p', { class: 'small muted mb-3', text: t('metrics.intro') }));
  root.appendChild(el('div', { class: 'grid grid-auto mb-3', id: 'metrics-kpis' }));
  root.appendChild(el('div', { class: 'card mb-3' }, [
    el('div', { class: 'card-header' }, [el('h3', { text: t('metrics.chain_title') }), el('span', { class: 'xs muted', text: t('metrics.chain_hint') })]),
    el('div', { id: 'metrics-chain' })
  ]));
  root.appendChild(el('div', { class: 'card mb-3' }, [
    el('div', { class: 'card-header' }, [el('h3', { text: t('metrics.client_title') }), el('span', { class: 'xs muted', text: t('metrics.client_hint') })]),
    el('div', { id: 'metrics-client' })
  ]));
  var filter = el('input', { class: 'input sm', type: 'search', placeholder: t('metrics.filter'), value: state.filter, attrs: { 'aria-label': t('metrics.filter') }, on: { input: partial(onFilter, context) } });
  root.appendChild(el('div', { class: 'card flush' }, [
    el('div', { class: 'card-header' }, [el('h3', { text: t('metrics.all_series') }), el('div', { style: { maxWidth: '280px', width: '100%' } }, filter)]),
    el('div', { class: 'table-wrap', id: 'metrics-table' })
  ]));
}

function onFilter(context, event) {
  state.filter = String(event.target.value || '').trim().toLowerCase();
  if (state.last) renderTable(context, state.last);
}

// =============================================================================
// DATA FLOW
// =============================================================================

function poll(context) {
  if (state.inFlight) return;
  state.inFlight = true;
  clientCommand(context.client, 'metrics.get', {}, { timeout_ms: 8000 }).then(partial(onReply, context)).catch(partial(onFailed, context));
}

function onReply(context, reply) {
  state.inFlight = false;
  renderAll(context, reply.result || {});
  return reply;
}

function onFailed(context, error) {
  state.inFlight = false;
  var stamp = state.root && state.root.querySelector('#metrics-stamp');
  if (stamp) stamp.textContent = t('metrics.failed', { message: error.message || error.code || '' });
  return null;
}

function onClientSample(payload) {
  var sample = Object.assign({ ts: Date.now() / 1000 }, payload || {});
  state.clientSamples.push(sample);
  if (state.clientSamples.length > MAX_CLIENT_SAMPLES) state.clientSamples.shift();
  if (state.root) renderClientSamples(state.context);
}

function onLanguage(context) {
  renderShell(context);
  if (state.last) renderAll(context, state.last);
}

function mount(context, root) {
  state.root = root; state.context = context;
  renderShell(context);
  if (state.last) renderAll(context, state.last);
  poll(context);
  state.timer = setInterval(partial(poll, context), POLL_MS);
  state.unsubscribe.push(busOn(context.bus, 'ws.metrics', onClientSample));
  state.unsubscribe.push(busOn(context.bus, 'language.changed', partial(onLanguage, context)));
}

function unmount() {
  if (state.timer) { clearInterval(state.timer); state.timer = null; }
  for (var i = 0; i < state.unsubscribe.length; i += 1) state.unsubscribe[i]();
  state.unsubscribe = [];
  state.inFlight = false;
}

function refresh() { if (state.context) poll(state.context); }

export var metricsView = { id: 'metrics', icon: 'metrics', titleKey: 'nav.metrics', section: 'system', mount: mount, unmount: unmount, refresh: partial(refresh) };
