/* view_diagnostics.js - live server log, browser event log, raw entity inspector and plant adapter reports */
'use strict';

import { el, clear, partial, formatTime } from './util.js';
import { t, currentLocale } from './i18n.js';
import { storeKinds, storeList, storeGet, storeHistory, storeSubscribe } from './store.js';
import { clientStatus, clientCommand } from './ws_client.js';
import { busOn } from './bus.js';

var MAX_LINES = 600;
var LEVELS = ['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'];
var CLIENT_TOPICS = ['ws.state', 'ws.error', 'ws.command.orphan', 'ws.unknown', 'ws.subscribed', 'ws.welcome', 'toast', 'plant.changed', 'theme.changed', 'language.changed', 'settings.changed'];

var state = {
  root: null, context: null, unsubscribe: [], tab: 'server',
  serverLines: [], clientLines: [], paused: false, minLevel: 'INFO', filter: '',
  inspectKind: 'sensor', inspectId: null, entityUnsubscribe: null, serverLoaded: false
};

// =============================================================================
// LOG BUFFERS
// =============================================================================

function pushLine(list, entry) {
  list.push(entry);
  if (list.length > MAX_LINES) list.splice(0, list.length - MAX_LINES);
}

function levelRank(level) { return Math.max(0, LEVELS.indexOf(String(level || 'INFO').toUpperCase())); }

function lineVisible(entry) {
  if (levelRank(entry.level) < levelRank(state.minLevel)) return false;
  if (!state.filter) return true;
  return (String(entry.logger || '') + ' ' + String(entry.message || '')).toLowerCase().indexOf(state.filter) >= 0;
}

function onServerLog(entry) {
  if (!entry) return;
  pushLine(state.serverLines, entry);
  if (!state.paused && state.tab === 'server' && state.root) appendLogLine(state.root.querySelector('#diag-server-log'), entry, true);
}

function describePayload(topic, payload) {
  if (payload == null) return '';
  if (typeof payload === 'string') return payload;
  if (topic === 'ws.state') return payload.state + (payload.detail && payload.detail.delay_ms ? ' (retry in ' + payload.detail.delay_ms + ' ms)' : '');
  if (topic === 'toast') return '[' + payload.kind + '] ' + payload.text;
  if (topic === 'plant.changed') return payload.plant_id || payload.name || '';
  if (topic === 'ws.welcome') return 'session ' + String(payload.session_id || '').slice(0, 8) + ' · ' + (payload.server ? payload.server.instance_id : '');
  if (topic === 'ws.error' || topic === 'ws.command.orphan' || topic === 'ws.unknown') return (payload.type || '') + ' ' + (payload.code || '') + ' ' + (payload.message || '');
  if (topic === 'settings.changed') return Object.keys(payload).length + ' keys';
  try { return JSON.stringify(payload).slice(0, 200); } catch (error) { return String(payload); }
}

function onClientEvent(topic, payload) {
  var entry = { ts: Date.now() / 1000, level: topic === 'ws.error' ? 'ERROR' : (topic.indexOf('orphan') >= 0 || topic.indexOf('unknown') >= 0 ? 'WARNING' : 'INFO'), logger: topic, message: describePayload(topic, payload) };
  pushLine(state.clientLines, entry);
  if (!state.paused && state.tab === 'client' && state.root) appendLogLine(state.root.querySelector('#diag-client-log'), entry, true);
}

function loadServerLog(context) {
  return fetch('/api/v1/logs', { cache: 'no-store' }).then(parseJson).then(installServerLog).catch(partial(onLoadFailed, context));
}

function parseJson(response) { if (!response.ok) throw new Error('HTTP ' + response.status); return response.json(); }

function installServerLog(reply) {
  var entries = (reply && reply.entries) || [];
  var known = {};
  for (var i = 0; i < state.serverLines.length; i += 1) known[state.serverLines[i].seq] = true;
  for (var j = 0; j < entries.length; j += 1) if (!known[entries[j].seq]) state.serverLines.push(entries[j]);
  state.serverLines.sort(bySeq);
  if (state.serverLines.length > MAX_LINES) state.serverLines.splice(0, state.serverLines.length - MAX_LINES);
  state.serverLoaded = true;
  if (state.root && state.tab === 'server') renderLog(state.root.querySelector('#diag-server-log'), state.serverLines);
  return entries.length;
}

