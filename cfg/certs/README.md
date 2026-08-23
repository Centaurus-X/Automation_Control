# Zertifikatsspeicher

| Ordner | Verwendung | Dateien |
| --- | --- | --- |
| `control_web/` | HTTPS des Control-Web-Listeners (`server.web.tls`) | `server.crt`, `server.key`, `ca.crt` |
| `wss/` | WSS des WebSocket-Listeners (`server.wss.tls`) | `server.crt`, `server.key`, `ca.crt` |
| `upstream/` | CA des Proxy-Gateways (`upstream.proxy.tls.cafile`) | `ca.crt` hier ablegen |

`../../tools/gen_certs.sh` erzeugt für `control_web` und `wss` je eine private CA und ein
Serverzertifikat (ECDSA P-256, SAN für Host/IPs). Produktiv die Dateien der eigenen PKI unter
denselben Namen ablegen. Private Schlüssel (`*.key`) sind `chmod 600` und gehören nie in ein
Repository oder Release-Archiv – das Release enthält nur leere Ordner und diese Datei.
