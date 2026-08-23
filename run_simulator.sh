#!/usr/bin/env bash
# run_simulator.sh - interactive demo: AFC with the built-in fake runtime (no control plane needed)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "${HERE}/run.sh" --upstream simulator "$@"
