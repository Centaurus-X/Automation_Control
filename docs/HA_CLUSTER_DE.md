# HA-/Cluster-Szenario (Vorschau – nicht produktiv)

AFC V0.001 bereitet den Clusterbetrieb des Web-Control-Interfaces vor. Die Bausteine sind
implementiert, getestet und in Helm/Kustomize abgebildet – **sie sind aber ausdrücklich
nicht für den produktiven Betrieb freigegeben** (`production_ready: false` erscheint in
jedem Status, jeder Welcome-Frame und jeder Ansicht).

## 1. Was heute funktioniert

| Baustein | Stand |
| --- | --- |
| Rollenmodell `active` / `standby` (`cluster.mode: active-standby`) | implementiert (statisch über Konfiguration/Umgebung) |
| Schreibfencing auf Standby (`standby_read_only`, Browser-Sitzungen schreibgeschützt) | implementiert, getestet (`test/test_cluster_preview.py`) |
| Snapshot-Replikation Standby ← Aktiv über `GET /api/v1/snapshot` (`cluster.sync`) | implementiert, getestet |
| Rollenbewusste Readiness (`/api/v1/health/ready?role=active`) für Load-Balancer/Kubernetes | implementiert, getestet |
| Cluster-Entität `cluster:<instance>` im Register, Metriken `afc_cluster_role`, `afc_cluster_sync_total` | implementiert |
| Datei-Lease (`data/cluster_lease.json`) als Platzhalter für eine spätere Leader-Wahl | implementiert (nur Heartbeat-Schreiben, keine Auswertung) |
| Kubernetes: Standby-Deployment + Service, Service-Selektor nur `afc.role=active` | implementiert (`ha.enabled`, Overlay `ha-preview`) |

Ablauf: Jeder Browser verbindet sich über den Service/Ingress mit dem **aktiven** Pod. Die
Standby-Instanz hält über den Snapshot-Sync (Standard alle 30 s) einen aktuellen Registerstand
und verbindet sich zusätzlich selbst mit dem Upstream, damit Live-Werte auch dort sichtbar sind.
Schreibbefehle werden auf dem Standby mit `standby_read_only` abgewiesen.

## 2. Was bewusst fehlt (vor Produktion zu liefern)

1. **Automatischer Failover / Leader-Wahl** – die Rolle ist statisch; der Wechsel erfolgt manuell
   (Umgebungsvariable `AFC_CLUSTER__ROLE` tauschen, neu ausrollen, Service-Selektor folgt dem Label).
2. **Sitzungsübernahme** – Browser verbinden sich nach einem Wechsel neu (Client-Reconnect mit
   frischem Snapshot ist vorhanden, Pending-Befehle werden als `connection_closed` gemeldet).
3. **Konfliktauflösung** – der Snapshot-Import auf dem Standby überschreibt lokal neuere Werte;
   bei gleichzeitigen Schreibbefehlen auf zwei Instanzen gibt es keine Arbitrierung.
4. **Gemeinsamer Speicher** – Persistenz ist je Instanz (PVC). Für einen echten Cluster sind ein
   geteilter Snapshot-Speicher oder ein Replikationsprotokoll nötig.
5. **Lease/Quorum** – die Datei-Lease ist nur ein Platzhalter; produktiv braucht es eine
   Kubernetes-Lease (coordination.k8s.io) oder einen externen Koordinator.
6. **Upstream-Sitzungen** – jede Instanz hält eine eigene Proxy-Sitzung; Dedupe von
   Schreibbefehlen über Idempotency-Keys ist vorhanden, aber nicht clusterweit getestet.

## 3. Konfiguration

```yaml
cluster:
  enabled: true
  mode: active-standby
  role: standby                   # active | standby
  peers:
    - {instance_id: afc-01, url: https://afc-01:8080, role: active}
  lease: {path: cluster_lease.json, ttl_s: 15}      # relativ zu afc.data_dir
  sync: {enabled: true, interval_s: 30, include_history: true, verify_tls: true}
```

Als Umgebungsvariablen: `AFC_CLUSTER__ENABLED=true AFC_CLUSTER__MODE=active-standby
AFC_CLUSTER__ROLE=standby AFC_CLUSTER__PEERS='[{"instance_id":"afc-01","url":"http://afc:8080","role":"active"}]'`.

## 4. Lokales Szenario (zwei Prozesse)

```bash
# Terminal 1 – aktiv
AFC_AFC__INSTANCE_ID=afc-a AFC_CLUSTER__ENABLED=true AFC_CLUSTER__MODE=active-standby AFC_CLUSTER__ROLE=active ./run.sh
# Terminal 2 – standby auf anderen Ports
AFC_AFC__INSTANCE_ID=afc-b AFC_SERVER__WEB__PORT=8090 AFC_SERVER__WSS__PORT=8091 \
AFC_REGISTER__PERSISTENCE__PATH=data/standby_snapshot.json \
AFC_CLUSTER__ENABLED=true AFC_CLUSTER__MODE=active-standby AFC_CLUSTER__ROLE=standby \
AFC_CLUSTER__SYNC__ENABLED=true AFC_CLUSTER__SYNC__INTERVAL_S=5 \
AFC_CLUSTER__PEERS='[{"instance_id":"afc-a","url":"http://127.0.0.1:8080","role":"active"}]' ./run.sh
```

`http://localhost:8090` zeigt die Standby-Oberfläche (Banner „schreibgeschützt“, Einstellungen →
Infrastruktur → HA/Cluster). Ein Failover-Test: Terminal 1 beenden, Terminal 2 mit
`AFC_CLUSTER__ROLE=active` neu starten, Browser verbinden sich automatisch neu.

## 5. Kubernetes

Siehe `deploy/kubernetes/README_DE.md` (Helm `ha.enabled=true`, Kustomize-Overlay `ha-preview`).
Der aktive Pod hat `readinessProbe: /api/v1/health/ready?role=active`, der Standby nur
`/api/v1/health/ready`; der Haupt-Service selektiert `afc.role=active`.
