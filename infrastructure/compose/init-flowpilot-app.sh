#!/usr/bin/env bash
set -euo pipefail

: "${FLOWPILOT_DB_APP_PASSWORD:?FLOWPILOT_DB_APP_PASSWORD must be set}"

psql -v ON_ERROR_STOP=1 \
  --set=database_name="$PGDATABASE" \
  --set=app_password="$FLOWPILOT_DB_APP_PASSWORD" <<'SQL'
SELECT 'CREATE ROLE flowpilot_app LOGIN' WHERE NOT EXISTS (
  SELECT 1 FROM pg_roles WHERE rolname = 'flowpilot_app'
) \gexec

ALTER ROLE flowpilot_app WITH LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD :'app_password';
GRANT CONNECT, CREATE ON DATABASE :"database_name" TO flowpilot_app;
GRANT USAGE, CREATE ON SCHEMA public TO flowpilot_app;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO flowpilot_app;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO flowpilot_app;
SELECT format(
  'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public '
  'GRANT ALL PRIVILEGES ON TABLES TO flowpilot_app',
  current_user
) \gexec
SELECT format(
  'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public '
  'GRANT ALL PRIVILEGES ON SEQUENCES TO flowpilot_app',
  current_user
) \gexec
SQL
