#!/usr/bin/env bash
# Compatibility wrapper: Phase 3 isolated canaries.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
exec "$ROOT/scripts/m_phase3_canary.sh"
