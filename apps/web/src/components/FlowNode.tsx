"use client";

import { Handle, Position, type NodeProps } from "@xyflow/react";
import type { FlowCanvasNode } from "@/lib/graphAdapter";

const CATEGORY_COLORS: Record<string, string> = {
  triggers: "#06b6d4",
  data: "#6366f1",
  control: "#f59e0b",
  http: "#3b82f6",
  ai: "#a855f7",
  connectors: "#10b981",
  communication: "#ec4899",
};

function statusBadgeClass(status?: string): string {
  switch (status) {
    case "SUCCEEDED":
      return "pill pill-success";
    case "FAILED":
    case "CANCELED":
      return "pill pill-danger";
    case "RUNNING":
    case "READY":
    case "RETRYING":
      return "pill pill-info";
    case "SKIPPED":
      return "pill pill-warning";
    default:
      return "pill";
  }
}

export function FlowNode({ data, selected }: NodeProps<FlowCanvasNode>) {
  const { nodeDef, catalog, executionStatus, durationMs, hasValidationError, diffBadge, isPinned } =
    data;
  const category = catalog?.metadata.category ?? "core";
  const hasNodeDetails =
    hasValidationError ||
    nodeDef.policy.require_approval ||
    Object.keys(nodeDef.credentials).length > 0 ||
    isPinned ||
    Boolean(diffBadge) ||
    typeof durationMs === "number";
  const accent = CATEGORY_COLORS[category] ?? "#6366f1";
  const isTrigger = catalog?.metadata.kind === "trigger";
  const branches = catalog?.metadata.output_branches ?? [];

  return (
    <div
      className={`fp-node ${selected ? "selected" : ""}`}
      style={{
        borderColor: hasValidationError ? "var(--danger)" : undefined,
      }}
    >
      {!isTrigger && (
        <Handle
          id="in"
          type="target"
          position={Position.Left}
          style={{
            width: 9,
            height: 9,
            background: "var(--border-strong)",
            border: "2px solid var(--handle-border)",
          }}
        />
      )}

      <div className="fp-node-header">
        <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
          <span className="fp-node-dot" style={{ background: accent }} />
          <div style={{ minWidth: 0 }}>
            <div
              style={{
                fontWeight: 600,
                fontSize: 12.5,
                letterSpacing: "-0.01em",
                whiteSpace: "nowrap",
                overflow: "hidden",
                textOverflow: "ellipsis",
              }}
            >
              {nodeDef.name || catalog?.metadata.name || nodeDef.id}
            </div>
            <div className="fp-node-kind">{category}</div>
          </div>
        </div>
        {executionStatus && (
          <span
            className={statusBadgeClass(executionStatus)}
            aria-label={`Run status: ${executionStatus}`}
          >
            {executionStatus.toLowerCase().replaceAll("_", " ")}
          </span>
        )}
      </div>

      {hasNodeDetails && (
        <div className="fp-node-body">
          <div className="fp-node-details">
            {nodeDef.policy.require_approval && (
              <span className="pill pill-warning">approval</span>
            )}
            {Object.keys(nodeDef.credentials).length > 0 && (
              <span className="pill pill-info">credentials</span>
            )}
            {hasValidationError && <span className="pill pill-danger">needs review</span>}
            {isPinned && <span className="pill pill-info">pinned</span>}
            {diffBadge && (
              <span
                className={
                  diffBadge === "added"
                    ? "pill pill-success"
                    : diffBadge === "modified"
                      ? "pill pill-warning"
                      : "pill pill-danger"
                }
              >
                {diffBadge}
              </span>
            )}
            {typeof durationMs === "number" && (
              <span className="fp-node-duration">{durationMs} ms</span>
            )}
          </div>
        </div>
      )}

      {branches.length > 0 ? (
        <>
          <Handle
            id="true"
            type="source"
            position={Position.Right}
            style={{
              top: "36%",
              width: 9,
              height: 9,
              background: "#10b981",
              border: "2px solid var(--handle-border)",
            }}
          />
          <Handle
            id="false"
            type="source"
            position={Position.Right}
            style={{
              top: "68%",
              width: 9,
              height: 9,
              background: "#f59e0b",
              border: "2px solid var(--handle-border)",
            }}
          />
        </>
      ) : (
        <Handle
          id="default"
          type="source"
          position={Position.Right}
          style={{
            top: "50%",
            width: 9,
            height: 9,
            background: accent,
            border: "2px solid var(--handle-border)",
          }}
        />
      )}

      {!isTrigger && (
        <Handle
          id="error"
          type="source"
          position={Position.Bottom}
          style={{
            width: 8,
            height: 8,
            background: "#ef4444",
            border: "2px solid var(--handle-border)",
          }}
        />
      )}
    </div>
  );
}
