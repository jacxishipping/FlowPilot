"""Release controls, scheduled triggers, and durable operational alert APIs."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from flowpilot_api.auth import (
    TenantContext,
    get_db_session,
    require_permission,
)
from flowpilot_api.db.models import (
    OperationalAlertModel,
    OperationalAlertRuleModel,
    WorkflowEvalSuiteModel,
    WorkflowEvalSuiteRunModel,
    WorkflowModel,
    WorkflowTriggerModel,
    WorkflowVersionModel,
)
from flowpilot_engine import EvalCase, WorkflowEvalRunner
from flowpilot_schema import WorkflowDefinition, WorkflowVersion, next_cron_run, validate_cron

operations_router = APIRouter(prefix="/api/v1")


class EvalSuiteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=200)
    cases: list[EvalCase] = Field(..., min_length=1, max_length=100)


class EvalSuitePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    cases: list[EvalCase] | None = Field(default=None, min_length=1, max_length=100)


class EvalSuiteRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_version_id: UUID | None = None


class ScheduleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cron: str = Field(..., min_length=5, max_length=128)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    misfire_policy: Literal["skip", "latest"] = "skip"

    @model_validator(mode="after")
    def validate_schedule(self) -> ScheduleRequest:
        validate_cron(self.cron)
        try:
            ZoneInfo(self.timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown timezone '{self.timezone}'.") from exc
        return self


class SchedulePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cron: str | None = Field(default=None, min_length=5, max_length=128)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    misfire_policy: Literal["skip", "latest"] | None = None
    enabled: bool | None = None

    @model_validator(mode="after")
    def validate_schedule(self) -> SchedulePatch:
        if self.cron is not None:
            validate_cron(self.cron)
        if self.timezone is not None:
            try:
                ZoneInfo(self.timezone)
            except ZoneInfoNotFoundError as exc:
                raise ValueError(f"Unknown timezone '{self.timezone}'.") from exc
        return self


class AlertRuleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=200)
    workflow_id: UUID | None = None
    alert_type: Literal["run_failed", "slow_run", "usage_threshold"]
    threshold: float | None = Field(default=None, gt=0)
    metric: str | None = Field(default=None, min_length=1, max_length=64)
    window_minutes: int = Field(default=60, ge=1, le=10080)

    @model_validator(mode="after")
    def validate_threshold(self) -> AlertRuleRequest:
        if self.alert_type in {"slow_run", "usage_threshold"} and self.threshold is None:
            raise ValueError("This alert type requires a threshold.")
        if self.alert_type == "usage_threshold" and self.metric is None:
            raise ValueError("Usage alerts require a metric name.")
        if self.alert_type != "usage_threshold" and self.metric is not None:
            raise ValueError("A metric can only be set for a usage threshold alert.")
        return self


class AlertRulePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)


def _eval_suite_out(row: WorkflowEvalSuiteModel) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "workflow_id": str(row.workflow_id),
        "name": row.name,
        "cases": row.cases_json,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def _schedule_out(row: WorkflowTriggerModel, *, now: datetime | None = None) -> dict[str, Any]:
    config = dict(row.config)
    cron = str(config.get("cron", ""))
    timezone_name = str(config.get("timezone", "UTC"))
    try:
        upcoming = next_cron_run(cron, now or datetime.now(UTC), timezone_name=timezone_name)
    except ValueError:
        upcoming = None
    return {
        "id": str(row.id),
        "workflow_id": str(row.workflow_id),
        "cron": cron,
        "timezone": timezone_name,
        "misfire_policy": str(config.get("misfire_policy", "skip")),
        "enabled": row.enabled,
        "next_run_at": upcoming.isoformat() if upcoming else None,
        "created_at": row.created_at.isoformat(),
    }


async def _get_workflow(
    session: AsyncSession,
    workflow_id: UUID,
    organization_id: UUID,
) -> WorkflowModel:
    workflow = (
        await session.execute(
            select(WorkflowModel).where(
                WorkflowModel.id == workflow_id,
                WorkflowModel.organization_id == organization_id,
            )
        )
    ).scalar_one_or_none()
    if workflow is None:
        raise HTTPException(status_code=404, detail="Workflow not found.")
    return workflow


@operations_router.get(
    "/workflows/{workflow_id}/versions/{version_number}/credential-bindings"
)
async def get_workflow_version_credential_bindings(
    workflow_id: UUID,
    version_number: int,
    tenant: TenantContext = Depends(require_permission("workflows:read")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    await _get_workflow(session, workflow_id, tenant.organization_id)
    version = (
        await session.execute(
            select(WorkflowVersionModel).where(
                WorkflowVersionModel.workflow_id == workflow_id,
                WorkflowVersionModel.organization_id == tenant.organization_id,
                WorkflowVersionModel.version_number == version_number,
            )
        )
    ).scalar_one_or_none()
    if version is None:
        raise HTTPException(status_code=404, detail="Workflow version not found.")
    definition = WorkflowDefinition.model_validate(version.definition_json)
    bindings = [
        {
            "credential_id": str(credential_id),
            "node_id": node.id,
            "slot": slot,
        }
        for node in definition.graph.nodes
        for slot, credential_id in node.credentials.items()
    ]
    return {
        "workflow_version_id": str(version.id),
        "version_number": version.version_number,
        "credential_bindings": bindings,
    }


@operations_router.get("/workflows/{workflow_id}/eval-suites")
async def list_eval_suites(
    workflow_id: UUID,
    tenant: TenantContext = Depends(require_permission("workflows:read")),
    session: AsyncSession = Depends(get_db_session),
) -> list[dict[str, Any]]:
    await _get_workflow(session, workflow_id, tenant.organization_id)
    rows = (
        await session.execute(
            select(WorkflowEvalSuiteModel)
            .where(
                WorkflowEvalSuiteModel.organization_id == tenant.organization_id,
                WorkflowEvalSuiteModel.workflow_id == workflow_id,
            )
            .order_by(WorkflowEvalSuiteModel.updated_at.desc())
        )
    ).scalars().all()
    return [_eval_suite_out(row) for row in rows]


@operations_router.post("/workflows/{workflow_id}/eval-suites", status_code=201)
async def create_eval_suite(
    workflow_id: UUID,
    body: EvalSuiteRequest,
    tenant: TenantContext = Depends(require_permission("workflows:write")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    await _get_workflow(session, workflow_id, tenant.organization_id)
    row = WorkflowEvalSuiteModel(
        organization_id=tenant.organization_id,
        workflow_id=workflow_id,
        name=body.name,
        cases_json=[case.model_dump(mode="json") for case in body.cases],
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return _eval_suite_out(row)


@operations_router.patch("/workflows/{workflow_id}/eval-suites/{suite_id}")
async def update_eval_suite(
    workflow_id: UUID,
    suite_id: UUID,
    body: EvalSuitePatch,
    tenant: TenantContext = Depends(require_permission("workflows:write")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    row = (
        await session.execute(
            select(WorkflowEvalSuiteModel).where(
                WorkflowEvalSuiteModel.id == suite_id,
                WorkflowEvalSuiteModel.organization_id == tenant.organization_id,
                WorkflowEvalSuiteModel.workflow_id == workflow_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Evaluation suite not found.")
    changes = body.model_dump(exclude_unset=True)
    if "name" in changes and changes["name"] is not None:
        row.name = changes["name"]
    if "cases" in changes and changes["cases"] is not None:
        row.cases_json = [case.model_dump(mode="json") for case in body.cases or []]
    await session.commit()
    await session.refresh(row)
    return _eval_suite_out(row)


@operations_router.delete("/workflows/{workflow_id}/eval-suites/{suite_id}", status_code=204)
async def delete_eval_suite(
    workflow_id: UUID,
    suite_id: UUID,
    tenant: TenantContext = Depends(require_permission("workflows:write")),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    row = (
        await session.execute(
            select(WorkflowEvalSuiteModel).where(
                WorkflowEvalSuiteModel.id == suite_id,
                WorkflowEvalSuiteModel.organization_id == tenant.organization_id,
                WorkflowEvalSuiteModel.workflow_id == workflow_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Evaluation suite not found.")
    await session.delete(row)
    await session.commit()


@operations_router.post("/workflows/{workflow_id}/eval-suites/{suite_id}/run", status_code=201)
async def run_eval_suite(
    workflow_id: UUID,
    suite_id: UUID,
    body: EvalSuiteRunRequest,
    request: Request,
    tenant: TenantContext = Depends(require_permission("runs:execute")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    workflow = await _get_workflow(session, workflow_id, tenant.organization_id)
    settings = request.app.state.settings
    if settings.execution_mode == "temporal" and not settings.use_s3_artifacts:
        raise HTTPException(
            status_code=503,
            detail="Temporal evaluation runs require shared S3-compatible artifact storage.",
        )
    suite = (
        await session.execute(
            select(WorkflowEvalSuiteModel).where(
                WorkflowEvalSuiteModel.id == suite_id,
                WorkflowEvalSuiteModel.organization_id == tenant.organization_id,
                WorkflowEvalSuiteModel.workflow_id == workflow_id,
            )
        )
    ).scalar_one_or_none()
    if suite is None:
        raise HTTPException(status_code=404, detail="Evaluation suite not found.")
    version_id = body.workflow_version_id or workflow.active_version_id
    if version_id is None:
        raise HTTPException(
            status_code=400,
            detail="Publish a workflow version before running tests.",
        )
    version_row = (
        await session.execute(
            select(WorkflowVersionModel).where(
                WorkflowVersionModel.id == version_id,
                WorkflowVersionModel.workflow_id == workflow_id,
                WorkflowVersionModel.organization_id == tenant.organization_id,
            )
        )
    ).scalar_one_or_none()
    if version_row is None:
        raise HTTPException(status_code=404, detail="Workflow version not found.")
    version = WorkflowVersion(
        id=version_row.id,
        workflow_id=version_row.workflow_id,
        organization_id=version_row.organization_id,
        version_number=version_row.version_number,
        definition=WorkflowDefinition.model_validate(version_row.definition_json),
        content_hash=version_row.content_hash,
        published_at=version_row.published_at,
        published_by=version_row.published_by,
        changelog=version_row.changelog,
    )
    cases = [EvalCase.model_validate(case) for case in suite.cases_json]
    result = await WorkflowEvalRunner(request.app.state.engine).run_suite(version, cases)
    result_json = result.model_dump(mode="json")
    run_row = WorkflowEvalSuiteRunModel(
        organization_id=tenant.organization_id,
        suite_id=suite.id,
        workflow_id=workflow_id,
        workflow_version_id=version.id,
        passed=result.passed,
        result_json=result_json,
    )
    session.add(run_row)
    await session.commit()
    return {"id": str(run_row.id), **result_json, "created_at": run_row.created_at.isoformat()}


@operations_router.get("/workflows/{workflow_id}/eval-suites/{suite_id}/runs")
async def list_eval_suite_runs(
    workflow_id: UUID,
    suite_id: UUID,
    limit: int = Query(default=25, ge=1, le=100),
    tenant: TenantContext = Depends(require_permission("workflows:read")),
    session: AsyncSession = Depends(get_db_session),
) -> list[dict[str, Any]]:
    await _get_workflow(session, workflow_id, tenant.organization_id)
    suite_exists = await session.scalar(
        select(WorkflowEvalSuiteModel.id).where(
            WorkflowEvalSuiteModel.id == suite_id,
            WorkflowEvalSuiteModel.organization_id == tenant.organization_id,
            WorkflowEvalSuiteModel.workflow_id == workflow_id,
        )
    )
    if suite_exists is None:
        raise HTTPException(status_code=404, detail="Evaluation suite not found.")
    rows = (
        await session.execute(
            select(WorkflowEvalSuiteRunModel)
            .where(
                WorkflowEvalSuiteRunModel.organization_id == tenant.organization_id,
                WorkflowEvalSuiteRunModel.workflow_id == workflow_id,
                WorkflowEvalSuiteRunModel.suite_id == suite_id,
            )
            .order_by(WorkflowEvalSuiteRunModel.created_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    return [
        {
            "id": str(row.id),
            "workflow_version_id": str(row.workflow_version_id),
            "passed": row.passed,
            "result": row.result_json,
            "created_at": row.created_at.isoformat(),
        }
        for row in rows
    ]


@operations_router.get("/workflows/{workflow_id}/schedules")
async def list_schedules(
    workflow_id: UUID,
    tenant: TenantContext = Depends(require_permission("workflows:read")),
    session: AsyncSession = Depends(get_db_session),
) -> list[dict[str, Any]]:
    await _get_workflow(session, workflow_id, tenant.organization_id)
    rows = (
        await session.execute(
            select(WorkflowTriggerModel).where(
                WorkflowTriggerModel.organization_id == tenant.organization_id,
                WorkflowTriggerModel.workflow_id == workflow_id,
                WorkflowTriggerModel.trigger_type == "schedule",
            )
        )
    ).scalars().all()
    return [_schedule_out(row) for row in rows]


@operations_router.post("/workflows/{workflow_id}/schedules", status_code=201)
async def create_schedule(
    workflow_id: UUID,
    body: ScheduleRequest,
    tenant: TenantContext = Depends(require_permission("workflows:write")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    await _get_workflow(session, workflow_id, tenant.organization_id)
    row = WorkflowTriggerModel(
        organization_id=tenant.organization_id,
        workflow_id=workflow_id,
        trigger_type="schedule",
        config={
            "cron": body.cron,
            "timezone": body.timezone,
            "misfire_policy": body.misfire_policy,
            "last_checked_at": datetime.now(UTC).isoformat(),
            "last_scheduled_at": None,
        },
        enabled=True,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return _schedule_out(row)


@operations_router.patch("/workflows/{workflow_id}/schedules/{schedule_id}")
async def update_schedule(
    workflow_id: UUID,
    schedule_id: UUID,
    body: SchedulePatch,
    tenant: TenantContext = Depends(require_permission("workflows:write")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    row = (
        await session.execute(
            select(WorkflowTriggerModel).where(
                WorkflowTriggerModel.id == schedule_id,
                WorkflowTriggerModel.organization_id == tenant.organization_id,
                WorkflowTriggerModel.workflow_id == workflow_id,
                WorkflowTriggerModel.trigger_type == "schedule",
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    changes = body.model_dump(exclude_unset=True)
    config = dict(row.config)
    for key in ("cron", "timezone", "misfire_policy"):
        if changes.get(key) is not None:
            config[key] = changes[key]
    if changes.get("cron") is not None or changes.get("timezone") is not None:
        config["last_checked_at"] = datetime.now(UTC).isoformat()
        config["last_scheduled_at"] = None
    row.config = config
    if changes.get("enabled") is not None:
        row.enabled = changes["enabled"]
    await session.commit()
    await session.refresh(row)
    return _schedule_out(row)


@operations_router.delete("/workflows/{workflow_id}/schedules/{schedule_id}", status_code=204)
async def delete_schedule(
    workflow_id: UUID,
    schedule_id: UUID,
    tenant: TenantContext = Depends(require_permission("workflows:write")),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    row = (
        await session.execute(
            select(WorkflowTriggerModel).where(
                WorkflowTriggerModel.id == schedule_id,
                WorkflowTriggerModel.organization_id == tenant.organization_id,
                WorkflowTriggerModel.workflow_id == workflow_id,
                WorkflowTriggerModel.trigger_type == "schedule",
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    await session.delete(row)
    await session.commit()


@operations_router.post("/schedules/preview")
async def preview_schedule(
    body: ScheduleRequest,
    _tenant: TenantContext = Depends(require_permission("workflows:read")),
) -> dict[str, Any]:
    next_run = next_cron_run(body.cron, datetime.now(UTC), timezone_name=body.timezone)
    return {
        "cron": body.cron,
        "timezone": body.timezone,
        "next_run_at": next_run.isoformat() if next_run else None,
    }


def _alert_rule_out(row: OperationalAlertRuleModel) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "name": row.name,
        "workflow_id": str(row.workflow_id) if row.workflow_id else None,
        "alert_type": row.alert_type,
        "threshold": row.threshold,
        "metric": row.metric,
        "window_minutes": row.window_minutes,
        "enabled": row.enabled,
        "last_triggered_at": row.last_triggered_at.isoformat() if row.last_triggered_at else None,
        "created_at": row.created_at.isoformat(),
    }


@operations_router.get("/alerts/rules")
async def list_alert_rules(
    tenant: TenantContext = Depends(require_permission("runs:read")),
    session: AsyncSession = Depends(get_db_session),
) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            select(OperationalAlertRuleModel)
            .where(OperationalAlertRuleModel.organization_id == tenant.organization_id)
            .order_by(OperationalAlertRuleModel.created_at.desc())
        )
    ).scalars().all()
    return [_alert_rule_out(row) for row in rows]


@operations_router.post("/alerts/rules", status_code=201)
async def create_alert_rule(
    body: AlertRuleRequest,
    tenant: TenantContext = Depends(require_permission("workflows:write")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    if body.workflow_id is not None:
        await _get_workflow(session, body.workflow_id, tenant.organization_id)
    row = OperationalAlertRuleModel(
        organization_id=tenant.organization_id,
        workflow_id=body.workflow_id,
        name=body.name,
        alert_type=body.alert_type,
        threshold=body.threshold,
        metric=body.metric,
        window_minutes=body.window_minutes,
        enabled=True,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return _alert_rule_out(row)


@operations_router.patch("/alerts/rules/{rule_id}")
async def update_alert_rule(
    rule_id: UUID,
    body: AlertRulePatch,
    tenant: TenantContext = Depends(require_permission("workflows:write")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    row = (
        await session.execute(
            select(OperationalAlertRuleModel).where(
                OperationalAlertRuleModel.id == rule_id,
                OperationalAlertRuleModel.organization_id == tenant.organization_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Alert rule not found.")
    changes = body.model_dump(exclude_unset=True)
    if changes.get("name") is not None:
        row.name = changes["name"]
    if changes.get("enabled") is not None:
        row.enabled = changes["enabled"]
    await session.commit()
    await session.refresh(row)
    return _alert_rule_out(row)


@operations_router.delete("/alerts/rules/{rule_id}", status_code=204)
async def delete_alert_rule(
    rule_id: UUID,
    tenant: TenantContext = Depends(require_permission("workflows:write")),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    row = (
        await session.execute(
            select(OperationalAlertRuleModel).where(
                OperationalAlertRuleModel.id == rule_id,
                OperationalAlertRuleModel.organization_id == tenant.organization_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Alert rule not found.")
    await session.delete(row)
    await session.commit()


@operations_router.get("/alerts")
async def list_alerts(
    unread: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
    tenant: TenantContext = Depends(require_permission("runs:read")),
    session: AsyncSession = Depends(get_db_session),
) -> list[dict[str, Any]]:
    stmt = select(OperationalAlertModel).where(
        OperationalAlertModel.organization_id == tenant.organization_id
    )
    if unread:
        stmt = stmt.where(OperationalAlertModel.read_at.is_(None))
    rows = (
        await session.execute(stmt.order_by(OperationalAlertModel.created_at.desc()).limit(limit))
    ).scalars().all()
    return [
        {
            "id": str(row.id),
            "rule_id": str(row.rule_id) if row.rule_id else None,
            "workflow_id": str(row.workflow_id) if row.workflow_id else None,
            "run_id": str(row.run_id) if row.run_id else None,
            "severity": row.severity,
            "message": row.message,
            "details": row.details,
            "created_at": row.created_at.isoformat(),
            "read_at": row.read_at.isoformat() if row.read_at else None,
        }
        for row in rows
    ]


@operations_router.post("/alerts/{alert_id}/read", status_code=204)
async def mark_alert_read(
    alert_id: UUID,
    tenant: TenantContext = Depends(require_permission("runs:read")),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    row = (
        await session.execute(
            select(OperationalAlertModel).where(
                OperationalAlertModel.id == alert_id,
                OperationalAlertModel.organization_id == tenant.organization_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Alert not found.")
    if row.read_at is None:
        row.read_at = datetime.now(UTC)
        await session.commit()
