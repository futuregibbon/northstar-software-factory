#!/usr/bin/env bash
# One command to check a change the way CI does.
# Used by people locally and by the implementer agent before opening a PR.
# If Docker is reachable, acceptance tests run against real PostgreSQL and a
# skip counts as a failure (as in the Acceptance workflow). Without Docker the
# PostgreSQL tests skip and this script says so.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ -z "${NORTHSTAR_TEST_DOCKER_HOST:-}" ] && command -v docker >/dev/null 2>&1; then
  NORTHSTAR_TEST_DOCKER_HOST="$(docker context inspect --format '{{.Endpoints.docker.Host}}' 2>/dev/null || true)"
fi
if [ -n "${NORTHSTAR_TEST_DOCKER_HOST:-}" ] && docker --host "$NORTHSTAR_TEST_DOCKER_HOST" info >/dev/null 2>&1; then
  export NORTHSTAR_TEST_DOCKER_HOST
  export NORTHSTAR_STAGE2_DOCKER_TESTS=1 NORTHSTAR_ACCEPTANCE_NO_SKIPS=1
  echo "Docker found at $NORTHSTAR_TEST_DOCKER_HOST: PostgreSQL tests included."
  # The PostgreSQL suite includes a live HTTPS browser test, as in CI.
  if [ -z "${NORTHSTAR_TEST_BROWSER:-}" ]; then
    mac_chrome="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    NORTHSTAR_TEST_BROWSER="$(command -v google-chrome || command -v chromium || { [ -x "$mac_chrome" ] && echo "$mac_chrome"; } || true)"
  fi
  export NORTHSTAR_TEST_BROWSER
else
  unset NORTHSTAR_ACCEPTANCE_NO_SKIPS
  echo "WARNING: no Docker, so PostgreSQL tests will skip. CI will still run them."
fi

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
