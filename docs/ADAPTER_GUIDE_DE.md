# Adapter-Guide: Plant-Factory-Export, Konfigurations-Shards, Upstream

AFC kennt drei Adapter-Familien. Alle sind **rein funktional** (Funktionen über
Dictionaries), generisch und über Registries erweiterbar.

| Familie | Modul | Eingabe | Ausgabe |
| --- | --- | --- | --- |
| Anlagen-Adapter | `src/adapter/pf_export_adapter.py`, Registry `adapter_registry.py` | Plant-Factory-Exporte (SVG, Bundle, Projekt, signals.json) | `afc.plant.v1` |
| Konfigurations-Adapter | `src/adapter/v9_config_adapter.py` | V9-Node-Shards, V8-Cross-Shards, PF-Projektionen, Legacy | `afc.entities.v1` |
| Upstream-Adapter | `src/adapter/upstream_proxy.py`, `upstream_simulator.py`, Manager `src/core/upstream_manager.py` | Proxy-Gateway (`automation.proxy.websocket.v1`) oder Simulator | Envelopes `automation.control.v1` + Befehlsantworten |

## 1. Anlagenpakete (`cfg/plants/<id>/plant.yaml`)

```yaml
plant_id: demo_reactor
name: Demo Reactor (fn-01)
description: …
svg: demo_reactor.svg          # Pflicht (oder project mit svgContent)
bundle: demo_reactor.json      # optional: PF-Bundle (hmi_ui v1/v2, devices, controllers, schema_version, __v9)
project: test4.project.json    # optional: unverändertes Editor-Projekt (Canvas-Save)
signals: signals.json          # optional
node_ids: [fn-01]              # Nodes, deren Steuerobjekte in "Bedienung → Aktuelle Anlage" erscheinen
order: 10
enabled: true
```

`plant.reload` (Einstellungen → Wartung) liest den Ordner neu ein; neue Pakete erscheinen ohne Neustart.

## 2. Der PF-Export-Adapter – was er 100 % generisch verarbeitet

**Eingangsvarianten (automatisch erkannt, `source.detected`):**

* `hmi_ui` Version **1 und 2** (`views`, `widgets`, `bindings`, `styles`, `alarms`, `event_animations`, `policy`, `active_view_id`)
* Bundle-Export (`schema_version`, `__v9`, `devices.assignments`, `controllers[]`, `sensors/actuators`),
  Editor-Projekt (Canvas-Save inkl. `svgContent`, `object_standard`, `automation.contract`) und reines SVG
* SVG-Datenattribute (`data-hmi-ui-*`, `data-controller-id`, `data-sensor-id`, `data-actuator-id`,
  `data-hmi-role`, `data-function-type`, `data-alias`, `data-runtime-state`) – bei fehlendem `hmi_ui`
  wird das Modell aus den Attributen **synthetisiert**
* `<plantfactory:snapshot>` in `metadata#pf-svg-event-animations` (Controller-UUIDs, Zuordnungen)
  und `<plantfactory:animations>` (Event-Animationen `plant-factory.svg-event-animation` v1, Presets
  `color_fill`, `color_stroke`, `temperature`, `flow`, `level`, `rotate`, `pulse`, `blink`, `opacity`, `glow`)
* Widget-Typen `text`, `indicator`, `button`, `toggle`, `slider`; Interaktionen in allen drei bekannten
  Formen (`actuator_set` mit `target`, `set_value`/`toggle`/`write_on_click`, Prozess-/Zustandsaktionen)
* Styles (`classes_add/remove` für Widget **und** SVG, `priority`, Bedingungen `sensor_cmp`,
  `actuator_cmp`, `state_cmp` mit allen Operatoren inkl. `between`, `truthy`, `contains`)
* Alarme (`severity` info|warn|critical, `latching`, `ack_required`, `visual`)

**Ausgabe `afc.plant.v1`** (vollständig in `plant.get`): bereinigtes SVG (Scripts, `on*`,
`javascript:`-Hrefs entfernt; `viewBox` sichergestellt), `views`, `widgets`, `bindings` mit
`identity` **und** `source.identity`, `styles`, `alarms`, `animations` (normalisiert: `trigger`,
`target`, `effect`), `interactive_elements` (`data-afc-action`), `signal_map`, `signals`,
`element_map`, `plant_entities`, `report{warnings, unresolved, dropped, notes}`.

### 2.1 Identitätsauflösung (Herzstück der Rückwärtskompatibilität)

PF-Quellen sprechen von **lokalen** IDs (`sensor_id`, `actuator_id`, `controller_id`), die Laufzeit von
`controller_uuid + sensor_id/actuator_id`. Der Adapter löst jede Quelle in dieser Reihenfolge auf und
dokumentiert den Weg im Feld `resolution`:

1. `assignment_uuid` – das SVG-Element trägt bereits die Controller-UUID
2. `assignment_controller_id` – `devices.assignments` / Elementattribut `data-controller-id` → `controllers[].controller_uuid`
3. `bundle_row_uuid` / `bundle_row_controller_id` – Sensor-/Aktorzeilen des Bundles
4. `entity_model_unique` – eindeutige lokale ID im Entitätenmodell (Shards + Spiegel)
5. `signal_map` – gleiche Quelle bereits über eine andere Bindung aufgelöst
6. Fallback: `uuid5(site.node.device)` (`derive_controller_uuid`) wie im Worker – mit Hinweis im Report

