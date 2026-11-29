/** Typed FlowPilot /api/v1 client with SSE event parsing and fallback offline node catalog. */

import type {
  BootstrapSession,
  CredentialMeta,
  ExecutionEvent,
  NodeCatalogEntry,
  ValidationResult,
  WorkflowDefinition,
  WorkflowGraph,
  WorkflowRecord,
  WorkflowRunState,
} from "./types";

function normalizeApiBaseUrl(raw?: string): string {
  const trimmed = raw?.trim().replace(/\/$/, "");
  if (!trimmed) return "http://localhost:8000";
  if (trimmed.startsWith("http://") || trimmed.startsWith("https://")) return trimmed;
  return `https://${trimmed}`;
}

export const API_BASE_URL = normalizeApiBaseUrl(process.env.NEXT_PUBLIC_API_URL);

export class ApiError extends Error {
  status: number;
  details: unknown;

  constructor(message: string, status: number, details?: unknown) {
    super(message);
    this.status = status;
    this.details = details;
  }
}

async function apiFetch<T>(
  path: string,
  options: RequestInit & { apiKey?: string } = {},
): Promise<T> {
  const { apiKey, headers, ...rest } = options;
  const reqHeaders: Record<string, string> = {
    "Content-Type": "application/json",
    ...(headers as Record<string, string> | undefined),
  };
  if (apiKey) {
    reqHeaders["Authorization"] = `Bearer ${apiKey}`;
  }

  const res = await fetch(`${API_BASE_URL}${path}`, {
    ...rest,
    credentials: "include",
    headers: reqHeaders,
  });

  if (!res.ok) {
    let payload: unknown = null;
    try {
      payload = await res.json();
    } catch {
      payload = await res.text();
    }
    const errMsg =
      typeof payload === "object" &&
      payload !== null &&
      "error" in payload &&
      typeof (payload as { error?: { message?: string } }).error?.message === "string"
        ? (payload as { error: { message: string } }).error.message
        : `HTTP ${res.status}`;
    throw new ApiError(errMsg, res.status, payload);
  }

  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export interface EvalCaseInput {
  name: string;
  trigger_input?: Record<string, unknown>;
  expected_status?: string;
  assertions?: string[];
  max_duration_ms?: number | null;
  max_cost_usd?: number | null;
  max_tokens?: number | null;
}

export interface EvalSuiteRecord {
  id: string;
  workflow_id: string;
  name: string;
  cases: EvalCaseInput[];
  created_at: string;
  updated_at: string;
}

export interface EvalSuiteRunRecord {
  id: string;
  workflow_version_id: string;
  passed: boolean;
  result: {
    workflow_version_id: string;
    passed: boolean;
    total_cases: number;
    passed_cases: number;
    pass_rate: number;
    case_results: Array<{
      name: string;
      passed: boolean;
      run_id: string;
      actual_status: string;
      duration_ms: number;
      total_tokens: number;
      total_cost_usd: number;
      failures: string[];
    }>;
  };
  created_at: string;
}

export interface ScheduleRecord {
  id: string;
  workflow_id: string;
  cron: string;
  timezone: string;
  misfire_policy: "skip" | "latest";
  enabled: boolean;
  next_run_at: string | null;
  created_at: string;
}

export interface OperationalAlertRule {
  id: string;
  name: string;
  workflow_id: string | null;
  alert_type: "run_failed" | "slow_run" | "usage_threshold";
  threshold: number | null;
  metric: string | null;
  window_minutes: number;
  enabled: boolean;
  last_triggered_at: string | null;
  created_at: string;
}

export interface OperationalAlert {
  id: string;
  rule_id: string | null;
  workflow_id: string | null;
  run_id: string | null;
  severity: string;
  message: string;
  details: Record<string, unknown>;
  created_at: string;
  read_at: string | null;
}

export interface EnvironmentRecord {
  id: string;
  project_id: string;
  name: string;
  credential_map?: Record<string, string>;
}

export interface WorkflowCredentialBinding {
  credential_id: string;
  node_id: string;
  slot: string;
}

export async function listEvalSuitesApi(
  apiKey: string,
  workflowId: string,
): Promise<EvalSuiteRecord[]> {
  return apiFetch(`/api/v1/workflows/${workflowId}/eval-suites`, { apiKey });
}

export async function createEvalSuiteApi(
  apiKey: string,
  workflowId: string,
  payload: { name: string; cases: EvalCaseInput[] },
): Promise<EvalSuiteRecord> {
  return apiFetch(`/api/v1/workflows/${workflowId}/eval-suites`, {
    method: "POST",
    apiKey,
    body: JSON.stringify(payload),
  });
}

export async function updateEvalSuiteApi(
  apiKey: string,
  workflowId: string,
  suiteId: string,
  payload: { name?: string; cases?: EvalCaseInput[] },
): Promise<EvalSuiteRecord> {
  return apiFetch(`/api/v1/workflows/${workflowId}/eval-suites/${suiteId}`, {
    method: "PATCH",
    apiKey,
    body: JSON.stringify(payload),
  });
}

export async function deleteEvalSuiteApi(
  apiKey: string,
  workflowId: string,
  suiteId: string,
): Promise<void> {
  return apiFetch(`/api/v1/workflows/${workflowId}/eval-suites/${suiteId}`, {
    method: "DELETE",
    apiKey,
  });
}

export async function runEvalSuiteApi(
  apiKey: string,
  workflowId: string,
  suiteId: string,
  workflowVersionId: string,
): Promise<EvalSuiteRunRecord["result"] & { id: string; created_at: string }> {
  return apiFetch(`/api/v1/workflows/${workflowId}/eval-suites/${suiteId}/run`, {
    method: "POST",
    apiKey,
    body: JSON.stringify({ workflow_version_id: workflowVersionId }),
  });
}

export async function listEvalSuiteRunsApi(
  apiKey: string,
  workflowId: string,
  suiteId: string,
): Promise<EvalSuiteRunRecord[]> {
  return apiFetch(`/api/v1/workflows/${workflowId}/eval-suites/${suiteId}/runs`, { apiKey });
}

export async function listEnvironmentsApi(
  apiKey: string,
  projectId: string,
): Promise<EnvironmentRecord[]> {
  return apiFetch(`/api/v1/environments?project_id=${encodeURIComponent(projectId)}`, { apiKey });
}

export async function createEnvironmentApi(
  apiKey: string,
  projectId: string,
  name: string,
): Promise<EnvironmentRecord> {
  return apiFetch("/api/v1/environments", {
    method: "POST",
    apiKey,
    body: JSON.stringify({ project_id: projectId, name }),
  });
}

export async function updateEnvironmentCredentialMapApi(
  apiKey: string,
  environmentId: string,
  credentialMap: Record<string, string>,
): Promise<EnvironmentRecord> {
  return apiFetch(`/api/v1/environments/${environmentId}/credential-map`, {
    method: "PATCH",
    apiKey,
    body: JSON.stringify({ credential_map: credentialMap }),
  });
}

export async function getWorkflowVersionCredentialBindingsApi(
  apiKey: string,
  workflowId: string,
  versionNumber: number,
): Promise<{ credential_bindings: WorkflowCredentialBinding[] }> {
  return apiFetch(
    `/api/v1/workflows/${workflowId}/versions/${versionNumber}/credential-bindings`,
    { apiKey },
  );
}

export async function promoteWorkflowApi(
  apiKey: string,
  workflowId: string,
  payload: { source_version_number: number; target_environment_id: string; changelog: string },
): Promise<{ promoted_version_id: string; version_number: number; target_environment: string }> {
  return apiFetch(`/api/v1/workflows/${workflowId}/promote`, {
    method: "POST",
    apiKey,
    body: JSON.stringify(payload),
  });
}

export async function listSchedulesApi(
  apiKey: string,
  workflowId: string,
): Promise<ScheduleRecord[]> {
  return apiFetch(`/api/v1/workflows/${workflowId}/schedules`, { apiKey });
}

export async function createScheduleApi(
  apiKey: string,
  workflowId: string,
  payload: { cron: string; timezone: string; misfire_policy: "skip" | "latest" },
): Promise<ScheduleRecord> {
  return apiFetch(`/api/v1/workflows/${workflowId}/schedules`, {
    method: "POST",
    apiKey,
    body: JSON.stringify(payload),
  });
}

export async function updateScheduleApi(
  apiKey: string,
  workflowId: string,
  scheduleId: string,
  payload: Partial<Pick<ScheduleRecord, "cron" | "timezone" | "misfire_policy" | "enabled">>,
): Promise<ScheduleRecord> {
  return apiFetch(`/api/v1/workflows/${workflowId}/schedules/${scheduleId}`, {
    method: "PATCH",
    apiKey,
    body: JSON.stringify(payload),
  });
}

export async function deleteScheduleApi(
  apiKey: string,
  workflowId: string,
  scheduleId: string,
): Promise<void> {
  return apiFetch(`/api/v1/workflows/${workflowId}/schedules/${scheduleId}`, {
    method: "DELETE",
    apiKey,
  });
}

export async function previewScheduleApi(
  apiKey: string,
  payload: { cron: string; timezone: string; misfire_policy: "skip" | "latest" },
): Promise<{ next_run_at: string | null }> {
  return apiFetch("/api/v1/schedules/preview", {
    method: "POST",
    apiKey,
    body: JSON.stringify(payload),
  });
}

export async function listAlertRulesApi(apiKey: string): Promise<OperationalAlertRule[]> {
  return apiFetch("/api/v1/alerts/rules", { apiKey });
}

export async function createAlertRuleApi(
  apiKey: string,
  payload: {
    name: string;
    workflow_id: string | null;
    alert_type: OperationalAlertRule["alert_type"];
    threshold?: number;
    metric?: string;
    window_minutes: number;
  },
): Promise<OperationalAlertRule> {
  return apiFetch("/api/v1/alerts/rules", {
    method: "POST",
    apiKey,
    body: JSON.stringify(payload),
  });
}

export async function updateAlertRuleApi(
  apiKey: string,
  ruleId: string,
  payload: { enabled?: boolean; name?: string },
): Promise<OperationalAlertRule> {
  return apiFetch(`/api/v1/alerts/rules/${ruleId}`, {
    method: "PATCH",
    apiKey,
    body: JSON.stringify(payload),
  });
}

export async function deleteAlertRuleApi(apiKey: string, ruleId: string): Promise<void> {
  return apiFetch(`/api/v1/alerts/rules/${ruleId}`, { method: "DELETE", apiKey });
}

export async function listOperationalAlertsApi(apiKey: string): Promise<OperationalAlert[]> {
  return apiFetch("/api/v1/alerts?limit=100", { apiKey });
}

export async function markOperationalAlertReadApi(apiKey: string, alertId: string): Promise<void> {
  return apiFetch(`/api/v1/alerts/${alertId}/read`, { method: "POST", apiKey });
}

export async function fetchNodeCatalog(): Promise<NodeCatalogEntry[]> {
  const data = await apiFetch<{ nodes: NodeCatalogEntry[] }>("/api/v1/nodes/catalog");
  return data.nodes;
}

export async function fetchWorkflowJsonSchema(): Promise<Record<string, unknown>> {
  return apiFetch<Record<string, unknown>>("/api/v1/schemas/workflow");
}

export async function bootstrapDevTenant(slug: string): Promise<BootstrapSession> {
  return apiFetch<BootstrapSession>("/api/v1/auth/bootstrap", {
    method: "POST",
    body: JSON.stringify({
      email: `founder+${slug}@flowpilot.dev`,
      full_name: "Studio Operator",
      password: "flowpilot-dev-password",
      organization_name: `FlowPilot Studio (${slug})`,
      organization_slug: slug,
      workspace_name: "Default Workspace",
      project_name: "Automation Studio",
    }),
  });
}

export async function createWorkflow(
  apiKey: string,
  payload: { project_id: string; name: string; description: string; graph: WorkflowGraph },
): Promise<WorkflowRecord> {
  return apiFetch<WorkflowRecord>("/api/v1/workflows", {
    method: "POST",
    apiKey,
    body: JSON.stringify(payload),
  });
}

export async function patchWorkflow(
  apiKey: string,
  workflowId: string,
  payload: {
    expected_revision: number;
    name?: string;
    description?: string;
    graph?: WorkflowGraph;
  },
): Promise<WorkflowRecord> {
  return apiFetch<WorkflowRecord>(`/api/v1/workflows/${workflowId}`, {
    method: "PATCH",
    apiKey,
    body: JSON.stringify(payload),
  });
}

export async function validateWorkflowApi(
  apiKey: string,
  workflowId: string,
): Promise<ValidationResult> {
  return apiFetch<ValidationResult>(`/api/v1/workflows/${workflowId}/validate`, {
    method: "POST",
    apiKey,
  });
}

export async function publishWorkflowApi(
  apiKey: string,
  workflowId: string,
  changelog = "Published from FlowPilot Studio",
): Promise<{ id: string; version_number: number; content_hash: string }> {
  return apiFetch(`/api/v1/workflows/${workflowId}/publish`, {
    method: "POST",
    apiKey,
    body: JSON.stringify({ changelog, activate: true }),
  });
}

export async function startWorkflowRunApi(
  apiKey: string,
  workflowId: string,
  triggerInput: Record<string, unknown>,
): Promise<WorkflowRunState> {
  return apiFetch<WorkflowRunState>(`/api/v1/workflows/${workflowId}/runs`, {
    method: "POST",
    apiKey,
    body: JSON.stringify({ trigger_input: triggerInput, trigger_type: "manual" }),
  });
}

export async function fetchRunEventsSse(
  apiKey: string,
  runId: string,
  onEvent?: (event: ExecutionEvent) => void,
): Promise<ExecutionEvent[]> {
  const eventsUrl = new URL(`${API_BASE_URL}/api/v1/runs/${runId}/events`);
  eventsUrl.searchParams.set("follow", "true");
  const res = await fetch(eventsUrl, {
    headers: apiKey ? { Authorization: `Bearer ${apiKey}` } : {},
    credentials: "include",
  });
  if (!res.ok) {
    throw new ApiError(`Failed to load SSE events (${res.status})`, res.status);
  }
  const events: ExecutionEvent[] = [];
  const consumeFrame = (frame: string) => {
    const dataLine = frame
      .split(/\r?\n/)
      .find((line) => line.startsWith("data: "));
    if (dataLine) {
      try {
        const event = JSON.parse(dataLine.slice(6)) as ExecutionEvent;
        events.push(event);
        onEvent?.(event);
      } catch {
        // ignore malformed frame
      }
    }
  };

  const reader = res.body?.getReader();
  if (!reader) {
    const text = await res.text();
    for (const frame of text.split(/\r?\n\r?\n/)) consumeFrame(frame);
    return events;
  }

  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { done, value } = await reader.read();
    buffer += decoder.decode(value, { stream: !done });
    let match: RegExpMatchArray | null;
    while ((match = buffer.match(/\r?\n\r?\n/)) !== null && match.index !== undefined) {
      consumeFrame(buffer.slice(0, match.index));
      buffer = buffer.slice(match.index + match[0].length);
    }
    if (done) break;
  }
  if (buffer.trim()) consumeFrame(buffer);
  return events;
}

