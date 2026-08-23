#!/usr/bin/env bash
# run.sh - start Automation Frontend Control on Linux (creates a venv on first use)
#
#   ./run.sh                       -> simulator upstream, http://localhost:8080
#   ./run.sh --upstream proxy      -> real Proxy Gateway (set AFC_PROXY_PASSWORD or AFC_PROXY_BEARER)
#   AFC_SERVER__WEB__TLS__ENABLED=true ./run.sh   -> any config key via environment
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${HERE}"
PYTHON="${PYTHON:-python3}"
VENV="${AFC_VENV:-${HERE}/.venv}"
if [ ! -x "${VENV}/bin/python" ]; then
  echo "creating virtual environment in ${VENV}"
  "${PYTHON}" -m venv "${VENV}"
  "${VENV}/bin/pip" install --quiet --upgrade pip
  "${VENV}/bin/pip" install --quiet -r requirements.txt
fi
mkdir -p data
exec "${VENV}/bin/python" afc.py "$@"