Da PF-Signalschlüssel (`sensor:<id>:value`) keinen Controller enthalten, kann eine Anlage mit
mehreren Controllern mehrdeutige Schlüssel haben. Jede Bindung behält deshalb ihre **exakte**
Identität; `signal_map` meldet Mehrdeutigkeiten im Report (`… is ambiguous across controllers`).

Unaufgelöste Quellen werden **nie verworfen**: das Widget wird gezeichnet, zeigt `--` und wird in
`report.unresolved` sowie im Inspektor ausgewiesen.

### 2.2 Buttons im SVG (Schnittstelle vorbereitet)

Ein SVG-Element mit `data-afc-action="<aktion>"` und optional `data-afc-payload='{…}'`
(JSON) wird zu einem `interactive_element`. Ein Klick ruft `onSvgAction` im Frontend
(`src/web/js/view_plant.js`) auf; dort werden `actuator.write`, `state.parameter`, `process.active`
und beliebige Befehle aus der Aktionsliste unterstützt – neue Aktionen lassen sich an einer Stelle
ergänzen (`SVG_ACTIONS`). Die Sanitizer-Whitelist erhält die `data-*`-Attribute.

### 2.3 Rückwärtskompatibilität

* Bestehende Exporte (v1 `hmi_ui`, Bundles ohne `__v9`, Canvas-Saves) werden unverändert geladen –
  das mitgelieferte Projekt `plant_factory_test4` ist ein unveränderter Editor-Stand.
* Unbekannte Felder werden durchgereicht (`raw` in Interaktionen), nie abgelehnt.
* Neue Felder sind optional; fehlende Abschnitte führen zu Hinweisen (`report.notes`), nicht zu Fehlern.

## 3. Konfigurations-Adapter (`afc.entities.v1`)

`adapt_config(document, origin=…)` erkennt `v9_node`, `v8_cross`, `v9_grouped`, `pf_projection`
und `legacy`, erzeugt Controller, Sensoren, Aktoren (mit Skalierungsprofilen `raw→eng`, `value_kind`
bool/number), Prozesszustände (Parameter, Modi, Werte, `io_refs`), Prozesse, Regeln, Timer, Filter.
`merge_entities([...])` vereinigt mehrere Modelle – **spätere gewinnen**. Der Upstream-Manager merged in
der Reihenfolge *Anlagenexporte < lokale Shards < Spiegel vom Control-Plane*, d. h. die Konfigurations-
autorität (Master/Worker) überschreibt immer lokale Annahmen, Anlagenexporte füllen nur Lücken
(z. B. reine PF-Sensoren ohne Shard-Zeile).

## 4. Upstream-Adapter

Capability-Map: `{name, start(), stop(), send_command(action, payload, **kw), status()}` plus
Callbacks `on_event(envelope)` und `on_state(state, detail)`.

* **proxy** – echter Client: Login (`/api/v1/auth/login`, Cookies `automation_session` +
  `automation_csrf` oder Bearer), `/ws/v1/control` (`connection.ready`, `command.request` →
  `command.accepted/result/rejected`, `idempotency_key` + `csrf_token` für mutierende Aktionen),
  `/ws/v1/events` (`subscribe` mit Filtern und `last_event_id`, `subscription.accepted`,
  `replay.resync_required`), Reconnect mit Backoff, Sitzungsrotation, proaktiver Reconnect vor dem
  Verbindungsalterslimit, Metriken.
* **simulator** – Physik für Temperatur/Füllstand/Druck/Spannung/Coil, Operationen mit Readback,
  Heartbeats, Konfigurationsspiegel mit CAS-Vorschlägen, Aktor-Readback-Stream.
* **AFC-Erweiterungsereignis `actuator.state`** `{controller_uuid, actuator_id, value, quality, source}` –
  ein Readback-Strom für Aktoren, der über den heutigen Proxy-Vertrag hinausgeht. Der Ingest
  verarbeitet ihn generisch, ohne Operationen zu erzeugen und ohne laufende Schreibbefehle zu überschreiben.

## 5. Eigenen Anlagen-Adapter ergänzen

```python
# src/adapter/my_format_adapter.py
def detect_my_format(sources):          # 0 = nicht zuständig, höher = passender
    return 80 if "my_marker" in (sources.get("bundle") or "") else 0

def adapt_my_format(sources, entity_model=None, **kwargs):
    return {"schema": "afc.plant.v1", "adapter": {"name": "my_format", "version": "1.0.0"}, ...}
```

In `src/adapter/adapter_registry.py` an `PLANT_ADAPTERS` anhängen
(`{"name": "my_format", "priority": 50, "detect": detect_my_format, "adapt": adapt_my_format}`).
Der Rest (Registry, Frontend, Inspektor, Alarme, Trends) arbeitet nur mit `afc.plant.v1`.