function bySeq(a, b) { return (a.seq || 0) - (b.seq || 0); }

function onLoadFailed(context, error) { context.toast('warn', t('diag.log_failed', { message: error.message || '' })); return null; }

// =============================================================================
// LOG RENDERING
// =============================================================================

function logLine(entry) {
  return el('div', { class: 'line ' + String(entry.level || 'INFO').toUpperCase() }, [
    el('span', { class: 'muted', text: formatTime(entry.ts, currentLocale()) }),
    el('span', { class: 'lvl', text: String(entry.level || '').slice(0, 7) }),
    el('span', { class: 'muted nowrap', text: entry.logger || '' }),
    el('span', { text: entry.message || '' })
  ]);
}

function appendLogLine(host, entry, scroll) {
  if (!host || !lineVisible(entry)) return;
  var stick = host.scrollHeight - host.scrollTop - host.clientHeight < 40;
  host.appendChild(logLine(entry));
  while (host.children.length > MAX_LINES) host.removeChild(host.firstChild);
  if (scroll && stick) host.scrollTop = host.scrollHeight;
}

function renderLog(host, lines) {
  if (!host) return;
  clear(host);
  var visible = lines.filter(lineVisible);
  if (!visible.length) { host.appendChild(el('div', { class: 'line', text: t('diag.no_lines') })); return; }
  var fragment = document.createDocumentFragment();
  for (var i = 0; i < visible.length; i += 1) fragment.appendChild(logLine(visible[i]));
  host.appendChild(fragment);
  host.scrollTop = host.scrollHeight;
}

function renderActiveLog() {
  if (!state.root) return;
  if (state.tab === 'server') renderLog(state.root.querySelector('#diag-server-log'), state.serverLines);
  if (state.tab === 'client') renderLog(state.root.querySelector('#diag-client-log'), state.clientLines);
}

function logToolbar(context) {
  var levelSelect = el('select', { class: 'select sm', attrs: { 'aria-label': t('diag.level') }, on: { change: partial(onLevel, context) } }, LEVELS.map(partial(levelOption)));
  levelSelect.value = state.minLevel;
  return el('div', { class: 'flex gap-2 items-center wrap mb-2' }, [
    el('input', { class: 'input sm', type: 'search', value: state.filter, placeholder: t('diag.filter'), attrs: { 'aria-label': t('diag.filter') }, style: { maxWidth: '260px' }, on: { input: partial(onFilter, context) } }),
    levelSelect,
    el('button', { class: 'btn sm', type: 'button', text: state.paused ? t('diag.resume') : t('diag.pause'), attrs: { 'aria-pressed': String(state.paused) }, on: { click: partial(togglePause, context) } }),
    el('button', { class: 'btn sm ghost', type: 'button', text: t('diag.clear'), on: { click: partial(clearLog, context) } }),
    el('button', { class: 'btn sm ghost', type: 'button', text: t('diag.reload'), on: { click: partial(loadServerLog, context) } }),
    el('span', { class: 'xs muted grow right', text: t('diag.lines', { n: state.tab === 'server' ? state.serverLines.length : state.clientLines.length }) })
  ]);
}

function levelOption(level) { return el('option', { value: level, text: level }); }
function onLevel(context, event) { state.minLevel = event.target.value; renderActiveLog(); }
function onFilter(context, event) { state.filter = String(event.target.value || '').trim().toLowerCase(); renderActiveLog(); }
function togglePause(context) { state.paused = !state.paused; render(context); }
function clearLog(context) { if (state.tab === 'server') state.serverLines = []; else state.clientLines = []; render(context); }

// =============================================================================
// ENTITY INSPECTOR
// =============================================================================

