/* view_settings.js - central settings: appearance, operation, server/shared settings, infrastructure status, local data */
'use strict';

import { el, clear, partial, formatTime, formatAge, storageGet, storageSet, toNumber, clamp } from './util.js';
import { t, currentLocale, currentLanguage, LANGUAGES } from './i18n.js';
import { THEMES, applyTheme, currentTheme, applyFontScale, applyMotion } from './theme.js';
import { clientCommand } from './ws_client.js';
import { busOn, busEmit } from './bus.js';

var FONT_SCALES = ['normal', 'large', 'xlarge'];
var CHART_WINDOWS = [60, 300, 900, 3600];
var LOCAL_KEYS = ['afc.settings', 'afc.theme', 'afc.language', 'afc.fontScale', 'afc.reducedMotion', 'afc.nav', 'afc.trends', 'afc.trendWindow', 'afc.token'];

var state = { root: null, context: null, unsubscribe: [], status: null, shared: null, sharedText: '', sharedDirty: false, snapshot: null };

// =============================================================================
// PRIMITIVES
// =============================================================================

function switchRow(label, hint, checked, onChange) {
  var node = el('button', { class: 'switch', type: 'button', attrs: { role: 'switch', 'aria-checked': String(!!checked), 'aria-label': label } }, [
    el('span', { class: 'track' }, el('span', { class: 'knob' })), el('span', { class: 'switch-label', text: label })
  ]);
  node.addEventListener('click', partial(toggleSwitch, node, onChange));
  return el('div', { class: 'setting-row' }, [node, hint ? el('span', { class: 'xs muted', text: hint }) : null]);
}

function toggleSwitch(node, onChange) {
  var next = node.getAttribute('aria-checked') !== 'true';
  node.setAttribute('aria-checked', String(next));
  onChange(next);
}

function selectRow(label, hint, options, value, onChange) {
  var select = el('select', { class: 'select', attrs: { 'aria-label': label }, on: { change: partial(onSelectChange, onChange) } }, options.map(partial(optionNode)));
  select.value = String(value);
  return el('div', { class: 'field' }, [el('label', { text: label }), select, hint ? el('span', { class: 'hint', text: hint }) : null]);
}

function optionNode(option) { return el('option', { value: String(option.value), text: option.label }); }
function onSelectChange(onChange, event) { onChange(event.target.value); }

function numberRow(label, hint, value, min, max, step, onChange) {
  var input = el('input', { class: 'input', type: 'number', value: String(value), min: String(min), max: String(max), step: String(step), attrs: { 'aria-label': label }, on: { change: partial(onNumberChange, onChange, min, max) } });
  return el('div', { class: 'field' }, [el('label', { text: label }), input, hint ? el('span', { class: 'hint', text: hint }) : null]);
}

function onNumberChange(onChange, min, max, event) {
  var value = clamp(toNumber(event.target.value, min), min, max);
  event.target.value = String(value);
  onChange(value);
}

function section(title, hint, children) {
  return el('div', { class: 'card mb-3' }, [el('div', { class: 'card-header' }, [el('h3', { text: title }), hint ? el('span', { class: 'xs muted', text: hint }) : null]), el('div', { class: 'flex-col gap-3' }, children)]);
}

function kv(label, value, cls) { return [el('dt', { text: label }), el('dd', { class: cls || '', text: value })]; }

// =============================================================================
// APPEARANCE
// =============================================================================

function themeCard(context, theme) {
  var active = currentTheme() === theme;
  return el('button', { class: 'theme-card', type: 'button', attrs: { 'data-theme-preview': theme, 'aria-pressed': String(active) }, on: { click: partial(chooseTheme, context, theme) } }, [
    el('span', { class: 'theme-swatch', attrs: { 'aria-hidden': 'true' } }, [el('span', { class: 'sw-bg' }), el('span', { class: 'sw-surface' }), el('span', { class: 'sw-accent' }), el('span', { class: 'sw-text' })]),
    el('span', { class: 'small', text: t('theme.' + theme) })
  ]);
}

