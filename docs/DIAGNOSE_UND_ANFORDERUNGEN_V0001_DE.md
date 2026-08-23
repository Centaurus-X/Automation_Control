# Diagnose, Systemverständnis und Anforderungsanalyse – AFC V0.001

Automation Frontend Control (AFC) · HMI/SCADA Virtual Web Controller · Release v0001-r1

Diese Diagnose fasst die vollständige Analyse der vier gelieferten Pakete und der
drei Konfigurationsshards zusammen. Sie bildet die verbindliche Grundlage für das
Design des Web-Control-Centers. Jede Aussage ist gegen den realen Code geprüft
(Dateipfade in Klammern beziehen sich auf die entpackten Originalarchive).

---

## 1. Geprüfte Eingangsartefakte

| Artefakt | SHA-256 (Sidecar) | Ergebnis |
|---|---|---|
| `automation_system_v0101.zip` (Worker-Runtime, 0.101.0) | `c1e62ead…1939467` | verifiziert, 192 Dateien |
| `automation_control_plane_release_v0027_r3.zip` (Master/Proxy/MQTT/PostgreSQL/MCP/K8s) | `eb7b3ed5…8196a971` | verifiziert, 872 Dateien |
| `Automated_SVG_Integration_64_r5.zip` (Plant Factory, PF-Export) | `ec5b8f00…aacd5d9` | verifiziert, 517 Dateien |
| `Automation_Frontend_Control.zip` (Legacy-Prototyp project15/16) | – (kein Sidecar) | 59 Dateien |
| `device_state_data_v9_node_fn01.json` / `…fn02.json` / `…v8_cross_fn01.json` | – | V9-Node-Shards + V8-Cross-Shard |

Alle drei Sidecar-Prüfsummen stimmen mit den Archiven überein.

---

## 2. Gesamtarchitektur des bestehenden Systems

```text
                         ┌──────────────────────────────────────────────────────┐
 Browser / HMI  ──WSS──▶ │ Proxy Gateway (0.26.0)                               │
 (AFC)          ──HTTPS─▶│ Auth (Cookie+CSRF | Bearer), RBAC, Event-Replay      │
                         └───────────────┬──────────────────────────────────────┘
                                         │ MQTTS  automation.control.v1
                         ┌───────────────▼──────────────────────────────────────┐
                         │ Master Node (0.26.0)  Registry · Relay · Mirror · Audit│
                         │ PostgreSQL (Operations, Mirrors, Audit, Identities)   │
                         └───────────────┬──────────────────────────────────────┘
                                         │ MQTTS  automation.mqtt.v1 / automation.distributed.v2
                         ┌───────────────▼──────────────────────────────────────┐
                         │ Worker fn-01 / fn-02 (automation_system_v0101)        │
                         │ SEM (Single Writer) · Data Center (V9-Heap) · Rules   │
                         │ FSM · PID · Controller-Threads · Modbus/S7-Adapter    │
                         └───────────────┬──────────────────────────────────────┘
                                         │ Modbus TCP / S7
                                   Feldgeräte (WAGO ctrl_wago_1..5)

 Plant Factory (V64_r5)  ──Export──▶  <anlage>.svg + <anlage>.json + signals.json + hmi_runtime.js
```

**Authority-Grenzen (unveränderlich, aus README/Diagnose-Dokumenten):**

| Verantwortung | Besitzer |
|---|---|
| Node-Config, SEM/Safety, Scope-Revision, Hardware, Aktuator-Readback | Worker |
| Registry, Relay, Mirror, Operation-Lifecycle, Audit | Master |
| Benutzer-Authentifizierung, RBAC, HTTPS/WSS, Event-Replay | Proxy |
| HMI-Export (SVG + hmi_ui-Modell), I/O-Zuweisungen | Plant Factory |
| **Visualisierung, Bedienung, Orchestrierung, Aggregation, Historie** | **AFC (neu)** |

