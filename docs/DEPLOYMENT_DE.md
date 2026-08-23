# Deployment – Linux, TLS, Proxy-Modus, Docker

## 1. Schnellstart (Linux, Python ≥ 3.11)

```bash
unzip automation_frontend_control_v0001.zip && cd automation_frontend_control_v0001
./run.sh                        # legt .venv an, installiert aiohttp/websockets/PyYAML, startet mit Simulator
# → http://localhost:8080   (WS-Listener ws://localhost:8081/ws/afc/v1)
```

`./run.sh --help` zeigt die CLI (`--config`, `--upstream simulator|proxy`, `--port`, `--host`,
`--no-wss-listener`, `--print-config`, `--log-level`). Ohne venv: `pip install -r requirements.txt && python3 afc.py`.

Systemd-Beispiel:

```ini
[Unit]
Description=Automation Frontend Control
After=network-online.target
[Service]
User=afc
WorkingDirectory=/opt/afc
Environment=AFC_PROXY_PASSWORD=…      # oder EnvironmentFile=/etc/afc/afc.env (chmod 600)
ExecStart=/opt/afc/.venv/bin/python afc.py --config cfg/afc_config.yaml
Restart=always
[Install]
WantedBy=multi-user.target
```

## 2. Konfiguration

`cfg/afc_config.yaml` ist vollständig kommentiert. Jeder Schlüssel lässt sich per Umgebungsvariable
überschreiben: `AFC_<ABSCHNITT>__<SCHLÜSSEL>__<…>` (doppelter Unterstrich = Ebene), Werte werden als
YAML/JSON interpretiert (`true`, `8443`, `[node:fn-01]`, `{"a":1}`).

| Bereich | Wichtige Schlüssel |
| --- | --- |
| `afc` | `instance_id`, `site_id`, `data_dir`, `default_language`, `default_theme` |
| `server.web` | Control-Web Host/Port, `tls.*` (Store `cfg/certs/control_web`) |
| `server.wss` | WS/WSS Listener Host/Port/Pfad, `public_url` (Ingress/Reverse-Proxy), `tls.*` (Store `cfg/certs/wss`) |
| `server` | `access_token`, `readonly_token`, `origin_allowlist`, `max_clients`, `delta_flush_ms`, `client_queue_maxsize` |
| `upstream` | `mode` (`simulator`/`proxy`), `proxy.*` (URLs, `auth.mode` session/bearer, `tls.cafile`, Filter, Scopes, Timeouts), `simulator.*` |
| `register` | `history_points`, `persistence.*` (Pfad, Autosave, Restore) |
| `plants` | `directory`, `default` |
| `config_sources.shards` | lokale V9/V8-Shards als Struktur-Fallback |
| `cluster` | HA-Vorschau (`docs/HA_CLUSTER_DE.md`) |

## 3. TLS – zwei Stores + Upstream-CA

```bash
./tools/gen_certs.sh --host afc.example.org --ip 10.0.0.5     # erzeugt je eine CA + Serverzertifikat
AFC_SERVER__WEB__TLS__ENABLED=true AFC_SERVER__WSS__TLS__ENABLED=true ./run.sh
# → https://afc.example.org:8080, wss://afc.example.org:8081/ws/afc/v1
```

| Store | Zweck | Dateien |
| --- | --- | --- |
| `cfg/certs/control_web/` | HTTPS des Control-Web-Listeners | `server.crt`, `server.key`, `ca.crt` (+ `ca.key` nur bei selbst erzeugter CA) |
| `cfg/certs/wss/` | WSS des WebSocket-Listeners | dito |
| `cfg/certs/upstream/` | CA des Proxy-Gateways (`upstream.proxy.tls.cafile`) | `ca.crt` ablegen |

Produktiv: Zertifikate der eigenen PKI unter denselben Dateinamen ablegen; `require_client_cert: true`
aktiviert mTLS (Browser-Zertifikat erforderlich). Die CAs der Stores müssen auf den
Bedienstationen vertrauenswürdig sein (Browser-Import oder Betriebssystem-Store).

## 4. Proxy-Modus (echtes Control-Plane)

