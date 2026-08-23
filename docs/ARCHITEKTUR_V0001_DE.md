# Architektur – Automation Frontend Control (AFC) V0.001

AFC ist der **HMI/SCADA „Virtual Web Controller“** für das Automation-System: ein
aiohttp-Server mit zwei Listenern (Control-Web HTTP/HTTPS, WS/WSS), einem generischen
State-Register im Heap, einem Upstream-Adapter zum Proxy-Gateway (oder Simulator) und
einer Vanilla-JS-Oberfläche, die alle Zustände, Bedienelemente und Anlagenbilder
**dynamisch aus den Daten** erzeugt.

```
┌──────────────┐   HTTPS (Bootstrap, REST, statisch)   ┌──────────────────────────────────────────────┐
│   Browser    │◄─────────────────────────────────────►│ Control-Web Listener  :8080  (TLS-Store 1)   │
│ Vanilla JS   │   WS/WSS  afc.ws.v1                   │ WS/WSS Listener       :8081  (TLS-Store 2)   │
│ 10 Ansichten │◄═════════════════════════════════════►│ ws_hub  ── command_router ── persistence     │
└──────────────┘                                       │      │            │                            │
                                                       │  state_register (Heap: Entitäten, History,   │
                                                       │  Dokumente, seq, Listener-Fan-out)           │
                                                       │      ▲                                       │
                                                       │  event_ingest ◄── upstream_manager           │
                                                       │                    │          │              │
                                                       │           upstream_proxy   upstream_simulator│
                                                       │  plant_registry ── pf_export_adapter         │
                                                       │  metrics · cluster · tls_context · log ring  │
                                                       └───────────┬──────────────────────────────────┘
                                                                   │ WSS automation.proxy.websocket.v1 (CA-Store 3)
                                                       ┌───────────▼──────────┐   ┌──────────┐   ┌────────┐
                                                       │ Proxy Gateway        │──►│ Master   │──►│ Worker │
                                                       └──────────────────────┘   └──────────┘   └────────┘
```

## 1. Prinzipien

* **Ereignisbasiert, nur WS/WSS** – Sensor- und Aktordaten fließen ausschließlich über
  WebSocket-Frames (Upstream-Envelopes → Register → koaleszierte Deltas → Browser). HTTP dient
  dem Bootstrap, statischen Dateien, Health/Metriken und dem Snapshot-Export.
* **Generisch und dynamisch** – es gibt keine festverdrahteten Sensoren, Aktoren oder Masken.
  Das Register speichert Entitäten `kind:key`; Ansichten, Bedienelemente, Trends, Alarme und
  Anlagenbilder entstehen zur Laufzeit aus den Entitäten und den Anlagenpaketen.
* **Funktional** – kein OOP, keine Klassen, keine Dekoratoren, keine Lambdas/Arrow-Functions;
  Capability-Maps (`{start, stop, send_command, status}`) statt Objekten, `functools.partial`
  bzw. `partial()` in JavaScript für Bindungen. Das Style-Gate (`tools/check_style.py`) erzwingt es.
* **Ehrliche Grenzen** – alles, was vorbereitet, aber nicht produktiv ist (HA/Cluster, K8s ohne
  echten Cluster-Rollout), ist im Code, in der UI und in der Dokumentation so markiert.

## 2. Projektstruktur (flach)

```
afc.py                      CLI / Einstieg
cfg/                        Konfiguration, Zertifikatsspeicher, Anlagenpakete, Shards
  afc_config.yaml           zentrale Konfiguration (jeder Schlüssel per AFC_A__B=… überschreibbar)
  certs/control_web|wss|upstream
  plants/<id>/plant.yaml    Anlagenpakete (SVG + Bundle/Projekt)
  shards/                   V9/V8-Shards (lokaler Fallback vor dem Upstream-Spiegel)
src/library/                reine Bibliotheksfunktionen (JSON-Kanonisierung, Ringpuffer, Metriken, TLS, Logging, SVG-Sanitizer, Konfiguration)
src/adapter/                Adapter (PF-Export, V9/V8-Konfiguration, Upstream Proxy/Simulator, Simulationskern, Registry)
src/core/                   Laufzeit (State-Register, Ingest, Upstream-Manager, Command-Router, WS-Hub, Persistenz, Anlagenregistry, Cluster, Server)
src/web/                    Frontend: index.html, css/, js/, i18n/, assets/
tools/                      Zertifikate, Style-Gate, Fake-Proxy, Demo-Anlage, Screenshots, Release-Build
test/                       funktionale Tests (Runner ohne Klassen), Browser-Smoke-Test über tools/screenshots.py
deploy/kubernetes/          unabhängiger Deploy-Layer (Helm, Kustomize)
docs/                       Diagnose, Architektur, Protokoll, Adapter, Deployment, HA, Metriken, Test & Freigabe
```

## 3. Datenfluss

1. **Bootstrap** – der Upstream-Manager fragt `runtime.status`, `nodes.list`, entdeckt Scopes
   (`config.get`), lädt Spiegel und **seeds** das Register aus dem Entitätenmodell
   (Anlagenexporte < lokale Shards < Spiegel). Jede Entität trägt `meta.origin`.
