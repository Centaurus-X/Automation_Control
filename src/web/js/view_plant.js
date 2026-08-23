/* view_plant.js - HMI process view: SVG stage, overlay widgets, inspector, interactions */
'use strict';

import { el, clear, partial, qs, toNumber, icon } from './util.js';
import { t, currentLocale } from './i18n.js';
import { storeGet, storeSubscribe, storeHistory } from './store.js';
import { clientCommand } from './ws_client.js';
import { busOn } from './bus.js';
import { mountPlant, unmountPlant, zoomBy, resetView, applyAlarmStates } from './svg_binder.js';
import { writeActuator, renderQuickControl } from './controls.js';
import { createChart, chartSetSeries, chartDestroy, chartRender } from './charts.js';
import { alarmEngineStates } from './alarms.js';

var state = { root: null, context: null, runtime: null, unsubscribe: [], stage: null, inspector: null, chart: null, selectedId: null, background: 'auto' };

// =============================================================================
// VALUE PROMPT
// =============================================================================

function promptValue(title, options) {
  return new Promise(partial(openPrompt, title, options || {}));
}

function openPrompt(title, options, resolve) {
  var root = qs('#modal-root');
  var min = toNumber(options.min, 0); var max = toNumber(options.max, 100); var step = toNumber(options.step, 0.1);
  var current = toNumber(options.value, min);
  var range = el('input', { type: 'range', min: min, max: max, step: step, value: current, attrs: { 'aria-label': title } });
  var number = el('input', { class: 'input', type: 'number', min: min, max: max, step: step, value: current, attrs: { 'aria-label': title } });
  var okButton = el('button', { class: 'btn primary', type: 'button', text: t('dialog.apply') });
  var cancelButton = el('button', { class: 'btn', type: 'button', text: t('dialog.cancel') });
  var backdrop = el('div', { class: 'modal-backdrop' }, el('div', { class: 'modal', attrs: { role: 'dialog', 'aria-modal': 'true' } }, [
    el('h2', { text: title }),
    el('div', { class: 'range-control' }, [range, number, el('span', { class: 'muted', text: options.unit || '' })]),
    el('p', { class: 'xs muted mt-2', text: t('dialog.range', { min: min, max: max }) }),
    el('div', { class: 'actions' }, [cancelButton, okButton])
  ]));
  function close(result) { if (backdrop.parentNode) root.removeChild(backdrop); document.removeEventListener('keydown', onKey); resolve(result); }
  function onKey(event) { if (event.key === 'Escape') close(null); if (event.key === 'Enter') close(toNumber(number.value)); }
  range.addEventListener('input', partial(mirrorValue, number, range));
  number.addEventListener('input', partial(mirrorValue, range, number));
  okButton.addEventListener('click', partial(closeWith, close, number));
  cancelButton.addEventListener('click', partial(close, null));
  document.addEventListener('keydown', onKey);
  root.appendChild(backdrop);
  number.focus(); number.select();
}

function mirrorValue(target, source) { target.value = source.value; }
function closeWith(close, number) { close(toNumber(number.value)); }

// =============================================================================
// INTERACTIONS
// =============================================================================

function onInteraction(context, info) {
  var interaction = info.interaction;
  if (interaction.op === 'actuator.write') return handleActuatorWrite(context, info);
  if (interaction.op === 'state.parameter') return handleSetpoint(context, info);
  if (interaction.op === 'process.active') return handleProcessActive(context, info);
  context.toast('warn', t('plant.unknown_interaction', { action: interaction.raw_action || interaction.op }));
  return null;
}

