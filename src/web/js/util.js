/* util.js - functional helpers: partial application, DOM construction, formatting.
 * Project rules: no classes, no arrow functions, no method shorthand; comments in English. */
'use strict';

/** Bind leading arguments to a function (functools.partial equivalent). */
export function partial(fn) {
  var bound = Array.prototype.slice.call(arguments, 1);
  return function partialApplied() {
    return fn.apply(this, bound.concat(Array.prototype.slice.call(arguments)));
  };
}

/** Create a DOM element: el('div', {class:'x', text:'..', attrs:{}, on:{click:fn}}, children) */
export function el(tag, options, children) {
  var node = document.createElement(tag);
  var opts = options || {};
  var keys = Object.keys(opts);
  for (var i = 0; i < keys.length; i += 1) {
    var key = keys[i];
    var value = opts[key];
    if (key === 'class' || key === 'className') {
      if (value) node.className = value;
    } else if (key === 'text') {
      node.textContent = value == null ? '' : String(value);
    } else if (key === 'html') {
      node.innerHTML = value == null ? '' : String(value);
    } else if (key === 'attrs' && value) {
      var names = Object.keys(value);
      for (var j = 0; j < names.length; j += 1) {
        if (value[names[j]] !== null && value[names[j]] !== undefined) node.setAttribute(names[j], String(value[names[j]]));
      }
    } else if (key === 'data' && value) {
      var dataKeys = Object.keys(value);
      for (var k = 0; k < dataKeys.length; k += 1) node.dataset[dataKeys[k]] = String(value[dataKeys[k]]);
    } else if (key === 'on' && value) {
      var events = Object.keys(value);
      for (var m = 0; m < events.length; m += 1) node.addEventListener(events[m], value[events[m]]);
    } else if (key === 'style' && value && typeof value === 'object') {
      Object.assign(node.style, value);
    } else if (key === 'title' || key === 'id' || key === 'type' || key === 'value' || key === 'placeholder' || key === 'href' || key === 'role' || key === 'tabIndex' || key === 'disabled' || key === 'checked' || key === 'min' || key === 'max' || key === 'step' || key === 'name' || key === 'for') {
      if (key === 'for') node.htmlFor = value;
      else node[key] = value;
    }
  }
  appendChildren(node, children);
  return node;
}

export function appendChildren(node, children) {
  if (children == null) return node;
  var list = Array.isArray(children) ? children : [children];
  for (var i = 0; i < list.length; i += 1) {
    var child = list[i];
    if (child == null || child === false) continue;
    if (typeof child === 'string' || typeof child === 'number') node.appendChild(document.createTextNode(String(child)));
    else if (Array.isArray(child)) appendChildren(node, child);
    else node.appendChild(child);
  }
  return node;
}

export function clear(node) {
  while (node && node.firstChild) node.removeChild(node.firstChild);
  return node;
}

export function qs(selector, root) { return (root || document).querySelector(selector); }
export function qsa(selector, root) { return Array.prototype.slice.call((root || document).querySelectorAll(selector)); }

export function on(target, event, handler, options) {
  target.addEventListener(event, handler, options);
  return partial(off, target, event, handler, options);
}

export function off(target, event, handler, options) {
  target.removeEventListener(event, handler, options);
}

/** Inline SVG icon from the sprite in assets/icons.svg. */
export function icon(name, className) {
  var svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('class', 'ico ' + (className || ''));
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('focusable', 'false');
  var use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  use.setAttributeNS('http://www.w3.org/1999/xlink', 'xlink:href', '/assets/icons.svg#' + name);
  use.setAttribute('href', '/assets/icons.svg#' + name);
  svg.appendChild(use);
  return svg;
}

export function uid(prefix) {
  return (prefix || 'id') + '-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8);
}

export function clamp(value, low, high) {
  var n = Number(value);
  if (!Number.isFinite(n)) return low;
  return Math.min(high, Math.max(low, n));
}

export function toNumber(value, fallback) {
  if (value === null || value === undefined || value === '') return fallback === undefined ? null : fallback;
  if (typeof value === 'boolean') return value ? 1 : 0;
  var n = Number(value);
  return Number.isFinite(n) ? n : (fallback === undefined ? null : fallback);
}

