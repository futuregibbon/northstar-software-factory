#!/usr/bin/env bash
# One command to check a change the way CI does (except the PostgreSQL suite,
# which needs Docker and runs in CI's postgresql job).
# Used by people locally and by the implementer agent before opening a PR.
set -euo pipefail
cd "$(dirname "$0")/.."

step() { printf '\n== %s\n' "$1"; }

step "Backend tests"
uv run --no-sync pytest -q

step "Acceptance tests (including pending)"
uv run --no-sync pytest acceptance -q

step "Frontend: typecheck, lint, tests, build"
( cd frontend && npm run typecheck && npm run lint && npm test && npm run build )

step "Frontend against the real Orders API over HTTP"
uv run --no-sync python frontend/integration/run_orders.py

printf '\nAll checks passed.\n'