function chooseTheme(context, theme) {
  applyTheme(theme);
  busEmit(context.bus, 'theme.changed', theme);
  var cards = state.root.querySelectorAll('.theme-card');
  for (var i = 0; i < cards.length; i += 1) cards[i].setAttribute('aria-pressed', String(cards[i].getAttribute('data-theme-preview') === theme));
}

function appearanceSection(context) {
  var languages = LANGUAGES.map(languageOption);
  return section(t('settings.appearance'), t('settings.appearance_hint'), [
    el('div', { class: 'form-grid' }, [
      selectRow(t('settings.language'), t('settings.language_hint'), languages, currentLanguage(), partial(changeLanguage, context)),
      selectRow(t('settings.font_scale'), t('settings.font_scale_hint'), FONT_SCALES.map(fontOption), storageGet('afc.fontScale', 'normal'), partial(changeFontScale, context))
    ]),
    el('div', { class: 'field' }, [el('label', { text: t('settings.theme') }), el('div', { class: 'theme-cards' }, THEMES.map(partial(themeCard, context)))]),
    switchRow(t('settings.reduced_motion'), t('settings.reduced_motion_hint'), storageGet('afc.reducedMotion', false), partial(changeMotion, context))
  ]);
}

function languageOption(language) { return { value: language.code, label: language.label }; }
function fontOption(scale) { return { value: scale, label: t('settings.font_' + scale) }; }
function changeLanguage(context, code) { context.setLanguage(code); }
function changeFontScale(context, scale) { applyFontScale(scale); busEmit(context.bus, 'theme.changed', currentTheme()); }
function changeMotion(context, reduced) { applyMotion(reduced); busEmit(context.bus, 'theme.changed', currentTheme()); }

// =============================================================================
// OPERATION
// =============================================================================

function operationSection(context) {
  var settings = context.settings;
  var plants = (context.app.plantList || []).map(plantOption);
  if (!plants.length) plants.push({ value: '', label: '--' });
  return section(t('settings.operation'), t('settings.operation_hint'), [
    el('div', { class: 'form-grid' }, [
      selectRow(t('settings.default_plant'), t('settings.default_plant_hint'), plants, settings.defaultPlant || (plants[0] && plants[0].value) || '', partial(changeDefaultPlant, context)),
      selectRow(t('settings.chart_window'), t('settings.chart_window_hint'), CHART_WINDOWS.map(windowOption), settings.chartWindow || 300, partial(saveNumber, context, 'chartWindow')),
      numberRow(t('settings.decimals'), t('settings.decimals_hint'), settings.decimals == null ? 2 : settings.decimals, 0, 6, 1, partial(saveNumber, context, 'decimals'))
    ]),
    switchRow(t('settings.confirm_writes'), t('settings.confirm_writes_hint'), settings.confirmWrites !== false, partial(saveFlag, context, 'confirmWrites')),
    switchRow(t('settings.sound'), t('settings.sound_hint'), !!settings.sound, partial(saveFlag, context, 'sound')),
    switchRow(t('settings.show_raw'), t('settings.show_raw_hint'), !!settings.showRaw, partial(saveFlag, context, 'showRaw')),
    switchRow(t('settings.auto_fit'), t('settings.auto_fit_hint'), settings.autoFit !== false, partial(saveFlag, context, 'autoFit')),
    switchRow(t('settings.dashboard_spark'), t('settings.dashboard_spark_hint'), settings.dashboardSpark !== false, partial(saveFlag, context, 'dashboardSpark'))
  ]);
}

