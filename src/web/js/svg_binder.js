/* svg_binder.js - Plant Factory compatible HMI runtime: SVG mount, overlay widgets,
 * styles, alarm decoration, event animations, interactions, zoom and pan. */
'use strict';

import { el, clear, partial, formatNumber, toNumber, frameScheduler } from './util.js';
import { t, currentLocale } from './i18n.js';
import { storeSignal, storeGet, storeSubscribe } from './store.js';
import { sourceRegisterId } from './plant_model.js';

var STATE_CLASSES = ['ok-green', 'warn-yellow', 'alarm-red', 'info-blue', 'idle-grey'];
var PRESET_CLASSES = {
  color_fill: ['pf-event-fill'], color_stroke: ['pf-event-stroke'], temperature: ['pf-event-temperature'],
  flow: ['pf-event-flow'], level: ['pf-event-fill', 'pf-event-level'], rotate: ['pf-event-rotate'],
  pulse: ['pf-event-pulse'], blink: ['pf-event-blink'], opacity: ['pf-event-opacity'], glow: ['pf-event-stroke', 'pf-event-glow']
};
var ALL_EVENT_CLASSES = ['pf-event-active', 'pf-event-fill', 'pf-event-stroke', 'pf-event-temperature', 'pf-event-flow',
  'pf-event-level', 'pf-event-rotate', 'pf-event-pulse', 'pf-event-blink', 'pf-event-opacity', 'pf-event-glow'];
var EVENT_VARS = ['--pf-event-duration', '--pf-event-color', '--pf-event-secondary-color', '--pf-event-intensity', '--pf-event-level', '--pf-event-opacity'];

// =============================================================================
// SIGNAL HELPERS
// =============================================================================

function signalValue(runtime, source) {
  if (!source) return undefined;
  var registerId = sourceRegisterId(runtime.plant, source);
  if (!registerId) return undefined;
  if (source.kind === 'state') {
    var entity = storeGet(runtime.store, registerId);
    if (!entity || !entity.value) return undefined;
    var field = source.field || 'value_id';
    if (field === 'active') return entity.value.active;
    return entity.value[field];
  }
  return storeSignal(runtime.store, registerId, source.field);
}

function registerIdOf(runtime, source) {
  return sourceRegisterId(runtime.plant, source);
}

export function compare(operator, value, expected) {
  if (operator === 'truthy') return !!value && value !== '0' && value !== 'false';
  if (operator === 'falsy') return !value || value === '0' || value === 'false';
  if (operator === '==') return String(value) === String(expected);
  if (operator === '!=') return String(value) !== String(expected);
  if (operator === 'contains') {
    if (Array.isArray(value)) return value.indexOf(expected) >= 0;
    return String(value == null ? '' : value).indexOf(String(expected)) >= 0;
  }
  var n = toNumber(value);
  if (n === null) return false;
  if (operator === 'between') {
    var bounds = Array.isArray(expected) ? expected : String(expected).split(';');
    var low = toNumber(bounds[0]); var high = toNumber(bounds[1]);
    return low !== null && high !== null && n >= low && n <= high;
  }
  var e = toNumber(expected);
  if (e === null) return false;
  if (operator === '>=') return n >= e;
  if (operator === '>') return n > e;
  if (operator === '<=') return n <= e;
  if (operator === '<') return n < e;
  return false;
}

export function formatBindingValue(binding, raw, locale) {
  var n = toNumber(raw);
  if (n === null) return null;
  var tr = binding.transform || {};
  n = n * (tr.scale == null ? 1 : tr.scale) + (tr.offset == null ? 0 : tr.offset);
  if (tr.clamp) {
    if (tr.clamp[0] != null) n = Math.max(tr.clamp[0], n);
    if (tr.clamp[1] != null) n = Math.min(tr.clamp[1], n);
  }
  var fmt = binding.format || {};
  var text = formatNumber(n, fmt.decimals == null ? 0 : fmt.decimals, locale);
  return fmt.unit ? text + ' ' + fmt.unit : text;
}

// =============================================================================
// SVG MOUNT / VIEWBOX
// =============================================================================

function parseSvg(text) {
  var doc = new DOMParser().parseFromString(text, 'image/svg+xml');
  var root = doc.documentElement;
  if (!root || root.nodeName.toLowerCase() !== 'svg' || doc.querySelector('parsererror')) return null;
  return document.importNode(root, true);
}

