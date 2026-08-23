#!/usr/bin/env bash
# tools/gen_certs.sh - create the two AFC certificate stores (Control-Web HTTPS, WS/WSS)
#
# What it is:
#   A small openssl helper that creates one private CA per store and a server
#   certificate signed by it, so HTTPS and WSS can be enabled immediately.
# Why it is needed:
#   AFC keeps two independent stores (cfg/certs/control_web and cfg/certs/wss)
#   plus cfg/certs/upstream for the CA of the Proxy Gateway.  Production sites
#   replace the generated files with certificates from their own PKI.
# How it works:
#   ./tools/gen_certs.sh [--host afc.example.org] [--ip 10.0.0.5] [--days 825] [--force]
#   Writes ca.crt/ca.key/server.crt/server.key into both stores and prints how
#   to enable TLS in cfg/afc_config.yaml.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CERT_ROOT="${HERE}/cfg/certs"
HOSTNAME_CN="${AFC_CERT_HOST:-localhost}"
EXTRA_IPS=("127.0.0.1")
EXTRA_DNS=("localhost")
DAYS=825
FORCE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --host) HOSTNAME_CN="$2"; EXTRA_DNS+=("$2"); shift 2 ;;
    --dns) EXTRA_DNS+=("$2"); shift 2 ;;
    --ip) EXTRA_IPS+=("$2"); shift 2 ;;
    --days) DAYS="$2"; shift 2 ;;
    --force) FORCE=1; shift ;;
    -h|--help)
      sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

command -v openssl >/dev/null 2>&1 || { echo "openssl is required" >&2; exit 1; }

san_list() {
  local parts=()
  local index=1
  for name in "${EXTRA_DNS[@]}"; do parts+=("DNS.${index}=${name}"); index=$((index + 1)); done
  index=1
  for ip in "${EXTRA_IPS[@]}"; do parts+=("IP.${index}=${ip}"); index=$((index + 1)); done
  printf '%s\n' "${parts[@]}"
}

make_store() {
  local store="$1"
  local label="$2"
  local dir="${CERT_ROOT}/${store}"
  mkdir -p "${dir}"
  if [ -f "${dir}/server.crt" ] && [ "${FORCE}" -ne 1 ]; then
    echo "skip ${store}: server.crt exists (use --force to overwrite)"
    return 0
  fi
  local tmp
  tmp="$(mktemp -d)"
  cat > "${tmp}/openssl.cnf" <<EOF
[req]
distinguished_name = dn
x509_extensions = v3_ca
prompt = no
[dn]
CN = AFC ${label} CA
O = Automation Frontend Control
[v3_ca]
basicConstraints = critical, CA:TRUE, pathlen:0
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
[server_req]
distinguished_name = server_dn
prompt = no
[server_dn]
CN = ${HOSTNAME_CN}
O = Automation Frontend Control
[v3_server]
basicConstraints = CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = @alt_names
[alt_names]
$(san_list)
EOF
  openssl ecparam -name prime256v1 -genkey -noout -out "${dir}/ca.key"
  openssl req -x509 -new -key "${dir}/ca.key" -sha256 -days "${DAYS}" -out "${dir}/ca.crt" \
    -config "${tmp}/openssl.cnf" -extensions v3_ca
  openssl ecparam -name prime256v1 -genkey -noout -out "${dir}/server.key"
  openssl req -new -key "${dir}/server.key" -out "${tmp}/server.csr" -config "${tmp}/openssl.cnf" -section server_req
  openssl x509 -req -in "${tmp}/server.csr" -CA "${dir}/ca.crt" -CAkey "${dir}/ca.key" -CAcreateserial \
    -out "${dir}/server.crt" -days "${DAYS}" -sha256 -extfile "${tmp}/openssl.cnf" -extensions v3_server
  rm -rf "${tmp}" "${dir}/ca.srl"
  chmod 600 "${dir}/ca.key" "${dir}/server.key"
  echo "created ${store}: $(openssl x509 -in "${dir}/server.crt" -noout -subject -ext subjectAltName | tr '\n' ' ')"
}

make_store control_web "Control-Web"
make_store wss "WSS"
mkdir -p "${CERT_ROOT}/upstream"
cat <<EOF

Stores ready under ${CERT_ROOT}:
  control_web/  -> HTTPS for the UI/REST listener  (server.web.tls.enabled: true)
  wss/          -> WSS for the WebSocket listener    (server.wss.tls.enabled: true)
  upstream/     -> drop the Proxy Gateway CA here as ca.crt (upstream.proxy.tls.cafile)

Trust the CAs on the operator workstation (or import them into the browser):
  ${CERT_ROOT}/control_web/ca.crt
  ${CERT_ROOT}/wss/ca.crt
EOF