function handleActuatorWrite(context, info) {
  var interaction = info.interaction;
  var registerId = (interaction.identity && interaction.identity.register_id) || info.registerId;
  var entity = registerId ? storeGet(context.store, registerId) : null;
  if (!entity) { context.toast('alarm', t('plant.actuator_unresolved')); return null; }
  var meta = entity.meta || {};
  var current = toNumber(entity.value && entity.value.value, 0);
  var widgetConfig = (info.widget && info.widget.config) || {};
  var mode = interaction.mode || 'toggle';
  if (info.widget && info.widget.type === 'slider') mode = 'set_value';
  if (mode === 'toggle') {
    if (meta.value_kind === 'bool') return writeActuator(context, entity, !(current > 0.5));
    var target = current > 0 ? 0 : toNumber(interaction.value, toNumber(meta.eng_max, 1));
    return writeActuator(context, entity, target);
  }
  if (mode === 'momentary') {
    return writeActuator(context, entity, meta.value_kind === 'bool' ? true : toNumber(interaction.value, 1)).then(partial(releaseMomentary, context, entity, widgetConfig.debounce_ms || 500));
  }
  var fixed = interaction.value;
  if (meta.value_kind === 'bool' && fixed !== undefined && fixed !== null && info.widget && info.widget.type !== 'slider') {
    return writeActuator(context, entity, toNumber(fixed, 1) > 0.5);
  }
  var min = toNumber(widgetConfig.min, toNumber(meta.eng_min, 0));
  var max = toNumber(widgetConfig.max, toNumber(meta.eng_max, 100));
  return promptValue(t('plant.set_value', { name: entity.value.label || entity.key }), { min: min, max: max, step: widgetConfig.step || 0.1, value: current, unit: widgetConfig.unit || meta.unit })
    .then(partial(writeIfValue, context, entity));
}

function writeIfValue(context, entity, value) { if (value === null || value === undefined) return null; return writeActuator(context, entity, value); }

function releaseMomentary(context, entity, delay, reply) {
  if (!reply) return null;
  var meta = entity.meta || {};
  setTimeout(partial(writeActuator, context, entity, meta.value_kind === 'bool' ? false : 0), delay);
  return reply;
}

function handleSetpoint(context, info) {
  var interaction = info.interaction;
  var entity = interaction.state_id != null ? storeGet(context.store, 'state:' + interaction.state_id) : null;
  if (!entity) { context.toast('alarm', t('plant.state_unresolved')); return null; }
  var field = interaction.field || 'target_temp_c';
  var current = toNumber((entity.value.parameters || {})[field], 0);
  return promptValue(t('plant.set_parameter', { field: field, id: interaction.state_id }), { min: 0, max: Math.max(100, current * 2 || 1000), step: 0.5, value: current })
    .then(partial(applySetpoint, context, interaction.state_id, field));
}

function applySetpoint(context, stateId, field, value) {
  if (value === null || value === undefined) return null;
  var parameters = {};
  parameters[field] = value;
  return context.confirm(t('controls.confirm_parameters', { id: stateId, count: 1 })).then(partial(sendState, context, { state_id: stateId, parameters: parameters }));
}

function sendState(context, payload, confirmed) {
  if (!confirmed) return null;
  return clientCommand(context.client, 'state.set', payload).then(partial(reportAccepted, context)).catch(partial(reportRejected, context));
}

function handleProcessActive(context, info) {
  var interaction = info.interaction;
  return context.confirm(t(interaction.active ? 'controls.confirm_activate' : 'controls.confirm_deactivate', { id: 'p' + interaction.p_id }))
    .then(partial(sendProcessActive, context, interaction));
}

function sendProcessActive(context, interaction, confirmed) {
  if (!confirmed) return null;
  return clientCommand(context.client, 'process.active', { p_id: interaction.p_id, state_type: interaction.state_type, active: interaction.active })
    .then(partial(reportAccepted, context)).catch(partial(reportRejected, context));
}

function reportAccepted(context, reply) { context.toast('ok', t('controls.accepted', { state: (reply.accepted && reply.accepted.state) || 'ACCEPTED', op: ((reply.accepted && reply.accepted.operation_id) || '').slice(0, 8) })); return reply; }
function reportRejected(context, error) { context.toast('alarm', t('controls.rejected', { code: error.code || 'error', message: error.message || '' })); return null; }