function fitViewBox(runtime) {
  var svg = runtime.svg;
  var layer = svg.querySelector('#elements-layer') || svg;
  var box = null;
  try { box = layer.getBBox(); } catch (error) { box = null; }
  if (!box || box.width < 1 || box.height < 1) {
    var vb = runtime.plant.svg.view_box || [0, 0, 1000, 600];
    runtime.view = { x: vb[0], y: vb[1], w: vb[2], h: vb[3] };
  } else {
    var pad = Math.max(24, Math.max(box.width, box.height) * 0.05);
    runtime.view = { x: box.x - pad, y: box.y - pad, w: box.width + 2 * pad, h: box.height + 2 * pad + 24 };
  }
  runtime.homeView = { x: runtime.view.x, y: runtime.view.y, w: runtime.view.w, h: runtime.view.h };
  applyView(runtime);
}

function applyView(runtime) {
  var v = runtime.view;
  runtime.svg.setAttribute('viewBox', v.x + ' ' + v.y + ' ' + v.w + ' ' + v.h);
  runtime.scheduleLayout();
}

export function zoomBy(runtime, factor, centerX, centerY) {
  var host = runtime.host.getBoundingClientRect();
  var v = runtime.view;
  var cx = centerX == null ? 0.5 : (centerX - host.left) / host.width;
  var cy = centerY == null ? 0.5 : (centerY - host.top) / host.height;
  var newW = Math.max(40, Math.min(runtime.homeView.w * 8, v.w / factor));
  var newH = v.h * (newW / v.w);
  runtime.view = { x: v.x + (v.w - newW) * cx, y: v.y + (v.h - newH) * cy, w: newW, h: newH };
  applyView(runtime);
}

export function resetView(runtime) {
  runtime.view = { x: runtime.homeView.x, y: runtime.homeView.y, w: runtime.homeView.w, h: runtime.homeView.h };
  applyView(runtime);
}

function onWheel(runtime, event) {
  event.preventDefault();
  zoomBy(runtime, event.deltaY < 0 ? 1.15 : 1 / 1.15, event.clientX, event.clientY);
}

function onPointerDown(runtime, event) {
  if (event.button !== 0) return;
  // Remember the pressed node: pointer capture retargets the matching pointerup to the host.
  runtime.drag = { x: event.clientX, y: event.clientY, view: runtime.view, moved: false, target: event.target };
  runtime.host.setPointerCapture && runtime.host.setPointerCapture(event.pointerId);
}

function onPointerMove(runtime, event) {
  if (!runtime.drag) return;
  var host = runtime.host.getBoundingClientRect();
  var dx = (event.clientX - runtime.drag.x) / host.width * runtime.drag.view.w;
  var dy = (event.clientY - runtime.drag.y) / host.height * runtime.drag.view.h;
  if (Math.abs(event.clientX - runtime.drag.x) + Math.abs(event.clientY - runtime.drag.y) > 3) runtime.drag.moved = true;
  runtime.view = { x: runtime.drag.view.x - dx, y: runtime.drag.view.y - dy, w: runtime.drag.view.w, h: runtime.drag.view.h };
  applyView(runtime);
}

function onPointerUp(runtime, event) {
  if (runtime.drag && !runtime.drag.moved) handleSvgClick(runtime, runtime.drag.target || event.target);
  runtime.drag = null;
}

function handleSvgClick(runtime, pressed) {
  var target = pressed;
  while (target && target !== runtime.svg) {
    if (target.classList && target.classList.contains('svg-element') && target.id) { selectElement(runtime, target.id); return; }
    if (target.getAttribute && target.getAttribute('data-afc-action')) { triggerInteractiveElement(runtime, target); return; }
    target = target.parentNode;
  }
  selectElement(runtime, null);
}

export function selectElement(runtime, elementId) {
  if (runtime.selected) {
    var previous = runtime.svg.getElementById(runtime.selected);
    if (previous) previous.classList.remove('afc-selected');
  }
  runtime.selected = elementId;
  if (elementId) {
    var node = runtime.svg.getElementById(elementId);
    if (node) node.classList.add('afc-selected');
  }
  if (runtime.hooks.onSelect) runtime.hooks.onSelect(elementId, runtime.plant.element_map[elementId] || null);
  var widgets = runtime.widgetNodes;
  var ids = Object.keys(widgets);
  for (var i = 0; i < ids.length; i += 1) widgets[ids[i]].classList.toggle('selected', runtime.bindingById[ids[i]].element_id === elementId);
}

// =============================================================================
// OVERLAY WIDGETS
// =============================================================================

