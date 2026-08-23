/* view_dashboard.js - overview: KPIs, plants, live sensor tiles with sparklines, actuator chips */
'use strict';

import { el, clear, partial, formatValue, formatAge, frameScheduler, toNumber, sortBy } from './util.js';
import { t, currentLocale } from './i18n.js';
import { storeList, storeSubscribe, storeHistory } from './store.js';
import { sparkline, seriesColor } from './charts.js';
import { busOn } from './bus.js';
import { plantSignalsOfKind } from './plant_model.js';
import { alarmSummary } from './alarms.js';
import { navigate } from './views.js';

var state = { root: null, context: null, unsubscribe: [], tiles: {}, schedule: null, nodes: {} };

function kpi(label, value, cls, sub) {
  return el('div', { class: 'tile ' + (cls || '') }, [
    el('div', { class: 'tile-label', text: label }),
    el('div', { class: 'tile-value', text: value }),
    sub ? el('div', { class: 'tile-meta', text: sub }) : null
  ]);
}

function plantSensorIds(plant) {
  if (!plant) return null;
  var ids = {};
  var signals = plantSignalsOfKind(plant, 'sensor');
  for (var i = 0; i < signals.length; i += 1) ids[signals[i]] = true;
  return ids;
}

function selectedSensors(context) {
  var plant = context.activePlant();
  var ids = plantSensorIds(plant);
  var all = storeList(context.store, 'sensor');
  if (!ids || !Object.keys(ids).length) return sortBy(all, labelOf);
  var chosen = [];
  for (var i = 0; i < all.length; i += 1) if (ids[all[i].id]) chosen.push(all[i]);
  return sortBy(chosen, labelOf);
}

function labelOf(entity) { return String((entity.value && entity.value.label) || entity.key); }

function qualityClass(value) {
  if (!value || value.quality === 'unknown' || value.value === null || value.value === undefined) return 'stale';
  if (value.quality === 'unavailable') return 'warn';
  return '';
}

function renderSensorTile(context, entity, index) {
  var value = entity.value || {};
  var tile = el('div', { class: 'tile clickable ' + qualityClass(value), attrs: { role: 'button', tabindex: '0', 'data-entity-id': entity.id, 'aria-label': value.label } }, [
    el('div', { class: 'tile-label' }, [el('span', { class: 'ellipsis', text: value.label || entity.key }), el('span', { class: 'faint', text: (entity.meta && entity.meta.sensor_group) || '' })]),
    el('div', { class: 'tile-value' }, [el('span', { class: 'num', text: formatValue(value.value, '', context.settings.decimals, currentLocale()) }), el('span', { class: 'unit', text: value.unit || '' })]),
    context.settings.dashboardSpark ? el('canvas', { class: 'spark', attrs: { 'aria-hidden': 'true' } }) : null,
    el('div', { class: 'tile-meta' }, [el('span', { class: 'age', text: value.ts ? formatAge(value.ts) : '--' }), el('span', { class: 'q', text: value.quality || '' })])
  ]);
  tile.addEventListener('click', partial(openTrend, context, entity.id));
  tile.addEventListener('keydown', partial(onTileKey, context, entity.id));
  tile._color = seriesColor(index);
  return tile;
}

function onTileKey(context, id, event) { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); openTrend(context, id); } }

function openTrend(context, id) {
  context.app.trendSelection = [id];
  navigate(context.registry, 'trends');
}

function refreshTile(context, tile, entity) {
  var value = entity.value || {};
  tile.className = 'tile clickable ' + qualityClass(value);
  tile.querySelector('.num').textContent = formatValue(value.value, '', context.settings.decimals, currentLocale());
  tile.querySelector('.unit').textContent = value.unit || '';
  tile.querySelector('.age').textContent = value.ts ? formatAge(value.ts) : '--';
  tile.querySelector('.q').textContent = value.quality || '';
  var canvas = tile.querySelector('canvas');
  if (canvas) sparkline(canvas, storeHistory(context.store, entity.id), tile._color, Math.max(60, context.settings.chartWindow));
}