Das AFC ist damit ein *normaler Client* im Sinne des Control-Plane-Vertrags
(`Normale Clients -> Proxy -> MQTT -> Master -> owning Worker -> Hardware`).
Es besitzt keine eigene Authority und führt niemals Regeln oder Hardwarezugriffe aus.

---

## 3. Kommunikationsanalyse – wie die Daten wirklich fließen

### 3.1 Proxy-WSS-Transport (`automation.proxy.websocket.v1`)

Quelle: `proxy_gateway/src/interfaces/async_websockets_server.py`, Schemas `integration_test/e2e_v0025/schemas/*.json`.

* Zwei Endpunkte auf einem TLS-Listener (Port 8443): `/ws/v1/events` (Abonnement) und
  `/ws/v1/control` (Kommandos). Query-Strings sind verboten, Origin muss exakt in der
  HTTPS-Allowlist stehen, Textframes ≤ 1 MiB, JSON-Wurzel Objekt, Tiefe ≤ 16.
* Authentifizierung beim Handshake: `Authorization: Bearer …` oder Cookie
  `automation_session`. Browser können auf WebSockets keine Header setzen → für
  Browser ist nur Cookie + CSRF möglich; der AFC-Server (Python) kann beides.
* **Events**: erste Nachricht `subscribe` mit `filters[{resource_type, resource_pattern}]`
  und optional `last_event_id`. Antwort `subscription.accepted` mit `generation` und
  `replay_high_watermark`. Replay-Frames tragen `extensions.replay_sequence`, Live-Frames
  `extensions.live_sequence`. `replay.resync_required` + Close 1013 erzwingt Neuabonnement.
* **Control**: erste Nachricht vom Server `connection.ready`. Kommandos
  `command.request{request_id, action, payload, idempotency_key?, ttl_s?, csrf_token?}`
  → `command.accepted{state, operation_id}` (+ optional `command.result{result}`) oder
  `command.rejected{code, message, details}`.
* Ressourcenklassifikation für Filter (`mqtt_gateway_interface.py:258-271`):
  `node:<node_id>`, `operation:<uuid>`, `sensor:<controller_uuid>:<sensor_id>`,
  `controller:<uuid>`, `config:<revision>`, `command:<request_uuid>`, sonst `event:<type>`.
* Sicherheitsgrenzen: 4096 Verbindungen, 256/Quell-IP, 128/Principal, Ratelimit 120/60 s,
  Verbindungsalter max. 1800 s (Close 1008 `authentication_expired`), Ping 20 s.

### 3.2 Event-Hülle (`automation.control.v1`)

Jedes Event ist eine unveränderte Master-Hülle:
`{protocol, schema_version:1, message_id, correlation_id, causation_id, idempotency_key,
event_type, source{service,instance_id}, target, site_id, principal, issued_at, expires_at,
authority_term, config_revision, payload, extensions}`.

Vom Master erzeugte Event-Typen (`master_node/src/core/coordinator_service.py`):

| event_type | payload | Bedeutung für das HMI |
|---|---|---|
| `sensor.value` | `{controller_uuid, sensor_id, value, quality, source_node_id}` | **Rohwert** (Modbus-Register/Coil). Skalierung über `scaling_profiles[profile_id]` ist Aufgabe des Clients. Kein Zeitstempel im Payload → `issued_at` verwenden. |
| `operation.result` | `{operation_id, terminal_state, result{success, write_succeeded, readback_checked, readback_verified, readback, command_value, …}}` | Einzige Quelle für Aktuator-Ist-Zustand (es gibt **kein** `actuator.state`-Event). |
| `operation.accepted` | `{operation_id, state:"ROUTED", owner_node_id}` | Korrelation über `correlation_id`/`causation_id`. |
| `node.heartbeat` / `node.registration` / `node.admission` / `node.desired_state` | `{node_id, observed_state…}` | Node-Liveness (45 s Fenster). |
| `config.proposal.result` | `{node_id, scope, proposal_id, accepted, code, authority_epoch, scope_revision, fingerprint}` | Asynchrones Ergebnis von `config.propose`. |
| `command.ack` | `{command, result}` | Späte Master-Antwort bei `PENDING`. |