function widgetClasses(widget) {
  var config = widget.config || {};
  var classes = ['hmi-widget', 'type-' + widget.type, 'variant-' + (config.variant || 'default'), 'size-' + (config.size || 'md'), 'shape-' + (config.shape || 'rounded')];
  for (var i = 0; i < (config.classes || []).length; i += 1) if (config.classes[i]) classes.push(config.classes[i]);
  return classes.join(' ');
}

function createWidgetNode(runtime, binding) {
  var widget = runtime.widgetById[binding.widget_id] || { type: 'text', name: binding.binding_id, config: {} };
  var config = widget.config || {};
  var isControl = widget.type === 'button' || widget.type === 'toggle' || widget.type === 'slider';
  var node = el(isControl ? 'button' : 'div', { class: widgetClasses(widget), attrs: { 'data-binding-id': binding.binding_id, 'data-widget-id': widget.widget_id, 'data-element-id': binding.element_id, role: isControl ? 'button' : 'status', tabindex: '0', 'aria-label': widget.name } });
  if (isControl) node.type = 'button';
  if (config.bg_color) node.style.background = config.bg_color;
  if (config.text_color) node.style.color = config.text_color;
  if (config.border_color) node.style.borderColor = config.border_color;
  if (config.border_width && config.border_width !== 1) node.style.borderWidth = config.border_width + 'px';
  if (config.font_size) node.style.fontSize = config.font_size + 'px';
  if (widget.type === 'toggle' || widget.type === 'indicator') node.appendChild(el('span', { class: 'led' }));
  if (widget.type === 'slider') node.appendChild(el('span', { class: 'mini-bar' }, el('span')));
  node.appendChild(el('span', { class: 'w-label', text: widget.type === 'button' ? (config.label || widget.name) : (widget.type === 'toggle' ? config.label_off : (widget.type === 'slider' ? (config.label || widget.name) : '')) }));
  node.appendChild(el('span', { class: 'w-value', text: widget.type === 'button' ? '' : (config.fallback || '--') }));
  if (binding.interaction || widget.type === 'button' || widget.type === 'toggle' || widget.type === 'slider') {
    node.addEventListener('click', partial(onWidgetClick, runtime, binding));
  } else {
    // Display-only widgets select their element so the inspector opens on click.
    node.addEventListener('click', partial(onDisplayWidgetClick, runtime, binding));
  }
  node.addEventListener('mouseenter', partial(highlightElement, runtime, binding.element_id, true));
  node.addEventListener('mouseleave', partial(highlightElement, runtime, binding.element_id, false));
  return node;
}

function highlightElement(runtime, elementId, on) {
  var node = runtime.svg.getElementById(elementId);
  if (node) node.classList.toggle('afc-hover', on);
}

function layoutWidgets(runtime) {
  if (!runtime.svg || !runtime.overlay) return;
  var stageRect = runtime.stage.getBoundingClientRect();
  var ids = Object.keys(runtime.widgetNodes);
  var groups = {};
  for (var i = 0; i < ids.length; i += 1) {
    var binding = runtime.bindingById[ids[i]];
    var node = runtime.widgetNodes[ids[i]];
    var target = runtime.svg.getElementById(binding.element_id);
    if (!target) { node.style.display = 'none'; continue; }
    var rect = target.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) { node.style.display = 'none'; continue; }
    node.style.display = '';
    var anchor = binding.placement.anchor;
    var x = rect.left + rect.width / 2 - stageRect.left;
    var y = rect.top + rect.height / 2 - stageRect.top;
    if (anchor === 'top') y = rect.top - stageRect.top;
    else if (anchor === 'bottom') y = rect.bottom - stageRect.top;
    else if (anchor === 'left') x = rect.left - stageRect.left;
    else if (anchor === 'right') x = rect.right - stageRect.left;
    var zoom = Math.min(1, Math.max(0.55, runtime.homeView.w / runtime.view.w));
    var key = binding.element_id + '|' + anchor + '|' + binding.placement.dx + '|' + binding.placement.dy;
    var stackIndex = groups[key] || 0;
    groups[key] = stackIndex + 1;
    node.style.left = (x + binding.placement.dx * zoom) + 'px';
    node.style.top = (y + binding.placement.dy * zoom + stackIndex * (node.offsetHeight + 6) * zoom) + 'px';
    node.style.transform = 'translate(-50%, -50%) scale(' + zoom.toFixed(3) + ')';
    var hidden = x < -40 || y < -40 || x > stageRect.width + 40 || y > stageRect.height + 40;
    node.style.visibility = hidden ? 'hidden' : 'visible';
  }
}

