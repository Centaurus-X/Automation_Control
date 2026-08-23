# Metriken – WS/WSS und End-to-End-Produktionskette

AFC misst die gesamte Kette **Feldwert → Runtime → Proxy-Gateway → AFC → Browser** (und
zurück für Befehle) ohne externe Bibliotheken: ein In-Heap-Register (`src/library/metrics.py`)
mit Zählern, Gauges und Histogrammen im Prometheus-Format.

| Zugang | Pfad | Inhalt |
| --- | --- | --- |
| Prometheus | `GET /metrics` (Control-Web **und** WSS-Listener) | Text-Exposition, Namensraum `afc_` |
| JSON | `GET /api/v1/metrics` | `metrics_snapshot` (Zähler, Gauges, Histogramm-Zusammenfassungen) |
| WebSocket | `metrics.get` | Snapshot + Register-/Hub-/Upstream-Status für die Ansicht **Metriken** |
| Browser | `client.metrics` alle 10 s (erste Meldung nach 2,5 s) | Render-Latenz, Sensor-E2E, RTT, angewendete Entitäten |

## 1. Die Kette und ihre Messpunkte

```
 issued_at (Envelope)        AFC ingest          Register-Änderung      Frame gesendet        im Browser angewendet
 ─────┬─────────────────────────┬──────────────────────┬──────────────────────┬──────────────────────┬────►
      │ upstream_event_age_s    │ ingest_seconds       │ ws_fanout_latency_s  │ (Netz) + ws_client_render_s │
      └──────────────────────────────── e2e_sensor_latency_seconds (Browser meldet issued_at → paint) ─┘

 Browser-Befehl ─► command_handler_seconds ─► upstream_command_latency_seconds (request → accepted)
                                            ─► upstream_operation_latency_seconds (accepted → CONFIRMED/FAILED)
 Browser ping ─► pong : ws_client_roundtrip_seconds
```

| Metrik | Typ | Labels | Bedeutung |
| --- | --- | --- | --- |
| `afc_upstream_event_age_seconds` | Histogramm | `adapter` | `issued_at` des Envelopes → Eintreffen in AFC (Uhrensynchronität vorausgesetzt) |
| `afc_ingest_seconds` | Histogramm | `event_type` | Dauer der Registerabbildung eines Envelopes |
| `afc_ws_fanout_latency_seconds` | Histogramm | – | Registeränderung → Delta-Frame in der Sitzungs-Warteschlange |
| `afc_ws_client_render_latency_seconds` | Histogramm | – | Frame im Browser empfangen → im Store angewendet (Parsen + Anwenden, vom Client gemeldet) |
| `afc_e2e_sensor_latency_seconds` | Histogramm | – | Sensor-Envelope `issued_at` → Darstellung im Browser (vom Client gemeldet) |
| `afc_ws_client_roundtrip_seconds` | Histogramm | – | Ping/Pong Browser ↔ AFC (Server-Ping und Client-Ping) |
| `afc_command_handler_seconds` | Histogramm | `action` | Dauer eines Browser-Befehls im AFC-Router |
| `afc_upstream_command_latency_seconds` | Histogramm | `adapter, action` | `command.request` → `command.accepted/rejected` |
| `afc_upstream_operation_latency_seconds` | Histogramm | `adapter` | `operation.accepted` → terminaler Zustand |
| `afc_ws_delta_batch_size` | Histogramm (1…1000) | – | Entitäten pro Delta-Frame |

Standard-Buckets: 1 ms … 30 s (Prometheus-kompatibel, `le`-Labels). Die Ansicht
**Metriken** schätzt p50/p90/p99 aus den kumulativen Buckets (lineare Interpolation,
gleiches Verfahren wie `histogram_quantile`).

## 2. WS/WSS-Betriebsmetriken

| Metrik | Typ | Labels |
| --- | --- | --- |
| `afc_ws_connections_total` / `afc_ws_connections_active` | Zähler / Gauge | – |
| `afc_ws_rejections_total` | Zähler | `reason` = `authentication`, `origin`, `connection_limit` |
| `afc_ws_messages_total` | Zähler | `direction` (in/out), `frame_type` |
| `afc_ws_bytes_total` | Zähler | `direction` |
| `afc_ws_queue_depth` | Gauge | – (maximale Warteschlangentiefe über alle Sitzungen) |
| `afc_ws_drops_total` | Zähler | `reason` (`backpressure`, `queue_full`), `frame_type` |
| `afc_ws_client_applied_entities_total` | Zähler | – |

## 3. Upstream, Register, Befehle, Betrieb

| Metrik | Typ | Labels |
| --- | --- | --- |
| `afc_upstream_state` | Gauge (1 = verbunden) | `adapter`, `mode` |
| `afc_upstream_reconnects_total` | Zähler | `adapter` |
| `afc_upstream_events_total` | Zähler | `adapter`, `event_type` |
| `afc_upstream_replay_lag_events` | Gauge | `adapter` |
| `afc_upstream_commands_total` | Zähler | `adapter`, `action`, `outcome` |
| `afc_commands_total` | Zähler | `action`, `outcome` (Browser-Befehle) |
| `afc_register_entities` / `afc_register_seq` | Gauge | `kind` / – |
| `afc_persistence_total` | Zähler | `operation`, `outcome` |
| `afc_http_requests_total` | Zähler | `route`, `status` |
| `afc_cluster_role` | Gauge (1 = aktiv) | `instance`, `mode` |
| `afc_cluster_sync_total` | Zähler | `outcome` |

## 4. Beispiel-Abfragen (PromQL)

```promql
# p95 Ende-zu-Ende Sensor → Browser
histogram_quantile(0.95, sum(rate(afc_e2e_sensor_latency_seconds_bucket[5m])) by (le))

# Anteil verworfener Frames (Backpressure)
sum(rate(afc_ws_drops_total[5m])) / sum(rate(afc_ws_messages_total{direction="out"}[5m]))

# Upstream-Verfügbarkeit
avg_over_time(afc_upstream_state[1h])

# Operationen, die nicht CONFIRMED enden
sum(rate(afc_upstream_commands_total{action="actuator.request",outcome!="ok"}[15m]))
```

## 5. Hinweise

* Browser-gemeldete Latenzen setzen synchronisierte Uhren voraus; der Client schätzt
  den Uhrenversatz über `hello.ack`/`ping` (`clock.offset_ms`) und korrigiert die E2E-Werte.
* Histogramme werden pro Instanz im Heap gehalten und **nicht** persistiert; ein Neustart setzt sie zurück.
* Der ServiceMonitor des Helm-Charts liest `/metrics` vom Control-Web-Port (HTTPS optional).
