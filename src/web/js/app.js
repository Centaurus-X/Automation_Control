/* app.js - bootstrap, shell wiring, plant loading, shared services (toasts, confirm, settings) */
'use strict';

import { el, clear, partial, qs, storageGet, storageSet, formatTime, formatNumber } from './util.js';
import { createBus, busOn, busEmit } from './bus.js';
import { createStore, storeSubscribe, storeList } from './store.js';
import { createClient, clientConnect, clientCommand, clientStatus } from './ws_client.js';
import { LANGUAGES, registerLanguages, loadLanguage, initialLanguage, t, currentLanguage, currentLocale, applyTranslations, onLanguageChange } from './i18n.js';
import { applyTheme, initialTheme, cycleTheme, restorePreferences, currentTheme } from './theme.js';
import { createAlarmEngine, alarmEngineSetPlants, alarmSummary } from './alarms.js';
import { createViewRegistry, registerView, renderNav, installRouter, navigate, updateNavBadge, refreshActive } from './views.js';
import { dashboardView } from './view_dashboard.js';
import { plantView } from './view_plant.js';
import { controlsView } from './view_controls.js';
import { trendsView } from './view_trends.js';
import { alarmsView } from './view_alarms.js';
import { operationsView } from './view_operations.js';
import { systemView } from './view_system.js';
import { metricsView } from './view_metrics.js';
import { diagnosticsView } from './view_diagnostics.js';
import { settingsView } from './view_settings.js';

var DEFAULT_SETTINGS = { confirmWrites: true, chartWindow: 300, decimals: 2, sound: false, defaultPlant: null, showRaw: false, autoFit: true, dashboardSpark: true };

var app = {
  config: null, store: null, bus: null, client: null, registry: null, alarms: null,
  plants: {}, plantList: [], activePlantId: null, settings: Object.assign({}, DEFAULT_SETTINGS, storageGet('afc.settings', {})),
  clockHandle: null, ready: false
};

// =============================================================================
// SHARED SERVICES
// =============================================================================

export function showToast(kind, text, timeoutMs) {
  var root = qs('#toasts');
  var toast = el('div', { class: 'toast ' + (kind || 'info'), attrs: { role: kind === 'alarm' ? 'alert' : 'status' } }, [
    el('span', { text: text }), el('button', { class: 'close', type: 'button', text: '×', attrs: { 'aria-label': t('a11y.close') } })
  ]);
  toast.querySelector('.close').addEventListener('click', partial(removeNode, toast));
  root.appendChild(toast);
  setTimeout(partial(removeNode, toast), timeoutMs || (kind === 'alarm' ? 8000 : 4500));
  while (root.children.length > 6) root.removeChild(root.firstChild);
}

function removeNode(node) { if (node.parentNode) node.parentNode.removeChild(node); }

export function confirmDialog(message, options) {
  var opts = options || {};
  if (opts.skip === true) return Promise.resolve(true);
  return new Promise(partial(openConfirm, message, opts));
}

function openConfirm(message, opts, resolve) {
  var root = qs('#modal-root');
  var backdrop = el('div', { class: 'modal-backdrop', attrs: { role: 'presentation' } });
  var okButton = el('button', { class: 'btn primary', type: 'button', text: opts.okText || t('dialog.confirm') });
  var cancelButton = el('button', { class: 'btn', type: 'button', text: t('dialog.cancel') });
  var modal = el('div', { class: 'modal', attrs: { role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'modal-title' } }, [
    el('h2', { id: 'modal-title', text: opts.title || t('dialog.title') }), el('p', { text: message }),
    el('div', { class: 'actions' }, [cancelButton, okButton])
  ]);
  backdrop.appendChild(modal);
  root.appendChild(backdrop);
  var previous = document.activeElement;
  function close(result) { root.removeChild(backdrop); document.removeEventListener('keydown', onKey); if (previous && previous.focus) previous.focus(); resolve(result); }
  function onKey(event) { if (event.key === 'Escape') close(false); if (event.key === 'Enter') close(true); }
  okButton.addEventListener('click', partial(close, true));
  cancelButton.addEventListener('click', partial(close, false));
  backdrop.addEventListener('click', partial(onBackdropClick, backdrop, close));
  document.addEventListener('keydown', onKey);
  okButton.focus();
}

function onBackdropClick(backdrop, close, event) { if (event.target === backdrop) close(false); }