function plantOption(plant) { return { value: plant.plant_id, label: plant.name || plant.plant_id }; }
function windowOption(seconds) { return { value: seconds, label: seconds < 3600 ? seconds / 60 + ' min' : seconds / 3600 + ' h' }; }
function saveFlag(context, key, value) { var patch = {}; patch[key] = !!value; context.saveSettings(patch); }
function saveNumber(context, key, value) { var patch = {}; patch[key] = Number(value); context.saveSettings(patch); }
function changeDefaultPlant(context, plantId) { context.saveSettings({ defaultPlant: plantId }); if (plantId && plantId !== context.app.activePlantId) context.setActivePlant(plantId); }

// =============================================================================
// SERVER (SHARED SETTINGS, PERSISTENCE, MAINTENANCE)
// =============================================================================

function serverSection(context) {
  var textarea = el('textarea', { class: 'input mono', id: 'settings-shared', attrs: { rows: '8', 'aria-label': t('settings.shared_json'), spellcheck: 'false' }, on: { input: onSharedInput } });
  textarea.value = state.sharedText;
  var snapshot = state.snapshot || {};
  return section(t('settings.server'), t('settings.server_hint'), [
    el('div', { class: 'field' }, [
      el('label', { text: t('settings.shared_json') }), textarea,
      el('span', { class: 'hint', text: t('settings.shared_hint') }),
      el('div', { class: 'flex gap-2 wrap' }, [
        el('button', { class: 'btn sm primary', type: 'button', text: t('settings.shared_save'), on: { click: partial(saveShared, context) } }),
        el('button', { class: 'btn sm ghost', type: 'button', text: t('settings.shared_reload'), on: { click: partial(loadShared, context) } })
      ])
    ]),
    el('div', { class: 'two-col' }, [
      el('div', { class: 'flex-col gap-2' }, [
        el('h4', { text: t('settings.persistence') }),
        el('dl', { class: 'kv' }, [
          kv(t('settings.enabled'), snapshot.enabled ? t('yes') : t('no')), kv(t('settings.path'), snapshot.path || '--'),
          kv(t('settings.autosave'), snapshot.autosave_s ? snapshot.autosave_s + ' s' : '--'),
          kv(t('settings.last_save'), snapshot.last_save ? formatTime(snapshot.last_save, currentLocale(), true) + ' (' + formatAge(snapshot.last_save) + ')' : '--'),
          kv(t('settings.last_load'), snapshot.last_load ? formatTime(snapshot.last_load, currentLocale(), true) : '--'),
          kv(t('settings.file'), snapshot.file_present ? Math.round((snapshot.file_bytes || 0) / 1024) + ' KiB' : t('settings.no_file')),
          kv(t('settings.last_error'), snapshot.last_error || '--', snapshot.last_error ? 'alarm-text' : '')
        ]),
        el('div', { class: 'flex gap-2 wrap' }, [
          el('button', { class: 'btn sm', type: 'button', text: t('settings.save_now'), on: { click: partial(runCommand, context, 'persist.save', {}, 'settings.saved') } }),
          el('button', { class: 'btn sm', type: 'button', text: t('settings.load_snapshot'), on: { click: partial(confirmCommand, context, 'persist.load', {}, 'settings.load_confirm', 'settings.loaded') } }),
          el('a', { class: 'btn sm ghost', href: '/api/v1/snapshot', attrs: { target: '_blank', rel: 'noopener' }, text: t('settings.snapshot_json') })
        ])
      ]),
      el('div', { class: 'flex-col gap-2' }, [
        el('h4', { text: t('settings.maintenance') }),
        el('p', { class: 'xs muted', text: t('settings.maintenance_hint') }),
        el('div', { class: 'flex gap-2 wrap' }, [
          el('button', { class: 'btn sm', type: 'button', text: t('settings.reconnect_upstream'), on: { click: partial(confirmCommand, context, 'upstream.reconnect', {}, 'settings.reconnect_confirm', 'settings.reconnected') } }),
          el('button', { class: 'btn sm', type: 'button', text: t('settings.reload_plants'), on: { click: partial(reloadPlants, context) } })
        ])
      ])
    ])
  ]);
}