// =============================================================================
// VALUE / STYLE / ALARM / ANIMATION APPLICATION
// =============================================================================

function updateWidgetValue(runtime, binding) {
  var node = runtime.widgetNodes[binding.binding_id];
  if (!node) return;
  var widget = runtime.widgetById[binding.widget_id] || { type: 'text', config: {} };
  var config = widget.config || {};
  var registerId = registerIdOf(runtime, binding.source);
  var entity = registerId ? storeGet(runtime.store, registerId) : null;
  var raw = binding.source ? signalValue(runtime, binding.source) : undefined;
  var valueNode = node.querySelector('.w-value');
  var quality = entity && entity.value ? entity.value.quality : null;
  node.classList.toggle('stale', !entity || quality === 'unavailable' || quality === 'unknown');
  var pending = entity && entity.value && entity.value.pending_operation_id;
  node.classList.toggle('is-pending', !!pending);
  node.setAttribute('data-quality', quality || 'unknown');
  if (widget.type === 'text') {
    var text = formatBindingValue(binding, raw, runtime.locale);
    if (text === null && typeof raw === 'string') text = raw;
    valueNode.textContent = (config.prefix || '') + (text === null ? (config.fallback || '--') : text) + (config.suffix || '');
  } else if (widget.type === 'indicator') {
    var text2 = formatBindingValue(binding, raw, runtime.locale);
    if (text2 === null && typeof raw === 'string') text2 = raw;
    valueNode.textContent = text2 === null ? (config.fallback || '--') : text2;
    applyIndicatorState(node, config, raw);
  } else if (widget.type === 'toggle') {
    var on = !!toNumber(raw) && toNumber(raw) > 0.5;
    node.classList.toggle('is-on', on);
    node.setAttribute('aria-pressed', String(on));
    node.querySelector('.w-label').textContent = on ? (config.label_on || 'ON') : (config.label_off || 'OFF');
    valueNode.textContent = '';
  } else if (widget.type === 'slider') {
    var n = toNumber(raw);
    var min = toNumber(config.min, 0); var max = toNumber(config.max, 100);
    var ratio = n === null ? 0 : Math.max(0, Math.min(1, (n - min) / Math.max(1e-9, max - min)));
    var bar = node.querySelector('.mini-bar > span');
    if (bar) bar.style.width = Math.round(ratio * 100) + '%';
    var text3 = formatBindingValue(binding, raw, runtime.locale);
    valueNode.textContent = text3 === null ? '--' : text3 + (config.unit && !(binding.format && binding.format.unit) ? ' ' + config.unit : '');
  } else if (widget.type === 'button') {
    valueNode.textContent = '';
  }
}

function applyIndicatorState(node, config, raw) {
  if (config.mode !== 'class') return;
  var stateName = typeof raw === 'string' ? raw : (config.default_state || 'ok');
  var cls = '';
  for (var i = 0; i < (config.states || []).length; i += 1) if (String(config.states[i].name) === String(stateName)) cls = config.states[i].class || '';
  var previous = node.getAttribute('data-indicator-state-class') || '';
  if (previous) previous.split(/\s+/).forEach(partial(removeClass, node));
  if (cls) cls.split(/\s+/).forEach(partial(addClass, node));
  node.setAttribute('data-indicator-state-class', cls);
}

function removeClass(node, cls) { if (cls) node.classList.remove(cls); }
function addClass(node, cls) { if (cls) node.classList.add(cls); }

function evaluateStyles(runtime) {
  var desired = {};
  for (var i = 0; i < runtime.plant.styles.length; i += 1) {
    var style = runtime.plant.styles[i];
    if (style.view_id && style.view_id !== runtime.viewId) continue;
    if (!style.when || !style.when.source) continue;
    var value = signalValue(runtime, style.when.source);
    if (value === undefined) continue;
    var targets = style.target_binding_id ? [style.target_binding_id] : bindingsForSource(runtime, style.when.source.key);
    var matches = compare(style.when.op, value, style.when.value);
    for (var j = 0; j < targets.length; j += 1) {
      var entry = desired[targets[j]] || (desired[targets[j]] = { addWidget: {}, removeWidget: {}, addSvg: {}, removeSvg: {} });
      if (!matches) continue;
      collect(entry.addWidget, style.apply.add_widget); collect(entry.removeWidget, style.apply.remove_widget);
      collect(entry.addSvg, style.apply.add_svg); collect(entry.removeSvg, style.apply.remove_svg);
    }
  }
  var ids = Object.keys(runtime.bindingById);
  for (var k = 0; k < ids.length; k += 1) {
    var binding = runtime.bindingById[ids[k]];
    var plan = desired[ids[k]] || { addWidget: {}, removeWidget: {}, addSvg: {}, removeSvg: {} };
    var widgetNode = runtime.widgetNodes[ids[k]];
    var svgNode = runtime.svg.getElementById(binding.element_id);
    applyManagedClasses(runtime.managedWidget, ids[k], widgetNode, resolveClasses(plan.addWidget, plan.removeWidget));
    applyManagedClasses(runtime.managedSvg, ids[k], svgNode, resolveClasses(plan.addSvg, plan.removeSvg));
  }
}

