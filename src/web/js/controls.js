/* controls.js - dynamic control generation from register entities (actuators, process states, nodes) */
'use strict';

import { el, clear, partial, toNumber, formatValue, formatAge, formatTime, groupBy, sortBy, icon } from './util.js';
import { t, currentLocale } from './i18n.js';
import { storeList, storeGet, storeSubscribe } from './store.js';
import { clientCommand } from './ws_client.js';
import { busEmit } from './bus.js';

// =============================================================================
// ACTUATOR CONTROLS
// =============================================================================

function actuatorStatusText(entity) {
  var value = entity.value || {};
  var meta = entity.meta || {};
  var parts = [];
  if (value.pending_operation_id) parts.push(t('controls.pending'));
  if (value.quality === 'failed') parts.push(t('controls.failed'));
  if (value.value !== null && value.value !== undefined) parts.push(formatValue(meta.value_kind === 'bool' ? toNumber(value.value) > 0.5 : value.value, meta.unit || value.unit, 2, currentLocale()));
  else parts.push('--');
  if (value.ts) parts.push(formatAge(value.ts));
  return parts.join(' · ');
}

function actuatorSubtitle(entity) {
  var meta = entity.meta || {};
  var value = entity.value || {};
  var bits = [(meta.controller_key || value.controller_uuid || '').slice(0, 24), 'A' + value.actuator_id];
  if (meta.function_type) bits.push(meta.function_type);
  if (meta.address !== undefined && meta.address !== null) bits.push('@' + meta.address);
  return bits.join(' · ');
}

export function writeActuator(context, entity, value) {
  var registerValue = entity.value || {};
  var label = registerValue.label || entity.key;
  var proceed = context.confirm ? context.confirm(t('controls.confirm_write', { name: label, value: typeof value === 'boolean' ? (value ? 'ON' : 'OFF') : value })) : Promise.resolve(true);
  return proceed.then(partial(sendActuatorWrite, context, entity, value));
}

function sendActuatorWrite(context, entity, value, confirmed) {
  if (!confirmed) return null;
  var registerValue = entity.value || {};
  busEmit(context.bus, 'toast', { kind: 'info', text: t('controls.sending', { name: registerValue.label || entity.key }) });
  return clientCommand(context.client, 'actuator.write', { controller_uuid: registerValue.controller_uuid, actuator_id: registerValue.actuator_id, value: value })
    .then(partial(onWriteAccepted, context, entity))
    .catch(partial(onWriteRejected, context, entity));
}

function onWriteAccepted(context, entity, reply) {
  var accepted = reply.accepted || {};
  busEmit(context.bus, 'toast', { kind: 'ok', text: t('controls.accepted', { state: accepted.state || 'ACCEPTED', op: (accepted.operation_id || '').slice(0, 8) }) });
  return reply;
}

function onWriteRejected(context, entity, error) {
  busEmit(context.bus, 'toast', { kind: 'alarm', text: t('controls.rejected', { code: error.code || 'error', message: error.message || '' }) });
  return null;
}

function renderSwitch(context, entity) {
  var value = entity.value || {};
  var on = toNumber(value.value) > 0.5;
  var node = el('button', { class: 'switch', type: 'button', attrs: { role: 'switch', 'aria-checked': String(on), 'aria-label': value.label || entity.key, 'data-pending': String(!!value.pending_operation_id), 'data-quality': value.quality || 'unknown' } }, [
    el('span', { class: 'track' }, el('span', { class: 'knob' })), el('span', { class: 'switch-label', text: on ? t('controls.on') : t('controls.off') })
  ]);
  node.addEventListener('click', partial(onSwitchClick, context, entity.id));
  return node;
}

function onSwitchClick(context, entityId) {
  var entity = storeGet(context.store, entityId);
  if (!entity) return;
  var on = toNumber((entity.value || {}).value) > 0.5;
  writeActuator(context, entity, !on);
}

function refreshSwitch(node, entity) {
  var value = entity.value || {};
  var on = toNumber(value.value) > 0.5;
  node.setAttribute('aria-checked', String(on));
  node.setAttribute('data-pending', String(!!value.pending_operation_id));
  node.setAttribute('data-quality', value.quality || 'unknown');
  node.querySelector('.switch-label').textContent = on ? t('controls.on') : t('controls.off');
}

