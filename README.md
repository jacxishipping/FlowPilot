# FlowPilot

Multi-tenant workflow automation and autonomous AI agent platform built around **deterministic orchestration around bounded autonomy**.

## Repository Overview

| Layer | Location | Highlights |
|---|---|---|
| **Core Contracts & Engine** | `packages/workflow-schema`, `packages/expression-engine`, `packages/node-sdk`, `packages/workflow-validator`, `packages/execution-engine`, `nodes/core`, `nodes/connectors` | Canonical JSON graph schema, restricted deterministic expression evaluator, typed Python Node SDK with allowlisted plugin entry points, SSRF-safe HTTP client & Ed25519 package signing, pre-publish DAG/policy validator, durable graph execution engine with Time-Travel Replay, Workflow Evals, reusable Sub-Workflows, synchronous Webhook Responses, and **27 first-party nodes** |
| **Agent Runtime & MCP Bridge** | `packages/agent-runtime`, `packages/policy-engine`, `packages/observability` | Bounded AI agents with OpenAI/Anthropic/Gemini providers, `AgentToolGateway`, outbound & inbound JSON-RPC 2.0 MCP bridges, generic workflow nodes for discovering and calling remote MCP tools, pre-LLM PII scrubbing, prompt-injection detection, JSON output schema enforcement, `pgvector` semantic memory, RBAC, and OpenTelemetry/Prometheus telemetry |
| **Credential Manager** | `packages/credential-manager` | Tenant-bound AES-256-GCM envelope encryption (per-record DEK + pluggable AWS/GCP/Vault/Local KMS KEK + Tenant CMK + key rotation) |
| **FastAPI Backend & Migrations** | `apps/api`, `migrations/` | Tenant-scoped SQLAlchemy schema with PostgreSQL `FORCE ROW LEVEL SECURITY` + `pgvector`, project-scoped environment promotion, saved workflow evaluation suites and version history, timezone-aware schedules with misfire controls, durable in-app alerts for failures, latency, and usage, version diff & rollback, approvals, templates, SSO (OIDC/SAML), SCIM 2.0, and SIEM audit export |
| **Flow-as-Code CLI** | `apps/cli` | `flowpilot` GitOps CLI (`validate`, `test`, `diff`, `pull`, `publish`) for versioning canonical workflow JSON in Git |
| **Temporal Workers & Scheduler** | `apps/workers/workflow`, `apps/workers/code`, `apps/workers/browser`, `apps/scheduler` | Optional Temporal lifecycle, persisted run state, approval and cancellation signals, shared S3-compatible payloads, per-node worker-pool dispatch, isolated code/browser workers, timezone-aware cron scheduler, and local execution mode |
| **Visual Studio** | `apps/web` | Next.js 15 + React 19 + TypeScript strict + React Flow (`@xyflow/react`) visual canvas with per-node worker routing, saved evaluation suites and version comparisons, environment promotion, schedule management, operational alerts, Live Data Pinning, expression preview, version diff & rollback, approvals, SSE execution log, encrypted vault, and AI draft generation |
| **Infrastructure & CI** | `infrastructure/compose`, `infrastructure/docker`, `infrastructure/k8s`, `infrastructure/terraform`, `.github/workflows/ci.yml` | Docker Compose dev stack, Kubernetes manifests, Prometheus alerts, Terraform AWS baseline, plus GitHub Actions CI with real PostgreSQL `FORCE ROW LEVEL SECURITY` + `pgvector` integration tests and live Playwright E2E |

## Local Development

### Python Backend & Core Engine

```bash
uv sync
uv run pytest -v
uv run ruff check .
uv run mypy packages nodes apps tests

# Run FastAPI locally (SQLite dev mode or PostgreSQL)
uv run uvicorn flowpilot_api.app:app --reload --port 8000
```

### Next.js Visual Editor

```bash
cd apps/web
npm install
npm run dev
```

### Deploy to Render (One-Click Blueprint)

This repository includes a ready-to-deploy [`render.yaml`](render.yaml) Blueprint provisioning:
- **`flowpilot-db`**: Managed PostgreSQL 16 (with `pgvector` + `FORCE ROW LEVEL SECURITY`)
- **`flowpilot-api`**: FastAPI Docker service (auto-runs `alembic upgrade head`, auto-generates secrets)
- **`flowpilot-web`**: Next.js Studio UI (auto-wired to `flowpilot-api`)

1. In the [Render Dashboard](https://dashboard.render.com/), click **New + → Blueprint**.
2. Connect this GitHub repository (`jacxishipping/FlowPilot`).
3. Click **Apply** — Render will provision the database, run migrations, and bring up both the API and Studio UI automatically.

### Full Docker Compose Stack

```bash
cp .env.example .env
docker compose -f infrastructure/compose/docker-compose.yml up --build
```

- **Studio UI**: http://localhost:3000
- **FastAPI Docs (OpenAPI)**: http://localhost:8000/docs
- **Temporal UI**: http://localhost:8080
- **MinIO Console**: http://localhost:9001

See [docs/architecture-spec.md](docs/architecture-spec.md) for the technical blueprint.

To enable Temporal orchestration in Docker Compose, set `FLOWPILOT_EXECUTION_MODE=temporal` in
`.env`. Temporal mode requires `FLOWPILOT_USE_S3_ARTIFACTS=true` and shared S3-compatible bucket
credentials for the API and workers; Compose configures MinIO by default. The Studio inspector's
**Worker pool** setting routes individual nodes to workflow, integrations, agents, browser, or code
queues. Nodes use their registry-assigned pool when **Automatic** is selected. Enable Python and
browser nodes in the API catalog with `FLOWPILOT_ENABLE_PYTHON_NODES=true` and
`FLOWPILOT_ENABLE_BROWSER_NODES=true`; their worker services are included in Compose.

### Community Nodes and MCP Servers

FlowPilot supports custom Python node packages through the `flowpilot-node-sdk`. A plugin package
publishes a Python entry point and registers typed `BaseNode` classes:

```toml
[project.entry-points."flowpilot.nodes"]
my_company_nodes = "my_company_flowpilot:register_nodes"
```

The entry point callback receives a `NodeRegistry` and registers its node classes. Add the plugin
package to the API and workflow-worker environments, then explicitly enable its entry-point name
in both processes with `FLOWPILOT_NODE_PLUGIN_ALLOWLIST='["my_company_nodes"]'` and restart them.
The plugin's node metadata and JSON Schemas then appear in the Studio catalog and execute on the
worker pool selected by each node. Plugins run as installed Python code, so only enable packages
that your deployment trusts.

For remote integrations, use **MCP: List Tools** to discover a server's tools and **MCP: Call Tool**
to invoke any discovered tool by name. Both nodes use the normal outbound URL protections and can
reference an encrypted `http_auth` credential; configure the node's allowed domains for the MCP
host. Tool calls are marked high-risk and irreversible, so the workflow can require approval before
running them. Private-network MCP servers require `FLOWPILOT_ALLOW_PRIVATE_NETWORKS=true` in
development; production configuration rejects that setting.

The Studio **Tests, Releases & Operations** panel manages saved test suites, runs them against
specific immutable versions, and keeps pass-rate history for version comparisons. Suite cases execute
the workflow's configured nodes, so use workflows with safe test inputs and side effects. The same
panel creates project environments and promotes versions, previews timezone-aware cron schedules,
sets missed-run behavior (`skip` or `latest`), and manages failure, slow-run, and usage-threshold
alerts in the in-app inbox. Compose starts a dedicated scheduler service; in local execution mode it
runs through the API engine, and in Temporal mode it starts durable workflow runs.
