# Test und Freigabe – AFC V0.001

Stand: 2026-08-23. Alle Prüfungen wurden in der Entwicklungsumgebung (Linux, Python 3.11,
aiohttp 3.14, websockets 17, Chromium via Playwright) ausgeführt. Reproduktion: `./test_all.sh --browser`.

## 1. Release-Gate (automatisiert)

| Stufe | Werkzeug | Ergebnis |
| --- | --- | --- |
| Kompilierung | `python3 -m compileall` | ok |
| Style-Gate | `tools/check_style.py` (Python-AST: keine Klassen/Lambdas/Dekoratoren; TypeScript-AST: keine Klassen/Arrow-Functions/Method-Shorthand) | 41 Python-, 24 JavaScript-Dateien, **0 Verstöße** |
| Lint | `pyflakes src tools test afc.py` | sauber |
| Tests | `test/run_tests.py` (funktionaler Runner, pytest-kompatibel) | **34 Tests, 0 Fehler** (≈ 13 s) |
| Browser-Smoke-Test | `tools/screenshots.py` (Chromium) | **0 Konsolenfehler/-warnungen, 0 fehlgeschlagene Requests**, 30 Screenshots |

## 2. Testumfang

| Modul | Abgedeckt |
| --- | --- |
| `test_library.py` | kanonische JSON-Fingerprints (Control-Plane-Regel), strikter JSON-Parser, Ringpuffer (Überschreiben, Filter, Ausdünnung), Metrikregister + Prometheus-Text, SVG-Sanitizer (Scripts/on*/javascript:, Snapshot-Extraktion), Konfigurationsschichten (Defaults < YAML < Umgebung) |
| `test_register_and_adapters.py` | Register (put/patch/delete/Historie/Listener/Snapshot/changes_since/Dokumente/Persistenz-Roundtrip), V9/V8-Erkennung, Entitäten + Skalierung + UUID-Ableitung, Merge mehrerer Shards, PF-Adapter Demo-Anlage (16 Bindungen, exakte Identität je Bindung, Mehrdeutigkeits-Hinweise, SVG-Buttons, 0 unaufgelöst), unverändertes PF-Projekt test4, Adapter-Registry, Simulation (Sensorwerte, Operation ROUTED→CONFIRMED mit Readback, CAS-Vorschlag angenommen + veralteter Vorschlag abgelehnt), `actuator.state`-Erweiterung |
| `test_server_e2e.py` | HTTP-Oberfläche (Bootstrap, Health, Status, Prometheus, Anlagen, SVG, statische Dateien, i18n), WS-Protokoll (Welcome→Subscribe→Snapshot→Live-Deltas, `actuator.write` bis CONFIRMED, `state.set` bis aktualisierter Zustand, History, Metriken, `plant.get`, Client-Metriken, Ablehnungen), Persistenz speichern/laden + gemeinsame Einstellungen, Zugriffstoken + schreibgeschützte Sitzungen, separater WSS-Listener, Backpressure (kritische Frames bleiben) |
| `test_upstream_proxy.py` | echter Proxy-Client gegen das Fake-Gateway: Session-Login + CSRF + Idempotency, Lese-/Schreibbefehle, Ereignisse (`sensor.value`, `operation.*`, `command.ack`), Reconnect nach serverseitigem Close mit Replay-Cursor, Bearer-Modus, `replay.resync_required`, vollständige AFC-Laufzeit im Proxy-Modus ohne lokale Shards (Struktur ausschließlich aus Spiegeln) |
| `test_cluster_preview.py` | Active/Standby: Snapshot-Replikation, Schreibfencing (`standby_read_only`), rollenbewusste Readiness, Cluster-Metriken |
| `test_frontend_static.py` | JS-Syntax aller Module, i18n-Vollständigkeit (5 Sprachen × 453 Schlüssel, Platzhalter-Konsistenz, alle verwendeten Schlüssel vorhanden), Icon-Sprite, Asset-Referenzen, Style-Gate |

## 3. Browser-Verifikation (Chromium)

Der Smoke-Test lädt die echte Oberfläche gegen den laufenden Server und

* öffnet alle 10 Ansichten in **Dark/DE**, **Light/EN** und **Dark-Contrast/JA** (30 Screenshots in `docs/screenshots/`),
* wählt ein SVG-Element (Inspektor zeigt Metadaten, Wert, Rohwert, Qualität, Historien-Chart),
* schaltet einen Aktor in der Bedienansicht (Bestätigungsdialog → Operation → `CONFIRMED`),
* prüft Einstellungen (6 Abschnitte) und sammelt Client-Statistiken (Frames, Updates, E2E-Latenz).

Zusätzlich manuell/skriptgestützt verifiziert: SVG-Buttons (`data-afc-action`) – Klick → Bestätigung →
Aktor CONFIRMED bzw. Ansichtswechsel; HTTPS + WSS mit den erzeugten CAs (Browser über
`https://…:8443`, WebSocket `wss://…:8444`); interaktive Einzeldatei `demo/afc_standalone.html`
(alle Ansichten, SVG-Button, Aktor-Schreiben, Metriken – ohne Server).

## 4. Nicht ausgeführt / offen (ehrlich)

* **Docker-Build** und **Kubernetes-Rollout**: kein Docker-Daemon und kein Cluster in der Umgebung.
  Dockerfile, Compose, Helm (`helm lint`/`helm template` ok) und Kustomize (YAML validiert) sind
  vorbereitet, aber nicht gegen eine echte Registry/einen Cluster geprüft.
* **Echtes Proxy-Gateway**: der Client wurde gegen das Fake-Gateway getestet, das den dokumentierten
  Vertrag nachbildet; Abweichungen des Produktiv-Gateways (z. B. weitere Pflichtfelder) müssen beim
  ersten Anschluss geprüft werden (Diagnose-Ansicht, `afc.upstream.proxy`-Logs).
* **HA/Cluster**: Vorschau, siehe `HA_CLUSTER_DE.md`.
* **Last**: keine Lasttests mit vielen Browsern; Backpressure-Mechanik ist getestet, Dimensionierung
  (`client_queue_maxsize`, `delta_flush_ms`) ist zu verifizieren.
* **Barrierefreiheit**: ARIA-Rollen, Fokus, Tastaturnavigation und Kontrast-Theme sind umgesetzt;
  ein Screenreader-Test wurde nicht durchgeführt.

## 5. Freigabeempfehlung

V0.001 ist als **Integrations-/Pilotstand** freigegeben: Simulatorbetrieb und Proxy-Modus
(gegen den dokumentierten Vertrag) sind vollständig, getestet und dokumentiert. Vor dem
Produktivbetrieb: Anschluss an das reale Proxy-Gateway verifizieren, Zertifikate der eigenen PKI
einspielen, Zugriffstoken/Origin-Allowlist setzen, Container-Build in der Ziel-CI prüfen.