### 3.3 Kommandos (Action-Registry, `action_payloads.schema.json`)

Lesend: `runtime.status`, `nodes.list`, `node.get`, `config.get{scope:"node:fn-01"}`,
`config.history`, `operation.get`, `sites.list`, `audit.list`, `users.list`, `roles.list`,
`permissions.list`, `api_tokens.list`.
Mutierend (Idempotency-Key Pflicht): `actuator.request{controller_uuid, actuator_id, value,
idempotent?, device_command_id_supported?}`, `config.propose` (config_scope_operations_v1),
`node.drain`, `node.state.set`, `node.admission.approve`, `terminal.execute`,
`user.create`, `api_tokens.create/revoke`.

Operation-Zustandsautomat (Master): `RECEIVED → ROUTED → DISPATCHED → CONFIRMED |
WRITE_UNVERIFIED | FAILED | REJECTED | UNCERTAIN | CANCELLED`. `CONFIRMED` nur bei
`success && readback_checked && readback_verified`.

`config.get` liefert `mirror{authority_epoch, scope_revision, fingerprint, snapshot{config}}`
mit dem **vollständigen flachen V9-Shard**. Diese drei Werte sind die CAS-Basis für
`config.propose`. Operationen: `replace_field{section, entity_key:"state:1",
json_pointer:"/payload/parameters/target_temp_c", value}` – der JSON-Pointer ist auf den
Entity-*Record* (nicht die Zeile) bezogen; Hashes sind SHA-256 über kanonisches JSON
(`sort_keys`, `separators=(",",":")`, `ensure_ascii=False`).

### 3.4 Worker-Runtime (automation_system_v0101)

* Reiner funktionaler Stil (keine Klassen, keine Lambdas, keine Decorators, keine
  Typannotationen) – erzwungen durch `test/test_architecture_hard_rules.py`.
* Sensorwerte werden nur bei **Änderung** publiziert (`_controller_thread.py:1773-1781`);
  Erstzustand muss über `config.get`/Replay rekonstruiert werden.
* `SENSOR_VALUE_UPDATE` trägt `controller_uuid, sensor_id, value(raw), quality,
  sensor_store_sequence, timestamp`; Skalierung `eng = eng_min + (raw-raw_min)*(eng_max-eng_min)/(raw_max-raw_min)`.
* Aktuator-Schreibpfad: `write_coil` → `1 if value > 0.5 else 0`; `write_register` →
  Engineering → Raw über `profile_id`; Readback-Verifikation; Ergebnisfelder
  `write_succeeded, readback_checked, readback_verified, success`.
* Prozesszustände: `value_id` (1 activated, 2 deactivated, 3 error, 4 maintenance),
  `mode_id` (1 manual, 2 automatic, 3 AI). Rule-Engine arbeitet nur in `required_mode_id=2`.
  Externe Writes müssen stabile Selektoren verwenden (`{"section":"process_states",
  "state_id":1,"field":"parameters.target_temp_c"}`), niemals Indexpfade.

### 3.5 Plant-Factory-Export (PF V64_r5)

Quelle: `public/js/ui.js:1423 exportiereScadaBundle`, `model_adapter.js:1104 buildExportConfig`,
`hmi_runtime.js`, `svg_event_runtime.js`, `hmi_snapshot.js`.

Exportiert werden `<base>.svg`, `<base>.json`, `<base>.html`, `signals.json`, Logic-Artefakte
und Kopien der Referenz-Runtime. Relevante Strukturen:

* `hmi_ui{version:1|2, active_view_id, views[], widgets[], bindings[], styles[], alarms[],
  event_animations[], policy}`; `hmi` ist ein identischer Klon.
