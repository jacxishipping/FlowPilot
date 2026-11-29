"""Temporal activities, workflow definition, and worker runner wired to FlowPilot engine."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Mapping
from contextlib import suppress
from datetime import timedelta
from typing import Any
from uuid import UUID

from temporalio import activity, workflow
from temporalio.client import Client
from temporalio.common import RetryPolicy as TemporalRetryPolicy
from temporalio.worker import Worker

with workflow.unsafe.imports_passed_through():
    from flowpilot import (
        ApprovalRequiredError,
        ControlledHttpClient,
        ExecutionContext,
        FlowPilotNodeError,
        NodeRegistry,
        NodeResult,
    )
    from flowpilot_api.config import Settings
    from flowpilot_api.db.stores import SqlAlchemyCredentialResolver
    from flowpilot_api.execution_runtime import build_execution_runtime
    from flowpilot_api.temporal_dispatch import TemporalDispatchClient
    from flowpilot_engine import (
        ActivityOutcome,
        ActivityTask,
        ApprovalSignal,
        PayloadManager,
        WorkflowExecutionEngine,
        task_queue_for_pool,
    )
    from flowpilot_schema import ErrorDetail, RunStatus, WorkerPool
    from flowpilot_worker_browser import PlaywrightBrowserDriver
    from flowpilot_worker_code import SubprocessCodeSandbox

logger = logging.getLogger("flowpilot.worker")


class NodeActivityExecutor:
    """Stateless activity executor running typed FlowPilot nodes inside a Temporal worker pool."""

    def __init__(
        self,
        *,
        registry: NodeRegistry,
        credential_resolver: SqlAlchemyCredentialResolver,
        payload_manager: PayloadManager | None = None,
        allow_private_networks: bool = False,
        services: Mapping[str, Any] | None = None,
    ) -> None:
        self._registry = registry
        self._credential_resolver = credential_resolver
        self._payloads = payload_manager or PayloadManager()
        self._allow_private_networks = allow_private_networks
        self._services = dict(services or {})

    @activity.defn(name="flowpilot.execute_node")
    async def execute_node(self, task_json: dict[str, Any]) -> dict[str, Any]:
        """Temporal activity entrypoint executing a single FlowPilot node."""
        task = ActivityTask.model_validate(task_json)
        node_cls = self._registry.require(task.node_type)
        node = node_cls()

        resolved_config_dict = await self._payloads.unpack(task.resolved_config_ref) or {}
        typed_config = node_cls.config_model.model_validate(resolved_config_dict)
        trigger_payload = (
            await self._payloads.unpack(task.trigger_payload_ref)
            if task.trigger_payload_ref is not None
            else {}
        )

        ctx = ExecutionContext(
            run_id=task.run_id,
            organization_id=task.organization_id,
            workflow_id=task.workflow_id,
            workflow_version_id=task.workflow_version_id,
            node_id=task.node_id,
            attempt=task.attempt,
            idempotency_key=task.idempotency_key,
            credential_bindings=task.credential_bindings,
            credential_resolver=self._credential_resolver,
            http_client=ControlledHttpClient(
                allowed_domains=task.allowed_domains,
                allow_private_networks=self._allow_private_networks,
            ),
            trigger_payload=trigger_payload if isinstance(trigger_payload, dict) else {},
            services=self._services,
        )

        t0 = time.monotonic()
        try:
            raw = await node.execute(typed_config, ctx)
        except ApprovalRequiredError as sig:
            outcome = ActivityOutcome(
                succeeded=False,
                approval_required={
                    "title": sig.title,
                    "description": sig.description,
                    "risk_level": sig.risk_level.value,
                    "payload": sig.payload,
                },
                duration_ms=max(0, int((time.monotonic() - t0) * 1000)),
                logs=self._serialized_logs(ctx),
                usage_records=[record.model_dump(mode="json") for record in ctx.usage_records],
            )
            return outcome.model_dump(mode="json")
        except FlowPilotNodeError as err:
            outcome = ActivityOutcome(
                succeeded=False,
                error=ErrorDetail(
                    code=err.code,
                    message=ctx.redact(err.message),
                    retryable=err.retryable,
                    node_id=task.node_id,
                    details=ctx.redact(err.details),
                ),
                duration_ms=max(0, int((time.monotonic() - t0) * 1000)),
                logs=self._serialized_logs(ctx),
                usage_records=[record.model_dump(mode="json") for record in ctx.usage_records],
            )
            return outcome.model_dump(mode="json")

        duration_ms = max(0, int((time.monotonic() - t0) * 1000))
        if isinstance(raw, NodeResult):
            normalized = raw
        elif isinstance(raw, dict):
            normalized = NodeResult(output=raw)
        else:
            normalized = NodeResult(output=raw.model_dump(mode="json"))

        out_ref = await self._payloads.pack(
            organization_id=task.organization_id,
            run_id=task.run_id,
            payload=ctx.redact(normalized.output),
        )
        return ActivityOutcome(
            succeeded=True,
            output_ref=out_ref,
            branch_taken=normalized.branch,
            duration_ms=duration_ms,
            logs=self._serialized_logs(ctx),
            usage_records=[record.model_dump(mode="json") for record in ctx.usage_records],
        ).model_dump(mode="json")

    @staticmethod
    def _serialized_logs(ctx: ExecutionContext) -> list[dict[str, Any]]:
        return [
            {
                "level": entry.level,
                "message": entry.message,
                "fields": entry.fields,
            }
            for entry in ctx.logs
        ]


@workflow.defn(name="FlowPilotDurableWorkflow")
class FlowPilotDurableWorkflow:
    """Temporal lifecycle wrapper around the canonical database-backed graph engine."""

    def __init__(self) -> None:
        self._approvals: dict[str, dict[str, Any]] = {}
        self._canceled = False

    @workflow.signal(name="approval_decision")
    async def on_approval_decision(self, signal_json: dict[str, Any]) -> None:
        signal = ApprovalSignal.model_validate(signal_json)
        self._approvals.setdefault(str(signal.approval_id), signal.model_dump(mode="json"))

    @workflow.signal(name="cancel_run")
    async def on_cancel_run(self) -> None:
        self._canceled = True

    async def _call_activity(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        result = await workflow.execute_activity(
            name,
            payload,
            task_queue=task_queue_for_pool(WorkerPool.WORKFLOW),
            start_to_close_timeout=timedelta(hours=24),
            heartbeat_timeout=timedelta(seconds=30),
            retry_policy=TemporalRetryPolicy(maximum_attempts=1),
            cancellation_type=workflow.ActivityCancellationType.TRY_CANCEL,
        )
        if not isinstance(result, dict):
            raise TypeError(f"Temporal activity '{name}' returned an invalid result.")
        return result

    async def _cancel(self, run_args: dict[str, Any]) -> dict[str, Any]:
        return await self._call_activity("flowpilot.cancel_run", run_args)

    async def _run_activity(
        self,
        name: str,
        payload: dict[str, Any],
        run_args: dict[str, Any],
    ) -> dict[str, Any]:
        task = asyncio.create_task(self._call_activity(name, payload))
        await workflow.wait_condition(lambda: self._canceled or task.done())
        if self._canceled:
            if not task.done():
                task.cancel()
                with suppress(BaseException):
                    await task
            return await self._cancel(run_args)
        try:
            return await task
        except Exception:
            return await self._call_activity("flowpilot.fail_run", run_args)

    @workflow.run
    async def run(self, run_args: dict[str, Any]) -> dict[str, Any]:
        summary = await self._run_activity("flowpilot.resume_run", run_args, run_args)
        while summary["status"] == RunStatus.WAITING_APPROVAL.value:
            pending_ids = [str(approval_id) for approval_id in summary["pending_approval_ids"]]

            def approvals_received(ids: list[str] = pending_ids) -> bool:
                return self._canceled or all(
                    approval_id in self._approvals for approval_id in ids
                )

            await workflow.wait_condition(approvals_received)
            if self._canceled:
                return await self._cancel(run_args)
            for approval_id in pending_ids:
                signal = self._approvals.pop(approval_id)
                summary = await self._run_activity(
                    "flowpilot.apply_approval",
                    {**run_args, "signal": signal},
                    run_args,
                )
                if summary["status"] != RunStatus.WAITING_APPROVAL.value:
                    break
        return summary


class WorkflowRunActivities:
    """Activities persist full graph execution and approval lifecycle through the shared engine."""

    def __init__(self, engine: WorkflowExecutionEngine) -> None:
        self._engine = engine

    @staticmethod
    def _summary(run: Any) -> dict[str, Any]:
        pending = [
            str(approval.id)
            for approval in run.approvals.values()
            if approval.decision.value == "pending"
        ]
        return {
            "run_id": str(run.id),
            "status": run.status.value,
            "pending_approval_ids": pending,
        }

    @activity.defn(name="flowpilot.resume_run")
    async def resume_run(self, args: dict[str, Any]) -> dict[str, Any]:
        run_id = UUID(args["run_id"])
        organization_id = UUID(args["organization_id"])
        heartbeat_task = asyncio.create_task(self._heartbeat())
        try:
            run = await self._engine.resume_run(run_id, organization_id=organization_id)
            return self._summary(run)
        except asyncio.CancelledError:
            await asyncio.shield(
                self._engine.cancel_run(
                    run_id,
                    organization_id=organization_id,
                    reason="Temporal workflow canceled",
                )
            )
            raise
        finally:
            heartbeat_task.cancel()
            await asyncio.gather(heartbeat_task, return_exceptions=True)

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(10)
            activity.heartbeat()

    @activity.defn(name="flowpilot.apply_approval")
    async def apply_approval(self, args: dict[str, Any]) -> dict[str, Any]:
        signal = ApprovalSignal.model_validate(args["signal"])
        run = await self._engine.submit_approval_decision(
            UUID(args["run_id"]),
            signal.approval_id,
            organization_id=UUID(args["organization_id"]),
            approved=signal.approved,
            decided_by=signal.decided_by,
            comment=signal.comment,
        )
        return self._summary(run)

    @activity.defn(name="flowpilot.cancel_run")
    async def cancel_run(self, args: dict[str, Any]) -> dict[str, Any]:
        run = await self._engine.cancel_run(
            UUID(args["run_id"]),
            organization_id=UUID(args["organization_id"]),
            reason="Canceled by user",
        )
        return self._summary(run)

    @activity.defn(name="flowpilot.fail_run")
    async def fail_run(self, args: dict[str, Any]) -> dict[str, Any]:
        run = await self._engine.fail_run(
            UUID(args["run_id"]),
            organization_id=UUID(args["organization_id"]),
            error=ErrorDetail(
                code="TEMPORAL_ACTIVITY_FAILED",
                message="The workflow worker failed while executing this run.",
            ),
        )
        return self._summary(run)


async def run_worker(pool: WorkerPool | None = None) -> None:
    """Connect to Temporal and start polling the configured FlowPilot worker pool queue."""
    settings = Settings()
    selected_pool = pool or WorkerPool(os.environ.get("FLOWPILOT_WORKER_POOL", "workflow"))
    queue = task_queue_for_pool(selected_pool)

    client = await Client.connect(
        settings.temporal_address,
        namespace=settings.temporal_namespace,
    )
    services: dict[str, Any] = {}
    if selected_pool == WorkerPool.WORKFLOW:
        services["node_activity_dispatcher"] = TemporalDispatchClient(
            address=settings.temporal_address,
            namespace=settings.temporal_namespace,
            client=client,
        )
    elif selected_pool == WorkerPool.CODE:
        services["python_sandbox"] = SubprocessCodeSandbox()
        settings.enable_python_nodes = True
    elif selected_pool == WorkerPool.BROWSER:
        services["browser_driver"] = PlaywrightBrowserDriver()
        settings.enable_browser_nodes = True
    runtime = build_execution_runtime(settings, services=services)
    executor = NodeActivityExecutor(
        registry=runtime.registry,
        credential_resolver=runtime.credential_resolver,
        payload_manager=runtime.payload_manager,
        allow_private_networks=settings.allow_private_networks,
        services=runtime.services,
    )
    run_activities = WorkflowRunActivities(runtime.engine)

    logger.info(
        "Connecting Temporal worker to %s (namespace=%s, task_queue=%s)",
        settings.temporal_address,
        settings.temporal_namespace,
        queue,
    )
    workflows_list = [FlowPilotDurableWorkflow] if selected_pool == WorkerPool.WORKFLOW else []
    activities_list: list[Any] = [executor.execute_node]
    if selected_pool == WorkerPool.WORKFLOW:
        activities_list.extend(
            [
                run_activities.resume_run,
                run_activities.apply_approval,
                run_activities.cancel_run,
                run_activities.fail_run,
            ]
        )
    worker = Worker(
        client,
        task_queue=queue,
        workflows=workflows_list,
        activities=activities_list,
    )
    logger.info("FlowPilot Temporal worker listening on queue '%s'", queue)
    try:
        await worker.run()
    finally:
        await runtime.db_engine.dispose()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run_worker())


__all__ = [
    "UUID",
    "FlowPilotDurableWorkflow",
    "NodeActivityExecutor",
    "main",
    "run_worker",
]
