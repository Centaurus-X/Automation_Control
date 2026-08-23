/* theme.js - light / dark / dark-contrast themes, font scale, motion preference */
'use strict';

import { storageGet, storageSet } from './util.js';

export var THEMES = ['light', 'dark', 'dark-contrast'];

export function applyTheme(theme) {
  var value = THEMES.indexOf(theme) >= 0 ? theme : 'dark';
  document.documentElement.setAttribute('data-theme', value);
  storageSet('afc.theme', value);
  var meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute('content', value === 'light' ? '#ffffff' : (value === 'dark' ? '#161d28' : '#000000'));
  return value;
}

export function currentTheme() {
  return document.documentElement.getAttribute('data-theme') || 'dark';
}

export function initialTheme(serverDefault) {
  var stored = storageGet('afc.theme', null);
  if (stored && THEMES.indexOf(stored) >= 0) return stored;
  if (serverDefault && THEMES.indexOf(serverDefault) >= 0) return serverDefault;
  return window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
}

export function cycleTheme() {
  var index = THEMES.indexOf(currentTheme());
  return applyTheme(THEMES[(index + 1) % THEMES.length]);
}

export function applyFontScale(scale) {
  var value = ['normal', 'large', 'xlarge'].indexOf(scale) >= 0 ? scale : 'normal';
  if (value === 'normal') document.documentElement.removeAttribute('data-font-scale');
  else document.documentElement.setAttribute('data-font-scale', value);
  storageSet('afc.fontScale', value);
  return value;
}

export function applyMotion(reduced) {
  if (reduced) document.documentElement.setAttribute('data-motion', 'reduced');
  else document.documentElement.removeAttribute('data-motion');
  storageSet('afc.reducedMotion', !!reduced);
  return !!reduced;
}

export function restorePreferences() {
  applyFontScale(storageGet('afc.fontScale', 'normal'));
  applyMotion(storageGet('afc.reducedMotion', false));
}
