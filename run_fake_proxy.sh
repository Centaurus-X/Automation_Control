#!/usr/bin/env bash
# run_fake_proxy.sh - start the fake Proxy Gateway (automation.proxy.websocket.v1) for proxy-mode tests
#
#   ./run_fake_proxy.sh                     -> ws/http on 127.0.0.1:8444, user admin / admin-secret
#   ./run_fake_proxy.sh --tls-cert cfg/certs/wss/server.crt --tls-key cfg/certs/wss/server.key
# Then:  AFC_PROXY_PASSWORD=admin-secret ./run.sh --upstream proxy \
#        (with upstream.proxy.wss_url/https_url pointing to the fake gateway, see docs/DEPLOYMENT_DE.md)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${HERE}"
VENV="${AFC_VENV:-${HERE}/.venv}"
PY="${VENV}/bin/python"
[ -x "${PY}" ] || PY="python3"
exec "${PY}" tools/fake_proxy.py "$@"
