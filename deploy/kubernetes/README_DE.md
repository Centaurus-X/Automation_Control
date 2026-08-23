# AFC auf Kubernetes – unabhängiger Deploy-Layer

Dieser Ordner ist ein **eigenständiger Deploy-Layer**: Er enthält keinen Anwendungscode und
kann unabhängig vom AFC-Release versioniert, erweitert oder durch GitOps-Werkzeuge
(Argo CD, Flux) verwaltet werden. Die Anwendung selbst wird als Container-Image
`afc:0.0.1` (siehe `Dockerfile` im Projektstamm) ausgeliefert.

| Variante | Pfad | Zweck |
| --- | --- | --- |
| Helm-Chart | `helm/afc/` | parametrierbares Deployment (TLS-Stores, Ingress, Secrets, HA-Vorschau, Monitoring) |
| Kustomize | `kustomize/base/` + `overlays/` | schlanke, GitOps-freundliche Manifeste ohne Templating |

Beide Varianten sind in dieser Version **gegen `helm lint`/`helm template` bzw. PyYAML validiert**;
ein Deployment in einen echten Cluster wurde in der Entwicklungsumgebung nicht ausgeführt
(kein Cluster verfügbar). Bitte den ersten Rollout deshalb in einer Staging-Umgebung verifizieren.

## 1. Image bauen und bereitstellen

```bash
docker build -t registry.example.org/afc:0.0.1 .
docker push registry.example.org/afc:0.0.1
```

## 2. Helm

```bash
# Demo (Simulator, ohne TLS)
helm upgrade --install afc deploy/kubernetes/helm/afc -n afc --create-namespace

# Produktionsnah: Proxy-Gateway, TLS-Stores, Ingress, Monitoring
kubectl -n afc create secret tls afc-tls-control-web --cert=cfg/certs/control_web/server.crt --key=cfg/certs/control_web/server.key
kubectl -n afc patch secret afc-tls-control-web -p "{\"data\":{\"ca.crt\":\"$(base64 -w0 cfg/certs/control_web/ca.crt)\"}}"
kubectl -n afc create secret tls afc-tls-wss --cert=cfg/certs/wss/server.crt --key=cfg/certs/wss/server.key
kubectl -n afc patch secret afc-tls-wss -p "{\"data\":{\"ca.crt\":\"$(base64 -w0 cfg/certs/wss/ca.crt)\"}}"
kubectl -n afc create secret generic afc-upstream-ca --from-file=ca.crt=proxy-gateway-ca.crt
kubectl -n afc create secret generic afc-secrets --from-literal=AFC_PROXY_PASSWORD='…' --from-literal=AFC_ACCESS_TOKEN='…'

helm upgrade --install afc deploy/kubernetes/helm/afc -n afc \
  --set image.repository=registry.example.org/afc \
  --set config.upstream.mode=proxy \
  --set config.upstream.proxy.wss_url=wss://proxy-gateway.control-plane.svc:8443 \
  --set config.upstream.proxy.https_url=https://proxy-gateway.control-plane.svc:8444 \
  --set config.upstream.proxy.origin=https://proxy-gateway.control-plane.svc:8444 \
  --set tls.controlWeb.enabled=true --set tls.wss.enabled=true --set tls.upstreamCa.enabled=true \
  --set secrets.existingSecret=afc-secrets \
  --set ingress.enabled=true --set ingress.host=afc.example.org \
  --set ingress.websocketPublicUrl=wss://afc.example.org/ws/afc/v1 \
  --set serviceMonitor.enabled=true
```

Wichtige Werte (`values.yaml`):

* `config.*` – die komplette `afc_config.yaml` (wird als ConfigMap gerendert, Secrets ausschließlich über Umgebungsvariablen).
* `tls.controlWeb` / `tls.wss` / `tls.upstreamCa` – die drei Zertifikatsspeicher als Kubernetes-Secrets; die Dateien werden als `server.crt`, `server.key`, `ca.crt` in `cfg/certs/<store>/` projiziert.
* `ingress.websocketPublicUrl` – öffentliche WSS-Adresse, die der Browser verwendet, wenn ein Ingress die beiden Listener hinter einem Host bündelt (rendert `server.wss.public_url`).
* `ha.enabled` – **HA-Vorschau** (siehe unten), Standard `false`.
* `persistence` – PVC für den Register-Snapshot (`/data`).
* `networkPolicy`, `podDisruptionBudget`, `serviceMonitor` – Härtung und Betrieb.

Jeder Wert unter `config.*` kann zusätzlich über `AFC_<SECTION>__<KEY>`-Umgebungsvariablen
überschrieben werden – exakt wie beim lokalen Betrieb.

## 3. Kustomize

```bash
kubectl apply -k deploy/kubernetes/kustomize/overlays/simulator     # Demo
kubectl apply -k deploy/kubernetes/kustomize/overlays/proxy         # echtes Proxy-Gateway (Secrets siehe Overlay)
kubectl apply -k deploy/kubernetes/kustomize/overlays/ha-preview    # Active + Standby (Vorschau)
```

## 4. Ingress und WebSockets

* Der WS/WSS-Listener (Port 8081, Pfad `/ws/afc/v1`) und Control-Web (Port 8080) werden vom
  Ingress unter einem Host zusammengeführt: Pfad `/ws/afc/v1` → Port `wss`, `/` → Port `web`.
* Für lange WebSocket-Verbindungen die Timeouts des Ingress-Controllers erhöhen
  (nginx: `proxy-read-timeout`/`proxy-send-timeout` 3600).
* `ingress.websocketPublicUrl` setzen, damit `GET /api/v1/bootstrap` dem Browser die
  Ingress-Adresse liefert statt Host:8081.
* TLS-Terminierung am Ingress **oder** Ende-zu-Ende mit den AFC-Stores – beides wird unterstützt.

## 5. HA-/Cluster-Vorschau (nicht produktiv)

`ha.enabled=true` erzeugt zusätzlich ein Deployment `…-standby` samt Service:

* Standby-Pods laufen mit `cluster.role=standby`, ziehen alle `ha.syncIntervalSeconds` den
  Register-Snapshot vom aktiven Service (`/api/v1/snapshot`) und **lehnen Schreibbefehle ab**
  (`standby_read_only`); Browser-Sitzungen dort sind schreibgeschützt.
* Der Haupt-Service selektiert ausschließlich `afc.role=active`; die Readiness-Probe des
  aktiven Deployments prüft `/api/v1/health/ready?role=active`.
* **Failover ist manuell** (Rolle per Umgebungsvariable tauschen und neu ausrollen). Es gibt keine
  Leader-Wahl, keine Sitzungsübernahme und keine Konfliktauflösung – Details in
  `docs/HA_CLUSTER_DE.md`.

## 6. Betrieb

* Health: `GET /api/v1/health/live`, `GET /api/v1/health/ready[?role=active]`.
* Metriken: `GET /metrics` (Prometheus) auf beiden Listenern; ServiceMonitor optional.
* Logs: stdout (JSON-freie Klartextzeilen, Level über `AFC_AFC__LOG_LEVEL`).
* Persistenz: `/data/afc_state_snapshot.json` (Autosave, Restore beim Start).
* Sicherheit: non-root (UID 10001), read-only Root-FS, `drop ALL` Capabilities, optional NetworkPolicy.