function bindingsForSource(runtime, key) {
  var result = [];
  var ids = Object.keys(runtime.bindingById);
  for (var i = 0; i < ids.length; i += 1) {
    var binding = runtime.bindingById[ids[i]];
    if (binding.source && binding.source.key === key) result.push(ids[i]);
  }
  return result;
}

function collect(target, classes) {
  for (var i = 0; i < (classes || []).length; i += 1) if (classes[i]) target[classes[i]] = true;
}

function resolveClasses(add, remove) {
  var result = [];
  var names = Object.keys(add);
  for (var i = 0; i < names.length; i += 1) if (!remove[names[i]]) result.push(names[i]);
  return result;
}

function applyManagedClasses(registry, key, node, desired) {
  if (!node) return;
  var previous = registry[key] || [];
  for (var i = 0; i < previous.length; i += 1) if (desired.indexOf(previous[i]) < 0) node.classList.remove(previous[i]);
  for (var j = 0; j < desired.length; j += 1) node.classList.add(desired[j]);
  registry[key] = desired;
}

/** Apply alarm decoration computed by alarms.js: states = {alarm_id: {active, severity, acked}} */
export function applyAlarmStates(runtime, states) {
  runtime.alarmStates = states || {};
  var perBinding = {};
  var perElement = {};
  for (var i = 0; i < runtime.plant.alarms.length; i += 1) {
    var alarm = runtime.plant.alarms[i];
    var state = runtime.alarmStates[alarm.alarm_id];
    if (!state || !state.active) continue;
    var targets = alarm.target_binding_id ? [alarm.target_binding_id] : (alarm.source ? bindingsForSource(runtime, alarm.source.key) : []);
    var classes = ['hmi-alarm', 'hmi-alarm-active', 'hmi-alarm-sev-' + alarm.severity];
    if (alarm.visual && alarm.visual.blink) classes.push(alarm.visual.blink_class || 'hmi-anim-blink');
    for (var j = 0; j < targets.length; j += 1) {
      var binding = runtime.bindingById[targets[j]];
      if (!binding) continue;
      perBinding[targets[j]] = (perBinding[targets[j]] || []).concat(classes, alarm.apply.add_widget || []);
      perElement[binding.element_id] = (perElement[binding.element_id] || []).concat(classes, alarm.apply.add_svg || []);
    }
  }
  var ids = Object.keys(runtime.bindingById);
  for (var k = 0; k < ids.length; k += 1) {
    applyManagedClasses(runtime.managedAlarmWidget, ids[k], runtime.widgetNodes[ids[k]], unique(perBinding[ids[k]] || []));
  }
  var elementIds = Object.keys(runtime.alarmElements);
  for (var m = 0; m < elementIds.length; m += 1) {
    if (!perElement[elementIds[m]]) applyManagedClasses(runtime.managedAlarmSvg, elementIds[m], runtime.svg.getElementById(elementIds[m]), []);
  }
  var newIds = Object.keys(perElement);
  for (var n = 0; n < newIds.length; n += 1) {
    runtime.alarmElements[newIds[n]] = true;
    applyManagedClasses(runtime.managedAlarmSvg, newIds[n], runtime.svg.getElementById(newIds[n]), unique(perElement[newIds[n]]));
  }
  evaluateAnimations(runtime);
}

function unique(list) {
  var seen = {}; var result = [];
  for (var i = 0; i < list.length; i += 1) if (list[i] && !seen[list[i]]) { seen[list[i]] = true; result.push(list[i]); }
  return result;
}

function animationTargets(runtime, animation) {
  var root = runtime.svg.getElementById(animation.target.element_id);
  if (!root) return [];
  if (animation.target.part_selector) {
    try {
      var parts = root.querySelectorAll(animation.target.part_selector);
      if (parts.length) return Array.prototype.slice.call(parts);
    } catch (error) { /* invalid selector falls back to root */ }
  }
  return [root];
}

