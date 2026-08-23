/* view_system.js - nodes, controllers, configuration scopes, upstream and runtime status */
'use strict';

import { el, clear, partial, formatAge, sortBy } from './util.js';
import { t } from './i18n.js';
import { storeList, storeSubscribe, storeGet } from './store.js';
import { clientCommand } from './ws_client.js';
import { busOn } from './bus.js';

var state = { root: null, context: null, unsubscribe: [] };

function keyOf(entity) { return entity.key; }

function nodeRow(context, entity) {
  var value = entity.value || {};
  var online = value.online;
  return el('tr', { class: online === false ? 'row-alarm' : '' }, [
    el('td', {}, [el('span', { class: 'dot ' + (online ? 'ok' : (online === false ? 'alarm' : '')) }), ' ', el('strong', { text: value.node_id || entity.key })]),
    el('td', { text: value.node_role || '' }),
    el('td', {}, el('span', { class: 'badge ' + (value.observed_state === 'ACTIVE' ? 'ok' : (value.observed_state ? 'warn' : '')), text: value.observed_state || '--' })),
    el('td', { text: value.desired_state || '--' }),
    el('td', { text: value.admission_state || '--' }),
    el('td', { class: 'num', text: value.node_replica_revision != null ? String(value.node_replica_revision) : (value.config_revision != null ? String(value.config_revision) : '--') }),
    el('td', { class: 'small', text: value.last_seen_ts ? formatAge(value.last_seen_ts) : '--' }),
    el('td', { class: 'small muted', text: (value.controller_uuids || []).length + ' ctrl' }),
    el('td', {}, el('div', { class: 'flex gap-1' }, [
      el('button', { class: 'btn sm ghost', type: 'button', text: t('system.maintenance'), on: { click: partial(setNodeState, context, value.node_id, 'MAINTENANCE') } }),
      el('button', { class: 'btn sm ghost', type: 'button', text: t('system.resume'), on: { click: partial(setNodeState, context, value.node_id, 'ACTIVE') } }),
      el('button', { class: 'btn sm ghost', type: 'button', text: t('system.drain'), on: { click: partial(drainNode, context, value.node_id) } })
    ]))
  ]);
}

function setNodeState(context, nodeId, desired) {
  context.confirm(t('system.confirm_node', { node: nodeId, state: desired })).then(partial(sendNodeState, context, nodeId, desired));
}

function sendNodeState(context, nodeId, desired, confirmed) {
  if (!confirmed) return;
  clientCommand(context.client, 'node.state.set', { node_id: nodeId, desired_state: desired, reason: 'AFC operator' }).then(partial(ok, context)).catch(partial(fail, context));
}

function drainNode(context, nodeId) {
  context.confirm(t('system.confirm_node', { node: nodeId, state: 'DRAINING' })).then(partial(sendDrain, context, nodeId));
}

function sendDrain(context, nodeId, confirmed) {
  if (!confirmed) return;
  clientCommand(context.client, 'node.drain', { node_id: nodeId, reason: 'AFC operator', deadline_s: 30 }).then(partial(ok, context)).catch(partial(fail, context));
}

function ok(context, reply) { context.toast('ok', t('controls.accepted', { state: (reply.accepted && reply.accepted.state) || 'COMPLETED', op: '' })); return reply; }
function fail(context, error) { context.toast('alarm', (error.code || 'error') + ': ' + (error.message || '')); return null; }

function controllerRow(context, entity) {
  var value = entity.value || {};
  var sensors = storeList(context.store, 'sensor').filter(partial(belongsTo, entity.key)).length;
  var actuators = storeList(context.store, 'actuator').filter(partial(belongsTo, entity.key)).length;
  return el('tr', {}, [
    el('td', {}, el('strong', { text: value.controller_key || value.device_name || entity.key.slice(0, 8) })),
    el('td', { class: 'mono small', title: entity.key, text: entity.key.slice(0, 13) + '…' }),
    el('td', { text: value.node_id || '--' }),
    el('td', { class: 'mono small', text: (value.bus_type || '') + ' ' + (value.host ? value.host + ':' + value.port : '') }),
    el('td', { class: 'num', text: String(value.local_controller_id == null ? '--' : value.local_controller_id) }),
    el('td', { class: 'num', text: sensors + ' / ' + actuators }),
    el('td', { text: (value.tags || []).join(', ') }),
    el('td', {}, value.virtual ? el('span', { class: 'badge ' + (value.virtual.active ? 'info' : ''), text: 'virtual ' + (value.virtual.active ? 'on' : 'off') }) : null)
  ]);
}