// =============================================================================
// SVG BUTTON INTERFACE (data-afc-action / data-afc-payload)
// =============================================================================

/** Action table for buttons embedded in the SVG; extend it here to support new actions. */
var SVG_ACTIONS = {
  'actuator.write': svgActuatorWrite,
  'state.set': svgStateSet,
  'process.active': svgProcessActive,
  'navigate': svgNavigate,
  'command': svgCommand
};

function svgActuatorWrite(context, info, payload) {
  if (!payload.controller_uuid || payload.actuator_id === undefined) return false;
  var entity = storeGet(context.store, 'actuator:' + payload.controller_uuid + ':' + payload.actuator_id);
  if (!entity) { context.toast('alarm', t('plant.actuator_unresolved')); return true; }
  writeActuator(context, entity, payload.value);
  return true;
}

function svgStateSet(context, info, payload) {
  if (payload.state_id === undefined) return false;
  context.confirm(t('controls.confirm_parameters', { id: payload.state_id, count: Object.keys(payload.parameters || {}).length || 1 }))
    .then(partial(sendState, context, payload));
  return true;
}

function svgProcessActive(context, info, payload) {
  if (payload.p_id === undefined) return false;
  handleProcessActive(context, { interaction: { p_id: payload.p_id, state_type: payload.state_type, active: payload.active !== false } });
  return true;
}

function svgNavigate(context, info, payload) {
  if (!payload.view) return false;
  window.location.hash = payload.view;
  return true;
}

/** Generic passthrough: {"action": "node.drain", "payload": {...}} - any action the server lists. */
function svgCommand(context, info, payload) {
  if (!payload.action) return false;
  context.confirm(t('plant.svg_action', { action: payload.action, element: info.element_id || '' }))
    .then(partial(sendSvgCommand, context, payload));
  return true;
}

function sendSvgCommand(context, payload, confirmed) {
  if (!confirmed) return null;
  return clientCommand(context.client, payload.action, payload.payload || {}).then(partial(reportAccepted, context)).catch(partial(reportRejected, context));
}

function onSvgAction(context, info) {
  var action = info.action;
  var payload = info.payload || {};
  var handler = SVG_ACTIONS[action];
  if (handler && handler(context, info, payload)) return null;
  context.toast('info', t('plant.svg_action', { action: action || '?', element: info.element_id || '' }));
  return null;
}

// =============================================================================
// INSPECTOR
// =============================================================================

