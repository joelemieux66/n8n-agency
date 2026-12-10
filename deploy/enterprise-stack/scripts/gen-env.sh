#!/bin/sh
# Fills the __gen__ placeholders in .env with random values. Idempotent: filled values are left alone.
# Adds COMPOSE_FILE (compose.yaml plus the socket overlay) when .env has no COMPOSE_FILE line.
set -eu
cd "$(dirname "$0")/.."
[ -f .env ] || cp .env.example .env
gen() { openssl rand -base64 33 | tr -d '/+=' | cut -c1-40; }
tmp=$(mktemp)
while IFS= read -r line; do
  case "$line" in
    *=__gen__) printf '%s=%s\n' "${line%%=*}" "$(gen)" ;;
    *=__gen_hex16__) printf '%s=%s\n' "${line%%=*}" "$(openssl rand -hex 16)" ;;
    *=__gen_b64_32__) printf '%s=%s\n' "${line%%=*}" "$(openssl rand -base64 32)" ;;
    *) printf '%s\n' "$line" ;;
  esac
done < .env > "$tmp"
mv "$tmp" .env
grep -q 'COMPOSE_FILE=' .env || printf '%s\n' 'COMPOSE_FILE=compose.yaml:compose.docker-socket.yaml' >> .env
chmod 600 .env
echo "gen-env: .env ready (placeholders filled, mode 600)"
