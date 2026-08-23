# Automation Control architecture and technical diagnosis

## Executive assessment

Automation Control `0.0.1` is a functional Python/Vanilla-JavaScript HMI/SCADA
system built around an explicit event path. The architecture separates the
browser-facing Control Web listener from the WS/WSS listener, normalizes every
upstream and engineering source into a generic in-memory register, and drives
all ten views from that model.

The central strength is traceability: upstream envelopes become monotonic
register changes, coalesced browser frames and rendered entities; browser
commands retain an operation identity through upstream acceptance and terminal
result. The main qualification gaps are a real production Proxy integration,
load/capacity evidence, live container/cluster acceptance and mature HA.

## Component architecture

```mermaid
flowchart TB
    subgraph Browser["Operator browser · Vanilla JavaScript"]
        Shell["Navigation · status · dialogs"]
        WSClient["afc.ws.v1 client<br/>reconnect · subscriptions · correlation"]
        ClientStore["Entity/document/history mirror"]
        Views["Dashboard · Plant · Controls · Trends<br/>Alarms · Operations · System<br/>Metrics · Diagnostics · Settings"]
        SVGBinder["SVG binder<br/>values · styles · alarms · actions · zoom"]
        I18N["DE · EN · FR · ES · JA"]
        Shell --> Views
        WSClient --> ClientStore --> Views
        ClientStore --> SVGBinder
        I18N --> Shell
    end

    subgraph AFC["Automation Control service"]
        Web["Control Web listener<br/>static · REST · health · metrics"]
        WSS["Dedicated WS/WSS listener"]
        Hub["WS hub<br/>session filters · coalescing · backpressure"]
        Router["Command router<br/>validation · fencing · correlation"]
        Register["State register<br/>entities · bounded history · documents · seq"]
        Ingest["Event ingest<br/>envelope → entity changes"]
        Persistence["Snapshot persistence<br/>save · restore · standby import"]
        Plants["Plant registry"]
        PF["Plant Factory adapter<br/>HMI v1/v2 · bundle · project · SVG"]
        V9["Node V9 / Cross V8 adapter"]
        Metrics["Prometheus / JSON metrics"]
        Upstream["Upstream manager<br/>lifecycle · reconnect · status"]
        ProxyAdapter["Proxy adapter<br/>session/bearer · WSS control/events"]
        Simulator["Deterministic simulator"]

        WSS --> Hub
        Hub <--> Register
        Hub --> Router
        Ingest --> Register
        Register <--> Persistence
        PF --> Plants --> Register
        V9 --> Register
        Upstream --> Ingest
        Router --> Upstream
        Upstream --> ProxyAdapter
        Upstream --> Simulator
        Register --> Metrics
        Hub --> Metrics
        Upstream --> Metrics
    end

    subgraph ControlPlane["External automation platform"]
        Proxy["Proxy Gateway<br/>auth · RBAC · HTTPS/WSS"]
        Master["Master<br/>registry · relay · mirror · audit"]
        Worker["Worker Runtime<br/>local authority · field I/O"]
        Hardware["Sensors · actuators · controllers"]
        Proxy --> Master --> Worker <--> Hardware
    end

    Browser <-->|"HTTP(S)"| Web
    WSClient <-->|"WS(S) afc.ws.v1"| WSS
    ProxyAdapter <-->|"automation.proxy.websocket.v1"| Proxy
```

Standalone source: [`diagrams/automation-control-components.mmd`](diagrams/automation-control-components.mmd).

## Live event flow

```mermaid
sequenceDiagram
    participant W as Worker / Proxy
    participant U as Upstream adapter
    participant I as Event ingest
    participant R as State register
    participant H as WS hub
    participant B as Browser store / view

    W->>U: sensor.value / operation.* / node.* envelope
    U->>I: validated normalized event
    I->>R: atomic entity/document change
    R-->>H: listener notification with monotonic seq
    H->>H: coalesce pending deltas (default 50 ms)
    H-->>B: update frame filtered for session
    B->>B: apply store update and render
    B-->>H: client.metrics / applied sequence
```