export async function submitApprovalDecisionApi(
  apiKey: string,
  approvalId: string,
  approved: boolean,
  comment: string,
): Promise<WorkflowRunState> {
  return apiFetch<WorkflowRunState>(`/api/v1/approvals/${approvalId}/decision`, {
    method: "POST",
    apiKey,
    body: JSON.stringify({ approved, comment }),
  });
}

export async function listCredentialsApi(apiKey: string): Promise<CredentialMeta[]> {
  return apiFetch<CredentialMeta[]>("/api/v1/credentials", { apiKey });
}

export async function createCredentialApi(
  apiKey: string,
  payload: { name: string; credential_type: string; secrets: Record<string, string> },
): Promise<CredentialMeta> {
  return apiFetch<CredentialMeta>("/api/v1/credentials", {
    method: "POST",
    apiKey,
    body: JSON.stringify(payload),
  });
}

export async function registerAccountApi(payload: {
  email: string;
  password: string;
  organization_name: string;
  organization_slug: string;
}): Promise<{
  access_token: string;
  organization_id: string;
  workspace_id: string;
  project_id: string;
  email: string;
  role: string;
}> {
  return apiFetch("/api/v1/auth/register", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function loginAccountApi(payload: {
  email: string;
  password: string;
}): Promise<{
  access_token: string;
  organization_id: string;
  email: string;
  role: string;
}> {
  return apiFetch("/api/v1/auth/login", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function currentSessionApi(): Promise<{
  actor: string;
  user_id: string | null;
  organization_id: string;
  role: string | null;
}> {
  return apiFetch("/api/v1/auth/me");
}

export async function listWorkflowsApi(apiKey: string): Promise<WorkflowRecord[]> {
  return apiFetch<WorkflowRecord[]>("/api/v1/workflows", { apiKey });
}

export async function listWorkflowVersionsApi(
  apiKey: string,
  workflowId: string,
): Promise<
  Array<{
    id: string;
    workflow_id: string;
    version_number: number;
    content_hash: string;
    changelog: string;
    published_at: string;
  }>
> {
  return apiFetch(`/api/v1/workflows/${workflowId}/versions`, { apiKey });
}

export async function listWorkflowRunsApi(
  apiKey: string,
  workflowId: string,
): Promise<WorkflowRunState[]> {
  return apiFetch<WorkflowRunState[]>(`/api/v1/workflows/${workflowId}/runs`, { apiKey });
}

export async function listProjectsApi(
  apiKey: string,
): Promise<Array<{ id: string; workspace_id: string; name: string }>> {
  return apiFetch("/api/v1/projects", { apiKey });
}

export interface WorkflowDiffResult {
  workflow_id: string;
  from_version: number;
  to_version: number;
  added_nodes: string[];
  removed_nodes: string[];
  modified_nodes: Array<{ node_id: string; changed_fields: string[] }>;
  added_edges: string[];
  removed_edges: string[];
}

export interface TemplateSummary {
  slug: string;
  name: string;
  category: string;
  description: string;
  tags: string[];
  node_count: number;
  graph: WorkflowGraph;
}

export interface InboxApprovalItem {
  id: string;
  run_id: string;
  node_id: string;
  title: string;
  description: string;
  risk_level: string;
  decision: string;
  decided_by?: string | null;
  comment?: string | null;
  requested_at: string;
}

export async function replayRunFromNodeApi(
  apiKey: string,
  runId: string,
  startNodeId: string,
  pinnedOutputs: Record<string, unknown> = {},
): Promise<WorkflowRunState> {
  return apiFetch<WorkflowRunState>(`/api/v1/runs/${runId}/replay`, {
    method: "POST",
    apiKey,
    body: JSON.stringify({
      start_node_id: startNodeId,
      pinned_outputs: pinnedOutputs,
    }),
  });
}

export async function diffWorkflowVersionsApi(
  apiKey: string,
  workflowId: string,
  fromVersion: number,
  toVersion: number,
): Promise<WorkflowDiffResult> {
  return apiFetch<WorkflowDiffResult>(
    `/api/v1/workflows/${workflowId}/diff?from_version=${fromVersion}&to_version=${toVersion}`,
    { apiKey },
  );
}

export async function rollbackWorkflowApi(
  apiKey: string,
  workflowId: string,
  targetVersionNumber: number,
): Promise<{
  new_version_number: number;
  revision: number;
  definition: WorkflowDefinition;
}> {
  return apiFetch(`/api/v1/workflows/${workflowId}/rollback`, {
    method: "POST",
    apiKey,
    body: JSON.stringify({ target_version_number: targetVersionNumber }),
  });
}

export async function listApprovalsInboxApi(apiKey: string): Promise<InboxApprovalItem[]> {
  return apiFetch<InboxApprovalItem[]>("/api/v1/approvals", { apiKey });
}

export async function generateApprovalActionLinksApi(
  apiKey: string,
  approvalId: string,
): Promise<{ approve_url: string; reject_url: string; slack_blocks: unknown[] }> {
  return apiFetch(`/api/v1/approvals/${approvalId}/action-links`, {
    method: "POST",
    apiKey,
  });
}

export async function listTemplatesApi(): Promise<TemplateSummary[]> {
  return apiFetch<TemplateSummary[]>("/api/v1/templates");
}

export async function previewExpressionApi(
  template: string,
  pinnedNodes: Record<string, unknown>,
  trigger: Record<string, unknown>,
): Promise<{ ok: boolean; value: unknown; error: string | null }> {
  return apiFetch("/api/v1/expressions/preview", {
    method: "POST",
    body: JSON.stringify({ template, pinned_nodes: pinnedNodes, trigger }),
  });
}

export interface SingleNodeTestResult {
  ok: boolean;
  node_id: string;
  resolved_input: unknown;
  output: unknown;
  branch?: string | null;
  duration_ms: number;
  logs: Array<{ level: string; message: string; fields: Record<string, unknown> }>;
  error: string | null;
}

export async function testSingleNodeApi(
  apiKey: string,
  payload: {
    node_id: string;
    node_type: string;
    config: Record<string, unknown>;
    credentials: Record<string, string>;
    pinned_nodes: Record<string, unknown>;
    trigger: Record<string, unknown>;
  },
): Promise<SingleNodeTestResult> {
  return apiFetch<SingleNodeTestResult>("/api/v1/nodes/test", {
    method: "POST",
    apiKey,
    body: JSON.stringify(payload),
  });
}

export interface WorkspaceInsights {
  total_runs: number;
  succeeded_runs: number;
  failed_runs: number;
  waiting_approval_runs: number;
  success_rate_pct: number;
  avg_duration_ms: number;
  p95_duration_ms: number;
  total_ai_tokens: number;
  total_ai_cost_usd: number;
  estimated_hours_saved: number;
}

export async function getInsightsApi(apiKey: string): Promise<WorkspaceInsights> {
  return apiFetch<WorkspaceInsights>("/api/v1/insights", { apiKey });
}

export interface DataTableSummary {
  id: string;
  name: string;
  description: string;
  columns_schema: Array<Record<string, unknown>>;
  created_at: string;
}

export interface DataTableRowItem {
  id: string;
  data: Record<string, unknown>;
  created_at: string;
}

export async function listDataTablesApi(apiKey: string): Promise<DataTableSummary[]> {
  return apiFetch<DataTableSummary[]>("/api/v1/tables", { apiKey });
}

export async function createDataTableApi(
  apiKey: string,
  name: string,
  description = "",
): Promise<DataTableSummary> {
  return apiFetch<DataTableSummary>("/api/v1/tables", {
    method: "POST",
    apiKey,
    body: JSON.stringify({ name, description }),
  });
}

export async function listTableRowsApi(
  apiKey: string,
  tableId: string,
): Promise<DataTableRowItem[]> {
  return apiFetch<DataTableRowItem[]>(`/api/v1/tables/${tableId}/rows`, { apiKey });
}

export async function insertTableRowApi(
  apiKey: string,
  tableId: string,
  data: Record<string, unknown>,
): Promise<DataTableRowItem> {
  return apiFetch<DataTableRowItem>(`/api/v1/tables/${tableId}/rows`, {
    method: "POST",
    apiKey,
    body: JSON.stringify({ data }),
  });
}

export async function deleteTableRowApi(
  apiKey: string,
  tableId: string,
  rowId: string,
): Promise<void> {
  await apiFetch(`/api/v1/tables/${tableId}/rows/${rowId}`, { method: "DELETE", apiKey });
}

export interface KnowledgeDocSummary {
  id: string;
  title: string;
  collection: string;
  mime_type: string;
  chunk_count: number;
  created_at: string;
}

export async function listKnowledgeDocsApi(apiKey: string): Promise<KnowledgeDocSummary[]> {
  return apiFetch<KnowledgeDocSummary[]>("/api/v1/knowledge/documents", { apiKey });
}

export async function ingestKnowledgeDocApi(
  apiKey: string,
  payload: { title: string; content: string; collection?: string },
): Promise<{ id: string; title: string; chunk_count: number }> {
  return apiFetch("/api/v1/knowledge/documents", {
    method: "POST",
    apiKey,
    body: JSON.stringify(payload),
  });
}

export async function searchKnowledgeApi(
  apiKey: string,
  query: string,
  topK = 5,
): Promise<{
  query: string;
  count: number;
  chunks: Array<{ chunk_id: string; score: number; content: string; collection: string }>;
}> {
  return apiFetch("/api/v1/knowledge/search", {
    method: "POST",
    apiKey,
    body: JSON.stringify({ query, top_k: topK }),
  });
}

export async function runAiAssistantApi(
  apiKey: string,
  payload: { message: string; graph: WorkflowGraph; workflow_name: string },
): Promise<{
  reply: string;
  modified: boolean;
  graph: WorkflowGraph;
  validation: ValidationResult;
}> {
  return apiFetch("/api/v1/ai/assistant", {
    method: "POST",
    apiKey,
    body: JSON.stringify(payload),
  });
}

export async function importOpenApiConnectorApi(
  apiKey: string,
  payload: { prefix: string; spec: Record<string, unknown>; base_url?: string },
): Promise<{ prefix: string; registered_count: number; node_types: string[] }> {
  return apiFetch("/api/v1/connectors/openapi/import", {
    method: "POST",
    apiKey,
    body: JSON.stringify(payload),
  });
}

export async function sendChatMessageApi(
  apiKey: string,
  workflowId: string,
  message: string,
  sessionId?: string | null,
): Promise<{ session_id: string; run_id: string; status: string; reply: string; output: unknown }> {
  return apiFetch(`/api/v1/chat/${workflowId}/messages`, {
    method: "POST",
    apiKey,
    body: JSON.stringify({ message, session_id: sessionId ?? null }),
  });
}

export async function acquireWorkflowLockApi(
  apiKey: string,
  workflowId: string,
  ttlSeconds = 120,
): Promise<{ locked: boolean; locked_by: string | null; expires_at: string | null; is_owner: boolean }> {
  return apiFetch(`/api/v1/workflows/${workflowId}/lock`, {
    method: "POST",
    apiKey,
    body: JSON.stringify({ ttl_seconds: ttlSeconds }),
  });
}

export async function uploadKnowledgeFileApi(
  apiKey: string,
  payload: { filename: string; mime_type: string; content_base64: string; collection?: string },
): Promise<{ id: string; title: string; extracted_chars: number; chunk_count: number }> {
  return apiFetch("/api/v1/knowledge/upload", {
    method: "POST",
    apiKey,
    body: JSON.stringify(payload),
  });
}

export interface FolderItem {
  id: string;
  project_id: string;
  name: string;
  parent_id: string | null;
}

export async function listFoldersApi(apiKey: string): Promise<FolderItem[]> {
  return apiFetch<FolderItem[]>("/api/v1/folders", { apiKey });
}

export async function createFolderApi(
  apiKey: string,
  projectId: string,
  name: string,
): Promise<FolderItem> {
  return apiFetch<FolderItem>("/api/v1/folders", {
    method: "POST",
    apiKey,
    body: JSON.stringify({ project_id: projectId, name }),
  });
}

export async function deleteFolderApi(apiKey: string, folderId: string): Promise<void> {
  await apiFetch(`/api/v1/folders/${folderId}`, { method: "DELETE", apiKey });
}

export function buildChatEmbedSnippet(workflowId: string): string {
  const studioOrigin =
    typeof window !== "undefined" ? window.location.origin : "https://flowpilot-web.onrender.com";
  return `<script src="${API_BASE_URL}/api/v1/chat/${workflowId}/embed.js?studio_url=${encodeURIComponent(studioOrigin)}" async></script>`;
}

export async function generateWorkflowDraftApi(
  apiKey: string,
  projectId: string,
  prompt: string,
): Promise<{
  draft: WorkflowDefinition;
  validation: ValidationResult;
  missing_configuration: string[];
  notes: string[];
}> {
  return apiFetch("/api/v1/ai/workflow-generation", {
    method: "POST",
    apiKey,
    body: JSON.stringify({ project_id: projectId, prompt }),
  });
}

/** Fallback local node catalog so canvas renders cleanly even when API is offline. */
export const FALLBACK_NODE_CATALOG: NodeCatalogEntry[] = [
  {
    metadata: {
      type: "core.manual_trigger",
      name: "Manual Trigger",
      description: "Starts a workflow manually with an optional JSON payload.",
      category: "triggers",
      kind: "trigger",
      version: "1.0.0",
      worker_pool: "workflow",
      side_effect: "none",
      risk_level: "low",
      credentials: [],
      required_permissions: [],
      output_branches: [],
      is_loop: false,
    },
    config_schema: {
      properties: { defaults: { type: "object", title: "Defaults", default: {} } },
    },
    output_schema: {},
  },
  {
    metadata: {
      type: "core.webhook_trigger",
      name: "Webhook Trigger",
      description: "Starts when an authenticated webhook request arrives.",
      category: "triggers",
      kind: "trigger",
      version: "1.0.0",
      worker_pool: "workflow",
      side_effect: "none",
      risk_level: "low",
      credentials: [],
      required_permissions: [],
      output_branches: [],
      is_loop: false,
    },
    config_schema: {
      properties: {
        path: { type: "string", default: "/hooks/incoming" },
        method: { type: "string", enum: ["GET", "POST", "PUT", "PATCH", "DELETE"], default: "POST" },
        require_signature: { type: "boolean", default: true },
      },
    },
    output_schema: {},
  },
  {
    metadata: {
      type: "core.set_data",
      name: "Set Data",
      description: "Emits a structured JSON object computed from expressions.",
      category: "data",
      kind: "action",
      version: "1.0.0",
      worker_pool: "workflow",
      side_effect: "none",
      risk_level: "low",
      credentials: [],
      required_permissions: [],
      output_branches: [],
      is_loop: false,
    },
    config_schema: {
      properties: { values: { type: "object", title: "Values", default: {} } },
    },
    output_schema: {},
  },
  {
    metadata: {
      type: "core.condition",
      name: "Condition (If / Else)",
      description: "Routes execution to true or false branches.",
      category: "control",
      kind: "control",
      version: "1.0.0",
      worker_pool: "workflow",
      side_effect: "none",
      risk_level: "low",
      credentials: [],
      required_permissions: [],
      output_branches: ["true", "false"],
      is_loop: false,
    },
    config_schema: {
      required: ["condition"],
      properties: { condition: { type: "string", title: "Condition Expression" } },
    },
    output_schema: {},
  },
  {
    metadata: {
      type: "core.http_request",
      name: "HTTP Request",
      description: "SSRF-protected outbound HTTP request with domain policies.",
      category: "http",
      kind: "action",
      version: "1.0.0",
      worker_pool: "integrations",
      side_effect: "idempotent",
      risk_level: "medium",
      credentials: [
        {
          slot: "auth",
          credential_type: "http_auth",
          required: false,
          scopes: [],
          description: "Optional API key or Bearer token credential.",
        },
      ],
      required_permissions: ["http.outbound"],
      output_branches: [],
      is_loop: false,
    },
    config_schema: {
      required: ["url"],
      properties: {
        method: { type: "string", enum: ["GET", "POST", "PUT", "PATCH", "DELETE"], default: "GET" },
        url: { type: "string", title: "URL" },
        headers: { type: "object", default: {} },
        fail_on_http_error: { type: "boolean", default: true },
      },
    },
    output_schema: {},
  },
  {
    metadata: {
      type: "core.human_approval",
      name: "Human Approval Gate",
      description: "Pauses durable run until an authorized human approves or rejects.",
      category: "control",
      kind: "approval",
      version: "1.0.0",
      worker_pool: "workflow",
      side_effect: "none",
      risk_level: "high",
      credentials: [],
      required_permissions: [],
      output_branches: ["true", "false"],
      is_loop: false,
    },
    config_schema: {
      required: ["title"],
      properties: {
        title: { type: "string", title: "Title" },
        description: { type: "string", title: "Description" },
        risk_level: { type: "string", enum: ["low", "medium", "high", "critical"], default: "high" },
        fail_on_reject: { type: "boolean", default: false },
      },
    },
    output_schema: {},
  },
  {
    metadata: {
      type: "core.ai_prompt",
      name: "AI Model Prompt",
      description: "Invokes an LLM with token/cost metering and budget enforcement.",
      category: "ai",
      kind: "ai",
      version: "1.0.0",
      worker_pool: "agents",
      side_effect: "none",
      risk_level: "low",
      credentials: [],
      required_permissions: ["ai.invoke"],
      output_branches: [],
      is_loop: false,
    },
    config_schema: {
      required: ["prompt"],
      properties: {
        provider: { type: "string", default: "openai" },
        model: { type: "string", default: "gpt-4o-mini" },
        prompt: { type: "string", title: "Prompt" },
        max_tokens: { type: "integer", default: 1024 },
      },
    },
    output_schema: {},
  },
  {
    metadata: {
      type: "core.bounded_agent",
      name: "Bounded AI Agent",
      description: "Bounded autonomous agent with tool allowlist & cost/step budgets.",
      category: "ai",
      kind: "agent",
      version: "1.0.0",
      worker_pool: "agents",
      side_effect: "irreversible",
      risk_level: "high",
      credentials: [],
      required_permissions: ["ai.agent.run"],
      output_branches: [],
      is_loop: false,
    },
    config_schema: {
      required: ["objective"],
      properties: {
        objective: { type: "string", title: "Objective" },
        model: { type: "string", default: "gpt-4o" },
        max_steps: { type: "integer", default: 6 },
        max_cost_usd: { type: "number", default: 2.0 },
      },
    },
    output_schema: {},
  },
  {
    metadata: {
      type: "core.mcp_list_tools",
      name: "MCP: List Tools",
      description: "Discovers the tools exposed by a remote MCP server.",
      category: "mcp",
      kind: "action",
      version: "1.0.0",
      worker_pool: "integrations",
      side_effect: "none",
      risk_level: "low",
      credentials: [
        {
          slot: "auth",
          credential_type: "http_auth",
          required: false,
          scopes: [],
          description: "Optional Bearer token or API key for the MCP server.",
        },
      ],
      required_permissions: ["mcp.connect"],
      output_branches: [],
      is_loop: false,
    },
    config_schema: {
      required: ["endpoint_url"],
      properties: {
        endpoint_url: { type: "string", title: "MCP Server URL" },
        auth_header_name: { type: "string", default: "Authorization" },
        auth_scheme: { type: "string", enum: ["Bearer", "", "none"], default: "Bearer" },
      },
    },
    output_schema: {},
  },
  {
    metadata: {
      type: "core.mcp_tool_call",
      name: "MCP: Call Tool",
      description: "Calls any tool exposed by a remote MCP server.",
      category: "mcp",
      kind: "action",
      version: "1.0.0",
      worker_pool: "integrations",
      side_effect: "irreversible",
      risk_level: "high",
      credentials: [
        {
          slot: "auth",
          credential_type: "http_auth",
          required: false,
          scopes: [],
          description: "Optional Bearer token or API key for the MCP server.",
        },
      ],
      required_permissions: ["mcp.connect", "mcp.call"],
      output_branches: [],
      is_loop: false,
    },
    config_schema: {
      required: ["endpoint_url", "tool_name"],
      properties: {
        endpoint_url: { type: "string", title: "MCP Server URL" },
        tool_name: { type: "string", title: "Tool Name" },
        arguments: { type: "object", title: "Tool Arguments", default: {} },
        auth_header_name: { type: "string", default: "Authorization" },
        auth_scheme: { type: "string", enum: ["Bearer", "", "none"], default: "Bearer" },
      },
    },
    output_schema: {},
  },
];