function renderActuatorChip(entity) {
  var value = entity.value || {};
  var meta = entity.meta || {};
  var on = toNumber(value.value) > 0.5;
  var cls = value.pending_operation_id ? 'warn' : (value.quality === 'failed' ? 'alarm' : (on ? 'ok' : ''));
  return el('span', { class: 'badge ' + cls, attrs: { 'data-entity-id': entity.id }, title: entity.key }, [
    el('span', { class: 'dot ' + (on ? 'ok' : '') }), (value.label || entity.key) + ': ' + (meta.value_kind === 'bool' ? (on ? t('controls.on') : t('controls.off')) : formatValue(value.value, meta.unit, 1, currentLocale()))
  ]);
}

function render(context) {
  var root = state.root;
  clear(root);
  state.tiles = {};
  var upstream = storeList(context.store, 'upstream')[0];
  var upstreamValue = upstream ? upstream.value : {};
  var nodes = storeList(context.store, 'node');
  var online = nodes.filter(isOnline).length;
  var operations = storeList(context.store, 'operation');
  var pending = operations.filter(isPending).length;
  var summary = alarmSummary(context.alarms);
  var sensors = storeList(context.store, 'sensor');
  var actuators = storeList(context.store, 'actuator');
  var kpis = el('div', { class: 'grid grid-auto mb-3' }, [
    kpi(t('dash.upstream'), upstreamValue.mode ? upstreamValue.mode + ' · ' + (upstreamValue.state || '') : '--', upstreamValue.state === 'connected' ? 'ok' : 'warn', upstreamValue.bootstrap ? t('dash.bootstrap') + ': ' + upstreamValue.bootstrap.state : ''),
    kpi(t('dash.nodes'), online + ' / ' + nodes.length, online === nodes.length && nodes.length ? 'ok' : 'warn', t('dash.nodes_online')),
    kpi(t('dash.alarms'), String(summary.active), summary.active ? (summary.highest === 'critical' ? 'alarm' : 'warn') : 'ok', t('dash.unacked', { n: summary.unacked })),
    kpi(t('dash.operations'), String(pending), pending ? 'warn' : '', t('dash.operations_total', { n: operations.length })),
    kpi(t('dash.io'), sensors.length + ' / ' + actuators.length, '', t('dash.io_sub')),
    kpi(t('dash.roundtrip'), context.client.statistics.roundtrip_ms == null ? '--' : Math.round(context.client.statistics.roundtrip_ms) + ' ms', '', t('dash.roundtrip_sub'))
  ]);
  root.appendChild(kpis);
  var plants = context.app.plantList || [];
  var plantCards = el('div', { class: 'grid grid-auto-lg mb-3' });
  for (var i = 0; i < plants.length; i += 1) {
    var summaryRow = plants[i];
    plantCards.appendChild(el('div', { class: 'card compact' + (summaryRow.plant_id === context.app.activePlantId ? ' selected' : '') }, [
      el('div', { class: 'card-header' }, [el('h3', { text: summaryRow.name }), el('span', { class: 'badge accent', text: 'hmi v' + summaryRow.hmi_version })]),
      el('div', { class: 'small muted', text: summaryRow.description || '' }),
      el('div', { class: 'flex gap-2 wrap mt-2' }, [
        el('span', { class: 'badge', text: t('dash.bindings', { n: summaryRow.bindings }) }),
        el('span', { class: 'badge', text: t('dash.alarm_defs', { n: summaryRow.alarms }) }),
        el('span', { class: 'badge', text: t('dash.animations', { n: summaryRow.animations }) }),
        summaryRow.unresolved ? el('span', { class: 'badge warn', text: t('dash.unresolved', { n: summaryRow.unresolved }) }) : null,
        summaryRow.warnings ? el('span', { class: 'badge info', text: t('dash.warnings', { n: summaryRow.warnings }) }) : null
      ]),
      el('div', { class: 'flex gap-2 mt-3' }, [
        el('button', { class: 'btn sm primary', type: 'button', text: t('dash.open_plant'), on: { click: partial(openPlant, context, summaryRow.plant_id) } })
      ])
    ]));
  }
  root.appendChild(el('h2', { text: t('dash.plants') }));
  root.appendChild(plantCards);
  var plant = context.activePlant();
  root.appendChild(el('h2', { text: t('dash.sensors') + (plant ? ' · ' + plant.name : '') }));
  var grid = el('div', { class: 'grid grid-auto mb-3' });
  var list = selectedSensors(context);
  if (!list.length) grid.appendChild(el('div', { class: 'empty', text: t('dash.no_sensors') }));
  for (var j = 0; j < list.length; j += 1) {
    var tile = renderSensorTile(context, list[j], j);
    state.tiles[list[j].id] = tile;
    grid.appendChild(tile);
  }
  root.appendChild(grid);
  root.appendChild(el('h2', { text: t('dash.actuators') }));
  var chips = el('div', { class: 'flex gap-2 wrap mb-3', id: 'dash-actuators' });
  var actuatorList = sortBy(actuators, labelOf);
  for (var k = 0; k < actuatorList.length; k += 1) chips.appendChild(renderActuatorChip(actuatorList[k]));
  root.appendChild(chips);
  state.schedule();
}