* Widget-Typen: `text | indicator | button | toggle | slider` mit Konfigurationsfeldern
  (`label, label_on/off, sync_mode, min/max/step/unit, confirm, debounce_ms, variant, size,
  shape, classes, bg_color, text_color, border_color, svg_target_classes`).
* Binding: `{binding_id, view_id, widget_id, element_id, source{kind:sensor|actuator|state,
  sensor_id|actuator_id|state_id, field}, format{unit, decimals}, transform{scale, offset,
  clamp}, placement{anchor, dx, dy}, interaction}`.
* Interaktionen (drei Varianten im Code): `{action:"actuator_set", mode:toggle|momentary|set_value,
  target{actuator_id}, value}`, `{action:"setpoint_override", target{state_id}, field}`,
  `{action:"process_set_active", p_id, state_type, active}` sowie Fixture-Form
  `{action:"set", kind:"actuator", actuator_id, value}`.
* Styles: `when{type:sensor_cmp|actuator_cmp, id, field, op, value}` →
  `apply{classes_add_widget/svg, classes_remove_widget/svg, classes_add, classes_remove}`.
* Alarme: `condition{…cmp}`, `severity INFO|WARN|CRITICAL`, `latching`, `ack_required`,
  `message`, `target{binding_id}`, `visual{blink, blink_class}` – Latching/Ack werden von
  der Referenz-Runtime **nicht** implementiert → AFC übernimmt das.
* Event-Animationen `plant-factory.svg-event-animation` v1: `trigger{type:signal|alarm|
  interaction|event, source, operator, value, mode:while_true|pulse, hold_ms}`,
  `target{element_id, part_selector}`, `effect{preset: color_fill|color_stroke|temperature|
  flow|level|rotate|pulse|blink|opacity|glow, color, secondary_color, duration_ms,
  intensity, level, opacity}`; CSS-Klassen `pf-event-*` + CSS-Variablen `--pf-event-*`.
* SVG-Datenattribute auf `g.svg-element#<id>`: `data-hmi-ui-binding-id/-widget-id/-view-id/
  -anchor/-dx/-dy/-source-kind/-source-field/-sensor-id/-actuator-id/-state-id/-widget-type/
  -widget-label`, `data-controller-id`, `data-sensor-id`, `data-actuator-id`, `data-hmi-role`,
  `data-runtime-state`, `data-pf-state-target`, `data-hmi-fill`; Snapshot als
  `plantfactory:snapshot` innerhalb von `metadata#pf-svg-event-animations`.
* **Identität**: Bindings kennen nur `sensor_id`/`actuator_id` (node-lokal). Der Controller
  kommt aus `devices.assignments[element_id].controller_id` (globale Editor-ID =
  `controllers[].controller_id`), die `controller_uuid` aus `controllers[]`, dem Snapshot
  oder dem aktiven V9-Shard. Nichts im Export trägt direkt eine `controller_uuid`.
* **Buttons im SVG**: Nicht vorhanden (Sanitizer entfernt `<a>`, `onclick`, `<script>`);
  Steuerungselemente sind HTML-Overlays. Passive Hinweise (`data-hmi-ui-widget-type`) sind
  im SVG enthalten → das AFC hält dafür ein Interface bereit (Abschnitt 6.4).

### 3.6 Legacy-Prototyp (project15/16)

Ein Bild-basiertes HMI (19 P&ID-PNG-Varianten), zwei unkoordinierte WebSockets
(Worker + Main-Thread), keine Reconnect-Strategie, Speicherlecks, globale Variablen, fixe
Pixel-Layouts, kein i18n, kein Theme. Bewahrenswert: die Informationsarchitektur
(Prozessbild · Trends · Diagnose), funktionale Gruppen (Temperatur/Feed/Gas/Kühlung),
Farbsemantik (rot Heizen, blau Kühlen, grün aktiver Fluss), Uhr-Widget, Rohdaten-Konsole.