```bash
cp proxy-gateway-ca.crt cfg/certs/upstream/ca.crt
export AFC_PROXY_PASSWORD='…'          # Session-Login (automation_session + automation_csrf)
# oder: export AFC_PROXY_BEARER='…' und AFC_UPSTREAM__PROXY__AUTH__MODE=bearer
AFC_UPSTREAM__MODE=proxy \
AFC_UPSTREAM__PROXY__WSS_URL=wss://proxy.example.org:8443 \
AFC_UPSTREAM__PROXY__HTTPS_URL=https://proxy.example.org:8444 \
AFC_UPSTREAM__PROXY__ORIGIN=https://proxy.example.org:8444 ./run.sh
```

Der Adapter meldet sich an, öffnet `/ws/v1/control` und `/ws/v1/events`, abonniert die
konfigurierten Filter, lädt `runtime.status`, `nodes.list` und alle Konfigurations-Scopes und
verbindet bei Abbruch mit Backoff neu (Replay ab `last_event_id`, Resync bei Bedarf).
Die Ansicht **System → Upstream** und `GET /api/v1/status` zeigen Zustand, Generation, Sequenz
und Statistik.

### Test ohne Control-Plane: Fake-Proxy-Gateway

```bash
./run_fake_proxy.sh --port 8444                       # Benutzer admin / admin-secret, ws/http
AFC_PROXY_PASSWORD=admin-secret AFC_UPSTREAM__MODE=proxy \
AFC_UPSTREAM__PROXY__WSS_URL=ws://127.0.0.1:8444 AFC_UPSTREAM__PROXY__HTTPS_URL=http://127.0.0.1:8444 \
AFC_UPSTREAM__PROXY__ORIGIN=http://127.0.0.1:8444 AFC_UPSTREAM__PROXY__TLS__CAFILE= ./run.sh
```

Mit `--tls-cert/--tls-key` (z. B. aus `cfg/certs/wss/`) läuft das Fake-Gateway über WSS/HTTPS –
dann `cfg/certs/upstream/ca.crt` auf die passende CA setzen und `wss://`/`https://` verwenden.

## 5. Docker / Compose

```bash
docker build -t afc:0.0.1 .
docker run --rm -p 8080:8080 -p 8081:8081 -v afc-data:/data afc:0.0.1
docker compose up --build                  # Simulator-Demo
docker compose --profile fake-proxy up     # zusätzlich Fake-Proxy-Gateway auf :8444
```

Das Image läuft als Benutzer `afc` (UID 10001), `/data` ist das persistente Volume,
`cfg/certs` und `cfg/plants` werden als Volumes eingebunden. Hinweis: Der Image-Build wurde
in der Entwicklungsumgebung nicht ausgeführt (kein Docker-Daemon); das Dockerfile ist
standardkonform und schlank, bitte beim ersten Build prüfen.

Kubernetes: `deploy/kubernetes/README_DE.md`.

## 6. Betrieb

| Endpunkt | Zweck |
| --- | --- |
| `GET /api/v1/health/live`, `GET /api/v1/health/ready[?role=active]` | Probes |
| `GET /api/v1/status` | Konfiguration (ohne Geheimnisse), Register, Upstream, Hub, Persistenz, Cluster, TLS-Stores, Aktionen |
| `GET /metrics`, `GET /api/v1/metrics` | Prometheus / JSON |
| `GET /api/v1/register`, `GET /api/v1/logs`, `GET /api/v1/plants[/{id}[/svg]]`, `GET /api/v1/i18n` | Diagnose |
| `GET/POST /api/v1/snapshot`, `POST /api/v1/snapshot/load`, `POST /api/v1/snapshot/import`, `GET /api/v1/snapshot/status` | Persistenz |

Logs gehen nach stdout (Level `afc.log_level`); die letzten 1000 Zeilen sind in der Ansicht
**Diagnose** live sichtbar. Daten liegen unter `afc.data_dir` (Snapshot, Cluster-Lease).

## 7. Reverse-Proxy / Ingress

Beide Listener können hinter einem Reverse-Proxy auf einem Host zusammengeführt werden:
`/ws/afc/v1` → Port 8081 (WebSocket-Upgrade, lange Timeouts), alles andere → Port 8080.
`server.wss.public_url` (z. B. `wss://afc.example.org/ws/afc/v1`) sorgt dafür, dass der Browser
die öffentliche Adresse erhält. `server.origin_allowlist` auf die öffentlichen Origins setzen.