function belongsTo(controllerUuid, entity) { return entity.value && entity.value.controller_uuid === controllerUuid; }

function configRow(context, entity) {
  var value = entity.value || {};
  var sections = value.sections || {};
  var names = Object.keys(sections);
  var summary = names.filter(partial(nonEmpty, sections)).map(partial(sectionText, sections)).join(', ');
  return el('tr', { class: value.stale ? 'row-warn' : '' }, [
    el('td', {}, el('strong', { text: value.scope || entity.key })),
    el('td', { text: value.scope_kind || '' }),
    el('td', { class: 'num', text: String(value.authority_epoch == null ? '--' : value.authority_epoch) }),
    el('td', { class: 'num', text: String(value.scope_revision == null ? '--' : value.scope_revision) }),
    el('td', { class: 'mono small', title: value.fingerprint || '', text: (value.fingerprint || '').slice(0, 16) }),
    el('td', { class: 'small', text: value.updated_at || '--' }),
    el('td', { class: 'xs muted', text: summary }),
    el('td', {}, el('button', { class: 'btn sm ghost', type: 'button', text: t('system.refresh'), on: { click: partial(refreshScope, context, value.scope) } }))
  ]);
}

function nonEmpty(sections, name) { return sections[name] > 0; }
function sectionText(sections, name) { return name + ' ' + sections[name]; }

function refreshScope(context, scope) {
  clientCommand(context.client, 'config.get', { scope: scope }).then(partial(ok, context)).catch(partial(fail, context));
}

function statusPanel(context) {
  var upstream = storeList(context.store, 'upstream')[0];
  var value = upstream ? upstream.value : {};
  var adapter = value.adapter || {};
  var steps = (value.bootstrap && value.bootstrap.steps) || [];
  var rows = [
    ['mode', value.mode], ['state', value.state], ['events', value.events], ['commands', value.commands],
    ['last_event', value.last_event_at ? formatAge(value.last_event_at) : '--'],
    ['scopes', (value.scopes || []).join(', ')], ['bootstrap', value.bootstrap ? value.bootstrap.state : '--']
  ];
  if (adapter.name === 'proxy') rows.push(['principal', adapter.principal ? adapter.principal.username : '--'], ['generation', adapter.generation], ['last_sequence', adapter.last_sequence], ['reconnects', adapter.statistics ? adapter.statistics.reconnects : '--'], ['last_error', adapter.last_error || '--'], ['wss_url', adapter.wss_url]);
  if (adapter.name === 'simulator') rows.push(['tick_ms', adapter.tick_ms], ['operations', adapter.simulation ? adapter.simulation.operations : '--'], ['proposals', adapter.simulation && adapter.simulation.statistics ? adapter.simulation.statistics.proposals : '--']);
  var kv = el('dl', { class: 'kv' });
  for (var i = 0; i < rows.length; i += 1) { kv.appendChild(el('dt', { text: rows[i][0] })); kv.appendChild(el('dd', { text: rows[i][1] == null ? '--' : String(rows[i][1]) })); }
  var stepList = el('ul', { class: 'xs muted' });
  for (var j = 0; j < steps.length; j += 1) stepList.appendChild(el('li', { text: steps[j].step + ': ' + (steps[j].ok ? 'ok' : (steps[j].code || 'failed')) }));
  return el('div', { class: 'card compact' }, [
    el('div', { class: 'card-header' }, [el('h3', { text: t('system.upstream') }), el('button', { class: 'btn sm', type: 'button', text: t('system.reconnect'), on: { click: partial(reconnect, context) } })]),
    kv, steps.length ? el('details', { class: 'mt-2' }, [el('summary', { text: t('system.bootstrap_steps') }), stepList]) : null
  ]);
}

function reconnect(context) {
  context.confirm(t('system.confirm_reconnect')).then(partial(sendReconnect, context));
}

function sendReconnect(context, confirmed) {
  if (!confirmed) return;
  clientCommand(context.client, 'upstream.reconnect', {}, { timeout_ms: 40000 }).then(partial(ok, context)).catch(partial(fail, context));
}

function runtimePanel(context) {
  var runtime = storeGet(context.store, 'runtime:status');
  var value = runtime && runtime.value ? runtime.value : null;
  var pre = el('pre', { class: 'xs mono', text: value ? JSON.stringify({ runtime: value.runtime, proxy: value.proxy }, null, 2).slice(0, 6000) : t('system.no_runtime') });
  return el('details', { class: 'card compact' }, [el('summary', {}, [el('strong', { text: t('system.runtime_status') }), ' ', el('button', { class: 'btn sm ghost', type: 'button', text: t('system.refresh'), on: { click: partial(fetchRuntime, context) } })]), pre]);
}