function inspectorPanel(context) {
  var kinds = storeKinds(context.store);
  if (kinds.indexOf(state.inspectKind) < 0 && kinds.length) state.inspectKind = kinds[0];
  var entities = storeList(context.store, state.inspectKind);
  if (!state.inspectId || !storeGet(context.store, state.inspectId)) state.inspectId = entities.length ? entities[0].id : null;
  var kindSelect = el('select', { class: 'select sm', attrs: { 'aria-label': t('diag.kind') }, on: { change: partial(onKind, context) } }, kinds.map(partial(option)));
  kindSelect.value = state.inspectKind;
  var entitySelect = el('select', { class: 'select sm', attrs: { 'aria-label': t('diag.entity') }, on: { change: partial(onEntity, context) } }, entities.map(partial(entityOption)));
  if (state.inspectId) entitySelect.value = state.inspectId;
  var panel = el('div', { class: 'two-col' }, [
    el('div', { class: 'flex-col gap-2' }, [
      el('div', { class: 'flex gap-2 wrap' }, [kindSelect, entitySelect]),
      el('div', { class: 'xs muted', text: t('diag.inspector_hint', { n: entities.length }) }),
      el('pre', { class: 'code-block', id: 'diag-entity-json', attrs: { 'aria-live': 'off' } })
    ]),
    el('div', { class: 'flex-col gap-2' }, [
      el('h4', { text: t('diag.history') }),
      el('div', { id: 'diag-entity-history', class: 'xs muted' }),
      el('h4', { text: t('diag.documents') }),
      el('div', { id: 'diag-documents' })
    ])
  ]);
  return panel;
}

function option(value) { return el('option', { value: value, text: value }); }
function entityOption(entity) { return el('option', { value: entity.id, text: entity.id + ((entity.value && entity.value.label) ? ' — ' + entity.value.label : '') }); }
function onKind(context, event) { state.inspectKind = event.target.value; state.inspectId = null; render(context); }
function onEntity(context, event) { state.inspectId = event.target.value; watchEntity(context); }

function watchEntity(context) {
  if (state.entityUnsubscribe) { state.entityUnsubscribe(); state.entityUnsubscribe = null; }
  renderEntity(context);
  if (state.inspectId) state.entityUnsubscribe = storeSubscribe(context.store, { id: state.inspectId }, partial(renderEntity, context));
}

function renderEntity(context) {
  var host = state.root && state.root.querySelector('#diag-entity-json');
  if (!host) return;
  var entity = state.inspectId ? storeGet(context.store, state.inspectId) : null;
  host.textContent = entity ? JSON.stringify(entity, null, 2) : t('diag.no_entity');
  var history = state.root.querySelector('#diag-entity-history');
  if (history) {
    var points = state.inspectId ? storeHistory(context.store, state.inspectId) : [];
    history.textContent = points.length ? t('diag.history_points', { n: points.length, from: formatTime(points[0][0], currentLocale()), to: formatTime(points[points.length - 1][0], currentLocale()) }) : t('diag.history_none');
  }
  var documents = state.root.querySelector('#diag-documents');
  if (documents) {
    clear(documents);
    var names = Object.keys(context.store.documents || {}).sort();
    if (!names.length) documents.appendChild(el('span', { class: 'xs muted', text: '--' }));
    for (var i = 0; i < names.length; i += 1) {
      var doc = context.store.documents[names[i]];
      documents.appendChild(el('div', { class: 'flex gap-2 items-center small' }, [
        el('span', { class: 'mono', text: names[i] }),
        el('span', { class: 'badge', text: 'seq ' + (doc.seq || 0) }),
        el('button', { class: 'btn sm ghost', type: 'button', text: t('diag.show'), on: { click: partial(showDocument, context, names[i]) } })
      ]));
    }
  }
}

function showDocument(context, name) {
  clientCommand(context.client, 'document.get', { name: name }, { timeout_ms: 20000 }).then(partial(onDocument, context, name)).catch(partial(onCommandFailed, context));
}

function onDocument(context, name, reply) {
  var host = state.root && state.root.querySelector('#diag-entity-json');
  if (host) host.textContent = JSON.stringify((reply.result && reply.result.document) || {}, null, 2).slice(0, 200000);
  return reply;
}

function onCommandFailed(context, error) { context.toast('warn', (error.code || 'error') + ': ' + (error.message || '')); return null; }

// =============================================================================
// PLANT REPORTS + SESSION
// =============================================================================