function renderRange(context, entity) {
  var value = entity.value || {};
  var meta = entity.meta || {};
  var min = toNumber(meta.eng_min, 0); var max = toNumber(meta.eng_max, meta.raw_max !== undefined && meta.raw_max !== null ? toNumber(meta.raw_max, 65535) : 100);
  if (min === null) min = 0;
  if (max === null || max <= min) max = min + 100;
  var step = (max - min) > 1000 ? 1 : ((max - min) > 50 ? 0.5 : 0.1);
  var current = toNumber(value.value, min);
  var range = el('input', { type: 'range', min: min, max: max, step: step, value: current, attrs: { 'aria-label': value.label || entity.key } });
  var number = el('input', { class: 'input sm', type: 'number', min: min, max: max, step: step, value: current, attrs: { 'aria-label': (value.label || entity.key) + ' ' + t('controls.setpoint') } });
  var unit = el('span', { class: 'xs muted', text: meta.unit || '' });
  var apply = el('button', { class: 'btn sm primary', type: 'button', text: t('controls.apply') });
  range.addEventListener('input', partial(syncNumber, number, range));
  number.addEventListener('input', partial(syncNumber, range, number));
  apply.addEventListener('click', partial(onRangeApply, context, entity.id, number));
  number.addEventListener('keydown', partial(onEnterApply, apply));
  return el('div', { class: 'range-control', attrs: { 'data-min': min, 'data-max': max } }, [range, number, unit, apply]);
}

function syncNumber(target, source) { target.value = source.value; }

function onEnterApply(button, event) { if (event.key === 'Enter') button.click(); }

function onRangeApply(context, entityId, number) {
  var entity = storeGet(context.store, entityId);
  if (!entity) return;
  var value = toNumber(number.value);
  if (value === null) return;
  writeActuator(context, entity, value);
}

function refreshRange(node, entity) {
  var value = entity.value || {};
  var range = node.querySelector('input[type="range"]');
  var number = node.querySelector('input[type="number"]');
  if (document.activeElement === range || document.activeElement === number) return;
  var current = toNumber(value.value);
  if (current === null) return;
  range.value = current;
  number.value = Number.isInteger(current) ? current : current.toFixed(2);
}

function renderActuatorRow(context, entity) {
  var value = entity.value || {};
  var meta = entity.meta || {};
  var control = meta.value_kind === 'bool' ? renderSwitch(context, entity) : renderRange(context, entity);
  var row = el('div', { class: 'control-row', attrs: { 'data-entity-id': entity.id } }, [
    el('div', { class: 'name' }, [el('span', { text: value.label || entity.key }), el('span', { class: 'sub', text: actuatorSubtitle(entity) })]),
    el('div', { class: 'control' }, control),
    el('div', { class: 'status', text: actuatorStatusText(entity) })
  ]);
  return row;
}

function refreshActuatorRow(row, entity) {
  var meta = entity.meta || {};
  var control = row.querySelector('.control > *');
  if (control && meta.value_kind === 'bool') refreshSwitch(control, entity); else if (control) refreshRange(control, entity);
  row.querySelector('.status').textContent = actuatorStatusText(entity);
}

// =============================================================================
// PROCESS STATE CONTROLS
// =============================================================================

function modeOptions(context) {
  var doc = context.documents && context.documents.entities;
  var modes = (doc && doc.process_modes) || { 1: 'manual', 2: 'automatic', 3: 'AI' };
  var ids = Object.keys(modes).sort();
  var result = [];
  for (var i = 0; i < ids.length; i += 1) result.push({ id: Number(ids[i]), label: t('mode.' + modes[ids[i]]) !== 'mode.' + modes[ids[i]] ? t('mode.' + modes[ids[i]]) : modes[ids[i]] });
  return result;
}

function sendStateSet(context, stateId, payload) {
  payload.state_id = stateId;
  busEmit(context.bus, 'toast', { kind: 'info', text: t('controls.state_sending', { id: stateId }) });
  return clientCommand(context.client, 'state.set', payload)
    .then(partial(onStateAccepted, context, stateId))
    .catch(partial(onStateRejected, context, stateId));
}