The register records entity identity, kind, value, metadata, timestamps,
sequence and update count. Configured history kinds use bounded ring buffers;
large configuration/plant objects remain documents outside normal delta frames.

## Operator command lifecycle

1. The browser submits an `afc.ws.v1` command with correlation metadata.
2. The command router validates session permissions, action and payload.
3. The selected upstream adapter emits an actuator request, state operation or
   compare-and-set configuration proposal.
4. Accepted operations remain pending on their target entity.
5. Upstream `operation.*`, `command.ack` and optional `actuator.state` events
   update the same register.
6. The browser shows a terminal `CONFIRMED`, `FAILED` or rejection state.

Browser intent is not direct hardware authority. In proxy mode the owning
Worker and its safety/authority path remain decisive.

## Adapter and identity model

- Plant Factory sources are detected and normalized from HMI v1/v2, bundles,
  projects and SVG metadata.
- Node V9 and Cross V8 shards create generic controller, sensor, actuator and
  process-state entities.
- Binding identity is resolved from explicit source metadata, assignments and
  stable controller UUIDs; ambiguity is surfaced rather than silently guessed.
- Upstream precedence is explicit: engineering plant sources, local shards and
  mirrored Control Plane configuration seed or refine the register with origin metadata.

## Concurrency and backpressure

The Python runtime is asyncio-based for listeners and upstream connections.
The state register uses a narrow lock around mutation and sequence allocation.
Hub fan-out is decoupled through bounded per-session queues. Under pressure,
non-critical update frames may be dropped and recovered through resync;
critical command/result frames remain protected by regression tests.

This design controls queue growth but does not establish a universal client or
event-rate limit. Capacity must be measured with realistic entities, SVG size,
history configuration, filters and network conditions.

## Security boundaries

| Boundary | Controls |
|---|---|
| Browser → AFC | access/read-only token, Origin allowlist, command validation, connection limit |
| Control Web / WSS | separate TLS stores and optional client certificates |
| AFC → Proxy | session or bearer authentication, CSRF, CA validation, WSS |
| Imported SVG | active-content removal and strict parsing |
| Runtime state | bounded snapshots, sanitized status/config output, explicit persistence paths |
| Operator actions | confirmation UI, read-only fencing, correlated upstream operation result |

Use organization PKI, secret files/environment injection and an authenticated
reverse proxy for shared access. Do not commit generated certificates or live
tokens. See [SECURITY.md](../SECURITY.md).

## Performance instrumentation

The release exposes measurable timestamps across the field-to-browser path:
upstream event age, ingest, register-to-frame fan-out, browser apply/render,
sensor end-to-end, ping/pong RTT, command handling and upstream operation
completion. Histograms use Prometheus-compatible buckets. Browser timing
depends on clock-offset estimation and should be interpreted with synchronized
hosts. Full metric definitions and PromQL examples are in
[`METRIKEN_DE.md`](METRIKEN_DE.md).

## Deployment topology

- Control Web defaults to port 8080; the browser socket listener defaults to 8081.
- Each listener can use a separate TLS certificate store.
- A reverse proxy may combine them on one public origin while preserving WebSocket upgrades.
- Docker uses an unprivileged `afc` user and a persistent `/data` volume.
- Helm/Kustomize provide probes, services, network policy and optional monitoring resources.
- Active/standby snapshot replication exists as a preview and requires manual failover discipline.

## Diagnostic conclusion

AFC is more than a static dashboard: it is a generic event projection and
command-lifecycle boundary for the Automation System. Its most credible
differentiators are the data-driven UI, explicit register/sequence model,
Plant Factory adapter and observability from upstream envelope to browser
paint. The documentation should continue to distinguish these implemented
capabilities from the open production gates: real gateway acceptance, scale,
HA automation, cluster deployment and plant-specific safety validation.
