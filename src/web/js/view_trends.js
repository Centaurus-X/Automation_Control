/* view_trends.js - live and historical charts for sensors and actuators */
'use strict';

import { el, clear, partial, sortBy, storageGet, storageSet, groupBy } from './util.js';
import { t, currentLocale } from './i18n.js';
import { storeList, storeGet, storeHistory, storeSetHistory, storeSubscribe } from './store.js';
import { clientCommand } from './ws_client.js';
import { createChart, chartSetSeries, chartDestroy, chartRender, chartSetWindow, seriesColor } from './charts.js';
import { busOn } from './bus.js';
import { plantSignals } from './plant_model.js';

var WINDOWS = [60, 300, 900, 3600, 0];
var state = { root: null, context: null, charts: [], selected: [], window: 300, unsubscribe: [], mode: 'unit', renderHandle: null, lastRender: 0 };

function labelOf(entity) { return String((entity.value && entity.value.label) || entity.key); }

function candidates(context) {
  return sortBy(storeList(context.store, 'sensor').concat(storeList(context.store, 'actuator')), labelOf);
}

function defaultSelection(context) {
  var plant = context.activePlant();
  var ids = [];
  if (plant) {
    var signals = plantSignals(plant);
    for (var i = 0; i < signals.length; i += 1) if (signals[i].indexOf('sensor:') === 0 && ids.indexOf(signals[i]) < 0) ids.push(signals[i]);
  }
  if (!ids.length) ids = storeList(context.store, 'sensor').slice(0, 6).map(idOf);
  return ids;
}

function idOf(entity) { return entity.id; }

function fetchHistory(context, ids) {
  if (!ids.length) return Promise.resolve(null);
  return clientCommand(context.client, 'history.get', { ids: ids, limit: 4000 }, { timeout_ms: 20000 }).then(partial(applyHistory, context)).catch(partial(ignoreError, context));
}

function applyHistory(context, reply) {
  var series = (reply.result && reply.result.series) || {};
  var ids = Object.keys(series);
  for (var i = 0; i < ids.length; i += 1) storeSetHistory(context.store, ids[i], series[ids[i]]);
  renderCharts(context);
  return reply;
}

function ignoreError(context, error) { context.toast('warn', t('trends.history_failed', { message: error.message || error.code || '' })); return null; }

function seriesSpec(context, id, index) {
  var entity = storeGet(context.store, id);
  var value = entity && entity.value ? entity.value : {};
  return { id: id, label: value.label || id, unit: value.unit || (entity && entity.meta ? entity.meta.unit : '') || '', color: seriesColor(index), getPoints: partial(storeHistory, context.store, id), decimals: context.settings.decimals };
}

function unitOf(context, id) {
  var entity = storeGet(context.store, id);
  var unit = entity && entity.value ? (entity.value.unit || (entity.meta ? entity.meta.unit : '')) : '';
  return unit || (id.indexOf('actuator:') === 0 ? 'actuator' : 'raw');
}

function renderCharts(context) {
  var host = state.root.querySelector('#trend-charts');
  if (!host) return;
  for (var i = 0; i < state.charts.length; i += 1) chartDestroy(state.charts[i]);
  state.charts = [];
  clear(host);
  if (!state.selected.length) { host.appendChild(el('div', { class: 'empty', text: t('trends.select_hint') })); return; }
  var groups = state.mode === 'unit' ? groupBy(state.selected, partial(unitOf, context)) : { all: state.selected.slice() };
  var names = Object.keys(groups);
  for (var g = 0; g < names.length; g += 1) {
    var container = el('div', { class: 'chart tall' });
    host.appendChild(container);
    var chart = createChart(container, { title: names[g] === 'all' ? t('trends.all_series') : t('trends.unit_group', { unit: names[g] }), windowSeconds: state.window, unit: names[g] === 'all' ? '' : names[g], locale: currentLocale(), showLegend: true });
    chartSetSeries(chart, groups[names[g]].map(partial(seriesSpec, context)));
    state.charts.push(chart);
  }
}

function scheduleRender() {
  var now = performance.now();
  if (now - state.lastRender < 250) { if (!state.renderHandle) state.renderHandle = setTimeout(flushRender, 250); return; }
  flushRender();
}

function flushRender() {
  state.renderHandle = null;
  state.lastRender = performance.now();
  for (var i = 0; i < state.charts.length; i += 1) chartRender(state.charts[i]);
}

function toggleSeries(context, id) {
  var index = state.selected.indexOf(id);
  if (index >= 0) state.selected.splice(index, 1); else state.selected.push(id);
  storageSet('afc.trends', state.selected);
  renderPicker(context);
  fetchHistory(context, [id]).then(partial(renderCharts, context));
}

function renderPicker(context) {
  var picker = state.root.querySelector('#trend-picker');
  clear(picker);
  var list = candidates(context);
  for (var i = 0; i < list.length; i += 1) {
    var selected = state.selected.indexOf(list[i].id) >= 0;
    picker.appendChild(el('button', { class: 'series-chip', type: 'button', attrs: { 'aria-pressed': String(selected) }, on: { click: partial(toggleSeries, context, list[i].id) } }, [
      el('span', { class: 'swatch', style: { background: selected ? seriesColor(state.selected.indexOf(list[i].id)) : 'transparent', border: '1px solid var(--border-strong)' } }),
      labelOf(list[i]) + (list[i].kind === 'actuator' ? ' (A)' : '')
    ]));
  }
}

