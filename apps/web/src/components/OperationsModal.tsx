"use client";

import { useEffect, useMemo, useState } from "react";
import { Bell, CalendarClock, FlaskConical, GitBranch, Plus, Trash2, X } from "lucide-react";
import {
  type EnvironmentRecord,
  type EvalCaseInput,
  type EvalSuiteRecord,
  type EvalSuiteRunRecord,
  type OperationalAlert,
  type OperationalAlertRule,
  type ScheduleRecord,
  type WorkflowCredentialBinding,
  createAlertRuleApi,
  createEnvironmentApi,
  createEvalSuiteApi,
  createScheduleApi,
  deleteAlertRuleApi,
  deleteEvalSuiteApi,
  deleteScheduleApi,
  getWorkflowVersionCredentialBindingsApi,
  listCredentialsApi,
  listAlertRulesApi,
  listEnvironmentsApi,
  listEvalSuitesApi,
  listEvalSuiteRunsApi,
  listOperationalAlertsApi,
  listSchedulesApi,
  markOperationalAlertReadApi,
  previewScheduleApi,
  promoteWorkflowApi,
  runEvalSuiteApi,
  updateAlertRuleApi,
  updateEnvironmentCredentialMapApi,
  updateEvalSuiteApi,
  updateScheduleApi,
} from "@/lib/api";
import type { CredentialMeta } from "@/lib/types";

type OperationsTab = "tests" | "releases" | "schedules" | "alerts";
type VersionOption = { id: string; version_number: number; changelog: string; published_at: string };

interface OperationsModalProps {
  open: boolean;
  apiKey: string | null;
  workflowId: string;
  projectId: string;
  versions: VersionOption[];
  activeVersionNumber: number | null;
  onPromotedVersion: (versionNumber: number) => Promise<void>;
  onClose: () => void;
}

const DEFAULT_CASES: EvalCaseInput[] = [
  { name: "baseline", trigger_input: {}, expected_status: "SUCCEEDED", assertions: [] },
];

function formattedDate(value: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? value : date.toLocaleString();
}