function isOnline(entity) { return !!(entity.value && entity.value.online); }
function isPending(entity) { return !(entity.value && entity.value.terminal_state); }

function openPlant(context, plantId) {
  context.setActivePlant(plantId).then(partial(navigate, context.registry, 'plant'));
}

function refreshTiles(context) {
  var ids = Object.keys(state.tiles);
  for (var i = 0; i < ids.length; i += 1) {
    var entity = context.store.entities[ids[i]];
    if (entity) refreshTile(context, state.tiles[ids[i]], entity);
  }
  var chips = state.root.querySelector('#dash-actuators');
  if (chips) {
    clear(chips);
    var actuators = sortBy(storeList(context.store, 'actuator'), labelOf);
    for (var k = 0; k < actuators.length; k += 1) chips.appendChild(renderActuatorChip(actuators[k]));
  }
}

function onBatch(context, batch) {
  if (batch.type === 'snapshot') { render(context); return; }
  var structural = false;
  for (var i = 0; i < batch.kinds.length; i += 1) if (batch.kinds[i] === 'upstream' || batch.kinds[i] === 'node' || batch.kinds[i] === 'operation') structural = true;
  if (structural) { render(context); return; }
  state.schedule();
}

function mount(context, root) {
  state.root = root;
  state.context = context;
  state.schedule = frameScheduler(partial(refreshTiles, context));
  render(context);
  state.unsubscribe.push(storeSubscribe(context.store, 'any', partial(onBatch, context)));
  state.unsubscribe.push(busOn(context.bus, 'plant.changed', partial(render, context)));
  state.unsubscribe.push(busOn(context.bus, 'alarms.changed', partial(render, context)));
  state.unsubscribe.push(busOn(context.bus, 'settings.changed', partial(render, context)));
  state.ticker = setInterval(state.schedule, 2000);
}

function unmount() {
  for (var i = 0; i < state.unsubscribe.length; i += 1) state.unsubscribe[i]();
  state.unsubscribe = [];
  if (state.ticker) clearInterval(state.ticker);
  state.tiles = {};
}

export var dashboardView = { id: 'dashboard', icon: 'dashboard', titleKey: 'nav.dashboard', section: 'operate', mount: mount, unmount: unmount, refresh: partial(renderIfMounted) };

function renderIfMounted() { if (state.root && state.context) render(state.context); }