function activateAnimation(runtime, animation, active, levelValue) {
  var targets = animationTargets(runtime, animation);
  var effect = animation.effect;
  var classes = PRESET_CLASSES[effect.preset] || ['pf-event-fill'];
  for (var i = 0; i < targets.length; i += 1) {
    var node = targets[i];
    if (!active) {
      for (var c = 0; c < ALL_EVENT_CLASSES.length; c += 1) node.classList.remove(ALL_EVENT_CLASSES[c]);
      for (var v = 0; v < EVENT_VARS.length; v += 1) node.style.removeProperty(EVENT_VARS[v]);
      node.removeAttribute('data-pf-event-animation-active');
      continue;
    }
    node.classList.add('pf-event-active');
    for (var k = 0; k < classes.length; k += 1) node.classList.add(classes[k]);
    node.style.setProperty('--pf-event-duration', effect.duration_ms + 'ms');
    node.style.setProperty('--pf-event-color', effect.color);
    node.style.setProperty('--pf-event-secondary-color', effect.secondary_color);
    node.style.setProperty('--pf-event-intensity', String(effect.intensity));
    node.style.setProperty('--pf-event-level', String(levelValue == null ? effect.level : levelValue));
    node.style.setProperty('--pf-event-opacity', String(effect.opacity));
    node.setAttribute('data-pf-event-animation-active', animation.animation_id);
  }
}

function evaluateAnimations(runtime) {
  for (var i = 0; i < runtime.plant.animations.length; i += 1) {
    var animation = runtime.plant.animations[i];
    if (!animation.enabled || (animation.view_id && animation.view_id !== runtime.viewId)) continue;
    var trigger = animation.trigger;
    var active = false;
    var level = null;
    if (trigger.type === 'signal') {
      var value = signalValue(runtime, trigger.source);
      if (value !== undefined) {
        active = compare(trigger.operator, value, trigger.value);
        if (animation.effect.preset === 'level') level = normalizedLevel(runtime, trigger.source, value, animation.effect.level);
      }
    } else if (trigger.type === 'alarm') {
      var states = runtime.alarmStates || {};
      if (trigger.alarm_id) active = !!(states[trigger.alarm_id] && states[trigger.alarm_id].active);
      else active = Object.keys(states).some(partial(alarmActive, states));
    } else {
      active = !!runtime.eventActive[animation.animation_id];
    }
    var previous = runtime.animationActive[animation.animation_id];
    if (previous !== active || (active && level !== null)) {
      activateAnimation(runtime, animation, active, level);
      runtime.animationActive[animation.animation_id] = active;
    }
  }
}

function alarmActive(states, id) { return !!states[id].active; }

/** AFC extension: the level preset follows the signal value when its range is known. */
function normalizedLevel(runtime, source, value, fallback) {
  var registerId = registerIdOf(runtime, source);
  var entity = registerId ? storeGet(runtime.store, registerId) : null;
  var n = toNumber(value);
  if (n === null) return fallback;
  var meta = entity && entity.meta ? entity.meta : {};
  var low = toNumber(meta.eng_min); var high = toNumber(meta.eng_max);
  if (low === null || high === null || high === low) {
    if (n >= 0 && n <= 1) return n;
    if (n >= 0 && n <= 100) return n / 100;
    return fallback;
  }
  return Math.max(0, Math.min(1, (n - low) / (high - low)));
}

/** Dispatch a named event (interaction:click, custom events) to event/interaction triggered animations. */
export function dispatchEvent(runtime, name, detail) {
  var info = detail || {};
  for (var i = 0; i < runtime.plant.animations.length; i += 1) {
    var animation = runtime.plant.animations[i];
    var trigger = animation.trigger;
    if (trigger.type !== 'event' && trigger.type !== 'interaction') continue;
    var eventName = trigger.event_name || trigger.type;
    var matches = name === eventName || name === trigger.type + ':' + eventName || name === trigger.type;
    if (!matches) continue;
    if (info.element_id && info.element_id !== animation.target.element_id) continue;
    var active = info.active !== false;
    runtime.eventActive[animation.animation_id] = active;
    if (active && trigger.mode === 'pulse') {
      if (runtime.pulseTimers[animation.animation_id]) clearTimeout(runtime.pulseTimers[animation.animation_id]);
      runtime.pulseTimers[animation.animation_id] = setTimeout(partial(clearPulse, runtime, animation.animation_id), trigger.hold_ms);
    }
  }
  evaluateAnimations(runtime);
}

