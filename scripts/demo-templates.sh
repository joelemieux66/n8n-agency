#!/bin/sh
# Templates demo driver. Runs scripts/demo_templates.py inside the running
# dashboard container (fed on stdin, so no image rebuild is needed).
# Usage: scripts/demo-templates.sh reset --staged | customer-edit | switch-cred | dev-change | status
# Pass compose options through COMPOSE, e.g. COMPOSE="docker compose -p agdenterprise".
cd "$(dirname "$0")/.." || exit 1
${COMPOSE:-docker compose} exec -T \
  -e DEMO_SOURCE="${DEMO_SOURCE:-Dev}" \
  -e DEMO_TENANTS="${DEMO_TENANTS:-tenant-1,tenant-2,tenant-3,tenant-4,tenant-5}" \
  dashboard python - "$@" < scripts/demo_templates.py
