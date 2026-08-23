/* views.js - view registry, hash router and navigation rendering */
'use strict';

import { el, clear, partial, icon } from './util.js';
import { t } from './i18n.js';

export function createViewRegistry() {
  return { views: [], byId: {}, active: null, root: null, nav: null, context: null };
}

/** view: {id, icon, titleKey, mount(context, root), unmount(), refresh(), badge()} */
export function registerView(registry, view) {
  registry.views.push(view);
  registry.byId[view.id] = view;
}

export function renderNav(registry, navNode) {
  registry.nav = navNode;
  clear(navNode);
  var section = null;
  for (var i = 0; i < registry.views.length; i += 1) {
    var view = registry.views[i];
    if (view.section && view.section !== section) {
      section = view.section;
      navNode.appendChild(el('div', { class: 'nav-section', text: t('nav.section.' + section) }));
    }
    var button = el('button', { class: 'nav-item', type: 'button', attrs: { 'data-view': view.id, 'aria-label': t(view.titleKey), title: t(view.titleKey) + (i < 9 ? ' (Alt+' + (i + 1) + ')' : '') } }, [
      icon(view.icon), el('span', { class: 'label', text: t(view.titleKey) }), el('span', { class: 'badge count hidden', attrs: { 'data-badge': view.id } })
    ]);
    button.addEventListener('click', partial(navigate, registry, view.id));
    navNode.appendChild(button);
  }
  navNode.appendChild(el('div', { class: 'nav-spacer' }));
  updateNavState(registry);
}

export function updateNavBadge(registry, viewId, count) {
  if (!registry.nav) return;
  var badge = registry.nav.querySelector('[data-badge="' + viewId + '"]');
  if (!badge) return;
  badge.textContent = String(count);
  badge.classList.toggle('hidden', !count);
}

function updateNavState(registry) {
  if (!registry.nav) return;
  var buttons = registry.nav.querySelectorAll('.nav-item');
  for (var i = 0; i < buttons.length; i += 1) {
    var current = buttons[i].getAttribute('data-view') === registry.active;
    if (current) buttons[i].setAttribute('aria-current', 'page'); else buttons[i].removeAttribute('aria-current');
  }
}

export function navigate(registry, viewId) {
  if (!registry.byId[viewId]) viewId = registry.views[0].id;
  if (window.location.hash !== '#' + viewId) { window.location.hash = viewId; return; }
  activate(registry, viewId);
}

export function activate(registry, viewId) {
  var view = registry.byId[viewId] || registry.views[0];
  if (registry.active === view.id) { if (view.refresh) view.refresh(); return; }
  if (registry.active && registry.byId[registry.active] && registry.byId[registry.active].unmount) {
    try { registry.byId[registry.active].unmount(); } catch (error) { console.error(error); }
  }
  var panels = registry.root.querySelectorAll('.view');
  for (var i = 0; i < panels.length; i += 1) panels[i].classList.toggle('active', panels[i].id === 'view-' + view.id);
  registry.active = view.id;
  updateNavState(registry);
  var panel = registry.root.querySelector('#view-' + view.id);
  if (panel) {
    try { view.mount(registry.context, panel); } catch (error) { console.error('view mount failed', error); panel.textContent = String(error); }
    panel.focus({ preventScroll: true });
  }
  document.title = t(view.titleKey) + ' · AFC';
}

export function installRouter(registry, root, context) {
  registry.root = root;
  registry.context = context;
  for (var i = 0; i < registry.views.length; i += 1) {
    if (!root.querySelector('#view-' + registry.views[i].id)) {
      root.appendChild(el('section', { class: 'view' + (registry.views[i].fill ? ' view-fill' : ''), id: 'view-' + registry.views[i].id, attrs: { role: 'region', 'aria-label': t(registry.views[i].titleKey), tabindex: '-1' } }));
    }
  }
  window.addEventListener('hashchange', partial(onHashChange, registry));
  onHashChange(registry);
}

function onHashChange(registry) {
  var id = (window.location.hash || '').replace(/^#/, '').split('?')[0];
  activate(registry, id || registry.views[0].id);
}

export function refreshActive(registry) {
  var view = registry.byId[registry.active];
  if (view && view.refresh) view.refresh();
}