function onStateAccepted(context, stateId, reply) {
  busEmit(context.bus, 'toast', { kind: 'ok', text: t('controls.state_accepted', { id: stateId, scope: (reply.accepted && reply.accepted.scope) || '' }) });
  return reply;
}

function onStateRejected(context, stateId, error) {
  busEmit(context.bus, 'toast', { kind: 'alarm', text: t('controls.rejected', { code: error.code || 'error', message: error.message || '' }) });
  return null;
}

function onModeChange(context, stateId, event) {
  var mode = toNumber(event.target.value);
  if (mode === null) return;
  var proceed = context.confirm ? context.confirm(t('controls.confirm_mode', { id: stateId, mode: event.target.selectedOptions[0].textContent })) : Promise.resolve(true);
  proceed.then(partial(applyMode, context, stateId, mode, event.target));
}

function applyMode(context, stateId, mode, select, confirmed) {
  if (!confirmed) { var entity = storeGet(context.store, 'state:' + stateId); if (entity) select.value = entity.value.mode_id; return; }
  sendStateSet(context, stateId, { mode_id: mode });
}

function onActivate(context, stateId, active) {
  var proceed = context.confirm ? context.confirm(t(active ? 'controls.confirm_activate' : 'controls.confirm_deactivate', { id: stateId })) : Promise.resolve(true);
  proceed.then(partial(applyActive, context, stateId, active));
}

function applyActive(context, stateId, active, confirmed) {
  if (!confirmed) return;
  sendStateSet(context, stateId, { value_id: active ? 1 : 2 });
}

function onParametersApply(context, stateId, form) {
  var inputs = form.querySelectorAll('input[data-param]');
  var parameters = {};
  var changed = 0;
  for (var i = 0; i < inputs.length; i += 1) {
    var input = inputs[i];
    var original = input.getAttribute('data-original');
    if (String(input.value) === String(original)) continue;
    var numeric = toNumber(input.value);
    parameters[input.getAttribute('data-param')] = numeric === null ? input.value : numeric;
    changed += 1;
  }
  if (!changed) { busEmit(context.bus, 'toast', { kind: 'info', text: t('controls.nothing_changed') }); return; }
  var proceed = context.confirm ? context.confirm(t('controls.confirm_parameters', { id: stateId, count: changed })) : Promise.resolve(true);
  proceed.then(partial(applyParameters, context, stateId, parameters));
}

function applyParameters(context, stateId, parameters, confirmed) {
  if (!confirmed) return;
  sendStateSet(context, stateId, { parameters: parameters });
}

function renderStateCard(context, entity) {
  var value = entity.value || {};
  var stateId = value.state_id;
  var card = el('div', { class: 'state-card' + (value.active ? ' active' : '') + (value.pending ? ' pending' : ''), attrs: { 'data-entity-id': entity.id } });
  var select = el('select', { class: 'select sm mode-select', attrs: { 'aria-label': t('controls.mode') } });
  var options = modeOptions(context);
  for (var i = 0; i < options.length; i += 1) select.appendChild(el('option', { value: String(options[i].id), text: options[i].label }));
  select.value = String(value.mode_id);
  select.addEventListener('change', partial(onModeChange, context, stateId));
  var head = el('div', { class: 'state-head' }, [
    el('div', {}, [
      el('strong', { text: t('controls.state_title', { id: stateId, type: value.state_type || '' }) }),
      el('div', { class: 'xs muted', text: (value.process_name || '') + (value.scope ? ' · ' + value.scope : '') })
    ]),
    el('div', { class: 'flex gap-2 items-center' }, [
      el('span', { class: 'badge ' + (value.active ? 'ok' : (value.value_id === 3 ? 'alarm' : (value.value_id === 4 ? 'warn' : ''))), text: t('value.' + (value.state_value || value.value_id)) !== 'value.' + (value.state_value || value.value_id) ? t('value.' + (value.state_value || value.value_id)) : String(value.state_value || value.value_id) }),
      select
    ])
  ]);
  var actions = el('div', { class: 'flex gap-2 wrap' }, [
    el('button', { class: 'btn sm ok', type: 'button', text: t('controls.activate'), disabled: !!value.active, on: { click: partial(onActivate, context, stateId, true) } }),
    el('button', { class: 'btn sm', type: 'button', text: t('controls.deactivate'), disabled: !value.active, on: { click: partial(onActivate, context, stateId, false) } }),
    value.pending ? el('span', { class: 'badge warn', text: t('controls.pending') }) : null
  ]);
  var params = el('div', { class: 'params' });
  var names = Object.keys(value.parameters || {});
  for (var j = 0; j < names.length; j += 1) {
    var current = value.parameters[names[j]];
    params.appendChild(el('label', { class: 'field param' }, [
      el('span', { text: names[j] }),
      el('input', { class: 'input sm', type: typeof current === 'number' ? 'number' : 'text', value: current, step: 'any', attrs: { 'data-param': names[j], 'data-original': String(current) } })
    ]));
  }
  if (names.length) {
    params.appendChild(el('div', { class: 'field' }, [el('span', { text: ' ' }), el('button', { class: 'btn sm primary', type: 'button', text: t('controls.apply_parameters'), on: { click: partial(onParametersApply, context, stateId, card) } })]));
  } else {
    params.appendChild(el('span', { class: 'xs faint', text: t('controls.no_parameters') }));
  }
  card.appendChild(head);
  card.appendChild(actions);
  card.appendChild(params);
  var io = describeIo(context, value);
  if (io) card.appendChild(el('div', { class: 'xs faint', text: io }));
  return card;
}

