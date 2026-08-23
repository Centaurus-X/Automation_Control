/* plant_model.js - helpers over the afc.plant.v1 document delivered by the server */
'use strict';

/** All register ids a plant references (``signals`` from the adapter; legacy fallback: signal_map values). */
export function plantSignals(plant) {
  if (!plant) return [];
  if (Array.isArray(plant.signals)) return plant.signals;
  var keys = Object.keys(plant.signal_map || {});
  var result = [];
  for (var i = 0; i < keys.length; i += 1) if (result.indexOf(plant.signal_map[keys[i]]) < 0) result.push(plant.signal_map[keys[i]]);
  return result;
}

/** Register ids of one kind ('sensor', 'actuator', 'state') referenced by the plant. */
export function plantSignalsOfKind(plant, kind) {
  var signals = plantSignals(plant);
  var result = [];
  for (var i = 0; i < signals.length; i += 1) if (signals[i].indexOf(kind + ':') === 0) result.push(signals[i]);
  return result;
}

/** Resolve a PF source (binding/condition/trigger) to its register id. */
export function sourceRegisterId(plant, source) {
  if (!source) return null;
  if (source.identity && source.identity.register_id) return source.identity.register_id;
  return (plant && plant.signal_map && plant.signal_map[source.key]) || null;
}