function setWindow(context, seconds) {
  state.window = seconds;
  storageSet('afc.trendWindow', seconds);
  var buttons = state.root.querySelectorAll('[data-window]');
  for (var i = 0; i < buttons.length; i += 1) buttons[i].setAttribute('aria-pressed', String(Number(buttons[i].getAttribute('data-window')) === seconds));
  for (var j = 0; j < state.charts.length; j += 1) chartSetWindow(state.charts[j], seconds);
}

function setMode(context, mode) {
  state.mode = mode;
  var buttons = state.root.querySelectorAll('[data-mode]');
  for (var i = 0; i < buttons.length; i += 1) buttons[i].setAttribute('aria-pressed', String(buttons[i].getAttribute('data-mode') === mode));
  renderCharts(context);
}

function windowLabel(seconds) {
  if (seconds === 0) return t('trends.window_all');
  if (seconds < 3600) return (seconds / 60 >= 1 ? seconds / 60 + ' min' : seconds + ' s');
  return seconds / 3600 + ' h';
}

function selectAllPlant(context) {
  state.selected = defaultSelection(context);
  storageSet('afc.trends', state.selected);
  renderPicker(context);
  fetchHistory(context, state.selected).then(partial(renderCharts, context));
}

function clearSelection(context) {
  state.selected = [];
  storageSet('afc.trends', state.selected);
  renderPicker(context);
  renderCharts(context);
}

function render(context) {
  var root = state.root;
  clear(root);
  var windowButtons = WINDOWS.map(partial(windowButton, context));
  root.appendChild(el('div', { class: 'trend-toolbar' }, [
    el('h1', { class: 'grow', text: t('nav.trends') }),
    el('div', { class: 'btn-group', attrs: { role: 'group', 'aria-label': t('trends.window') } }, windowButtons),
    el('div', { class: 'btn-group', attrs: { role: 'group', 'aria-label': t('trends.mode') } }, [
      el('button', { class: 'btn sm', type: 'button', text: t('trends.mode_unit'), attrs: { 'data-mode': 'unit', 'aria-pressed': String(state.mode === 'unit') }, on: { click: partial(setMode, context, 'unit') } }),
      el('button', { class: 'btn sm', type: 'button', text: t('trends.mode_single'), attrs: { 'data-mode': 'single', 'aria-pressed': String(state.mode === 'single') }, on: { click: partial(setMode, context, 'single') } })
    ]),
    el('button', { class: 'btn sm', type: 'button', text: t('trends.select_plant'), on: { click: partial(selectAllPlant, context) } }),
    el('button', { class: 'btn sm ghost', type: 'button', text: t('trends.clear'), on: { click: partial(clearSelection, context) } })
  ]));
  root.appendChild(el('div', { class: 'card compact mb-3' }, [el('div', { class: 'card-header' }, [el('h3', { text: t('trends.series') })]), el('div', { class: 'series-picker', id: 'trend-picker' })]));
  root.appendChild(el('div', { class: 'grid', id: 'trend-charts', style: { gridTemplateColumns: '1fr' } }));
  renderPicker(context);
  renderCharts(context);
  fetchHistory(context, state.selected);
}

function windowButton(context, seconds) {
  return el('button', { class: 'btn sm', type: 'button', text: windowLabel(seconds), attrs: { 'data-window': seconds, 'aria-pressed': String(seconds === state.window) }, on: { click: partial(setWindow, context, seconds) } });
}

function onBatch(batch) {
  for (var i = 0; i < batch.ids.length; i += 1) if (state.selected.indexOf(batch.ids[i]) >= 0) { scheduleRender(); return; }
}

function mount(context, root) {
  state.root = root; state.context = context;
  state.window = storageGet('afc.trendWindow', context.settings.chartWindow || 300);
  var requested = context.app.trendSelection;
  if (requested && requested.length) { state.selected = requested.slice(); context.app.trendSelection = null; }
  else state.selected = storageGet('afc.trends', null) || defaultSelection(context);
  render(context);
  state.unsubscribe.push(storeSubscribe(context.store, 'any', onBatch));
  state.unsubscribe.push(busOn(context.bus, 'theme.changed', flushRender));
  state.unsubscribe.push(busOn(context.bus, 'language.changed', partial(render, context)));
  state.ticker = setInterval(flushRender, 1000);
}

function unmount() {
  for (var i = 0; i < state.unsubscribe.length; i += 1) state.unsubscribe[i]();
  state.unsubscribe = [];
  for (var j = 0; j < state.charts.length; j += 1) chartDestroy(state.charts[j]);
  state.charts = [];
  if (state.ticker) clearInterval(state.ticker);
}

export var trendsView = { id: 'trends', icon: 'chart', titleKey: 'nav.trends', section: 'operate', mount: mount, unmount: unmount, refresh: partial(refresh) };

function refresh() { if (state.context) render(state.context); }
