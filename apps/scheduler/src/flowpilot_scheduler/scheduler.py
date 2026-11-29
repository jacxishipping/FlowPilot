"""UTC-minute scheduler for tenant-scoped cron workflow triggers."""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from flowpilot_api.config import Settings
from flowpilot_api.db.models import (
    OrganizationModel,
    WorkflowModel,
    WorkflowTriggerModel,
    WorkflowVersionModel,
)
from flowpilot_api.db.session import set_tenant_rls_context
from flowpilot_api.execution_runtime import build_execution_runtime
from flowpilot_api.temporal_dispatch import TemporalDispatchClient
from flowpilot_engine import WorkflowExecutionEngine
from flowpilot_schema import WorkflowDefinition, WorkflowVersion, cron_matches

logger = logging.getLogger("flowpilot.scheduler")


class TriggerScheduler:
    """Dispatch enabled schedules with stable minute-bucket idempotency keys."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        engine: WorkflowExecutionEngine,
        execution_mode: str = "local",
        temporal_dispatch: TemporalDispatchClient | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._engine = engine
        self._execution_mode = execution_mode
        self._temporal_dispatch = temporal_dispatch

    async def tick(self, *, now: datetime | None = None) -> list[UUID]:
        """Evaluate enabled schedule triggers for the current UTC minute bucket."""
        instant = now or datetime.now(UTC)
        instant = instant.replace(tzinfo=UTC) if instant.tzinfo is None else instant.astimezone(UTC)
        ts = instant.astimezone(UTC).replace(second=0, microsecond=0)
        dispatched_run_ids: list[UUID] = []

        async with self._session_factory() as session:
            organization_ids = (await session.execute(select(OrganizationModel.id))).scalars().all()
            for organization_id in organization_ids:
                await set_tenant_rls_context(session, organization_id)
                stmt = select(WorkflowTriggerModel).where(
                    WorkflowTriggerModel.organization_id == organization_id,
                    WorkflowTriggerModel.enabled.is_(True),
                    WorkflowTriggerModel.trigger_type == "schedule",
                )
                triggers = (await session.execute(stmt)).scalars().all()

                for trigger in triggers:
                    cron_expr = str(trigger.config.get("cron", "")).strip()
                    timezone_name = str(trigger.config.get("timezone", "UTC"))
                    misfire_policy = str(trigger.config.get("misfire_policy", "skip"))
                    try:
                        scheduled_at = self._scheduled_minute(
                            cron_expr,
                            current_minute=ts,
                            previous_check=trigger.config.get("last_checked_at"),
                            previous_scheduled=trigger.config.get("last_scheduled_at"),
                            timezone_name=timezone_name,
                            misfire_policy=misfire_policy,
                        )
                    except ValueError:
                        logger.exception("Skipping invalid schedule trigger %s", trigger.id)
                        continue
                    config = dict(trigger.config)

                    workflow = await session.get(WorkflowModel, trigger.workflow_id)
                    if (
                        workflow is None
                        or workflow.organization_id != organization_id
                        or not workflow.is_active
                        or workflow.active_version_id is None
                    ):
                        config["last_checked_at"] = instant.isoformat()
                        trigger.config = config
                        continue
                    version_row = await session.get(
                        WorkflowVersionModel, workflow.active_version_id
                    )
                    if version_row is None:
                        config["last_checked_at"] = instant.isoformat()
                        trigger.config = config
                        continue

                    if scheduled_at is None:
                        config["last_checked_at"] = instant.isoformat()
                        trigger.config = config
                        continue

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
                    scheduled_bucket = scheduled_at.strftime("%Y%m%d%H%M")
                    idempotency_key = f"sched:{trigger.id}:{scheduled_bucket}"
                    trigger_input = {
                        "scheduled_at": scheduled_at.isoformat(),
                        "timezone": timezone_name,
                        "trigger_id": str(trigger.id),
                    }

                    if self._execution_mode == "temporal":
                        if self._temporal_dispatch is None:
                            raise RuntimeError("Temporal schedule dispatch is not configured.")
                        run = await self._engine.prepare_run(
                            version,
                            organization_id=organization_id,
                            trigger_input=trigger_input,
                            trigger_type="schedule",
                            idempotency_key=idempotency_key,
                        )
                        if run.temporal_run_id:
                            dispatched_run_ids.append(run.id)
                            config["last_checked_at"] = instant.isoformat()
                            config["last_scheduled_at"] = scheduled_at.isoformat()
                            trigger.config = config
                            continue
                        temporal_workflow_id, temporal_run_id = (
                            await self._temporal_dispatch.start_workflow_run(
                                run_id=run.id,
                                organization_id=organization_id,
                            )
                        )
                        run.temporal_workflow_id = temporal_workflow_id
                        run.temporal_run_id = temporal_run_id
                        await self._engine.store.save_run(run)
                    else:
                        run = await self._engine.start_run(
                            version,
                            organization_id=organization_id,
                            trigger_input=trigger_input,
                            trigger_type="schedule",
                            idempotency_key=idempotency_key,
                        )
                    dispatched_run_ids.append(run.id)
                    config["last_checked_at"] = instant.isoformat()
                    config["last_scheduled_at"] = scheduled_at.isoformat()
                    trigger.config = config

            await session.commit()
        return dispatched_run_ids

    @staticmethod
    def _scheduled_minute(
        cron_expression: str,
        *,
        current_minute: datetime,
        previous_check: object,
        timezone_name: str,
        misfire_policy: str,
        previous_scheduled: object = None,
    ) -> datetime | None:
        """Choose the current due minute or latest missed minute under the selected policy."""
        if not cron_expression:
            return None
        if misfire_policy not in {"skip", "latest"}:
            raise ValueError(f"Unknown schedule misfire policy '{misfire_policy}'.")

        previous: datetime | None = None
        if isinstance(previous_check, str) and previous_check:
            try:
                previous = datetime.fromisoformat(previous_check)
            except ValueError as exc:
                raise ValueError("Invalid last_checked_at timestamp in schedule config.") from exc
            if previous.tzinfo is None:
                previous = previous.replace(tzinfo=UTC)
            previous = previous.astimezone(UTC).replace(second=0, microsecond=0)

        if previous is None:
            return (
                current_minute
                if cron_matches(cron_expression, current_minute, timezone_name=timezone_name)
                else None
            )

        if previous == current_minute:
            # Re-poll only a minute already selected by this schedule, so idempotency can return
            # the original run without treating a newly-created schedule as immediately due.
            if isinstance(previous_scheduled, str) and previous_scheduled:
                try:
                    scheduled = datetime.fromisoformat(previous_scheduled)
                except ValueError as exc:
                    raise ValueError(
                        "Invalid last_scheduled_at timestamp in schedule config."
                    ) from exc
                if scheduled.tzinfo is None:
                    scheduled = scheduled.replace(tzinfo=UTC)
                if scheduled.astimezone(UTC).replace(second=0, microsecond=0) == current_minute:
                    return (
                        current_minute
                        if cron_matches(
                            cron_expression,
                            current_minute,
                            timezone_name=timezone_name,
                        )
                        else None
                    )
            return None
        if previous > current_minute:
            return None

        if misfire_policy == "skip":
            return (
                current_minute
                if cron_matches(cron_expression, current_minute, timezone_name=timezone_name)
                else None
            )

        candidate = current_minute
        earliest = previous + timedelta(minutes=1)
        while candidate >= earliest:
            if cron_matches(cron_expression, candidate, timezone_name=timezone_name):
                return candidate
            candidate -= timedelta(minutes=1)
        return None


async def run_scheduler() -> None:
    """Poll the scheduler safely within each minute bucket until the process stops."""
    settings = Settings()
    if settings.execution_mode == "temporal" and not settings.use_s3_artifacts:
        raise RuntimeError("Temporal schedule execution requires shared S3-compatible artifacts.")
    runtime = build_execution_runtime(settings)
    temporal_dispatch = (
        TemporalDispatchClient(
            address=settings.temporal_address,
            namespace=settings.temporal_namespace,
        )
        if settings.execution_mode == "temporal"
        else None
    )
    scheduler = TriggerScheduler(
        session_factory=runtime.session_factory,
        engine=runtime.engine,
        execution_mode=settings.execution_mode,
        temporal_dispatch=temporal_dispatch,
    )
    logger.info("FlowPilot schedule runner started in %s mode", settings.execution_mode)
    try:
        while True:
            try:
                await scheduler.tick()
            except Exception:
                logger.exception("Schedule tick failed; the next poll will retry due triggers")
            await asyncio.sleep(5)
    finally:
        await runtime.db_engine.dispose()


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    asyncio.run(run_scheduler())


__all__ = ["TriggerScheduler", "cron_matches", "main", "run_scheduler"]
