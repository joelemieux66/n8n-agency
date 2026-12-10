#!/bin/sh
# Creates the three roles and databases once; safe to re-run.
set -eu
until pg_isready -q; do sleep 1; done
mk() {
  role="$1"; pw="$2"
  psql -v ON_ERROR_STOP=1 -tc "SELECT 1 FROM pg_roles WHERE rolname='$role'" | grep -q 1 \
    || psql -v ON_ERROR_STOP=1 -c "CREATE ROLE $role LOGIN PASSWORD '$pw'"
  psql -v ON_ERROR_STOP=1 -c "ALTER ROLE $role PASSWORD '$pw'"
  psql -v ON_ERROR_STOP=1 -tc "SELECT 1 FROM pg_database WHERE datname='$role'" | grep -q 1 \
    || psql -v ON_ERROR_STOP=1 -c "CREATE DATABASE $role OWNER $role"
}
mk n8n "$N8N_DB_PASSWORD"
mk agd "$AGD_DB_PASSWORD"
mk infisical "$INFISICAL_DB_PASSWORD"
echo "init-db: roles and databases ready"