function onSharedInput(event) { state.sharedText = event.target.value; state.sharedDirty = true; }

function loadShared(context) {
  return clientCommand(context.client, 'settings.get', {}, { timeout_ms: 8000 }).then(partial(onShared, context)).catch(partial(onCommandFailed, context));
}

function onShared(context, reply) {
  state.shared = (reply.result && reply.result.settings) || {};
  state.sharedText = JSON.stringify(state.shared, null, 2);
  state.sharedDirty = false;
  var textarea = state.root && state.root.querySelector('#settings-shared');
  if (textarea) textarea.value = state.sharedText;
  return reply;
}

function saveShared(context) {
  var parsed;
  try { parsed = JSON.parse(state.sharedText || '{}'); } catch (error) { context.toast('warn', t('settings.shared_invalid', { message: error.message })); return; }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) { context.toast('warn', t('settings.shared_invalid', { message: 'object expected' })); return; }
  clientCommand(context.client, 'settings.set', { settings: parsed }, { timeout_ms: 8000 }).then(partial(onShared, context)).then(partial(toastOk, context, 'settings.shared_saved')).catch(partial(onCommandFailed, context));
}

function toastOk(context, key, reply) { context.toast('ok', t(key)); return reply; }

function runCommand(context, action, payload, okKey) {
  return clientCommand(context.client, action, payload, { timeout_ms: 30000 }).then(partial(toastOk, context, okKey)).then(partial(loadStatus, context)).catch(partial(onCommandFailed, context));
}

function confirmCommand(context, action, payload, confirmKey, okKey) {
  context.confirm(t(confirmKey)).then(partial(afterConfirm, context, action, payload, okKey));
}

function afterConfirm(context, action, payload, okKey, accepted) { if (accepted) runCommand(context, action, payload, okKey); }

function reloadPlants(context) {
  clientCommand(context.client, 'plant.reload', {}, { timeout_ms: 30000 }).then(partial(onPlantsReloaded, context)).catch(partial(onCommandFailed, context));
}

function onPlantsReloaded(context, reply) {
  context.app.plants = {};
  context.toast('ok', t('settings.plants_reloaded', { n: ((reply.result && reply.result.plants) || []).length }));
  if (context.app.activePlantId) context.setActivePlant(context.app.activePlantId);
  return reply;
}

function onCommandFailed(context, error) { context.toast('warn', (error.code || 'error') + ': ' + (error.message || '')); return null; }

// =============================================================================
// INFRASTRUCTURE STATUS
// =============================================================================

function storeRow(label, store) {
  if (!store) return kv(label, '--');
  var parts = [store.enabled ? t('settings.tls_enabled') : t('settings.tls_disabled')];
  if (store.enabled) {
    parts.push(store.certfile_present ? 'cert ✓' : 'cert ✗');
    parts.push(store.keyfile_present ? 'key ✓' : 'key ✗');
    if (store.cafile) parts.push(store.cafile_present ? 'ca ✓' : 'ca ✗');
    if (store.require_client_cert) parts.push('mTLS');
    parts.push(store.minimum_tls_version);
  }
  return kv(label, parts.join(' · '), store.enabled && (!store.certfile_present || !store.keyfile_present) ? 'alarm-text' : '');
}

