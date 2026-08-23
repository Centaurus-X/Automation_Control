/* view_alarms.js - active alarms, acknowledgement and shared alarm history */
'use strict';

import { el, clear, partial, formatTime, formatAge, sortBy, severityRank } from './util.js';
import { t, currentLocale } from './i18n.js';
import { storeList, storeSubscribe } from './store.js';
import { alarmEngineStates, alarmEngineAck, alarmValueText, alarmSummary } from './alarms.js';
import { busOn } from './bus.js';

var state = { root: null, context: null, unsubscribe: [] };

function severityBadge(severity) {
  var cls = severity === 'critical' ? 'alarm' : (severity === 'warn' ? 'warn' : 'info');
  return el('span', { class: 'badge ' + cls, text: t('severity.' + severity) });
}

function rankDesc(stateEntry) { return -(severityRank(stateEntry.severity) * 1e12 + (stateEntry.raised_ts || 0)); }

function ackAll(context) {
  var states = alarmEngineStates(context.alarms);
  var ids = Object.keys(states);
  for (var i = 0; i < ids.length; i += 1) if (states[ids[i]].active && !states[ids[i]].acked) alarmEngineAck(context.alarms, ids[i]);
}

function render(context) {
  var root = state.root;
  clear(root);
  var states = alarmEngineStates(context.alarms);
  var ids = Object.keys(states);
  var active = [];
  for (var i = 0; i < ids.length; i += 1) if (states[ids[i]].active) active.push(states[ids[i]]);
  active = sortBy(active, rankDesc);
  var summary = alarmSummary(context.alarms);
  root.appendChild(el('div', { class: 'flex items-center gap-3 mb-3 wrap' }, [
    el('h1', { class: 'grow', text: t('nav.alarms') }),
    el('span', { class: 'badge alarm', text: t('alarms.critical', { n: summary.critical || 0 }) }),
    el('span', { class: 'badge warn', text: t('alarms.warn', { n: summary.warn || 0 }) }),
    el('span', { class: 'badge info', text: t('alarms.info', { n: summary.info || 0 }) }),
    el('button', { class: 'btn sm primary', type: 'button', text: t('alarms.ack_all'), disabled: !summary.unacked, on: { click: partial(ackAll, context) } })
  ]));
  var table = el('table', {}, [
    el('thead', {}, el('tr', {}, [el('th', { text: t('alarms.severity') }), el('th', { text: t('alarms.message') }), el('th', { text: t('alarms.plant') }), el('th', { text: t('alarms.value') }), el('th', { text: t('alarms.raised') }), el('th', { text: t('alarms.state') }), el('th', { text: '' })])),
    el('tbody', {}, active.length ? active.map(partial(activeRow, context)) : el('tr', {}, el('td', { attrs: { colspan: '7' }, class: 'center muted', text: t('alarms.none') })))
  ]);
  root.appendChild(el('div', { class: 'card flush mb-3' }, [el('div', { class: 'card-header' }, el('h3', { text: t('alarms.active') })), el('div', { class: 'table-wrap' }, table)]));
  var shared = sortBy(storeList(context.store, 'alarm'), partial(sharedRank));
  var history = el('table', {}, [
    el('thead', {}, el('tr', {}, [el('th', { text: t('alarms.alarm_id') }), el('th', { text: t('alarms.severity') }), el('th', { text: t('alarms.message') }), el('th', { text: t('alarms.count') }), el('th', { text: t('alarms.raised') }), el('th', { text: t('alarms.cleared') }), el('th', { text: t('alarms.acked') })])),
    el('tbody', {}, shared.length ? shared.map(partial(sharedRow)) : el('tr', {}, el('td', { attrs: { colspan: '7' }, class: 'center muted', text: t('alarms.none') })))
  ]);
  root.appendChild(el('div', { class: 'card flush' }, [el('div', { class: 'card-header' }, [el('h3', { text: t('alarms.history') }), el('span', { class: 'xs muted', text: t('alarms.history_hint') })]), el('div', { class: 'table-wrap' }, history)]));
}

function sharedRank(entity) { return -((entity.value && (entity.value.raised_ts || entity.value.ts)) || 0); }

function activeRow(context, entry) {
  return el('tr', { class: entry.severity === 'critical' ? 'row-alarm' : (entry.severity === 'warn' ? 'row-warn' : '') }, [
    el('td', {}, severityBadge(entry.severity)),
    el('td', { text: entry.message }),
    el('td', { class: 'small muted', text: entry.plant_id }),
    el('td', { class: 'num', text: alarmValueText(entry, currentLocale()) }),
    el('td', { class: 'small', text: entry.raised_ts ? formatTime(entry.raised_ts, currentLocale()) + ' (' + formatAge(entry.raised_ts) + ')' : '--' }),
    el('td', {}, el('span', { class: 'badge ' + (entry.acked ? 'ok' : 'warn'), text: entry.acked ? t('alarms.acked') : (entry.condition_active ? t('alarms.active_state') : t('alarms.latched')) })),
    el('td', {}, el('button', { class: 'btn sm', type: 'button', text: t('alarms.ack'), disabled: entry.acked, on: { click: partial(alarmEngineAck, context.alarms, entry.alarm_id) } }))
  ]);
}

function sharedRow(entity) {
  var value = entity.value || {};
  return el('tr', { class: value.active ? (value.severity === 'critical' ? 'row-alarm' : 'row-warn') : 'row-muted' }, [
    el('td', { class: 'mono small', text: value.alarm_id || entity.key }),
    el('td', {}, severityBadge(value.severity || 'info')),
    el('td', { text: value.message || '' }),
    el('td', { class: 'num', text: String(value.count || 0) }),
    el('td', { class: 'small', text: value.raised_ts ? formatTime(value.raised_ts, currentLocale(), true) : '--' }),
    el('td', { class: 'small', text: value.cleared_ts ? formatTime(value.cleared_ts, currentLocale(), true) : (value.active ? t('alarms.active_state') : '--') }),
    el('td', { class: 'small', text: value.acked ? (value.acked_by || '✓') + (value.acked_ts ? ' · ' + formatTime(value.acked_ts, currentLocale()) : '') : '--' })
  ]);
}

function mount(context, root) {
  state.root = root; state.context = context;
  render(context);
  state.unsubscribe.push(busOn(context.bus, 'alarms.changed', partial(render, context)));
  state.unsubscribe.push(storeSubscribe(context.store, { kind: 'alarm' }, partial(render, context)));
  state.unsubscribe.push(busOn(context.bus, 'language.changed', partial(render, context)));
  state.ticker = setInterval(partial(render, context), 5000);
}

function unmount() {
  for (var i = 0; i < state.unsubscribe.length; i += 1) state.unsubscribe[i]();
  state.unsubscribe = [];
  if (state.ticker) clearInterval(state.ticker);
}

export var alarmsView = { id: 'alarms', icon: 'bell', titleKey: 'nav.alarms', section: 'operate', mount: mount, unmount: unmount, refresh: partial(refresh) };

function refresh() { if (state.context) render(state.context); }