function renderInspector(context, elementId) {
  var panel = state.inspector;
  clear(panel);
  var plant = context.activePlant();
  if (!plant) return;
  if (!elementId) {
    panel.appendChild(el('h3', { text: plant.name }));
    panel.appendChild(el('div', { class: 'kv' }, [
      el('dt', { text: t('inspector.adapter') }), el('dd', { text: plant.adapter.name + ' ' + plant.adapter.version }),
      el('dt', { text: t('inspector.hmi_version') }), el('dd', { text: String(plant.hmi_version) }),
      el('dt', { text: t('inspector.bindings') }), el('dd', { text: String(plant.bindings.length) }),
      el('dt', { text: t('inspector.animations') }), el('dd', { text: String(plant.animations.length) }),
      el('dt', { text: t('inspector.unresolved') }), el('dd', { text: String((plant.report.unresolved || []).length) })
    ]));
    panel.appendChild(el('p', { class: 'small muted', text: t('inspector.hint') }));
    var warnings = plant.report.warnings || [];
    if (warnings.length) panel.appendChild(el('details', {}, [el('summary', { text: t('inspector.warnings', { n: warnings.length }) }), el('ul', { class: 'xs muted' }, warnings.map(partial(li)))]));
    return;
  }
  var info = plant.element_map[elementId] || { bindings: [], signals: [] };
  panel.appendChild(el('h3', { text: elementId }));
  var svgData = (info.svg && info.svg.data) || {};
  var tag = svgData['data-entity-tag'];
  if (tag) panel.appendChild(el('div', { class: 'badge accent', text: tag }));
  var assignment = info.assignment || {};
  var kv = el('dl', { class: 'kv' });
  var keys = Object.keys(assignment);
  for (var i = 0; i < keys.length; i += 1) { kv.appendChild(el('dt', { text: keys[i] })); kv.appendChild(el('dd', { text: String(assignment[keys[i]]) })); }
  if (keys.length) panel.appendChild(kv);
  var signals = info.signals || [];
  var controls = el('div', { class: 'controls' });
  for (var j = 0; j < signals.length; j += 1) {
    var entity = storeGet(context.store, signals[j]);
    controls.appendChild(el('h4', { class: 'mt-2', text: entity && entity.value ? (entity.value.label || signals[j]) : signals[j] }));
    controls.appendChild(renderQuickControl(context, entity));
  }
  if (!signals.length) controls.appendChild(el('div', { class: 'empty small', text: t('inspector.no_signals') }));
  panel.appendChild(controls);
  var numericSignals = signals.filter(partial(isSensorOrActuator));
  if (numericSignals.length) {
    var chartHost = el('div', { class: 'chart mt-3', style: { minHeight: '180px' } });
    panel.appendChild(chartHost);
    if (state.chart) chartDestroy(state.chart);
    state.chart = createChart(chartHost, { title: t('inspector.history'), windowSeconds: context.settings.chartWindow, locale: currentLocale(), showLegend: true });
    chartSetSeries(state.chart, numericSignals.map(partial(seriesFor, context)));
  }
  var bindings = info.bindings || [];
  if (bindings.length) panel.appendChild(el('p', { class: 'xs faint mt-2', text: t('inspector.binding_ids') + ': ' + bindings.join(', ') }));
}

function li(text) { return el('li', { text: text }); }
function isSensorOrActuator(id) { return id.indexOf('sensor:') === 0 || id.indexOf('actuator:') === 0; }

function seriesFor(context, id, index) {
  var entity = storeGet(context.store, id);
  return { id: id, label: entity && entity.value ? entity.value.label : id, unit: entity && entity.value ? entity.value.unit : '', getPoints: partial(storeHistory, context.store, id), decimals: context.settings.decimals };
}

function onSelect(context, elementId) {
  state.selectedId = elementId;
  renderInspector(context, elementId);
}

// =============================================================================
// MOUNT
// =============================================================================

function buildStage(context) {
  var stage = el('div', { class: 'plant-stage', attrs: { 'data-background': state.background } }, [
    el('div', { class: 'svg-host', attrs: { role: 'img', 'aria-label': t('plant.stage') } }),
    el('div', { class: 'overlay' }),
    el('div', { class: 'stage-toolbar', attrs: { role: 'toolbar', 'aria-label': t('plant.toolbar') } }, [
      el('button', { class: 'btn icon sm ghost', type: 'button', title: t('plant.zoom_in'), attrs: { 'aria-label': t('plant.zoom_in') }, on: { click: partial(zoomStage, 1.25) } }, icon('zoom-in')),
      el('button', { class: 'btn icon sm ghost', type: 'button', title: t('plant.zoom_out'), attrs: { 'aria-label': t('plant.zoom_out') }, on: { click: partial(zoomStage, 0.8) } }, icon('zoom-out')),
      el('button', { class: 'btn icon sm ghost', type: 'button', title: t('plant.fit'), attrs: { 'aria-label': t('plant.fit') }, on: { click: fitStage } }, icon('fit')),
      el('button', { class: 'btn icon sm ghost', type: 'button', title: t('plant.background'), attrs: { 'aria-label': t('plant.background') }, on: { click: cycleBackground } }, icon('contrast')),
      el('button', { class: 'btn icon sm ghost', type: 'button', title: t('plant.fullscreen'), attrs: { 'aria-label': t('plant.fullscreen') }, on: { click: toggleFullscreen } }, icon('fullscreen'))
    ]),
    el('div', { class: 'stage-legend' }, [
      el('span', {}, [el('span', { class: 'dot ok' }), ' ' + t('legend.ok')]), el('span', {}, [el('span', { class: 'dot warn' }), ' ' + t('legend.warn')]),
      el('span', {}, [el('span', { class: 'dot alarm' }), ' ' + t('legend.alarm')]), el('span', { class: 'faint', text: t('legend.hint') })
    ])
  ]);
  return stage;
}

