# Automation Frontend Control (AFC) – V0.001

**HMI/SCADA „Virtual Web Controller“** für das Automation-System: Anlagen steuern,
beobachten und orchestrieren – kompatibel mit Worker-Runtime, Master, Proxy-Gateway und den
Plant-Factory-Exporten.

* Webserver **aiohttp** mit zwei Listenern: Control-Web (HTTP/HTTPS) und **WS/WSS** (eigener
  Zertifikatsspeicher), Upstream über `websockets` zum Proxy-Gateway.
* Sensor-/Aktordaten **ausschließlich ereignisbasiert über WS/WSS**; generisches State-Register im
  Heap (Historie, Dokumente, Persistenz über `/api/v1/snapshot`).
* Oberfläche in **Vanilla JS/CSS/HTML** (keine Frameworks): Übersicht, Anlage (SVG live, Zoom,
  Inspektor), dynamische Bedienung, Trends (live + Historie), Alarme, Operationen, System,
  **Metriken (End-to-End-Kette)**, Diagnose, Einstellungen; **DE/EN/FR/ES/JA**; Light + 2× Dark.
* **100 % generischer Plant-Factory-Adapter** (hmi_ui v1/v2, Bundle, Projekt, SVG, Animationen,
  Styles, Alarme, SVG-Buttons über `data-afc-action`), rückwärtskompatibel und dokumentiert.
* Rein funktionaler Code (keine Klassen, keine Dekoratoren, keine Lambdas/Arrow-Functions),
  erzwungen durch ein Style-Gate.

## Schnellstart

```bash
./run.sh                  # Simulator mit Fake-Daten → http://localhost:8080
./test_all.sh             # Style-Gate + 34 Tests (optional --browser: Chromium-Smoke-Test + Screenshots)
./tools/gen_certs.sh      # zwei TLS-Stores erzeugen, dann AFC_SERVER__WEB__TLS__ENABLED=true … ./run.sh
```

Echtes Control-Plane: `AFC_PROXY_PASSWORD=… AFC_UPSTREAM__MODE=proxy ./run.sh` (URLs in
`cfg/afc_config.yaml` oder per `AFC_UPSTREAM__PROXY__*`). Ohne Control-Plane testen:
`./run_fake_proxy.sh` (spricht den echten Proxy-Vertrag). Docker: `docker compose up --build`.
Kubernetes: `deploy/kubernetes/` (Helm + Kustomize, unabhängiger Deploy-Layer).

## Dokumentation (`docs/`)

| Dokument | Inhalt |
| --- | --- |
| `DIAGNOSE_UND_ANFORDERUNGEN_V0001_DE.md` | Analyse der vier Pakete, Kommunikationsdiagnose, Anforderungsmatrix |
| `ARCHITEKTUR_V0001_DE.md` | Aufbau, Datenfluss, Register, Frontend, Sicherheit, Erweiterungspunkte |
| `PROTOKOLL_AFC_WS_V1_DE.md` | Browser-Protokoll `afc.ws.v1` (Frames, Befehle, Fehlercodes, Backpressure) |
| `ADAPTER_GUIDE_DE.md` | PF-Export-Adapter, Identitätsauflösung, Shards, Upstream, eigene Adapter |
| `DEPLOYMENT_DE.md` | Linux, Konfiguration, TLS-Stores, Proxy-Modus, Fake-Proxy, Docker, Betrieb |
| `METRIKEN_DE.md` | WS/WSS- und End-to-End-Metriken, Prometheus, PromQL |
| `HA_CLUSTER_DE.md` | HA/Cluster-Vorschau (nicht produktiv) |
| `TEST_UND_FREIGABE_V0001_DE.md` | Testumfang, Ergebnisse, Screenshots, bekannte Grenzen |
| `RELEASE_NOTES_V0001_DE.md` | Lieferumfang und Änderungen |
| `deploy/kubernetes/README_DE.md` | Helm/Kustomize |

## Struktur

```
afc.py · run.sh · run_simulator.sh · run_fake_proxy.sh · test_all.sh · Dockerfile · docker-compose.yml
cfg/      afc_config.yaml, certs/{control_web,wss,upstream}, plants/, shards/
src/      library/ adapter/ core/ web/{index.html,css,js,i18n,assets}
tools/    gen_certs.sh, check_style.py, fake_proxy.py, build_demo_plant.py, screenshots.py, build_release.py
test/     run_tests.py + test_*.py        deploy/kubernetes/  helm/ kustomize/        docs/
```

## Bekannte Grenzen (ehrlich)

* HA/Cluster ist **Vorschau**: statische Rollen, manueller Failover, keine Leader-Wahl.
* Der Kubernetes-Layer ist gerendert und validiert (`helm lint/template`), aber nicht in einem
  echten Cluster ausgerollt; der Docker-Build wurde in der Entwicklungsumgebung nicht ausgeführt.
* Aktor-Rückmeldungen im echten Control-Plane kommen nur über Operationsergebnisse; der
  AFC-Erweiterungsevent `actuator.state` (Readback-Strom) wird vom Simulator/Fake-Proxy geliefert.
* Browser-gemeldete Latenzen setzen synchronisierte Uhren voraus (Versatz wird geschätzt).

Lizenz/Urheber: projektintern. Version: siehe `VERSION`.
