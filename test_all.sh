#!/usr/bin/env bash
# test_all.sh - release gate: lint, style gate, unit/E2E tests and (optional) browser smoke test
#
#   ./test_all.sh            -> python checks + tests
#   ./test_all.sh --browser  -> additionally starts the server and runs tools/screenshots.py
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${HERE}"
VENV="${AFC_VENV:-${HERE}/.venv}"
PY="${VENV}/bin/python"
[ -x "${PY}" ] || PY="python3"
BROWSER=0
for arg in "$@"; do [ "${arg}" = "--browser" ] && BROWSER=1; done

echo "== 1/4 compile"
"${PY}" -m compileall -q src tools test afc.py
echo "== 2/4 style gate (no classes / lambdas / decorators / arrow functions)"
"${PY}" tools/check_style.py
if "${PY}" -c "import pyflakes" 2>/dev/null; then
  echo "== 2b lint (pyflakes)"
  "${PY}" -m pyflakes src tools test afc.py
fi
echo "== 3/4 tests"
"${PY}" test/run_tests.py
if [ "${BROWSER}" -eq 1 ]; then
  echo "== 4/4 browser smoke test"
  PORT="${AFC_TEST_PORT:-8090}"
  AFC_SERVER__WEB__PORT="${PORT}" AFC_SERVER__WSS__PORT="$((PORT + 1))" AFC_REGISTER__PERSISTENCE__ENABLED=false \
    "${PY}" afc.py --log-level WARNING > "${HERE}/data/test_server.log" 2>&1 &
  SERVER_PID=$!
  trap 'kill ${SERVER_PID} 2>/dev/null || true' EXIT
  for _ in $(seq 1 40); do
    curl -s -o /dev/null "http://127.0.0.1:${PORT}/api/v1/health/ready" && break
    sleep 0.5
  done
  "${PY}" tools/screenshots.py --base "http://127.0.0.1:${PORT}" --out "${HERE}/docs/screenshots"
else
  echo "== 4/4 browser smoke test skipped (use --browser; requires playwright + chromium)"
fi
echo "ALL CHECKS PASSED"
