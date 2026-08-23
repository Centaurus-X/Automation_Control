/* view_operations.js - actuator operations and configuration proposals with their lifecycle */
'use strict';

import { el, clear, partial, formatTime, formatAge, sortBy, formatValue } from './util.js';
import { t, currentLocale } from './i18n.js';
import { storeList, storeSubscribe, storeGet } from './store.js';
import { clientCommand } from './ws_client.js';
import { busOn } from './bus.js';

var state = { root: null, context: null, unsubscribe: [], filter: 'all' };

function newestFirst(entity) { return -((entity.value && (entity.value.updated_ts || entity.value.created_ts || entity.value.ts)) || entity.ts || 0); }

function stateBadge(value) {
  var s = String(value || 'UNKNOWN');
  return el('span', { class: 'op-state ' + s, text: s });
}

function refreshOperation(context, operationId) {
  clientCommand(context.client, 'operation.get', { operation_id: operationId }).then(partial(onRefreshed, context)).catch(partial(onRefreshFailed, context));
}

function onRefreshed(context, reply) { context.toast('ok', t('ops.refreshed')); return reply; }
function onRefreshFailed(context, error) { context.toast('warn', (error.code || 'error') + ': ' + (error.message || '')); return null; }

function operationRow(context, entity) {
  var value = entity.value || {};
  var result = value.result || {};
  var actuator = value.controller_uuid ? storeGet(context.store, 'actuator:' + value.controller_uuid + ':' + value.actuator_id) : null;
  var label = value.label || (actuator && actuator.value ? actuator.value.label : (value.controller_uuid ? value.controller_uuid.slice(0, 8) + ':' + value.actuator_id : '--'));
  var latency = value.created_ts && value.updated_ts ? Math.round((value.updated_ts - value.created_ts) * 1000) + ' ms' : '--';
  return el('tr', { class: value.terminal_state && value.terminal_state !== 'CONFIRMED' ? 'row-alarm' : '' }, [
    el('td', { class: 'mono small', title: value.operation_id, text: String(value.operation_id || entity.key).slice(0, 8) }),
    el('td', { text: label }),
    el('td', { class: 'num', text: formatValue(value.requested_value, '', 2, currentLocale()) }),
    el('td', {}, stateBadge(value.state)),
    el('td', { class: 'num', text: result.readback === undefined ? '--' : String(result.readback) }),
    el('td', { class: 'small', text: result.readback_verified === undefined ? '--' : (result.readback_verified ? t('ops.verified') : t('ops.unverified')) + (result.code ? ' · ' + result.code : '') }),
    el('td', { class: 'small', text: value.created_ts ? formatTime(value.created_ts, currentLocale()) : '--' }),
    el('td', { class: 'small', text: latency }),
    el('td', { class: 'small muted', text: value.principal || value.session_id ? String(value.principal || value.session_id).slice(0, 12) : '--' }),
    el('td', {}, el('button', { class: 'btn sm ghost', type: 'button', text: t('ops.refresh'), on: { click: partial(refreshOperation, context, value.operation_id) } }))
  ]);
}

function proposalRow(entity) {
  var value = entity.value || {};
  return el('tr', { class: value.accepted ? '' : 'row-alarm' }, [
    el('td', { class: 'mono small', text: String(value.proposal_id || entity.key).slice(0, 8) }),
    el('td', { text: value.scope || '' }),
    el('td', {}, el('span', { class: 'badge ' + (value.accepted ? 'ok' : 'alarm'), text: value.code || (value.accepted ? 'accepted' : 'rejected') })),
    el('td', { class: 'num', text: value.scope_revision == null ? '--' : String(value.scope_revision) }),
    el('td', { class: 'mono small', text: (value.fingerprint || '').slice(0, 12) }),
    el('td', { class: 'small', text: value.ts ? formatTime(value.ts, currentLocale()) + ' (' + formatAge(value.ts) + ')' : '--' })
  ]);
}