---

## 4. Identifizierte Lücken, die das AFC schließen muss

| # | Lücke im Bestand | AFC-Lösung |
|---|---|---|
| L1 | Kein Aktuator-Zustands-Event/-Query | Zustandsregister leitet Ist-Zustand aus `operation.result`, `operation.get` und Readback ab; Erstzustand aus Config + Persistenz. |
| L2 | Keine Sensor-Historie im Control Plane | Ringpuffer-Historie im AFC-Heap (konfigurierbar), optional persistiert. |
| L3 | Sensorwerte roh | Skalierung im Register über `scaling_profiles`, Einheit aus Profil. |
| L4 | Keine `operations.list` | Eigener Operation-Index im Register. |
| L5 | Browser kann nur Cookie-Auth (kein Header auf WS) | AFC-Server als Upstream-Client (Bearer oder Session) – Browser sprechen nur mit dem AFC. |
| L6 | Replay/Resync/Generation-Handling komplex | Kapselung im Upstream-Adapter, Browser sieht konsistente Snapshots + Deltas. |
| L7 | PF-Export ohne `controller_uuid` | Identitätsauflösung im PF-Adapter (Assignments → Controller-ID → UUID → Shard). |
| L8 | Latching/Ack von Alarmen fehlt | Alarm-Engine im Frontend mit Quittierung, Alarm-Liste und Historie. |
| L9 | Float/Int-Kanonisierung Python vs. JS | Kanonisches JSON + Fingerprint in Python (`library/json_canon.py`), Hashes nur serverseitig. |
| L10 | Config-Änderungen brauchen CAS (epoch/revision/fingerprint) | Command-Router liest Mirror, baut `config.propose`, verfolgt `config.proposal.result`. |

---

## 5. Anforderungsanalyse (Kriterienmatrix)

