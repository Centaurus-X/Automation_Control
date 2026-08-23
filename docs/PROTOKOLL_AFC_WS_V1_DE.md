# AFC WebSocket-Protokoll `afc.ws.v1`

Das Browser-Protokoll zwischen der Web-Oberfläche und dem AFC-Server. Es ist bewusst
schmal, rein ereignisbasiert und vollständig in JSON (Textframes, keine Binärframes).
Transport ist ausschließlich WS/WSS – HTTP dient nur dem Bootstrap, statischen
Dateien und Betriebs-Endpunkten.

```
Browser ──(WS/WSS  /ws/afc/v1)──► AFC  ──(WSS automation.proxy.websocket.v1)──► Proxy Gateway ──► Master ──► Worker
```

## 1. Verbindungsaufbau

| Schritt | Richtung | Frame |
| --- | --- | --- |
| 1 | Browser → HTTP | `GET /api/v1/bootstrap` liefert `ws_url` (`ws://host:8081/ws/afc/v1`, `wss://…` bei TLS oder `server.wss.public_url`) |
| 2 | Browser → AFC | WebSocket öffnen (`?token=…` falls `server.access_token` gesetzt; alternativ Cookie `afc_token`) |
| 3 | AFC → Browser | **`welcome`** – immer der erste Frame: `session_id`, `server{instance_id, site_id, version, protocol, upstream_mode, delta_flush_ms, default_language, default_theme, cluster, features}`, `plants[]`, `actions[]`, `read_only` |
| 4 | Browser → AFC | `hello` `{client:{lang, theme, user_agent, version}, client_ts, subject?}` → `hello.ack {server_ts, client_ts}` (Uhrenversatz) |
| 5 | Browser → AFC | `subscribe {request_id, filters:[{kind, pattern}], snapshot:true}` |
| 6 | AFC → Browser | `subscription.accepted {request_id, filters, seq}` danach `snapshot {seq, ts, entities:{id: entity}, documents:[…]}` |
| 7 | AFC → Browser | laufend `update {seq, ts, entities:[change…]}` (koalesziert alle `delta_flush_ms`), `documents`, `ping`, `log` |

Filter-Syntax: `kind` ist die Entitätsart (`sensor`, `actuator`, `state`, `node`, `operation`, …
oder `*`), `pattern` ein `fnmatch`-Muster über den Schlüssel (`*`, `62671112-*`, `*:1`).
Leere Filterliste = alles.

## 2. Entitäten (`afc.register`)

Jede Entität hat die Form

```json
{"id": "sensor:<controller_uuid>:<sensor_id>", "kind": "sensor", "key": "<controller_uuid>:<sensor_id>",
 "value": {…}, "meta": {…}, "ts": 1787450000.12, "seq": 1234, "created_seq": 23, "updates": 17}
```

| kind | key | value (Auszug) |
| --- | --- | --- |
| `sensor` | `uuid:sensor_id` | `value` (Engineering), `raw`, `unit`, `quality`, `label`, `node_id`, `controller_id` |
| `actuator` | `uuid:actuator_id` | `value`, `raw`, `command_value`, `readback`, `quality`, `pending_operation_id`, `terminal_state`, `state_source` |
| `state` | `state_id` | `p_id`, `mode_id`, `mode`, `value_id`, `state_value`, `active`, `parameters{…}`, `io_refs`, `state_type`, `owner_node_id` |
| `process` | `p_id` | `name`, `states[]`, `active` |
| `operation` | `operation_id` | `state`, `terminal_state`, `requested_value`, `result{readback, readback_verified, success, code}`, `created_ts`, `updated_ts`, `principal` |
| `proposal` | `proposal_id` | `accepted`, `code`, `scope`, `scope_revision`, `fingerprint`, `authority_epoch` |
| `node` | `node_id` | `online`, `observed_state`, `desired_state`, `admission_state`, `last_seen_ts`, `endpoint` |
| `controller` | `controller_uuid` | `controller_key`, `node_id`, `tags`, `kind` |
| `config` | `scope` | `scope_revision`, `fingerprint`, `authority_epoch`, `stale`, `sections{…}`, `has_document` |
| `alarm` | `alarm_id` | gemeinsamer Alarmzustand (`active`, `severity`, `acked`, `count`, `raised_ts`, `cleared_ts`) |
| `upstream` | adapter | `state`, `mode`, `statistics`, `bootstrap` |
| `cluster` | instance_id | `role`, `writable`, `peers`, `sync`, `production_ready:false` |
| `runtime`, `ack`, `event` | – | Runtime-Status, Command-Acks, unbekannte Ereignistypen |

Dokumente (große Objekte, nicht in `update`): `entities` (Entitätenmodell), `config:<scope>`
(gespiegelte Konfiguration), `settings` (gemeinsame Einstellungen). Sie werden über
`documents`-Frames angekündigt und mit `document.get` geladen.