function describeIo(context, value) {
  var refs = value.io_refs || {};
  var parts = [];
  var sensors = refs.sensors || []; var actuators = refs.actuators || [];
  for (var i = 0; i < sensors.length; i += 1) {
    var sensor = storeGet(context.store, 'sensor:' + sensors[i].controller_uuid + ':' + sensors[i].sensor_id);
    parts.push('S ' + (sensor && sensor.value ? sensor.value.label : sensors[i].sensor_id));
  }
  for (var j = 0; j < actuators.length; j += 1) {
    var actuator = storeGet(context.store, 'actuator:' + actuators[j].controller_uuid + ':' + actuators[j].actuator_id);
    parts.push('A ' + (actuator && actuator.value ? actuator.value.label : actuators[j].actuator_id));
  }
  return parts.join(' · ');
}

// =============================================================================
// PANEL COMPOSITION
// =============================================================================

function controllerLabel(context, controllerUuid) {
  var entity = storeGet(context.store, 'controller:' + controllerUuid);
  if (!entity || !entity.value) return controllerUuid.slice(0, 8);
  var value = entity.value;
  return (value.controller_key || value.device_name || controllerUuid.slice(0, 8)) + (value.host ? ' · ' + value.host : '') + (value.node_id ? ' · ' + value.node_id : '');
}

function byLabel(entity) { return String((entity.value && entity.value.label) || entity.key); }
function byStateId(entity) { return Number(entity.value ? entity.value.state_id : 0); }

