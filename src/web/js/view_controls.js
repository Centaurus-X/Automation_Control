/* view_controls.js - dynamic control centre generated from the register */
'use strict';

import { el, clear, partial } from './util.js';
import { t } from './i18n.js';
import { busOn } from './bus.js';
import { renderControlPanel, destroyControlPanel } from './controls.js';

var state = { root: null, context: null, handle: null, unsubscribe: [], scope: 'plant' };

function render(context) {
  var root = state.root;
  clear(root);
  if (state.handle) { destroyControlPanel(state.handle); state.handle = null; }
  var plant = context.activePlant();
  var nodeIds = state.scope === 'plant' && plant && plant.node_ids && plant.node_ids.length ? plant.node_ids : null;
  var toolbar = el('div', { class: 'flex gap-2 items-center mb-3 wrap' }, [
    el('h1', { class: 'grow', text: t('nav.controls') }),
    el('div', { class: 'btn-group', attrs: { role: 'group', 'aria-label': t('controls.scope') } }, [
      el('button', { class: 'btn sm', type: 'button', text: t('controls.scope_plant'), attrs: { 'aria-pressed': String(state.scope === 'plant') }, on: { click: partial(setScope, context, 'plant') } }),
      el('button', { class: 'btn sm', type: 'button', text: t('controls.scope_all'), attrs: { 'aria-pressed': String(state.scope === 'all') }, on: { click: partial(setScope, context, 'all') } })
    ])
  ]);
  root.appendChild(toolbar);
  root.appendChild(el('p', { class: 'small muted', text: t('controls.intro') }));
  var panel = el('div', { class: 'flex-col gap-3' });
  root.appendChild(panel);
  var documents = {};
  var entitiesDoc = context.store.documents.entities;
  if (entitiesDoc && entitiesDoc.document) documents.entities = entitiesDoc.document;
  state.handle = renderControlPanel(panel, { store: context.store, client: context.client, bus: context.bus, confirm: context.confirm, nodeIds: nodeIds, documents: documents });
}

function setScope(context, scope) { state.scope = scope; render(context); }

function mount(context, root) {
  state.root = root; state.context = context;
  render(context);
  state.unsubscribe.push(busOn(context.bus, 'plant.changed', partial(render, context)));
  state.unsubscribe.push(busOn(context.bus, 'language.changed', partial(render, context)));
  state.unsubscribe.push(busOn(context.bus, 'ws.snapshot', partial(render, context)));
}

function unmount() {
  for (var i = 0; i < state.unsubscribe.length; i += 1) state.unsubscribe[i]();
  state.unsubscribe = [];
  if (state.handle) { destroyControlPanel(state.handle); state.handle = null; }
}

export var controlsView = { id: 'controls', icon: 'sliders', titleKey: 'nav.controls', section: 'operate', mount: mount, unmount: unmount, refresh: partial(refresh) };

function refresh() { if (state.context) render(state.context); }
