/* bus.js - minimal synchronous event bus */
'use strict';

import { partial } from './util.js';

export function createBus() {
  return { handlers: {} };
}

export function busOn(bus, topic, handler) {
  if (!bus.handlers[topic]) bus.handlers[topic] = [];
  bus.handlers[topic].push(handler);
  return partial(busOff, bus, topic, handler);
}

export function busOff(bus, topic, handler) {
  var list = bus.handlers[topic];
  if (!list) return;
  var index = list.indexOf(handler);
  if (index >= 0) list.splice(index, 1);
}

export function busEmit(bus, topic, payload) {
  var list = bus.handlers[topic];
  if (!list || !list.length) return 0;
  var snapshot = list.slice();
  for (var i = 0; i < snapshot.length; i += 1) {
    try { snapshot[i](payload, topic); } catch (error) { console.error('bus handler failed for ' + topic, error); }
  }
  return snapshot.length;
}