export function formatNumber(value, decimals, locale) {
  var n = toNumber(value);
  if (n === null) return '--';
  var dec = decimals == null ? 2 : Math.max(0, Math.min(6, Number(decimals) || 0));
  try {
    return new Intl.NumberFormat(locale || undefined, { minimumFractionDigits: dec, maximumFractionDigits: dec }).format(n);
  } catch (error) {
    return n.toFixed(dec);
  }
}

export function formatValue(value, unit, decimals, locale) {
  if (value === null || value === undefined) return '--';
  if (typeof value === 'boolean') return value ? 'ON' : 'OFF';
  var text = typeof value === 'number' ? formatNumber(value, decimals, locale) : String(value);
  return unit ? text + ' ' + unit : text;
}

export function formatTime(ts, locale, withDate) {
  if (!ts) return '--';
  var date = new Date(Number(ts) * (Number(ts) < 1e12 ? 1000 : 1));
  try {
    var opts = { hour: '2-digit', minute: '2-digit', second: '2-digit' };
    if (withDate) { opts.year = 'numeric'; opts.month = '2-digit'; opts.day = '2-digit'; }
    return new Intl.DateTimeFormat(locale || undefined, opts).format(date);
  } catch (error) {
    return date.toLocaleTimeString();
  }
}

export function formatAge(ts, now) {
  if (!ts) return '--';
  var seconds = Math.max(0, ((now || Date.now() / 1000) - Number(ts)));
  if (seconds < 1) return '<1s';
  if (seconds < 60) return Math.round(seconds) + 's';
  if (seconds < 3600) return Math.round(seconds / 60) + 'min';
  if (seconds < 86400) return (seconds / 3600).toFixed(1) + 'h';
  return (seconds / 86400).toFixed(1) + 'd';
}

export function debounce(fn, waitMs) {
  var handle = null;
  return function debounced() {
    var args = arguments;
    var self = this;
    if (handle) clearTimeout(handle);
    handle = setTimeout(partial(invokeLater, fn, self, args), waitMs);
  };
}

function invokeLater(fn, self, args) { fn.apply(self, args); }

/** Schedule a function once per animation frame (coalescing repeated requests). */
export function frameScheduler(fn) {
  var pending = false;
  function run() { pending = false; fn(); }
  return function schedule() {
    if (pending) return;
    pending = true;
    window.requestAnimationFrame(run);
  };
}

export function deepClone(value) {
  if (value === null || value === undefined) return value;
  try { return JSON.parse(JSON.stringify(value)); } catch (error) { return value; }
}

export function escapeHtml(text) {
  return String(text == null ? '' : text).replace(/[&<>"']/g, replaceHtmlChar);
}

function replaceHtmlChar(ch) {
  return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
}

export function storageGet(key, fallback) {
  try {
    var raw = window.localStorage.getItem(key);
    return raw === null ? fallback : JSON.parse(raw);
  } catch (error) {
    return fallback;
  }
}

export function storageSet(key, value) {
  try { window.localStorage.setItem(key, JSON.stringify(value)); } catch (error) { /* storage unavailable */ }
}

export function keyOf(kind, key) { return kind + ':' + key; }

export function splitId(identifier) {
  var index = String(identifier).indexOf(':');
  return index < 0 ? [identifier, ''] : [identifier.slice(0, index), identifier.slice(index + 1)];
}

export function sortBy(list, keyFn) {
  return list.slice().sort(partial(compareByKey, keyFn));
}

function compareByKey(keyFn, a, b) {
  var ka = keyFn(a);
  var kb = keyFn(b);
  if (ka < kb) return -1;
  if (ka > kb) return 1;
  return 0;
}

export function groupBy(list, keyFn) {
  var groups = {};
  for (var i = 0; i < list.length; i += 1) {
    var key = String(keyFn(list[i]));
    if (!groups[key]) groups[key] = [];
    groups[key].push(list[i]);
  }
  return groups;
}

export function severityRank(severity) {
  var map = { critical: 3, alarm: 3, warn: 2, warning: 2, info: 1 };
  return map[String(severity || '').toLowerCase()] || 0;
}
