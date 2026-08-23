# Release Notes – AFC V0.001 (0.0.1)

Erstes vollständiges Release des **Automation Frontend Control** (HMI/SCADA Virtual Web Controller).

## Lieferumfang

* Server: aiohttp, zwei Listener (Control-Web HTTP/HTTPS, WS/WSS mit eigenem TLS-Store), Upstream-CA-Ordner,
  State-Register (Heap, Historie, Dokumente, Persistenz), WS-Hub (Deltas, Backpressure), Command-Router
  (Aktor-Schreiben mit Readback-Lifecycle, State-Parameter als CAS-Proposal, Prozess aktiv/inaktiv, 30 Aktionen).
* Upstream-Adapter: Proxy-Gateway-Client (`automation.proxy.websocket.v1`, Session/Bearer, CSRF, Replay/Resync,
  Reconnect) und Simulator (Fake-Daten, Operationen, Konfigurationsspiegel, Aktor-Readback).
* Adapter: V9/V8-Shards → `afc.entities.v1`; Plant-Factory-Export → `afc.plant.v1` (hmi_ui v1/v2, Bundle/Projekt/SVG,
  Styles, Alarme, Event-Animationen, SVG-Buttons), Identitätsauflösung mit Report.
* Frontend: Vanilla JS/CSS/HTML, 10 Ansichten, DE/EN/FR/ES/JA, Light + Dark + Dark-Contrast, Barrierefreiheit
  (ARIA, Tastatur, Schriftskalierung, reduzierte Bewegung), zentrales Einstellungsmenü.
* Metriken: Prometheus `/metrics`, Ansicht **Metriken** mit End-to-End-Kette (p50/p90/p99), Browser-Selbstmeldungen.
* HA/Cluster-Vorschau (Active/Standby, Snapshot-Sync, Fencing, rollenbewusste Readiness) – nicht produktiv.
* Deployment: `run.sh`, `gen_certs.sh`, Dockerfile/Compose, unabhängiger Kubernetes-Layer (Helm + Kustomize).
* Qualität: Style-Gate (Python-AST + TypeScript-AST), 34 Tests (Bibliothek, Register, Adapter, Simulation, Server-E2E,
  Proxy-Adapter gegen Fake-Gateway, Cluster-Vorschau, Frontend-Statik), Chromium-Smoke-Test mit Screenshots.
* Demo-Anlagen: `demo_reactor` (generierter PF-PID-V1-Export, 16 Bindungen, 2 SVG-Buttons) und
  `plant_factory_test4` (unverändertes Editor-Projekt).

## Bekannte Einschränkungen

Siehe `README.md` und `docs/TEST_UND_FREIGABE_V0001_DE.md`.