function infrastructureSection(context) {
  var status = state.status || {};
  var config = status.config || {};
  var cluster = status.cluster || {};
  var tls = status.tls || {};
  var peers = (cluster.peers || []).map(peerText).join(', ') || '--';
  return section(t('settings.infrastructure'), t('settings.infrastructure_hint'), [
    el('div', { class: 'two-col' }, [
      el('div', {}, [
        el('h4', { text: t('settings.endpoints') }),
        el('dl', { class: 'kv' }, [
          kv(t('settings.web_listener'), config.web ? (config.web.tls ? 'https://' : 'http://') + config.web.host + ':' + config.web.port : '--'),
          kv(t('settings.wss_listener'), config.wss ? (config.wss.enabled ? (config.wss.tls ? 'wss://' : 'ws://') + config.wss.host + ':' + config.wss.port + config.wss.path : t('settings.disabled')) : '--'),
          kv(t('settings.upstream_mode'), config.upstream_mode || '--'),
          kv(t('settings.proxy_url'), config.proxy ? config.proxy.wss_url : '--'),
          kv(t('settings.instance'), (config.instance_id || '--') + ' · ' + (config.site_id || '--')),
          kv(t('settings.uptime'), status.uptime_s != null ? formatAge(Date.now() / 1000 - status.uptime_s) : '--')
        ])
      ]),
      el('div', {}, [
        el('h4', { text: t('settings.tls_stores') }),
        el('dl', { class: 'kv' }, [
          storeRow('Control-Web (HTTPS)', tls.control_web), storeRow('WSS', tls.wss), kv(t('settings.upstream_ca'), tls.upstream_cafile || '--')
        ]),
        el('h4', { class: 'mt-3', text: t('settings.cluster') }),
        el('dl', { class: 'kv' }, [
          kv(t('settings.cluster_mode'), cluster.enabled ? cluster.mode : t('settings.disabled')),
          kv(t('settings.cluster_role'), cluster.role || '--'), kv(t('settings.cluster_peers'), peers),
          kv(t('settings.cluster_sync'), cluster.sync && cluster.sync.enabled ? (cluster.sync.count || 0) + ' × / ' + cluster.sync.interval_s + ' s' : '--'),
          kv(t('settings.cluster_production'), cluster.production_ready ? t('yes') : t('settings.preview_only'), cluster.production_ready ? '' : 'warn-text')
        ])
      ])
    ]),
    el('div', { class: 'flex gap-2 wrap' }, [
      el('button', { class: 'btn sm ghost', type: 'button', text: t('settings.refresh_status'), on: { click: partial(loadStatus, context) } }),
      el('a', { class: 'btn sm ghost', href: '/api/v1/status', attrs: { target: '_blank', rel: 'noopener' }, text: 'status.json' }),
      el('a', { class: 'btn sm ghost', href: '/api/v1/health/ready', attrs: { target: '_blank', rel: 'noopener' }, text: 'ready' })
    ])
  ]);
}

function peerText(peer) { return typeof peer === 'string' ? peer : (peer.name || peer.url || JSON.stringify(peer)); }

function loadStatus(context) {
  return fetch('/api/v1/status', { cache: 'no-store' }).then(parseJson).then(partial(onStatus, context)).catch(partial(onStatusFailed, context));
}

function parseJson(response) { if (!response.ok) throw new Error('HTTP ' + response.status); return response.json(); }

function onStatus(context, reply) {
  state.status = reply;
  state.snapshot = reply.persistence || null;
  if (state.root) renderSections(context);
  return reply;
}

function onStatusFailed(context, error) { context.toast('warn', t('settings.status_failed', { message: error.message || '' })); return null; }

// =============================================================================
// LOCAL DATA / ABOUT
// =============================================================================

function localSection(context) {
  var tokenInput = el('input', { class: 'input', type: 'password', value: storageGet('afc.token', ''), placeholder: t('settings.token_placeholder'), attrs: { 'aria-label': t('settings.token'), autocomplete: 'off' } });
  return section(t('settings.local'), t('settings.local_hint'), [
    el('div', { class: 'field' }, [el('label', { text: t('settings.token') }), tokenInput, el('span', { class: 'hint', text: t('settings.token_hint') }),
      el('div', { class: 'flex gap-2 wrap' }, [el('button', { class: 'btn sm', type: 'button', text: t('settings.token_apply'), on: { click: partial(applyToken, context, tokenInput) } })])]),
    el('div', { class: 'flex gap-2 wrap' }, [
      el('button', { class: 'btn sm ghost', type: 'button', text: t('settings.reset_local'), on: { click: partial(resetLocal, context) } }),
      el('button', { class: 'btn sm ghost', type: 'button', text: t('settings.export_local'), on: { click: partial(exportLocal, context) } })
    ])
  ]);
}