export function saveSettings(patch) {
  Object.assign(app.settings, patch || {});
  storageSet('afc.settings', app.settings);
  busEmit(app.bus, 'settings.changed', app.settings);
  return app.settings;
}

function confirmWrites(message) {
  return confirmDialog(message, { skip: !app.settings.confirmWrites });
}

// =============================================================================
// PLANTS
// =============================================================================

function loadPlant(plantId) {
  if (app.plants[plantId]) return Promise.resolve(app.plants[plantId]);
  return clientCommand(app.client, 'plant.get', { plant_id: plantId }, { timeout_ms: 20000 }).then(partial(storePlant, plantId));
}

function storePlant(plantId, reply) {
  var plant = reply.result && reply.result.plant;
  if (!plant) throw new Error('plant.get returned no plant');
  app.plants[plantId] = plant;
  alarmEngineSetPlants(app.alarms, Object.keys(app.plants).map(partial(lookupPlant)));
  return plant;
}

function lookupPlant(id) { return app.plants[id]; }

export function activePlant() { return app.activePlantId ? app.plants[app.activePlantId] : null; }

export function setActivePlant(plantId) {
  if (!plantId) return Promise.resolve(null);
  return loadPlant(plantId).then(partial(activatePlant, plantId)).catch(partial(onPlantError, plantId));
}

function activatePlant(plantId, plant) {
  app.activePlantId = plantId;
  saveSettings({ defaultPlant: plantId });
  var select = qs('#plant-select');
  if (select && select.value !== plantId) select.value = plantId;
  busEmit(app.bus, 'plant.changed', plant);
  return plant;
}

function onPlantError(plantId, error) {
  showToast('alarm', t('plant.load_failed', { id: plantId, message: error.message || error.code || '' }));
  return null;
}

function fillPlantSelect(plants) {
  var select = qs('#plant-select');
  clear(select);
  for (var i = 0; i < plants.length; i += 1) {
    select.appendChild(el('option', { value: plants[i].plant_id, text: plants[i].name + (plants[i].enabled === false ? ' (off)' : '') }));
  }
}

function onPlantSelect(event) { setActivePlant(event.target.value); }

function onWelcome(frame) {
  app.plantList = frame.plants || [];
  fillPlantSelect(app.plantList);
  var preferred = app.settings.defaultPlant;
  var candidate = null;
  for (var i = 0; i < app.plantList.length; i += 1) {
    if (app.plantList[i].plant_id === preferred) candidate = preferred;
  }
  if (!candidate && app.plantList.length) {
    for (var j = 0; j < app.plantList.length; j += 1) if (app.plantList[j].default) candidate = app.plantList[j].plant_id;
    if (!candidate) candidate = app.plantList[0].plant_id;
  }
  var loads = [];
  for (var k = 0; k < app.plantList.length; k += 1) loads.push(loadPlant(app.plantList[k].plant_id).catch(partial(onPlantError, app.plantList[k].plant_id)));
  Promise.all(loads).then(partial(finishWelcome, candidate, frame));
}

function finishWelcome(candidate, frame) {
  if (candidate) setActivePlant(candidate);
  qs('#status-instance').textContent = frame.server.instance_id + ' · ' + frame.server.upstream_mode + (frame.server.cluster && frame.server.cluster.role ? ' · ' + frame.server.cluster.role : '');
  if (frame.read_only) showToast('warn', t('app.read_only'));
  app.ready = true;
  busEmit(app.bus, 'app.ready', app);
  refreshActive(app.registry);
}

// =============================================================================
// HEADER / STATUS WIRING
// =============================================================================

function onWsState(info) {
  var dot = qs('#conn-dot'); var text = qs('#conn-text');
  var state = info.state;
  var cls = state === 'ready' ? 'ok' : (state === 'open' || state === 'connecting' ? 'warn' : 'alarm');
  dot.className = 'dot ' + cls + (state === 'connecting' || state === 'reconnecting' ? ' pulse' : '');
  text.textContent = t('conn.' + state) === 'conn.' + state ? state : t('conn.' + state);
  if (state === 'ready') showToast('ok', t('conn.connected_toast'), 2500);
  if (state === 'reconnecting') qs('#status-left').textContent = t('conn.reconnecting_in', { s: Math.round((info.detail && info.detail.delay_ms || 0) / 1000) });
}