function plantReports(context) {
  var ids = Object.keys(context.app.plants || {}).sort();
  if (!ids.length) return el('div', { class: 'empty', text: t('diag.no_plants') });
  return el('div', { class: 'grid grid-auto-lg' }, ids.map(partial(plantReportCard, context)));
}

function plantReportCard(context, plantId) {
  var plant = context.app.plants[plantId];
  var report = plant.report || {};
  var warnings = report.warnings || [];
  var unresolved = report.unresolved || [];
  var dropped = report.dropped || [];
  var notes = report.notes || [];
  return el('div', { class: 'card compact' }, [
    el('div', { class: 'card-header' }, [el('h3', { text: plant.name || plantId }), el('span', { class: 'badge ' + (unresolved.length ? 'warn' : 'ok'), text: unresolved.length ? t('diag.unresolved', { n: unresolved.length }) : t('diag.resolved') })]),
    el('dl', { class: 'kv' }, [
      kv('ID', plantId), kv(t('diag.adapter'), plant.adapter || 'pf_export'), kv('hmi_ui', String(plant.hmi_version || '--')),
      kv(t('diag.bindings'), String((plant.bindings || []).length)), kv(t('diag.widgets'), String((plant.widgets || []).length)),
      kv(t('diag.styles'), String((plant.styles || []).length)), kv(t('diag.alarms'), String((plant.alarms || []).length)),
      kv(t('diag.animations'), String((plant.animations || []).length)), kv(t('diag.interactive'), String((plant.interactive_elements || []).length)),
      kv(t('diag.nodes'), (plant.node_ids || []).join(', ') || '--')
    ]),
    listBlock(t('diag.warnings'), warnings), listBlock(t('diag.unresolved_list'), unresolved.map(describeUnresolved)), listBlock(t('diag.dropped'), dropped.map(describeUnresolved)), listBlock(t('diag.notes'), notes)
  ]);
}

function describeUnresolved(item) { return typeof item === 'string' ? item : JSON.stringify(item); }

function kv(label, value) { return [el('dt', { text: label }), el('dd', { text: value })]; }

function listBlock(title, items) {
  if (!items || !items.length) return null;
  return el('details', { class: 'mt-2' }, [el('summary', { class: 'small', text: title + ' (' + items.length + ')' }), el('ul', { class: 'small' }, items.slice(0, 50).map(partial(listItem)))]);
}

function listItem(text) { return el('li', { text: String(text) }); }

function sessionPanel(context) {
  var status = clientStatus(context.client);
  var welcome = context.client.welcome || {};
  var server = welcome.server || {};
  return el('dl', { class: 'kv' }, [
    kv(t('diag.session'), status.session_id || '--'), kv(t('diag.state'), status.state), kv('URL', status.url),
    kv(t('diag.protocol'), server.protocol || '--'), kv(t('diag.server'), (server.instance_id || '--') + ' · v' + (server.version || '--')),
    kv(t('diag.upstream_mode'), server.upstream_mode || '--'), kv(t('diag.cluster'), server.cluster && server.cluster.role ? server.cluster.role + (server.cluster.production ? '' : ' (' + t('diag.preview') + ')') : '--'),
    kv(t('diag.clock_offset'), status.clock ? Math.round(status.clock.offset_ms) + ' ms (' + status.clock.samples + ')' : '--'),
    kv(t('diag.pending'), String(status.pending)), kv(t('diag.frames'), status.statistics.frames_in + ' in / ' + status.statistics.frames_out + ' out'),
    kv(t('diag.actions'), String((welcome.actions || []).length)), kv(t('diag.read_only'), welcome.read_only ? t('yes') : t('no'))
  ]);
}

function downloadSnapshot(context) {
  clientCommand(context.client, 'snapshot.get', {}, { timeout_ms: 30000 }).then(partial(onSnapshot, context)).catch(partial(onCommandFailed, context));
}

function onSnapshot(context, reply) {
  var text = JSON.stringify((reply.result && reply.result.snapshot) || {}, null, 1);
  var blob = new Blob([text], { type: 'application/json' });
  var url = URL.createObjectURL(blob);
  var link = el('a', { href: url, attrs: { download: 'afc_snapshot_' + new Date().toISOString().replace(/[:.]/g, '-') + '.json' } });
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  setTimeout(partial(URL.revokeObjectURL, url), 2000);
  context.toast('ok', t('diag.snapshot_downloaded'));
  return reply;
}