function clearPulse(runtime, animationId) {
  runtime.eventActive[animationId] = false;
  evaluateAnimations(runtime);
}

function updateElementQuality(runtime, entity) {
  var elements = runtime.elementsByRegister[entity.id] || [];
  for (var i = 0; i < elements.length; i += 1) {
    var node = runtime.svg.getElementById(elements[i]);
    if (!node) continue;
    var quality = entity.value ? entity.value.quality : 'unknown';
    node.setAttribute('data-afc-quality', quality || 'unknown');
    var state = entity.kind === 'actuator' ? (toNumber(entity.value && entity.value.value) > 0.5 ? 'running' : 'ready') : (quality === 'unavailable' ? 'warning' : 'ready');
    node.setAttribute('data-runtime-state', state);
  }
}

// =============================================================================
// INTERACTIONS
// =============================================================================

function onWidgetClick(runtime, binding, event) {
  event.stopPropagation();
  selectElement(runtime, binding.element_id);
  var widget = runtime.widgetById[binding.widget_id] || { type: 'text', config: {} };
  var interaction = binding.interaction;
  var registerId = registerIdOf(runtime, binding.source);
  if (!interaction && widget.type === 'toggle' && registerId && registerId.indexOf('actuator:') === 0) {
    interaction = { op: 'actuator.write', mode: 'toggle', identity: { register_id: registerId } };
  }
  if (!interaction && widget.type === 'slider' && registerId && registerId.indexOf('actuator:') === 0) {
    interaction = { op: 'actuator.write', mode: 'set_value', identity: { register_id: registerId } };
  }
  dispatchEvent(runtime, 'interaction:' + (widget.type === 'toggle' ? 'toggle' : 'click'), { element_id: binding.element_id, binding_id: binding.binding_id, widget_id: binding.widget_id, active: true });
  if (!interaction || !runtime.hooks.onInteraction) return;
  runtime.hooks.onInteraction({ binding: binding, widget: widget, interaction: interaction, registerId: registerId, node: event.currentTarget, currentValue: binding.source ? signalValue(runtime, binding.source) : undefined });
}

function onDisplayWidgetClick(runtime, binding, event) {
  event.stopPropagation();
  selectElement(runtime, binding.element_id);
}

function triggerInteractiveElement(runtime, node) {
  if (!runtime.hooks.onSvgAction) return;
  var payload = {};
  try { payload = JSON.parse(node.getAttribute('data-afc-payload') || '{}'); } catch (error) { payload = {}; }
  runtime.hooks.onSvgAction({ element_id: node.id || node.getAttribute('data-element-id'), action: node.getAttribute('data-afc-action'), payload: payload, node: node });
}

// =============================================================================
// RUNTIME LIFECYCLE
// =============================================================================

function onStoreBatch(runtime, batch) {
  var touched = false;
  for (var i = 0; i < batch.entities.length; i += 1) {
    var entity = batch.entities[i];
    if (!entity) continue;
    var bindings = runtime.bindingsByRegister[entity.id];
    if (bindings) { touched = true; for (var j = 0; j < bindings.length; j += 1) updateWidgetValue(runtime, runtime.bindingById[bindings[j]]); }
    if (runtime.elementsByRegister[entity.id]) { touched = true; updateElementQuality(runtime, entity); }
    if (runtime.watchedRegisters[entity.id]) touched = true;
  }
  if (touched || batch.type === 'snapshot') {
    evaluateStyles(runtime);
    evaluateAnimations(runtime);
    if (runtime.hooks.onSignals) runtime.hooks.onSignals();
  }
}

function indexPlant(runtime) {
  var plant = runtime.plant;
  runtime.widgetById = {};
  for (var i = 0; i < plant.widgets.length; i += 1) runtime.widgetById[plant.widgets[i].widget_id] = plant.widgets[i];
  runtime.bindingById = {};
  runtime.bindingsByRegister = {};
  runtime.elementsByRegister = {};
  runtime.watchedRegisters = {};
  for (var j = 0; j < plant.bindings.length; j += 1) {
    var binding = plant.bindings[j];
    if (binding.view_id && binding.view_id !== runtime.viewId) continue;
    runtime.bindingById[binding.binding_id] = binding;
    var registerId = registerIdOf(runtime, binding.source);
    if (registerId) {
      (runtime.bindingsByRegister[registerId] || (runtime.bindingsByRegister[registerId] = [])).push(binding.binding_id);
      (runtime.elementsByRegister[registerId] || (runtime.elementsByRegister[registerId] = [])).push(binding.element_id);
    }
  }
  var elementIds = Object.keys(plant.element_map || {});
  for (var k = 0; k < elementIds.length; k += 1) {
    var signals = (plant.element_map[elementIds[k]] || {}).signals || [];
    for (var m = 0; m < signals.length; m += 1) {
      var list = runtime.elementsByRegister[signals[m]] || (runtime.elementsByRegister[signals[m]] = []);
      if (list.indexOf(elementIds[k]) < 0) list.push(elementIds[k]);
    }
  }
  var watch = [].concat(plant.styles.map(styleSource), plant.alarms.map(alarmSource), plant.animations.map(animationSource));
  for (var n = 0; n < watch.length; n += 1) {
    var id = watch[n] ? registerIdOf(runtime, watch[n]) : null;
    if (id) runtime.watchedRegisters[id] = true;
  }
}