| ID | Anforderung (Auftrag) | Kriterium / Nachweis | Umsetzung in V0.001 |
|---|---|---|---|
| A01 | Events/Echtzeit per WebSocket | Browser ↔ AFC ausschließlich WS/WSS; kein Polling | `core/ws_hub.py`, `web/js/ws_client.js` |
| A02 | Sensor/Aktuator EVENT-basiert, nur WS/WSS | Alle Sensor-/Aktuatordaten über WS-Events; REST nur für statische Assets, Snapshot-Persistenz, Health | Protokoll `afc.ws.v1` |
| A03 | WSS-Zertifikate über Webserver | Zwei getrennte TLS-Listener (HTTPS Control-Web, WSS Events) mit eigenen Cert-Stores | `cfg/certs/control_web`, `cfg/certs/wss`, `library/tls_context.py` |
| A04 | Vanilla JS/CSS/HTML | Keine Frameworks, keine Bundler, ES-Module nativ | `src/web/` |
| A05 | Webserver aiohttp | Statik, Routen, WS, zwei `TCPSite`s | `core/server.py` |
| A06 | Zustände dynamisch/generisch im Heap, optional persistiert per Route | Generisches Register, `GET/POST /api/v1/snapshot`, Autosave | `core/state_register.py`, `core/persistence.py` |
| A07 | Register dynamisch, performant, konsistent | O(1)-Updates, Sequenznummern, Delta-Batching, Ringpuffer | `core/state_register.py` |
| A08 | Kein OOP, keine Klassen, keine Decorators (alle Sprachen) | Style-Gate `tools/check_style.py` (Python-AST + TypeScript-AST für JS: keine Klassen, Methoden, Arrow-Functions, Lambdas, Decorators) | `test/test_style.py` |
| A09 | Mehrsprachig DE/EN/FR/ES/JA, leicht erweiterbar | JSON-Sprachdateien, Registry, Fallback-Kette | `web/i18n/*.json`, `web/js/i18n.js` |
| A10 | Saubere, flache Projektstruktur | `src/{core,adapter,library,web}`, `cfg`, `tools`, `test`, `docs` | Abschnitt 6.1 |
| A11 | JS performant/async | Async WS-Client, rAF-Rendering, Delta-Batching, Canvas-Charts | `web/js/*` |
| A12 | Sensor-Daten live + Historie in Diagrammen | Canvas-Chart-Engine mit Live-Fenster, Historie aus Register | `web/js/charts.js` |
| A13 | Buttons im SVG vorbereiten | Adapter-Interface `svg_interactive_elements` (data-hmi-ui-widget-type, role=button, data-afc-action) | `adapter/pf_export_adapter.py`, `web/js/svg_binder.js` |
| A14 | Buttons/Regler/Anzeigen dynamisch aus Config erzeugen | Control-Generator aus Entities (Actuator → Toggle/Slider, State → Mode/Value/Parameter, Sensor → Kachel) | `web/js/controls.js` |
| A15 | Zentrales Einstellungsmenü | Settings-Panel (Sprache, Theme, Verbindung, Anlage, Historie, Persistenz, Barrierefreiheit) | `web/js/settings.js` |
| A16 | UI/UX modern, Dark-Mode 2×, Light-Mode | Themes `light`, `dark`, `dark-contrast` (OLED/High-Contrast) | `web/css/themes.css` |
| A17 | Barrierefreiheit | ARIA-Rollen, Tastaturbedienung, Fokus-Ringe, `prefers-reduced-motion`, Kontrast ≥ 4.5:1 | `web/css/*`, `web/js/*` |
| A18 | Einfache Nutzung/Deployment, Docker optional | `run.sh`, `run_simulator.sh`, `Dockerfile`, `docker-compose.yml` | Wurzel |
| A19 | 2× CA-Stores getrennt | `cfg/certs/control_web/`, `cfg/certs/wss/` (+ `upstream/` als Trust-Store) | `tools/gen_certs.sh` |
| A20 | 100 % generische PF-Kompatibilität per Adapter, abwärtskompatibel, dokumentiert | Adapter-Registry mit Versionserkennung (hmi v1/v2, schema 1/9, V8/V9-Shards), Adapter-Guide | `adapter/adapter_registry.py`, `docs/ADAPTER_GUIDE_DE.md` |
| A21 | Kompatibel zu Runtime/Master/Proxy/PlantFactory | Upstream-Adapter spricht exakt `automation.proxy.websocket.v1`; Fake-Proxy reproduziert den Vertrag für Tests | `adapter/upstream_proxy.py`, `tools/fake_proxy.py` |
| A22 | Test mit Fake-Daten vor Release | In-Prozess-Simulator + Fake-Proxy-E2E + Playwright-Screenshots | `test/`, `tools/screenshots.py` |
| A23 | Vollständiges ZIP + SHA256 | Release-Builder | `tools/build_release.py` |
| A24 | Erweiterbar für neue Features | Modulare ES-Module, Event-Bus, Adapter-Registry, View-Registry | `docs/ARCHITEKTUR_V0001_DE.md` |

---

## 6. Zielarchitektur AFC V0.001

### 6.1 Projektstruktur

```text
automation_frontend_control_v0001/
├── afc.py                    Einstiegspunkt (python3 afc.py --config cfg/afc_config.yaml)
├── run.sh · run_simulator.sh · test_all.sh · Dockerfile · docker-compose.yml
├── cfg/
│   ├── afc_config.yaml       zentrale Konfiguration (Server, TLS, Upstream, Register, Anlagen)
│   ├── certs/control_web/    HTTPS-Zertifikat (Control-Web)
│   ├── certs/wss/            WSS-Zertifikat (Event-Listener)
│   ├── certs/upstream/       CA zum Vertrauen des Proxy (WSS/HTTPS)
│   ├── plants/<anlage>/      PF-Export (SVG + JSON) + plant.yaml
│   └── shards/               V9-Node-/V8-Cross-Shards (Fallback-Konfiguration)
├── src/core/                 server · ws_hub · state_register · command_router · upstream_manager · persistence · plant_registry
├── src/adapter/              adapter_registry · pf_export_adapter · v9_config_adapter · upstream_proxy · upstream_simulator · simulation_core
├── src/library/              json_canon · tls_context · config_loader · ring_buffer · svg_sanitizer · log_setup
├── src/web/                  index.html · css/ · js/ · i18n/ · assets/
├── tools/                    gen_certs.sh · fake_proxy.py · check_style.py · build_release.py · screenshots.py · build_demo_plant.py
├── test/                     Unit-, Protokoll- und E2E-Tests
└── docs/                     Diagnose · Architektur · Adapter-Guide · Protokoll · Deployment · Test & Freigabe
```