// =============================================================================
// VIEW
// =============================================================================

function tabButton(context, id, label) {
  return el('button', { class: 'tab', type: 'button', text: label, attrs: { role: 'tab', 'aria-selected': String(state.tab === id) }, on: { click: partial(setTab, context, id) } });
}

function setTab(context, id) { state.tab = id; render(context); }

function render(context) {
  var root = state.root;
  clear(root);
  root.appendChild(el('div', { class: 'flex items-center gap-3 mb-3 wrap' }, [
    el('h1', { class: 'grow', text: t('nav.diagnostics') }),
    el('a', { class: 'btn sm ghost', href: '/api/v1/status', attrs: { target: '_blank', rel: 'noopener' }, text: t('diag.status_json') }),
    el('a', { class: 'btn sm ghost', href: '/api/v1/register', attrs: { target: '_blank', rel: 'noopener' }, text: t('diag.register_json') }),
    el('button', { class: 'btn sm', type: 'button', text: t('diag.download_snapshot'), on: { click: partial(downloadSnapshot, context) } })
  ]));
  root.appendChild(el('div', { class: 'tabs', attrs: { role: 'tablist' } }, [
    tabButton(context, 'server', t('diag.tab_server')), tabButton(context, 'client', t('diag.tab_client')),
    tabButton(context, 'inspector', t('diag.tab_inspector')), tabButton(context, 'plants', t('diag.tab_plants')), tabButton(context, 'session', t('diag.tab_session'))
  ]));
  var body = el('div', { attrs: { role: 'tabpanel' } });
  root.appendChild(body);
  if (state.tab === 'server') {
    body.appendChild(logToolbar(context));
    body.appendChild(el('div', { class: 'card flush' }, el('div', { class: 'log-list', id: 'diag-server-log', attrs: { 'aria-live': 'off' } })));
    renderLog(body.querySelector('#diag-server-log'), state.serverLines);
    if (!state.serverLoaded) loadServerLog(context);
  } else if (state.tab === 'client') {
    body.appendChild(logToolbar(context));
    body.appendChild(el('div', { class: 'card flush' }, el('div', { class: 'log-list', id: 'diag-client-log' })));
    renderLog(body.querySelector('#diag-client-log'), state.clientLines);
  } else if (state.tab === 'inspector') {
    body.appendChild(el('div', { class: 'card' }, inspectorPanel(context)));
    watchEntity(context);
  } else if (state.tab === 'plants') {
    body.appendChild(plantReports(context));
  } else {
    body.appendChild(el('div', { class: 'card' }, sessionPanel(context)));
  }
}

function mount(context, root) {
  state.root = root; state.context = context;
  render(context);
  state.unsubscribe.push(busOn(context.bus, 'language.changed', partial(render, context)));
  state.unsubscribe.push(busOn(context.bus, 'plant.changed', partial(onPlantChanged, context)));
}

function onPlantChanged(context) { if (state.tab === 'plants' || state.tab === 'session') render(context); }

function unmount() {
  for (var i = 0; i < state.unsubscribe.length; i += 1) state.unsubscribe[i]();
  state.unsubscribe = [];
  if (state.entityUnsubscribe) { state.entityUnsubscribe(); state.entityUnsubscribe = null; }
}

/** Log capture runs for the whole session so the buffers are complete when the view opens. */
export function installDiagnosticsCapture(bus) {
  busOn(bus, 'ws.log', onServerLog);
  for (var i = 0; i < CLIENT_TOPICS.length; i += 1) busOn(bus, CLIENT_TOPICS[i], partial(onClientEvent, CLIENT_TOPICS[i]));
}

function refresh() { if (state.context) render(state.context); }

export var diagnosticsView = { id: 'diagnostics', icon: 'diagnostics', titleKey: 'nav.diagnostics', section: 'system', mount: mount, unmount: unmount, refresh: partial(refresh), install: installDiagnosticsCapture };