function onUpstreamEntity() {
  var list = storeList(app.store, 'upstream');
  var dot = qs('#upstream-dot'); var text = qs('#upstream-text');
  if (!list.length) { dot.className = 'dot'; text.textContent = '--'; return; }
  var value = list[0].value || {};
  var state = value.state || 'unknown';
  dot.className = 'dot ' + (state === 'connected' ? 'ok' : (state === 'connecting' ? 'warn pulse' : 'alarm'));
  text.textContent = (value.mode || value.name || '') + ' · ' + (t('upstream.' + state) === 'upstream.' + state ? state : t('upstream.' + state));
}

function onAlarmsChanged() {
  var summary = alarmSummary(app.alarms);
  var badge = qs('#alarm-badge');
  badge.textContent = String(summary.active);
  badge.classList.toggle('hidden', !summary.active);
  badge.className = 'badge count' + (summary.active ? '' : ' hidden') + (summary.highest === 'critical' ? ' critical' : '');
  updateNavBadge(app.registry, 'alarms', summary.unacked);
  var button = qs('#alarm-button');
  button.classList.toggle('alarm-red', summary.highest === 'critical' && summary.unacked > 0);
}

function onAlarmToastChanged(payload) {
  for (var i = 0; i < payload.changed.length; i += 1) {
    var state = payload.changed[i];
    if (state.active) {
      showToast(state.severity === 'critical' ? 'alarm' : (state.severity === 'warn' ? 'warn' : 'info'), t('alarm.raised', { message: state.message }));
      if (app.settings.sound && state.severity !== 'info') beep(state.severity === 'critical' ? 880 : 660);
    }
  }
}

function beep(frequency) {
  try {
    var ctx = new (window.AudioContext || window.webkitAudioContext)();
    var osc = ctx.createOscillator(); var gain = ctx.createGain();
    osc.frequency.value = frequency; osc.connect(gain); gain.connect(ctx.destination); gain.gain.value = 0.05;
    osc.start(); setTimeout(partial(stopBeep, osc, ctx), 180);
  } catch (error) { /* audio not available */ }
}

function stopBeep(osc, ctx) { osc.stop(); ctx.close(); }

function tickClock() {
  qs('#clock').textContent = formatTime(Date.now() / 1000, currentLocale());
  var status = clientStatus(app.client);
  qs('#status-seq').textContent = 'seq ' + app.store.seq;
  var rtt = status.statistics.roundtrip_ms;
  qs('#status-latency').textContent = rtt == null ? '--' : 'rtt ' + formatNumber(rtt, 0) + ' ms';
  if (app.ready && status.state === 'ready') {
    var sensors = storeList(app.store, 'sensor').length; var actuators = storeList(app.store, 'actuator').length;
    qs('#status-left').textContent = t('status.summary', { sensors: sensors, actuators: actuators, frames: status.statistics.frames_in, updates: status.statistics.updates });
  }
}

function onToast(payload) { showToast(payload.kind, payload.text, payload.timeout); }

function onNavToggle() {
  var appNode = qs('#app');
  var collapsed = appNode.getAttribute('data-nav') === 'collapsed';
  appNode.setAttribute('data-nav', collapsed ? 'expanded' : 'collapsed');
  storageSet('afc.nav', collapsed ? 'expanded' : 'collapsed');
}

function onThemeButton() {
  var theme = cycleTheme();
  showToast('info', t('settings.theme') + ': ' + t('theme.' + theme), 1500);
  busEmit(app.bus, 'theme.changed', theme);
}

function fillLanguageSelect() {
  var select = qs('#lang-select');
  clear(select);
  for (var i = 0; i < LANGUAGES.length; i += 1) select.appendChild(el('option', { value: LANGUAGES[i].code, text: LANGUAGES[i].label }));
  select.value = currentLanguage();
}

function onLanguageSelect(event) {
  changeLanguage(event.target.value);
}

/** Single entry point for language switches (header select, settings view). */
export function changeLanguage(code) {
  if (!code || code === currentLanguage()) return Promise.resolve(currentLanguage());
  return loadLanguage(code).then(partial(afterLanguage));
}

