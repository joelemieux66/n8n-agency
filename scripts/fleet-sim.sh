#!/bin/sh
# Fleet simulator driver. Starts the fleet-sim container if needed, then runs
# scripts/fleet_sim.py inside the dashboard container (fed on stdin: no rebuild).
# Usage: scripts/fleet-sim.sh up 1000 | seed | drift 3 | chaos 5 5 | status | down
# Guide: docs/fleet-simulator.md
cd "$(dirname "$0")/.." || exit 1
files="docker-compose.yml"
[ -f docker-compose.override.yml ] && files="$files:docker-compose.override.yml"
export COMPOSE_FILE="$files:docker-compose.fleet-sim.yml"
# Every command needs the simulator, down included (it clears the simulator's own records).
if [ -z "$(docker compose ps -q fleet-sim 2>/dev/null)" ]; then
  docker compose up -d fleet-sim >/dev/null || exit 1
  sleep 3
fi
docker compose exec -T dashboard python - "$@" < scripts/fleet_sim.py