function fetchRuntime(context, event) {
  event.preventDefault();
  clientCommand(context.client, 'runtime.status', {}).then(partial(ok, context)).catch(partial(fail, context));
}

function render(context) {
  var root = state.root;
  clear(root);
  root.appendChild(el('h1', { text: t('nav.system') }));
  var nodes = sortBy(storeList(context.store, 'node'), keyOf);
  var nodeTable = el('table', {}, [
    el('thead', {}, el('tr', {}, [el('th', { text: t('system.node') }), el('th', { text: t('system.role') }), el('th', { text: t('system.observed') }), el('th', { text: t('system.desired') }), el('th', { text: t('system.admission') }), el('th', { text: t('system.revision') }), el('th', { text: t('system.last_seen') }), el('th', { text: '' }), el('th', { text: '' })])),
    el('tbody', {}, nodes.length ? nodes.map(partial(nodeRow, context)) : el('tr', {}, el('td', { attrs: { colspan: '9' }, class: 'center muted', text: t('system.none') })))
  ]);
  root.appendChild(el('div', { class: 'card flush mb-3' }, [el('div', { class: 'card-header' }, el('h3', { text: t('system.nodes') })), el('div', { class: 'table-wrap' }, nodeTable)]));
  var controllers = sortBy(storeList(context.store, 'controller'), partial(controllerSort));
  var controllerTable = el('table', {}, [
    el('thead', {}, el('tr', {}, [el('th', { text: t('system.controller') }), el('th', { text: 'UUID' }), el('th', { text: t('system.node') }), el('th', { text: t('system.endpoint') }), el('th', { text: 'local id' }), el('th', { text: 'S / A' }), el('th', { text: 'tags' }), el('th', { text: '' })])),
    el('tbody', {}, controllers.map(partial(controllerRow, context)))
  ]);
  root.appendChild(el('div', { class: 'card flush mb-3' }, [el('div', { class: 'card-header' }, el('h3', { text: t('system.controllers') })), el('div', { class: 'table-wrap' }, controllerTable)]));
  var configs = sortBy(storeList(context.store, 'config'), keyOf);
  var configTable = el('table', {}, [
    el('thead', {}, el('tr', {}, [el('th', { text: t('system.scope') }), el('th', { text: t('system.kind') }), el('th', { text: 'epoch' }), el('th', { text: t('system.revision') }), el('th', { text: t('system.fingerprint') }), el('th', { text: t('system.updated') }), el('th', { text: t('system.sections') }), el('th', { text: '' })])),
    el('tbody', {}, configs.length ? configs.map(partial(configRow, context)) : el('tr', {}, el('td', { attrs: { colspan: '8' }, class: 'center muted', text: t('system.none') })))
  ]);
  root.appendChild(el('div', { class: 'card flush mb-3' }, [el('div', { class: 'card-header' }, [el('h3', { text: t('system.config_scopes') }), el('span', { class: 'xs muted', text: t('system.config_hint') })]), el('div', { class: 'table-wrap' }, configTable)]));
  root.appendChild(el('div', { class: 'grid grid-2' }, [statusPanel(context), runtimePanel(context)]));
}

function controllerSort(entity) { return ((entity.value && entity.value.node_id) || '') + ':' + String((entity.value && entity.value.local_controller_id) || 0).padStart(3, '0'); }

function mount(context, root) {
  state.root = root; state.context = context;
  render(context);
  var kinds = ['node', 'controller', 'config', 'upstream', 'runtime'];
  for (var i = 0; i < kinds.length; i += 1) state.unsubscribe.push(storeSubscribe(context.store, { kind: kinds[i] }, partial(scheduleRender, context)));
  state.unsubscribe.push(busOn(context.bus, 'language.changed', partial(render, context)));
}

function scheduleRender(context) {
  if (state.renderHandle) return;
  state.renderHandle = setTimeout(partial(flushRender, context), 400);
}

function flushRender(context) {
  state.renderHandle = null;
  if (state.root && !state.root.querySelector('input:focus, select:focus')) render(context);
}

function unmount() {
  for (var i = 0; i < state.unsubscribe.length; i += 1) state.unsubscribe[i]();
  state.unsubscribe = [];
  if (state.renderHandle) { clearTimeout(state.renderHandle); state.renderHandle = null; }
}

export var systemView = { id: 'system', icon: 'server', titleKey: 'nav.system', section: 'manage', mount: mount, unmount: unmount, refresh: partial(refresh) };

function refresh() { if (state.context) render(state.context); }