function zoomStage(factor) { if (state.runtime) zoomBy(state.runtime, factor); }
function fitStage() { if (state.runtime) resetView(state.runtime); }
function cycleBackground() {
  var order = ['auto', 'light', 'dark'];
  state.background = order[(order.indexOf(state.background) + 1) % order.length];
  if (state.stage) state.stage.setAttribute('data-background', state.background);
}
function toggleFullscreen() {
  if (!state.stage) return;
  if (document.fullscreenElement) document.exitFullscreen(); else if (state.stage.requestFullscreen) state.stage.requestFullscreen();
}

function mountRuntime(context) {
  var plant = context.activePlant();
  if (state.runtime) { unmountPlant(state.runtime); state.runtime = null; }
  if (!plant) { clear(state.stage.querySelector('.svg-host')); state.stage.querySelector('.svg-host').appendChild(el('div', { class: 'empty', text: t('plant.none') })); renderInspector(context, null); return; }
  state.runtime = mountPlant(state.stage, plant, context.store, {
    onSelect: partial(onSelect, context),
    onInteraction: partial(onInteraction, context),
    onSvgAction: partial(onSvgAction, context)
  });
  if (state.runtime) applyAlarmStates(state.runtime, alarmEngineStates(context.alarms));
  renderInspector(context, null);
}

function onAlarms(payload) {
  if (state.runtime) applyAlarmStates(state.runtime, payload.states || payload);
}

function onStoreBatch(context, batch) {
  if (!state.selectedId || !state.inspector) return;
  var plant = context.activePlant();
  if (!plant) return;
  var info = plant.element_map[state.selectedId] || {};
  var signals = info.signals || [];
  var touched = false;
  for (var i = 0; i < batch.ids.length && !touched; i += 1) if (signals.indexOf(batch.ids[i]) >= 0) touched = true;
  if (touched) {
    if (state.inspector.querySelector('input:focus, select:focus')) return;
    renderInspector(context, state.selectedId);
  }
}

function mount(context, root) {
  state.root = root; state.context = context;
  clear(root);
  var layout = el('div', { class: 'two-col', style: { height: '100%' } });
  state.stage = buildStage(context);
  state.inspector = el('aside', { class: 'card inspector', attrs: { 'aria-label': t('inspector.title') }, style: { overflow: 'auto' } });
  layout.appendChild(state.stage);
  layout.appendChild(state.inspector);
  root.appendChild(layout);
  mountRuntime(context);
  state.unsubscribe.push(busOn(context.bus, 'plant.changed', partial(mountRuntime, context)));
  state.unsubscribe.push(busOn(context.bus, 'alarms.evaluated', onAlarms));
  state.unsubscribe.push(busOn(context.bus, 'language.changed', partial(mountRuntime, context)));
  state.unsubscribe.push(busOn(context.bus, 'theme.changed', partial(rerenderChart)));
  state.unsubscribe.push(storeSubscribe(context.store, 'any', partial(onStoreBatch, context)));
}

function rerenderChart() { if (state.chart) chartRender(state.chart); }

function unmount() {
  for (var i = 0; i < state.unsubscribe.length; i += 1) state.unsubscribe[i]();
  state.unsubscribe = [];
  if (state.runtime) { unmountPlant(state.runtime); state.runtime = null; }
  if (state.chart) { chartDestroy(state.chart); state.chart = null; }
  state.selectedId = null;
}

export var plantView = { id: 'plant', icon: 'plant', titleKey: 'nav.plant', section: 'operate', fill: true, mount: mount, unmount: unmount, refresh: partial(refresh) };

function refresh() { if (state.context && state.runtime) { resetView(state.runtime); } }