/** Render the complete dynamic control panel; returns a handle for incremental refresh. */
export function renderControlPanel(container, context) {
  clear(container);
  var handle = { container: container, context: context, rows: {}, cards: {}, unsubscribe: [] };
  var filterNodes = context.nodeIds && context.nodeIds.length ? context.nodeIds : null;
  var actuators = storeList(context.store, 'actuator').filter(partial(matchesNode, filterNodes));
  var groups = groupBy(sortBy(actuators, byLabel), partial(controllerOf));
  var controllerIds = Object.keys(groups).sort();
  var actuatorSection = el('section', { class: 'card compact' }, [el('div', { class: 'card-header' }, [el('h3', { text: t('controls.actuators') }), el('span', { class: 'badge', text: String(actuators.length) })])]);
  if (!controllerIds.length) actuatorSection.appendChild(el('div', { class: 'empty', text: t('controls.none') }));
  for (var i = 0; i < controllerIds.length; i += 1) {
    var details = el('details', { class: 'control-group', attrs: { open: '' } }, el('summary', {}, [icon('chevron', 'chev'), controllerLabel(context, controllerIds[i]), el('span', { class: 'badge', text: String(groups[controllerIds[i]].length) })]));
    for (var j = 0; j < groups[controllerIds[i]].length; j += 1) {
      var row = renderActuatorRow(context, groups[controllerIds[i]][j]);
      handle.rows[groups[controllerIds[i]][j].id] = row;
      details.appendChild(row);
    }
    actuatorSection.appendChild(details);
  }
  var states = sortBy(storeList(context.store, 'state').filter(partial(matchesNode, filterNodes)), byStateId);
  var stateSection = el('section', { class: 'card compact' }, [el('div', { class: 'card-header' }, [el('h3', { text: t('controls.process_states') }), el('span', { class: 'badge', text: String(states.length) })])]);
  var grid = el('div', { class: 'grid grid-auto-lg' });
  if (!states.length) grid.appendChild(el('div', { class: 'empty', text: t('controls.none') }));
  for (var k = 0; k < states.length; k += 1) {
    var card = renderStateCard(context, states[k]);
    handle.cards[states[k].id] = card;
    grid.appendChild(card);
  }
  stateSection.appendChild(grid);
  container.appendChild(stateSection);
  container.appendChild(actuatorSection);
  handle.unsubscribe.push(storeSubscribe(context.store, { kind: 'actuator' }, partial(onActuatorUpdate, handle)));
  handle.unsubscribe.push(storeSubscribe(context.store, { kind: 'state' }, partial(onStateUpdate, handle)));
  return handle;
}

function controllerOf(entity) { return (entity.value && entity.value.controller_uuid) || 'unknown'; }

function matchesNode(nodeIds, entity) {
  if (!nodeIds) return true;
  var node = entity.value && (entity.value.node_id || entity.value.owner_node_id);
  return !node || nodeIds.indexOf(node) >= 0;
}

function onActuatorUpdate(handle, kind, batch) {
  for (var i = 0; i < batch.entities.length; i += 1) {
    var entity = batch.entities[i];
    if (entity.kind !== 'actuator') continue;
    var row = handle.rows[entity.id];
    if (row) refreshActuatorRow(row, entity);
    else if (!handle.rebuildPending) { handle.rebuildPending = true; setTimeout(partial(rebuild, handle), 500); }
  }
}

function onStateUpdate(handle, kind, batch) {
  for (var i = 0; i < batch.entities.length; i += 1) {
    var entity = batch.entities[i];
    if (entity.kind !== 'state') continue;
    var card = handle.cards[entity.id];
    if (!card) { if (!handle.rebuildPending) { handle.rebuildPending = true; setTimeout(partial(rebuild, handle), 500); } continue; }
    if (card.querySelector('input:focus, select:focus')) { card.classList.toggle('pending', !!(entity.value && entity.value.pending)); continue; }
    var fresh = renderStateCard(handle.context, entity);
    card.replaceWith(fresh);
    handle.cards[entity.id] = fresh;
  }
}

function rebuild(handle) {
  handle.rebuildPending = false;
  destroyControlPanel(handle);
  var fresh = renderControlPanel(handle.container, handle.context);
  handle.rows = fresh.rows; handle.cards = fresh.cards; handle.unsubscribe = fresh.unsubscribe;
}

export function destroyControlPanel(handle) {
  if (!handle) return;
  for (var i = 0; i < handle.unsubscribe.length; i += 1) handle.unsubscribe[i]();
  handle.unsubscribe = [];
}

/** Compact quick-control for the plant inspector: one actuator or state. */
export function renderQuickControl(context, entity) {
  if (!entity) return el('span', { class: 'faint xs', text: t('controls.none') });
  if (entity.kind === 'actuator') return renderActuatorRow(context, entity);
  if (entity.kind === 'state') return renderStateCard(context, entity);
  var value = entity.value || {};
  return el('div', { class: 'kv' }, [
    el('dt', { text: t('inspector.value') }), el('dd', { text: formatValue(value.value, value.unit, 2, currentLocale()) }),
    el('dt', { text: t('inspector.raw') }), el('dd', { text: value.raw == null ? '--' : String(value.raw) }),
    el('dt', { text: t('inspector.quality') }), el('dd', { text: value.quality || '--' }),
    el('dt', { text: t('inspector.updated') }), el('dd', { text: value.ts ? formatTime(value.ts, currentLocale(), true) : '--' })
  ]);
}