function matchesFilter(entity) {
  var value = entity.value || {};
  if (state.filter === 'all') return true;
  if (state.filter === 'pending') return !value.terminal_state;
  if (state.filter === 'failed') return !!value.terminal_state && value.terminal_state !== 'CONFIRMED';
  return value.terminal_state === 'CONFIRMED';
}

function setFilter(context, filter) { state.filter = filter; render(context); }

function render(context) {
  var root = state.root;
  clear(root);
  var operations = sortBy(storeList(context.store, 'operation'), newestFirst);
  var filtered = operations.filter(matchesFilter);
  var filters = ['all', 'pending', 'confirmed', 'failed'];
  root.appendChild(el('div', { class: 'flex items-center gap-3 mb-3 wrap' }, [
    el('h1', { class: 'grow', text: t('nav.operations') }),
    el('div', { class: 'btn-group', attrs: { role: 'group' } }, filters.map(partial(filterButton, context)))
  ]));
  var table = el('table', {}, [
    el('thead', {}, el('tr', {}, [el('th', { text: 'ID' }), el('th', { text: t('ops.actuator') }), el('th', { text: t('ops.requested') }), el('th', { text: t('ops.state') }), el('th', { text: t('ops.readback') }), el('th', { text: t('ops.verification') }), el('th', { text: t('ops.created') }), el('th', { text: t('ops.latency') }), el('th', { text: t('ops.principal') }), el('th', { text: '' })])),
    el('tbody', {}, filtered.length ? filtered.slice(0, 200).map(partial(operationRow, context)) : el('tr', {}, el('td', { attrs: { colspan: '10' }, class: 'center muted', text: t('ops.none') })))
  ]);
  root.appendChild(el('div', { class: 'card flush mb-3' }, [el('div', { class: 'card-header' }, [el('h3', { text: t('ops.actuator_operations') }), el('span', { class: 'badge', text: String(operations.length) })]), el('div', { class: 'table-wrap' }, table)]));
  var proposals = sortBy(storeList(context.store, 'proposal'), newestFirst);
  var proposalTable = el('table', {}, [
    el('thead', {}, el('tr', {}, [el('th', { text: 'ID' }), el('th', { text: t('ops.scope') }), el('th', { text: t('ops.result') }), el('th', { text: t('ops.revision') }), el('th', { text: t('ops.fingerprint') }), el('th', { text: t('ops.time') })])),
    el('tbody', {}, proposals.length ? proposals.slice(0, 100).map(proposalRow) : el('tr', {}, el('td', { attrs: { colspan: '6' }, class: 'center muted', text: t('ops.none') })))
  ]);
  root.appendChild(el('div', { class: 'card flush' }, [el('div', { class: 'card-header' }, [el('h3', { text: t('ops.proposals') }), el('span', { class: 'xs muted', text: t('ops.proposals_hint') })]), el('div', { class: 'table-wrap' }, proposalTable)]));
}

function filterButton(context, filter) {
  return el('button', { class: 'btn sm', type: 'button', text: t('ops.filter_' + filter), attrs: { 'aria-pressed': String(state.filter === filter) }, on: { click: partial(setFilter, context, filter) } });
}

function onBatch(context, kind, batch) { render(context); }

function mount(context, root) {
  state.root = root; state.context = context;
  render(context);
  state.unsubscribe.push(storeSubscribe(context.store, { kind: 'operation' }, partial(onBatch, context)));
  state.unsubscribe.push(storeSubscribe(context.store, { kind: 'proposal' }, partial(onBatch, context)));
  state.unsubscribe.push(busOn(context.bus, 'language.changed', partial(render, context)));
}

function unmount() {
  for (var i = 0; i < state.unsubscribe.length; i += 1) state.unsubscribe[i]();
  state.unsubscribe = [];
}

export var operationsView = { id: 'operations', icon: 'list', titleKey: 'nav.operations', section: 'operate', mount: mount, unmount: unmount, refresh: partial(refresh) };

function refresh() { if (state.context) render(state.context); }