function applyToken(context, input) {
  storageSet('afc.token', String(input.value || ''));
  context.toast('info', t('settings.token_applied'));
  setTimeout(reloadPage, 600);
}

function reloadPage() { window.location.reload(); }

function resetLocal(context) {
  context.confirm(t('settings.reset_confirm')).then(partial(afterResetConfirm, context));
}

function afterResetConfirm(context, accepted) {
  if (!accepted) return;
  for (var i = 0; i < LOCAL_KEYS.length; i += 1) { try { window.localStorage.removeItem(LOCAL_KEYS[i]); } catch (error) { /* ignore */ } }
  context.toast('ok', t('settings.reset_done'));
  setTimeout(reloadPage, 600);
}

function exportLocal(context) {
  var data = {};
  for (var i = 0; i < LOCAL_KEYS.length; i += 1) data[LOCAL_KEYS[i]] = LOCAL_KEYS[i] === 'afc.token' ? '***' : storageGet(LOCAL_KEYS[i], null);
  var blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
  var url = URL.createObjectURL(blob);
  var link = el('a', { href: url, attrs: { download: 'afc_local_preferences.json' } });
  document.body.appendChild(link); link.click(); document.body.removeChild(link);
  setTimeout(partial(URL.revokeObjectURL, url), 2000);
}

function aboutSection(context) {
  var welcome = context.client.welcome || {};
  var server = welcome.server || {};
  return section(t('settings.about'), null, [
    el('dl', { class: 'kv' }, [
      kv(t('settings.product'), 'Automation Frontend Control (AFC) — HMI/SCADA Virtual Web Controller'),
      kv(t('settings.version'), 'V0.001 · server ' + (server.version || '--') + ' · ' + (server.protocol || 'afc.ws.v1')),
      kv(t('settings.features'), (server.features || []).join(', ') || '--'),
      kv(t('settings.languages'), (context.config.languages || LANGUAGES.map(codeOf)).join(', ')),
      kv(t('settings.shortcuts'), 'Alt+1…9 ' + t('settings.shortcuts_hint'))
    ])
  ]);
}

function codeOf(language) { return language.code; }

// =============================================================================
// VIEW
// =============================================================================

function renderSections(context) {
  var host = state.root.querySelector('#settings-sections');
  if (!host) return;
  clear(host);
  host.appendChild(appearanceSection(context));
  host.appendChild(operationSection(context));
  host.appendChild(serverSection(context));
  host.appendChild(infrastructureSection(context));
  host.appendChild(localSection(context));
  host.appendChild(aboutSection(context));
}

function render(context) {
  var root = state.root;
  clear(root);
  root.appendChild(el('div', { class: 'flex items-center gap-3 mb-3 wrap' }, [el('h1', { class: 'grow', text: t('nav.settings') }), el('span', { class: 'xs muted', text: t('settings.intro') })]));
  root.appendChild(el('div', { id: 'settings-sections', class: 'settings-grid' }));
  renderSections(context);
}

function mount(context, root) {
  state.root = root; state.context = context;
  render(context);
  loadStatus(context);
  if (!state.sharedDirty) loadShared(context);
  state.unsubscribe.push(busOn(context.bus, 'language.changed', partial(render, context)));
  state.unsubscribe.push(busOn(context.bus, 'ws.welcome', partial(render, context)));
}

function unmount() {
  for (var i = 0; i < state.unsubscribe.length; i += 1) state.unsubscribe[i]();
  state.unsubscribe = [];
}

function refresh() { if (state.context) { render(state.context); loadStatus(state.context); } }

export var settingsView = { id: 'settings', icon: 'settings', titleKey: 'nav.settings', section: 'system', mount: mount, unmount: unmount, refresh: partial(refresh) };
