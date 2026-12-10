#!/bin/sh
# Writes .env with fresh random values. Refuses to overwrite an existing one.
set -eu
cd "$(dirname "$0")/.."
[ -e .env ] && { echo ".env exists; not overwriting" >&2; exit 1; }
umask 077
rnd() { openssl rand -hex 32; }
fernet() { openssl rand -base64 32 | tr '+/' '-_'; }
cat > .env <<EOV
POSTGRES_PASSWORD=$(rnd)
AGD_ADMIN_TOKEN=$(rnd)
AGD_SECRET_KEY=$(fernet)
AGD_OTEL_TOKEN=$(rnd)
AGD_PORT=3100
COMPOSE_FILE=compose.yaml:compose.docker-socket.yaml
EOV
echo "wrote .env (mode 600)"