function styleSource(style) { return style.when ? style.when.source : null; }
function alarmSource(alarm) { return alarm.condition ? alarm.condition.source : (alarm.source || null); }
function animationSource(animation) { return animation.trigger ? animation.trigger.source : null; }

/** Mount a plant into a stage element. hooks: {onSelect, onInteraction, onSvgAction, onSignals} */
export function mountPlant(stage, plant, store, hooks) {
  var host = stage.querySelector('.svg-host');
  var overlay = stage.querySelector('.overlay');
  clear(host); clear(overlay);
  var svg = parseSvg(plant.svg.text || '');
  if (!svg) {
    host.appendChild(el('div', { class: 'empty', text: t('plant.svg_invalid') }));
    return null;
  }
  svg.removeAttribute('width'); svg.removeAttribute('height');
  svg.setAttribute('preserveAspectRatio', 'xMidYMid meet');
  host.appendChild(svg);
  var runtime = {
    stage: stage, host: host, overlay: overlay, svg: svg, plant: plant, store: store, hooks: hooks || {},
    viewId: plant.active_view_id || 'main', locale: currentLocale(),
    widgetNodes: {}, widgetById: {}, bindingById: {}, bindingsByRegister: {}, elementsByRegister: {}, watchedRegisters: {},
    managedWidget: {}, managedSvg: {}, managedAlarmWidget: {}, managedAlarmSvg: {}, alarmElements: {},
    alarmStates: {}, animationActive: {}, eventActive: {}, pulseTimers: {}, selected: null, drag: null,
    view: null, homeView: null, unsubscribe: null, observer: null
  };
  runtime.scheduleLayout = frameScheduler(partial(layoutWidgets, runtime));
  indexPlant(runtime);
  var ids = Object.keys(runtime.bindingById);
  for (var i = 0; i < ids.length; i += 1) {
    var node = createWidgetNode(runtime, runtime.bindingById[ids[i]]);
    runtime.widgetNodes[ids[i]] = node;
    overlay.appendChild(node);
    updateWidgetValue(runtime, runtime.bindingById[ids[i]]);
  }
  fitViewBox(runtime);
  evaluateStyles(runtime);
  evaluateAnimations(runtime);
  var registerIds = Object.keys(runtime.elementsByRegister);
  for (var r = 0; r < registerIds.length; r += 1) {
    var entity = storeGet(store, registerIds[r]);
    if (entity) updateElementQuality(runtime, entity);
  }
  runtime.unsubscribe = storeSubscribe(store, 'any', partial(onStoreBatch, runtime));
  runtime.observer = new ResizeObserver(runtime.scheduleLayout);
  runtime.observer.observe(stage);
  host.addEventListener('wheel', partial(onWheel, runtime), { passive: false });
  host.addEventListener('pointerdown', partial(onPointerDown, runtime));
  host.addEventListener('pointermove', partial(onPointerMove, runtime));
  host.addEventListener('pointerup', partial(onPointerUp, runtime));
  host.addEventListener('pointercancel', partial(onPointerUp, runtime));
  setTimeout(runtime.scheduleLayout, 50);
  return runtime;
}

export function unmountPlant(runtime) {
  if (!runtime) return;
  if (runtime.unsubscribe) runtime.unsubscribe();
  if (runtime.observer) runtime.observer.disconnect();
  var timers = Object.keys(runtime.pulseTimers);
  for (var i = 0; i < timers.length; i += 1) clearTimeout(runtime.pulseTimers[timers[i]]);
  clear(runtime.host); clear(runtime.overlay);
}

export function setBackground(runtime, mode) {
  runtime.stage.setAttribute('data-background', mode || 'auto');
}