2. **Live** – Envelopes (`sensor.value`, `operation.*`, `node.*`, `config.proposal.result`,
   `command.ack`, AFC-Erweiterung `actuator.state`) werden in `event_ingest` auf Entitäten
   abgebildet (Skalierung raw→eng über die Profile, Qualität, Historie).
3. **Fan-out** – Registeränderungen landen in `hub.pending`; alle `delta_flush_ms` (50 ms) werden sie
   zu einem `update`-Frame koalesziert und nach Sitzungsfiltern verteilt. Backpressure verwirft nur
   nicht-kritische Frames.
4. **Befehle** – Browser-`command` → `command_router` (Validierung, Fencing) → Upstream
   (`actuator.request`, `config.propose` als Compare-and-Set mit Fingerprints, Passthrough-Aktionen).
   Ergebnisse fließen als Ereignisse zurück; Aktoren tragen `pending_operation_id` bis zum
   terminalen Zustand (`CONFIRMED`/`FAILED`/…).
5. **Persistenz** – optional: Snapshot des Registers (Entitäten, Historie, Dokumente) als JSON
   (`/api/v1/snapshot`, Autosave, Restore beim Start, Import für Standby-Sync).

## 4. State-Register (`src/core/state_register.py`)

* Entität: `{id, kind, key, value, meta, ts, seq, created_seq, updates}`; Index `kinds[kind][id]`.
* Historie: Ringpuffer je Entität (`history_points`, Standard 7200) für `history_kinds`
  (Sensor, Aktor); Abfrage mit `since/until/limit` und gleichmäßiger Ausdünnung.
* Dokumente: große Objekte (Entitätenmodell, Konfigurationsspiegel, Einstellungen) außerhalb des
  Delta-Stroms.
* Konsistenz: ein RLock, monotone `seq`, Änderungsdatensätze an Listener (Hub, Metriken, Alarme);
  `register_changes_since(seq)` für günstige Resyncs; `operation_retention` begrenzt Operationen.

## 5. Frontend (`src/web/js`)

| Modul | Aufgabe |
| --- | --- |
| `app.js` | Bootstrap, Shell (Header, Navigation, Statuszeile), Toasts, Bestätigungsdialoge, Einstellungen, Sprachwechsel |
| `ws_client.js` | `afc.ws.v1`-Client: Reconnect, Abonnement, Befehlskorrelation (Promises), Uhrenversatz, Selbstmeldung der Metriken |
| `store.js` | Client-Spiegel des Registers (Entitäten, Arten, Dokumente, Historie) mit Listener-Selektoren |
| `svg_binder.js` | bindet `afc.plant.v1` an das SVG: Overlay-Widgets, Styles, Alarme, Event-Animationen, Zoom/Pan, Auswahl, SVG-Buttons |
| `controls.js` | dynamische Bedienelemente (Schalter, Slider, Prozesszustände mit Parametern/Modi, Quick-Controls) |
| `charts.js` | Canvas-Charts (Live + Historie, Fenster, Einheiten-Gruppen, Sparklines) |
| `alarms.js` | Alarm-Engine (PF-Bedingungen, Latching, Quittierung, gemeinsamer Zustand über das Register) |
| `i18n.js`, `theme.js`, `views.js`, `bus.js`, `util.js`, `plant_model.js` | Sprachen, Themes, Router/Navigation, Event-Bus, Helfer (`partial`, `el`), Anlagenmodell-Helfer |
| `view_*.js` | Übersicht, Anlage, Bedienung, Trends, Alarme, Operationen, System, Metriken, Diagnose, Einstellungen |

Themes: `light`, `dark`, `dark-contrast` (`[data-theme]`, CSS-Tokens), Schriftskalierung,
reduzierte Bewegung, Tastaturbedienung (Alt+1…9, Fokusreihenfolge, ARIA-Rollen/Live-Regionen).

## 6. Sicherheit

* Zwei getrennte TLS-Stores (Control-Web, WSS) + Upstream-CA-Verzeichnis; minimale TLS-Version,
  optional mTLS (`require_client_cert`).
* Zugriffstoken (`access_token`, `readonly_token`), Origin-Allowlist, Sicherheits-Header
  (CSP, Frame-Optionen, Referrer-Policy), Limits (Clients, Framegröße, Queue).
* SVG-Sanitizer entfernt aktive Inhalte aus Anlagenbildern; Browser bauen DOM ohne `innerHTML`
  für Nutzdaten.
* Proxy-Zugangsdaten ausschließlich über Umgebungsvariablen; der Browser kennt keine
  Proxy-Credentials (AFC ist der einzige authentifizierte Proxy-Client).

## 7. Erweiterungspunkte

* Neue Entitätsarten: `register_put(register, kind, key, value)` – Ansichten listen Arten dynamisch
  (Diagnose-Inspektor), Filter per `subscribe`.
* Neue Befehle: Eintrag in der Handler-Tabelle des `command_router` (Funktion + `partial`).
* Neue Anlagenformate: Adapter in `adapter_registry.PLANT_ADAPTERS`.
* Neue Sprachen: `src/web/i18n/<code>.json` (Schlüsselvollständigkeit wird getestet).
* Neue SVG-Button-Aktionen: `SVG_ACTIONS` in `view_plant.js`.
* Neue Metriken: `metric_inc/set/observe` + Hilfetext in `describe_standard_metrics`.
