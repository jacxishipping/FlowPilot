#!/usr/bin/env bash
set -euo pipefail

: "${FLOWPILOT_DB_APP_PASSWORD:?FLOWPILOT_DB_APP_PASSWORD must be set}"

psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  --set=db_name="$POSTGRES_DB" \
  --set=app_password="$FLOWPILOT_DB_APP_PASSWORD" <<'SQL'
CREATE ROLE flowpilot_app LOGIN NOBYPASSRLS PASSWORD :'app_password';
GRANT CONNECT, CREATE ON DATABASE :"db_name" TO flowpilot_app;
GRANT USAGE, CREATE ON SCHEMA public TO flowpilot_app;
SQL