export function OperationsModal({
  open,
  apiKey,
  workflowId,
  projectId,
  versions,
  activeVersionNumber,
  onPromotedVersion,
  onClose,
}: OperationsModalProps) {
  const [tab, setTab] = useState<OperationsTab>("tests");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [suites, setSuites] = useState<EvalSuiteRecord[]>([]);
  const [suiteId, setSuiteId] = useState("");
  const [suiteName, setSuiteName] = useState("");
  const [casesJson, setCasesJson] = useState(JSON.stringify(DEFAULT_CASES, null, 2));
  const [suiteRuns, setSuiteRuns] = useState<EvalSuiteRunRecord[]>([]);
  const [evalVersionId, setEvalVersionId] = useState("");

  const [environments, setEnvironments] = useState<EnvironmentRecord[]>([]);
  const [environmentName, setEnvironmentName] = useState("staging");
  const [targetEnvironmentId, setTargetEnvironmentId] = useState("");
  const [promotionVersion, setPromotionVersion] = useState("");
  const [credentials, setCredentials] = useState<CredentialMeta[]>([]);
  const [credentialBindings, setCredentialBindings] = useState<WorkflowCredentialBinding[]>([]);
  const [credentialMap, setCredentialMap] = useState<Record<string, string>>({});
  const [changelog, setChangelog] = useState("");

  const [schedules, setSchedules] = useState<ScheduleRecord[]>([]);
  const [cron, setCron] = useState("0 9 * * 1-5");
  const [timezone, setTimezone] = useState("UTC");
  const [misfirePolicy, setMisfirePolicy] = useState<"skip" | "latest">("skip");
  const [schedulePreview, setSchedulePreview] = useState<string | null>(null);

  const [alertRules, setAlertRules] = useState<OperationalAlertRule[]>([]);
  const [alerts, setAlerts] = useState<OperationalAlert[]>([]);
  const [alertType, setAlertType] = useState<OperationalAlertRule["alert_type"]>("run_failed");
  const [alertName, setAlertName] = useState("Workflow failures");
  const [alertThreshold, setAlertThreshold] = useState("5000");
  const [alertMetric, setAlertMetric] = useState("ai_cost_usd");
  const [alertWindow, setAlertWindow] = useState("60");
  const [alertWorkflowOnly, setAlertWorkflowOnly] = useState(true);

  const versionById = useMemo(() => new Map(versions.map((item) => [item.id, item])), [versions]);
  const uniqueCredentialBindings = useMemo(
    () => [...new Map(credentialBindings.map((binding) => [binding.credential_id, binding])).values()],
    [credentialBindings],
  );
  const selectedSuite = suites.find((suite) => suite.id === suiteId) ?? null;

  const reloadSuites = async (key: string) => setSuites(await listEvalSuitesApi(key, workflowId));
  const reloadSchedules = async (key: string) => setSchedules(await listSchedulesApi(key, workflowId));
  const reloadAlerts = async (key: string) => {
    const [rules, items] = await Promise.all([
      listAlertRulesApi(key),
      listOperationalAlertsApi(key),
    ]);
    setAlertRules(rules);
    setAlerts(items);
  };

  useEffect(() => {
    if (!open || !apiKey) return;
    setBusy(true);
    setMessage(null);
    setEvalVersionId(versions.find((version) => version.version_number === activeVersionNumber)?.id ?? versions[0]?.id ?? "");
    setPromotionVersion(String(activeVersionNumber ?? versions[0]?.version_number ?? ""));
    void Promise.all([
      reloadSuites(apiKey),
      reloadSchedules(apiKey),
      reloadAlerts(apiKey),
      listCredentialsApi(apiKey).then(setCredentials),
      listEnvironmentsApi(apiKey, projectId).then((rows) => {
        setEnvironments(rows);
        setTargetEnvironmentId((current) =>
          rows.some((row) => row.id === current) ? current : rows[0]?.id || "",
        );
      }),
    ])
      .catch((error: unknown) => setMessage(error instanceof Error ? error.message : String(error)))
      .finally(() => setBusy(false));
  }, [open, apiKey, workflowId, projectId, activeVersionNumber, versions]);

  useEffect(() => {
    if (!open || !apiKey || !promotionVersion) {
      setCredentialBindings([]);
      return;
    }
    void getWorkflowVersionCredentialBindingsApi(apiKey, workflowId, Number(promotionVersion))
      .then((result) => setCredentialBindings(result.credential_bindings))
      .catch((error: unknown) => setMessage(error instanceof Error ? error.message : String(error)));
  }, [open, apiKey, workflowId, promotionVersion]);

  useEffect(() => {
    const environment = environments.find((item) => item.id === targetEnvironmentId);
    setCredentialMap(environment?.credential_map ?? {});
  }, [environments, targetEnvironmentId]);

  useEffect(() => {
    if (!open || !apiKey || !suiteId) {
      setSuiteRuns([]);
      return;
    }
    void listEvalSuiteRunsApi(apiKey, workflowId, suiteId)
      .then(setSuiteRuns)
      .catch((error: unknown) => setMessage(error instanceof Error ? error.message : String(error)));
  }, [open, apiKey, workflowId, suiteId]);

  useEffect(() => {
    if (!selectedSuite) return;
    setSuiteName(selectedSuite.name);
    setCasesJson(JSON.stringify(selectedSuite.cases, null, 2));
  }, [selectedSuite]);

  useEffect(() => {
    if (suiteId && !suites.some((suite) => suite.id === suiteId)) setSuiteId("");
  }, [suiteId, suites]);

  if (!open) return null;

  const perform = async (operation: () => Promise<void>) => {
    setBusy(true);
    setMessage(null);
    try {
      await operation();
    } catch (error) {
      setMessage(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  };

  const saveSuite = () => {
    if (!apiKey) return;
    void perform(async () => {
      const cases = JSON.parse(casesJson) as EvalCaseInput[];
      if (!Array.isArray(cases) || cases.length === 0) throw new Error("Add at least one test case.");
      if (selectedSuite) {
        const updated = await updateEvalSuiteApi(apiKey, workflowId, selectedSuite.id, {
          name: suiteName,
          cases,
        });
        await reloadSuites(apiKey);
        setSuiteId(updated.id);
        setMessage("Test suite saved.");
      } else {
        const created = await createEvalSuiteApi(apiKey, workflowId, { name: suiteName, cases });
        await reloadSuites(apiKey);
        setSuiteId(created.id);
        setMessage("Test suite created.");
      }
    });
  };

  const selectTab = (next: OperationsTab) => {
    setTab(next);
    setMessage(null);
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal-card"
        style={{ width: 820, maxWidth: "96vw", maxHeight: "90vh", overflowY: "auto" }}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="modal-header">
          <div className="modal-title">Operations</div>
          <button type="button" className="btn btn-ghost btn-icon" onClick={onClose} aria-label="Close">
            <X size={15} />
          </button>
        </div>

        <div className="tabs" style={{ marginTop: 10, marginBottom: 14, overflowX: "auto" }}>
          <button className={`tab-btn ${tab === "tests" ? "active" : ""}`} onClick={() => selectTab("tests")}>
            <FlaskConical size={13} /> Tests
          </button>
          <button className={`tab-btn ${tab === "releases" ? "active" : ""}`} onClick={() => selectTab("releases")}>
            <GitBranch size={13} /> Releases
          </button>
          <button className={`tab-btn ${tab === "schedules" ? "active" : ""}`} onClick={() => selectTab("schedules")}>
            <CalendarClock size={13} /> Schedules
          </button>
          <button className={`tab-btn ${tab === "alerts" ? "active" : ""}`} onClick={() => selectTab("alerts")}>
            <Bell size={13} /> Alerts
          </button>
        </div>

        {message && <div className="surface-card" role="status" style={{ marginBottom: 12 }}>{message}</div>}
        {!apiKey ? (
          <div className="surface-card">Connect a workspace session to manage workflow operations.</div>
        ) : (
          <>
            {tab === "tests" && (
              <div>
                <div className="surface-card" style={{ marginBottom: 12, color: "var(--text-secondary)", fontSize: 12 }}>
                  Test runs execute the selected workflow version and its configured nodes. Review side effects before running a suite.
                </div>
                <div style={{ display: "grid", gridTemplateColumns: "220px minmax(0, 1fr)", gap: 14 }}>
                  <div>
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 8 }}>
                      <strong>Suites</strong>
                      <button type="button" className="btn btn-ghost btn-icon" aria-label="New suite" onClick={() => {
                        setSuiteId(""); setSuiteName(""); setCasesJson(JSON.stringify(DEFAULT_CASES, null, 2));
                      }}><Plus size={14} /></button>
                    </div>
                    <div style={{ display: "grid", gap: 6 }}>
                      {suites.map((suite) => (
                        <button key={suite.id} type="button" className={`btn ${suite.id === suiteId ? "btn-primary" : ""}`} style={{ justifyContent: "flex-start" }} onClick={() => setSuiteId(suite.id)}>
                          {suite.name}
                        </button>
                      ))}
                      {suites.length === 0 && <div style={{ color: "var(--text-muted)", fontSize: 12 }}>No saved suites yet.</div>}
                    </div>
                  </div>
                  <div>
                    <label className="field-label">Suite name</label>
                    <input className="input" value={suiteName} onChange={(event) => setSuiteName(event.target.value)} placeholder="Regression suite" />
                    <label className="field-label" style={{ display: "block", marginTop: 10 }}>Cases (JSON)</label>
                    <textarea className="textarea" rows={9} value={casesJson} onChange={(event) => setCasesJson(event.target.value)} spellCheck={false} />
                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", marginTop: 10 }}>
                      <button type="button" className="btn" onClick={saveSuite} disabled={busy || !suiteName.trim()}>{selectedSuite ? "Save suite" : "Create suite"}</button>
                      {selectedSuite && <button type="button" className="btn btn-danger" disabled={busy} onClick={() => void perform(async () => {
                        await deleteEvalSuiteApi(apiKey, workflowId, selectedSuite.id);
                        setSuiteId(""); setSuiteName(""); setCasesJson(JSON.stringify(DEFAULT_CASES, null, 2));
                        await reloadSuites(apiKey);
                      })}><Trash2 size={13} /> Delete</button>}
                      <select className="select" value={evalVersionId} onChange={(event) => setEvalVersionId(event.target.value)} aria-label="Test version">
                        {versions.map((version) => <option key={version.id} value={version.id}>v{version.version_number}</option>)}
                      </select>
                      <button type="button" className="btn btn-primary" disabled={busy || !selectedSuite || !evalVersionId} onClick={() => void perform(async () => {
                        const result = await runEvalSuiteApi(apiKey, workflowId, selectedSuite!.id, evalVersionId);
                        await listEvalSuiteRunsApi(apiKey, workflowId, selectedSuite!.id).then(setSuiteRuns);
                        setMessage(`v${versionById.get(evalVersionId)?.version_number ?? "?"}: ${result.passed_cases}/${result.total_cases} cases passed.`);
                      })}>Run on version</button>
                    </div>
                    {suiteRuns.length > 0 && (
                      <div style={{ marginTop: 14 }}>
                        <strong>Version history</strong>
                        <div style={{ display: "grid", gap: 6, marginTop: 8 }}>
                          {suiteRuns.map((run) => {
                            const version = versionById.get(run.workflow_version_id);
                            return <div key={run.id} className="surface-card" style={{ display: "flex", justifyContent: "space-between", gap: 10, fontSize: 12 }}>
                              <span>v{version?.version_number ?? "?"} · {run.result.passed_cases}/{run.result.total_cases} passed</span>
                              <span style={{ color: run.passed ? "var(--success)" : "var(--danger)" }}>{Math.round(run.result.pass_rate * 100)}% · {formattedDate(run.created_at)}</span>
                            </div>;
                          })}
                        </div>
                      </div>
                    )}
                    {suiteRuns[0]?.result.case_results.some((result) => !result.passed) && (
                      <div style={{ marginTop: 10, display: "grid", gap: 6 }}>
                        {suiteRuns[0].result.case_results.filter((result) => !result.passed).map((result) => (
                          <div key={result.run_id} className="surface-card" style={{ color: "var(--danger)", fontSize: 12 }}>
                            <strong>{result.name}</strong>{result.failures.map((failure) => <div key={failure}>{failure}</div>)}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              </div>
            )}

            {tab === "releases" && (
              <div>
                <div className="surface-card" style={{ marginBottom: 12, color: "var(--text-secondary)", fontSize: 12 }}>
                  Promote an immutable workflow version into a project environment. Credential values are not shown here.
                </div>
                <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 1fr) auto", gap: 12, alignItems: "end" }}>
                  <div>
                    <label className="field-label">New environment</label>
                    <input className="input" value={environmentName} onChange={(event) => setEnvironmentName(event.target.value)} placeholder="dev, staging, prod" />
                  </div>
                  <button type="button" className="btn" disabled={busy || !environmentName.trim()} onClick={() => void perform(async () => {
                    const created = await createEnvironmentApi(apiKey, projectId, environmentName.trim());
                    setEnvironments((current) => [...current.filter((item) => item.id !== created.id), created]);
                    setTargetEnvironmentId(created.id);
                    setMessage(`Environment '${created.name}' created.`);
                  })}>Create environment</button>
                </div>
                <div style={{ display: "flex", gap: 10, flexWrap: "wrap", margin: "14px 0" }}>
                  {environments.map((environment) => <span className="pill" key={environment.id}>{environment.name}</span>)}
                  {environments.length === 0 && <span style={{ color: "var(--text-muted)", fontSize: 12 }}>Create an environment to enable promotion.</span>}
                </div>
                {targetEnvironmentId && uniqueCredentialBindings.length > 0 && (
                  <div className="surface-card" style={{ marginBottom: 12 }}>
                    <strong>Environment credentials</strong>
                    <div style={{ color: "var(--text-muted)", fontSize: 11, margin: "4px 0 10px" }}>
                      Map version {promotionVersion} credentials to same-type credentials stored in the Vault. Secret values stay hidden.
                    </div>
                    <div style={{ display: "grid", gap: 8 }}>
                      {uniqueCredentialBindings.map((binding) => {
                        const source = credentials.find((credential) => credential.id === binding.credential_id);
                        const targets = credentials.filter((credential) => credential.credential_type === source?.credential_type && credential.id !== binding.credential_id);
                        return (
                          <div key={binding.credential_id} style={{ display: "grid", gridTemplateColumns: "minmax(0, 1fr) minmax(0, 1fr)", gap: 10, alignItems: "center" }}>
                            <div style={{ fontSize: 12 }}>
                              <strong>{source?.name ?? `Missing credential ${binding.credential_id.slice(0, 8)}`}</strong>
                              <div style={{ color: "var(--text-muted)", fontSize: 10 }}>{source?.credential_type ?? "Unavailable"} · {binding.node_id}.{binding.slot}</div>
                            </div>
                            <select
                              className="select"
                              value={credentialMap[binding.credential_id] ?? ""}
                              onChange={(event) => setCredentialMap((current) => ({ ...current, [binding.credential_id]: event.target.value }))}
                              aria-label={`Target credential for ${source?.name ?? binding.credential_id}`}
                            >
                              <option value="">Use source credential</option>
                              {targets.map((target) => <option key={target.id} value={target.id}>{target.name} · {target.credential_type}</option>)}
                            </select>
                          </div>
                        );
                      })}
                    </div>
                    <button type="button" className="btn" style={{ marginTop: 10 }} disabled={busy} onClick={() => void perform(async () => {
                      const nextMap = { ...credentialMap };
                      for (const binding of uniqueCredentialBindings) {
                        if (!nextMap[binding.credential_id]) delete nextMap[binding.credential_id];
                      }
                      const saved = await updateEnvironmentCredentialMapApi(apiKey, targetEnvironmentId, nextMap);
                      setEnvironments((current) => current.map((environment) => environment.id === saved.id ? { ...environment, credential_map: saved.credential_map ?? {} } : environment));
                      setCredentialMap(saved.credential_map ?? {});
                      setMessage("Environment credential mapping saved.");
                    })}>Save credential mapping</button>
                  </div>
                )}
                <div className="surface-card" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
                  <div>
                    <label className="field-label">Source version</label>
                    <select className="select" value={promotionVersion} onChange={(event) => setPromotionVersion(event.target.value)}>
                      {versions.map((version) => <option key={version.id} value={version.version_number}>v{version.version_number}</option>)}
                    </select>
                  </div>
                  <div>
                    <label className="field-label">Target environment</label>
                    <select className="select" value={targetEnvironmentId} onChange={(event) => setTargetEnvironmentId(event.target.value)}>
                      {environments.map((environment) => <option key={environment.id} value={environment.id}>{environment.name}</option>)}
                    </select>
                  </div>
                  <div style={{ gridColumn: "1 / -1" }}>
                    <label className="field-label">Release note</label>
                    <input className="input" value={changelog} onChange={(event) => setChangelog(event.target.value)} placeholder="Optional release note" />
                  </div>
                  <button type="button" className="btn btn-primary" disabled={busy || !promotionVersion || !targetEnvironmentId} onClick={() => void perform(async () => {
                    const result = await promoteWorkflowApi(apiKey, workflowId, {
                      source_version_number: Number(promotionVersion), target_environment_id: targetEnvironmentId, changelog,
                    });
                    await onPromotedVersion(result.version_number);
                    setMessage(`Promoted to ${result.target_environment} as v${result.version_number}.`);
                  })}>Promote version</button>
                </div>
              </div>
            )}

            {tab === "schedules" && (
              <div>
                <div className="surface-card" style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: 10 }}>
                  <div><label className="field-label">Cron</label><input className="input" value={cron} onChange={(event) => setCron(event.target.value)} placeholder="0 9 * * 1-5" /></div>
                  <div><label className="field-label">Timezone</label><input className="input" value={timezone} onChange={(event) => setTimezone(event.target.value)} placeholder="America/New_York" /></div>
                  <div><label className="field-label">Misfire</label><select className="select" value={misfirePolicy} onChange={(event) => setMisfirePolicy(event.target.value as "skip" | "latest")}><option value="skip">Skip missed runs</option><option value="latest">Run latest missed</option></select></div>
                  <div style={{ display: "flex", gap: 6, alignItems: "end" }}>
                    <button type="button" className="btn" disabled={busy} onClick={() => void perform(async () => {
                      const preview = await previewScheduleApi(apiKey, { cron, timezone, misfire_policy: misfirePolicy });
                      setSchedulePreview(preview.next_run_at);
                    })}>Preview</button>
                    <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void perform(async () => {
                      await createScheduleApi(apiKey, workflowId, { cron, timezone, misfire_policy: misfirePolicy });
                      await reloadSchedules(apiKey); setMessage("Schedule created.");
                    })}>Add schedule</button>
                  </div>
                </div>
                {schedulePreview && <div style={{ marginTop: 8, color: "var(--text-secondary)", fontSize: 12 }}>Next run: {formattedDate(schedulePreview)}</div>}
                <div style={{ display: "grid", gap: 8, marginTop: 14 }}>
                  {schedules.map((schedule) => <div className="surface-card" key={schedule.id} style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                    <div style={{ flex: 1, minWidth: 180 }}><strong>{schedule.cron}</strong><div style={{ color: "var(--text-muted)", fontSize: 11 }}>{schedule.timezone} · next {formattedDate(schedule.next_run_at)}</div></div>
                    <span className="pill">{schedule.misfire_policy}</span>
                    <button type="button" className="btn" disabled={busy} onClick={() => void perform(async () => {
                      await updateScheduleApi(apiKey, workflowId, schedule.id, { enabled: !schedule.enabled }); await reloadSchedules(apiKey);
                    })}>{schedule.enabled ? "Pause" : "Enable"}</button>
                    <button type="button" className="btn btn-ghost btn-icon" aria-label="Delete schedule" disabled={busy} onClick={() => void perform(async () => {
                      await deleteScheduleApi(apiKey, workflowId, schedule.id); await reloadSchedules(apiKey);
                    })}><Trash2 size={14} /></button>
                  </div>)}
                  {schedules.length === 0 && <div style={{ color: "var(--text-muted)", fontSize: 12 }}>No schedules for this workflow.</div>}
                </div>
              </div>
            )}

            {tab === "alerts" && (
              <div>
                <div className="surface-card" style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: 10 }}>
                  <div><label className="field-label">Rule name</label><input className="input" value={alertName} onChange={(event) => setAlertName(event.target.value)} /></div>
                  <div><label className="field-label">Signal</label><select className="select" value={alertType} onChange={(event) => setAlertType(event.target.value as OperationalAlertRule["alert_type"])}><option value="run_failed">Run failures</option><option value="slow_run">Slow run</option><option value="usage_threshold">Usage threshold</option></select></div>
                  {alertType !== "run_failed" && <div><label className="field-label">Threshold {alertType === "slow_run" ? "(ms)" : ""}</label><input className="input" type="number" min="0.01" value={alertThreshold} onChange={(event) => setAlertThreshold(event.target.value)} /></div>}
                  {alertType === "usage_threshold" && <div><label className="field-label">Metric</label><input className="input" value={alertMetric} onChange={(event) => setAlertMetric(event.target.value)} /></div>}
                  {alertType === "usage_threshold" && <div><label className="field-label">Window (minutes)</label><input className="input" type="number" min="1" value={alertWindow} onChange={(event) => setAlertWindow(event.target.value)} /></div>}
                  <label style={{ display: "flex", gap: 7, alignItems: "center", fontSize: 12 }}><input type="checkbox" checked={alertWorkflowOnly} onChange={(event) => setAlertWorkflowOnly(event.target.checked)} />This workflow only</label>
                  <button type="button" className="btn btn-primary" disabled={busy || !alertName.trim()} onClick={() => void perform(async () => {
                    await createAlertRuleApi(apiKey, {
                      name: alertName.trim(), workflow_id: alertWorkflowOnly ? workflowId : null, alert_type: alertType,
                      ...(alertType !== "run_failed" ? { threshold: Number(alertThreshold) } : {}),
                      ...(alertType === "usage_threshold" ? { metric: alertMetric.trim(), window_minutes: Number(alertWindow) } : { window_minutes: 60 }),
                    });
                    await reloadAlerts(apiKey); setMessage("Alert rule created.");
                  })}>Add rule</button>
                </div>
                <div style={{ display: "grid", gap: 7, marginTop: 12 }}>
                  {alertRules.map((rule) => <div className="surface-card" key={rule.id} style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <div style={{ flex: 1 }}><strong>{rule.name}</strong><div style={{ color: "var(--text-muted)", fontSize: 11 }}>{rule.alert_type}{rule.threshold !== null ? ` · ${rule.metric ?? "ms"} ≥ ${rule.threshold}` : ""}</div></div>
                    <button type="button" className="btn" disabled={busy} onClick={() => void perform(async () => { await updateAlertRuleApi(apiKey, rule.id, { enabled: !rule.enabled }); await reloadAlerts(apiKey); })}>{rule.enabled ? "On" : "Off"}</button>
                    <button type="button" className="btn btn-ghost btn-icon" aria-label="Delete alert rule" disabled={busy} onClick={() => void perform(async () => { await deleteAlertRuleApi(apiKey, rule.id); await reloadAlerts(apiKey); })}><Trash2 size={14} /></button>
                  </div>)}
                </div>
                <div style={{ marginTop: 16 }}><strong>Recent alerts</strong></div>
                <div style={{ display: "grid", gap: 7, marginTop: 8 }}>
                  {alerts.map((alert) => <div className="surface-card" key={alert.id} style={{ display: "flex", alignItems: "center", gap: 8, opacity: alert.read_at ? 0.65 : 1 }}>
                    <div style={{ flex: 1 }}><div>{alert.message}</div><div style={{ color: "var(--text-muted)", fontSize: 11 }}>{formattedDate(alert.created_at)} · {alert.severity}</div></div>
                    {!alert.read_at && <button type="button" className="btn" disabled={busy} onClick={() => void perform(async () => { await markOperationalAlertReadApi(apiKey, alert.id); await reloadAlerts(apiKey); })}>Mark read</button>}
                  </div>)}
                  {alerts.length === 0 && <div style={{ color: "var(--text-muted)", fontSize: 12 }}>No alerts yet.</div>}
                </div>
              </div>
            )}
          </>
        )}
        {busy && <div style={{ marginTop: 12, color: "var(--text-muted)", fontSize: 11 }}>Saving…</div>}
      </div>
    </div>
  );
}