## 3. Befehle

```json
{"protocol": "afc.ws.v1", "type": "command", "request_id": "c-42", "action": "actuator.write",
 "payload": {"controller_uuid": "…", "actuator_id": 4, "value": true}}
```

Antworten (immer mit derselben `request_id`):

* `command.accepted {state, operation_id}` – angenommen; bei Schreibbefehlen ist `state` der
  Upstream-Zustand (`ROUTED`, `relayed`, …), das Ergebnis kommt über `update`-Frames der
  Entitäten `operation`/`proposal`/`actuator`/`state`.
* `command.result {result}` – Lesebefehle liefern zusätzlich das Ergebnis.
* `command.rejected {code, message, details?}` – Codes: `invalid_payload`, `not_found`,
  `authorization_denied`, `standby_read_only`, `not_ready`, `timeout`, `internal_error`,
  Upstream-Codes werden 1:1 durchgereicht (`conflict`, `worker_not_synchronised`, …).

| Aktion | Payload | Wirkung |
| --- | --- | --- |
| `actuator.write` | `controller_uuid, actuator_id, value, idempotent?` | Validierung (Coil bool, Register numerisch im Engineering-Bereich) → `actuator.request` am Upstream; optimistische `operation`-Entität, Aktor `pending_operation_id` bis zum terminalen Ergebnis |
| `state.set` | `state_id, mode_id?, value_id?, parameters{…}` | Compare-and-Set-Vorschlag (`config.propose` mit `replace_field`, `expected_value_hash`) gegen den Scope des Zustands; Ergebnis als `proposal`, Spiegel wird neu geladen |
| `process.active` | `p_id, active` | aktiviert/deaktiviert die Prozesszustände eines Prozesses (`value_id` 1/2) als Vorschlag |
| `history.get` | `ids[], since?, until?, limit?` | Historienreihen `[[ts, value], …]` (ausgedünnt auf `limit`) |
| `snapshot.get` | `kinds?` | vollständiger Registerauszug |
| `document.get` | `name` | Dokument |
| `plant.list` / `plant.get` / `plant.reload` | `plant_id` | Anlagenpakete (`afc.plant.v1`) |
| `persist.save` / `persist.load` | – | Snapshot speichern / laden |
| `upstream.status` / `upstream.reconnect` | – | Upstream-Adapter |
| `alarm.ack` / `alarm.state` | `alarm_id, …` | gemeinsamer Alarmzustand (von Browsern publiziert) |
| `settings.get` / `settings.set` | `settings{…}` | gemeinsame Einstellungen (Dokument `settings`) |
| `metrics.get` | – | Metrik-Snapshot + Register-/Hub-/Upstream-Status |
| `client.metrics` | `render_latency_ms, sensor_e2e_ms, roundtrip_ms, applied_entities` | Browser-Selbstmeldung (schließt die E2E-Messkette) |
| `ping` | `client_ts` | Umlaufzeit |
| Passthrough | `runtime.status, nodes.list, node.get, config.get, config.history, operation.get, sites.list, audit.list, node.state.set, node.drain` | 1:1 an das Proxy-Gateway (Aktionsregister), Antwort als `command.result` |

Schreibbefehle werden abgelehnt, wenn die Sitzung schreibgeschützt ist (`readonly_token`)
oder die Instanz ein Standby-Replikat ist (`standby_read_only`).

## 4. Weitere Frames

| Frame | Inhalt |
| --- | --- |
| `ping` / `pong` | Server-Ping alle `ping_interval_s`; Browser antwortet `pong {server_ts}` → Metrik `ws_client_roundtrip_seconds` |
| `log` | `{entry:{seq, ts, level, logger, message}}` – Serverlog für die Diagnose-Ansicht (nur an abonnierte Sitzungen) |
| `documents` | `{documents:[{name, meta, seq}]}` – geänderte Dokumente |
| `error` | `{code, message}` – Protokollfehler (`invalid_payload`, `internal_error`) |

## 5. Backpressure und Grenzen

* Pro Sitzung eine Ausgabewarteschlange (`client_queue_maxsize`, Standard 512). Ist sie voll,
  werden **nicht-kritische** Frames (`update`, `log`, `ping`) verworfen und gezählt
  (`ws_drops_total`); kritische Frames (`welcome`, `snapshot`, `command.*`) bleiben erhalten.
  Läuft auch das über, wird die Verbindung mit Code 1013 geschlossen.
* `max_message_bytes` (1 MiB) pro Frame, `max_clients` (256) pro Instanz, Binärframes sind verboten.
* `request_id`: `[A-Za-z0-9._:-]{1,128}`.
* Der Browser-Client (`src/web/js/ws_client.js`) verbindet mit exponentiellem Backoff neu
  (1 s … 20 s), abonniert erneut und erhält einen frischen Snapshot.
