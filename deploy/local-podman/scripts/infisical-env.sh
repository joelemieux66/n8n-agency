#!/bin/sh
# Put the Infisical connection for the Secrets view into .env. Values are read into variables and never printed.
# Needs a machine identity (universal auth) with read access to the project, stored as two secrets:
#   AGD_LOCAL_INFISICAL_CLIENT_ID and AGD_LOCAL_INFISICAL_CLIENT_SECRET, in the env given by SRC_ENV (default dev).
# Usage: SRC_DIR=<dir with .infisical.json> INFISICAL_HOST=<base URL the container can reach> scripts/infisical-env.sh
#        then: podman compose up -d agd
set -eu
cd "$(dirname "$0")/.."
[ -e .env ] || { echo "no .env; run scripts/gen-env.sh first" >&2; exit 1; }
: "${SRC_DIR:?directory holding .infisical.json}" "${INFISICAL_HOST:?base URL of the Infisical server}"
SRC_ENV="${SRC_ENV:-dev}"
get() { (cd "$SRC_DIR" && infisical secrets get "$1" --env "$SRC_ENV" --plain --silent); }
CID="$(get AGD_LOCAL_INFISICAL_CLIENT_ID)"
CSEC="$(get AGD_LOCAL_INFISICAL_CLIENT_SECRET)"
[ -n "$CID" ] && [ -n "$CSEC" ] || { echo "machine identity not found in Infisical env $SRC_ENV" >&2; exit 1; }
PID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["workspaceId"])' "$SRC_DIR/.infisical.json")"
umask 077
grep -v '^INFISICAL_' .env > .env.new || true
{
  printf 'INFISICAL_HOST=%s\n' "$INFISICAL_HOST"
  printf 'INFISICAL_MACHINE_IDENTITY_CLIENT_ID=%s\n' "$CID"
  printf 'INFISICAL_MACHINE_IDENTITY_CLIENT_SECRET=%s\n' "$CSEC"
  printf 'INFISICAL_PROJECT_ID=%s\n' "$PID"
  printf 'INFISICAL_ENV=%s\n' "${INFISICAL_ENV:-prod}"
  printf 'INFISICAL_PATH=%s\n' "${INFISICAL_PATH:-/}"
} >> .env.new
mv .env.new .env
echo "wrote Infisical settings to .env (client id length ${#CID}, secret length ${#CSEC})"
