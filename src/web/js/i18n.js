/* i18n.js - language registry, dictionary loading, DOM application.
 * Adding a language = drop src/web/i18n/<code>.json and add it to LANGUAGES (or let the server list it). */
'use strict';

import { partial, qsa, storageGet, storageSet } from './util.js';

export var LANGUAGES = [
  { code: 'de', label: 'Deutsch', locale: 'de-DE' },
  { code: 'en', label: 'English', locale: 'en-GB' },
  { code: 'fr', label: 'Français', locale: 'fr-FR' },
  { code: 'es', label: 'Español', locale: 'es-ES' },
  { code: 'ja', label: '日本語', locale: 'ja-JP' }
];

var state = { code: 'en', dictionaries: {}, fallback: {}, listeners: [] };

export function currentLanguage() { return state.code; }

export function currentLocale() {
  for (var i = 0; i < LANGUAGES.length; i += 1) if (LANGUAGES[i].code === state.code) return LANGUAGES[i].locale;
  return undefined;
}

export function registerLanguages(codes) {
  for (var i = 0; i < codes.length; i += 1) {
    var known = false;
    for (var j = 0; j < LANGUAGES.length; j += 1) if (LANGUAGES[j].code === codes[i]) known = true;
    if (!known) LANGUAGES.push({ code: codes[i], label: codes[i].toUpperCase(), locale: codes[i] });
  }
}

function fetchDictionary(code) {
  return fetch('/i18n/' + encodeURIComponent(code) + '.json', { cache: 'no-cache' }).then(parseJson).catch(partial(emptyDictionary, code));
}

function parseJson(response) {
  if (!response.ok) throw new Error('HTTP ' + response.status);
  return response.json();
}

function emptyDictionary(code, error) {
  console.warn('language ' + code + ' could not be loaded', error);
  return {};
}

export function loadLanguage(code) {
  var target = code || 'en';
  var promises = [fetchDictionary(target)];
  if (!state.fallback.__loaded) promises.push(fetchDictionary('en'));
  return Promise.all(promises).then(partial(installDictionaries, target));
}

function installDictionaries(target, results) {
  state.dictionaries[target] = results[0] || {};
  if (results.length > 1) { state.fallback = results[1] || {}; state.fallback.__loaded = true; }
  state.code = target;
  storageSet('afc.language', target);
  document.documentElement.setAttribute('lang', target);
  applyTranslations(document);
  for (var i = 0; i < state.listeners.length; i += 1) {
    try { state.listeners[i](target); } catch (error) { console.error(error); }
  }
  return target;
}

export function onLanguageChange(listener) {
  state.listeners.push(listener);
  return partial(removeListener, listener);
}

function removeListener(listener) {
  var index = state.listeners.indexOf(listener);
  if (index >= 0) state.listeners.splice(index, 1);
}

/** Translate key with {placeholders}; falls back to English, then to the key itself. */
export function t(key, params) {
  var dictionary = state.dictionaries[state.code] || {};
  var text = dictionary[key];
  if (text === undefined) text = state.fallback[key];
  if (text === undefined) text = key;
  if (params) {
    var names = Object.keys(params);
    for (var i = 0; i < names.length; i += 1) {
      text = text.split('{' + names[i] + '}').join(String(params[names[i]]));
    }
  }
  return text;
}

/** Apply data-i18n / data-i18n-title / data-i18n-placeholder attributes under root. */
export function applyTranslations(root) {
  var nodes = qsa('[data-i18n]', root);
  for (var i = 0; i < nodes.length; i += 1) nodes[i].textContent = t(nodes[i].getAttribute('data-i18n'));
  var titles = qsa('[data-i18n-title]', root);
  for (var j = 0; j < titles.length; j += 1) titles[j].setAttribute('title', t(titles[j].getAttribute('data-i18n-title')));
  var labels = qsa('[data-i18n-aria]', root);
  for (var k = 0; k < labels.length; k += 1) labels[k].setAttribute('aria-label', t(labels[k].getAttribute('data-i18n-aria')));
  var placeholders = qsa('[data-i18n-placeholder]', root);
  for (var m = 0; m < placeholders.length; m += 1) placeholders[m].setAttribute('placeholder', t(placeholders[m].getAttribute('data-i18n-placeholder')));
}

export function initialLanguage(serverDefault) {
  var stored = storageGet('afc.language', null);
  if (stored) return stored;
  var browser = (navigator.language || 'en').slice(0, 2).toLowerCase();
  for (var i = 0; i < LANGUAGES.length; i += 1) if (LANGUAGES[i].code === browser) return browser;
  return serverDefault || 'en';
}