function afterLanguage() {
  renderNav(app.registry, qs('#app-nav'));
  applyTranslations(document);
  fillPlantSelect(app.plantList);
  if (app.activePlantId) qs('#plant-select').value = app.activePlantId;
  var select = qs('#lang-select');
  if (select && select.value !== currentLanguage()) select.value = currentLanguage();
  onUpstreamEntity();
  busEmit(app.bus, 'language.changed', currentLanguage());
  refreshActive(app.registry);
  return currentLanguage();
}

function onKeyboard(event) {
  if (!event.altKey || event.ctrlKey || event.metaKey) return;
  var index = parseInt(event.key, 10);
  if (!Number.isNaN(index) && index >= 1 && index <= app.registry.views.length) {
    event.preventDefault();
    navigate(app.registry, app.registry.views[index - 1].id);
  }
}

// =============================================================================
// BOOTSTRAP
// =============================================================================

function registerViews() {
  var registry = createViewRegistry();
  registerView(registry, dashboardView);
  registerView(registry, plantView);
  registerView(registry, controlsView);
  registerView(registry, trendsView);
  registerView(registry, alarmsView);
  registerView(registry, operationsView);
  registerView(registry, systemView);
  registerView(registry, metricsView);
  registerView(registry, diagnosticsView);
  registerView(registry, settingsView);
  return registry;
}

function start(config) {
  app.config = config;
  registerLanguages(config.languages || []);
  restorePreferences();
  applyTheme(initialTheme(config.default_theme));
  app.store = createStore({ historyCap: 7200 });
  app.bus = createBus();
  var token = storageGet('afc.token', '') || new URLSearchParams(window.location.search).get('token') || '';
  if (token) storageSet('afc.token', token);
  app.client = createClient({ url: config.ws_url, token: token, store: app.store, bus: app.bus, filters: [] });
  app.alarms = createAlarmEngine(app.store, app.client, app.bus);
  app.registry = registerViews();
  var context = { app: app, store: app.store, bus: app.bus, client: app.client, alarms: app.alarms, settings: app.settings,
                  confirm: confirmWrites, toast: showToast, activePlant: activePlant, setActivePlant: setActivePlant, registry: app.registry, config: config,
                  saveSettings: saveSettings, setLanguage: changeLanguage };
  if (diagnosticsView.install) diagnosticsView.install(app.bus);
  return loadLanguage(initialLanguage(config.default_language)).then(partial(finishStart, context));
}

function finishStart(context) {
  fillLanguageSelect();
  renderNav(app.registry, qs('#app-nav'));
  installRouter(app.registry, qs('#app-main'), context);
  applyTranslations(document);
  qs('#app').setAttribute('data-nav', storageGet('afc.nav', 'expanded'));
  qs('#nav-toggle').addEventListener('click', onNavToggle);
  qs('#theme-button').addEventListener('click', onThemeButton);
  qs('#lang-select').addEventListener('change', onLanguageSelect);
  qs('#plant-select').addEventListener('change', onPlantSelect);
  qs('#alarm-button').addEventListener('click', partial(navigate, app.registry, 'alarms'));
  document.addEventListener('keydown', onKeyboard);
  busOn(app.bus, 'ws.welcome', onWelcome);
  busOn(app.bus, 'ws.state', onWsState);
  busOn(app.bus, 'toast', onToast);
  busOn(app.bus, 'alarms.changed', onAlarmsChanged);
  busOn(app.bus, 'alarms.changed', onAlarmToastChanged);
  busOn(app.bus, 'alarms.evaluated', onAlarmsChanged);
  busOn(app.bus, 'ws.error', onWsError);
  storeSubscribe(app.store, { kind: 'upstream' }, onUpstreamEntity);
  onLanguageChange(partial(noop));
  app.clockHandle = setInterval(tickClock, 1000);
  tickClock();
  clientConnect(app.client);
  window.afc = { app: app, store: app.store, client: app.client, bus: app.bus, t: t, theme: currentTheme };
}

function onWsError(frame) {
  showToast('warn', (frame.code || 'error') + (frame.message ? ': ' + frame.message : ''));
}

function noop() { return null; }

function bootstrapFailed(error) {
  document.body.innerHTML = '<div class="empty" style="margin:40px">Automation Frontend Control could not bootstrap: ' + String(error) + '</div>';
}

fetch('/api/v1/bootstrap', { cache: 'no-store' }).then(parseBootstrap).then(start).catch(bootstrapFailed);

function parseBootstrap(response) {
  if (!response.ok) throw new Error('bootstrap HTTP ' + response.status);
  return response.json();
}