### 6.2 Datenfluss

```text
Proxy ──events──▶ upstream_proxy ──normalize──▶ state_register ──delta──▶ ws_hub ──▶ Browser
Browser ──command──▶ ws_hub ──▶ command_router ──validate/correlate──▶ upstream_proxy ──▶ Proxy
                                        └──▶ state_register (operation:<id> = pending…)
Simulator (in-process | fake_proxy) ersetzt den Proxy transparent über dieselbe Adapter-Schnittstelle.
```

### 6.3 Zustandsregister (Heap)

Generische Entität: `kind:key → {value, meta, ts, seq}` mit globaler Sequenz und
Ringpuffer-Historie je Entität. Kinds: `sensor`, `actuator`, `state`, `process`, `node`,
`controller`, `operation`, `config`, `upstream`, `alarm`, `plant`. Das Register kennt keine
festen Felder – neue Entitäten entstehen dynamisch aus Konfiguration und Events.

### 6.4 Adapter-Vertrag

* **PF-Export-Adapter** (`pf_export_adapter.py`): erkennt Bundle-JSON, Projekt-JSON oder
  SVG-only; normalisiert `hmi_ui` (v1/v2, Objekt-Map-Bindings), Interaktionen (drei
  Varianten → kanonisch), Styles/Alarme/Animationen; löst Identität bis `controller_uuid`
  auf; sanitisiert SVG (Layer-Transform, viewBox, Scripte); liefert `afc.plant.v1` mit
  Report (`warnings`, `unresolved`). Interface `interactive_elements` für künftige
  In-SVG-Buttons (`data-afc-action`, `role="button"`, `data-hmi-ui-widget-type`).
* **V9/V8-Config-Adapter** (`v9_config_adapter.py`): V9-Node-Shard, V8-Cross-Shard und
  Legacy-Projektion (flach, `controller_id`) → kanonische Entitäten inkl. Profile, Units,
  Funktionstypen, Prozesszustände, Regeln (read-only).
* **Upstream-Adapter** (`upstream_proxy.py` | `upstream_simulator.py`): einheitliche
  Capability-Map (`start`, `stop`, `send_command`, `status`) mit Callback `on_event`.

---

## 7. Ehrliche Bewertung und bewusste Grenzen von V0.001

* Die Kompatibilität mit dem Proxy ist gegen den Quellcode und die E2E-Tests des Control
  Plane modelliert und mit einem eigenen Fake-Proxy (gleicher Vertrag) verifiziert – **nicht**
  gegen ein laufendes Produktiv-Control-Plane (nicht verfügbar in dieser Umgebung).
* `config.propose` wird für Prozesszustände (mode_id, value_id, parameters) mit CAS
  implementiert; entity-weite Upserts bleiben dem Engineering (Plant Factory) vorbehalten.
* Historie wird im Heap gehalten (Standard 7200 Punkte je Sensor) und optional als
  Snapshot persistiert; eine Zeitreihendatenbank ist ein späterer Ausbau.
* Benutzerverwaltung/RBAC bleiben beim Proxy; das AFC besitzt einen optionalen, einfachen
  Zugriffsschutz (Token) für seinen eigenen Listener.
