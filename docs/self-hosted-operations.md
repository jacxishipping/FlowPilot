# FlowPilot Self-Hosted Operations & Production Readiness Guide

## 1. Quick Start (Docker Compose)

```bash
cp .env.example .env
# Edit .env and set unique high-entropy encryption, session, webhook, and database secrets for production
docker compose -f infrastructure/compose/docker-compose.yml up -d --build
```

## 2. Database Migrations & Row-Level Security

Migrations are managed by Alembic (`migrations/versions/0001_initial_schema_and_rls.py`):

```bash
uv run alembic upgrade head
```

Every tenant-scoped table enforces PostgreSQL Row-Level Security (`FORCE ROW LEVEL SECURITY`) against the transaction-local setting `app.current_org_id`.

Docker Compose provisions the least-privilege `flowpilot_app` role on every startup through
`postgres-app-role-init`. This is intentionally separate from PostgreSQL's one-time
`docker-entrypoint-initdb.d` scripts, so it also updates grants and the application password on
existing Compose volumes. Back up the database before changing `FLOWPILOT_DB_APP_PASSWORD`; the
role-init service changes the database password to match the current `.env` value before the API
starts. For an existing Compose install, apply the updated stack with:

```bash
docker compose -f infrastructure/compose/docker-compose.yml up -d postgres postgres-app-role-init
docker compose -f infrastructure/compose/docker-compose.yml up -d --build
```

For a manually managed PostgreSQL server, run the idempotent role setup script as a database
administrator after setting `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD`, `PGDATABASE`, and
`FLOWPILOT_DB_APP_PASSWORD`:

```bash
bash infrastructure/compose/init-flowpilot-app.sh
```

Run Alembic migrations as `flowpilot_app`, not as the PostgreSQL administrator, so the application
role owns the migrated tables while remaining subject to forced RLS.

## 3. Credential Encryption & Key Rotation

Credentials are encrypted per-record with AES-256-GCM DEKs bound to `(organization_id, credential_id)` via AAD. To rotate your Key Encryption Key (KEK) without downtime:

1. Configure both the old and new key IDs in `LocalMasterKeyProvider` (or your Cloud KMS / Vault provider) with `active_key_id` pointing to the new key.
2. Re-wrap stored envelopes using `EnvelopeCipher.rewrap_envelope(...)` without exposing plaintext secrets.

## 4. Backup, Restore & Upgrades

- **Backup**: `./scripts/backup_postgres.sh ./backups` (generates compressed dump + `.sha256` checksum)
- **Restore**: `./scripts/restore_postgres.sh ./backups/flowpilot_<timestamp>.dump` (verifies SHA-256 checksum and restores in a single transaction)
- **Upgrade**: `./scripts/upgrade_self_hosted.sh` (backup -> build -> `alembic upgrade head` -> rolling restart -> `/health/ready` verification)

## 5. Kubernetes Enterprise Deployment

Deploy hardened non-root manifests under `infrastructure/kubernetes/`:

```bash
kubectl apply -f infrastructure/kubernetes/namespace.yaml
kubectl apply -f infrastructure/kubernetes/migration-job.yaml
kubectl apply -f infrastructure/kubernetes/api-deployment.yaml
kubectl apply -f infrastructure/kubernetes/workers-deployment.yaml
```

Production settings fail during startup if signing/encryption secrets are shorter than 32 bytes,
database settings are not PostgreSQL, automatic schema creation or private-network access is
enabled, or browser origins are not HTTPS and narrowly scoped. Generate unique secrets for every
environment and rotate the master key through envelope rewrapping before retiring an old key.
`/health/live` checks that the API process is serving; `/health/ready` checks PostgreSQL as well and
is used for deployment readiness. The legacy `/health` path remains available for liveness probes.

For untrusted user code execution (`flowpilot-worker-code`), uncomment `runtimeClassName: gvisor` in `workers-deployment.yaml` and apply a strict Kubernetes `NetworkPolicy` blocking all pod egress.

## 6. Temporal Orchestration

Set `FLOWPILOT_EXECUTION_MODE=temporal` to dispatch runs through `FlowPilotDurableWorkflow`. The
API persists a queued run before starting Temporal; approval and cancellation requests are signaled
to that workflow, while run and event state remain in PostgreSQL. Temporal mode requires
`FLOWPILOT_USE_S3_ARTIFACTS=true` because API and worker processes need to share large payloads.
Docker Compose enables MinIO-backed artifacts by default and passes the same bucket settings to
both services. If Temporal is unavailable after a run is persisted, retry the request with the same
`Idempotency-Key` to attach to the existing run.

At present the workflow worker runs the full graph in one engine-backed activity on the workflow
queue. The code, browser, and integration worker queues are available, but individual graph nodes
are not yet routed to those isolated queues by Temporal.
