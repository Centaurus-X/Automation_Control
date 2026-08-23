# Automation Control

<p align="center">
  <img src="docs/screenshots/dark_de_plant.png" alt="Automation Control mit live gebundenem Reaktor-Anlagenbild" width="100%">
</p>

<p align="center">
  <strong>Ein datengetriebener HMI/SCADA-Webcontroller, der Live-Zustände des Automation Systems und Plant-Factory-Exporte in Bedienbilder, Trends, Alarme und Diagnose übersetzt.</strong>
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="docs/ARCHITECTURE.md">Architektur</a> ·
  <a href="docs/TEST_UND_FREIGABE_V0001_DE.md">Freigabe</a> ·
  <a href="SECURITY.md">Security</a>
</p>

## Ein Live-Modell statt fest verdrahteter Masken

Automation Control (AFC) erzeugt Anlagenansicht, Bedienung, Trends, Alarme,
Operationen, Systemstatus, Metriken und Diagnose dynamisch aus einem generischen
State-Register. Plant-Factory- und V9/V8-Daten werden über Adapter normalisiert;
Sensor- und Aktorereignisse fließen ausschließlich über WS/WSS.

Die Oberfläche besteht aus Vanilla JavaScript, CSS und HTML und unterstützt
Deutsch, Englisch, Französisch, Spanisch und Japanisch sowie Light, Dark und
Dark-Contrast.

## Kernnutzen

- Live-SVG-Anlagenbilder mit semantischen Werten, Zuständen und Animationen.
- Dynamisch erzeugte Aktor- und Prozesszustandsbedienung.
- Nachverfolgte Befehle von Annahme bis Readback/Endzustand.
- Historie, Trends, Alarme, Operationen, Logs und End-to-End-Metriken.
- Simulator, Fake Proxy und echter Proxy-Gateway-Modus über denselben Kern.
- Lokaler Betrieb sowie bereitgestellte Docker-, Helm- und Kustomize-Artefakte.

## Architektur

```mermaid
flowchart LR
    Browser["Browser · 10 Ansichten"] <-->|"HTTP(S)"| Web["Control-Web-Listener"]
    Browser <-->|"WS(S) · afc.ws.v1"| Hub["WS-Hub"]
    Hub <--> Register["State-Register<br/>Entities · Historie · Dokumente"]
    Hub --> Router["Command Router"]
    Ingest["Event Ingest"] --> Register
    Router --> Upstream["Upstream Manager"]
    Upstream --> Ingest
    Upstream --> Proxy["Proxy Gateway"] --> Master["Master"] --> Worker["Worker / Feld-I/O"]
```

Die vollständige technische Diagnose steht in
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Schnellstart

```bash
git clone https://github.com/Centaurus-X/Automation_Control.git
cd Automation_Control
./run.sh
```

Anschließend `http://localhost:8080` öffnen. Standardmäßig läuft der
mitgelieferte Simulator; der Proxy-Modus wird über `AFC_UPSTREAM__MODE=proxy`
und die dokumentierten HTTPS/WSS-, Origin- und Credential-Quellen aktiviert.

## Reifegrad und Grenzen

`0.0.1` ist ein Integrations-/Pilotstand. Die dokumentierte Linux-Freigabe
umfasst 34 Tests, 41 Python-/24 JavaScript-Dateien im funktionalen Style-Gate
und 30 Chromium-Screenshots. Nicht als Produktionsnachweis gelten ein reales
Proxy-Gateway, Last-/Kapazitätsgrenzen, ein echter Cluster-Rollout, automatische
HA-Führung oder anlagenspezifische Safety.

## Lizenz

Das öffentliche Repository steht unter [GNU GPL v3.0 only](LICENSE). Weitere
Informationen: [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md)
und [COMMERCIAL_LICENSE.md](COMMERCIAL_LICENSE.md).

---

<p align="center">
  Über Jahre gewachsene Automationserfahrung, verdichtet zu einer ruhigen
  Bedienoberfläche: Jeder Zustand hat eine Herkunft, jeder Befehl einen Lebenszyklus.
</p>
