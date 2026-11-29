"""Temporal dispatch adapter wiring FastAPI run/approval endpoints to Temporal workflows."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

from temporalio.common import RetryPolicy as TemporalRetryPolicy
from temporalio.exceptions import TemporalError, WorkflowAlreadyStartedError

from flowpilot_engine import ActivityOutcome, ActivityTask, ApprovalSignal, task_queue_for_pool
from flowpilot_schema import ErrorDetail, WorkerPool


class TemporalDispatchClient:
    """Starts and signals FlowPilotDurableWorkflow executions via a Temporal client."""

    def __init__(
        self,
        *,
        address: str,
        namespace: str = "default",
        client: Any | None = None,
    ) -> None:
        self._address = address
        self._namespace = namespace
        self._client = client

    async def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        from temporalio.client import Client

        self._client = await Client.connect(self._address, namespace=self._namespace)
        return self._client

    async def start_workflow_run(
        self,
        *,
        run_id: UUID,
        organization_id: UUID,
    ) -> tuple[str, str]:
        """Start a durable engine-backed workflow for an already persisted run."""
        client = await self._get_client()
        wf_id = f"flowpilot-run-{run_id}"
        try:
            handle = await client.start_workflow(
                "FlowPilotDurableWorkflow",
                {"run_id": str(run_id), "organization_id": str(organization_id)},
                id=wf_id,
                task_queue=task_queue_for_pool(WorkerPool.WORKFLOW),
            )
        except WorkflowAlreadyStartedError:
            handle = client.get_workflow_handle(wf_id)
        t_run_id = getattr(handle, "first_execution_run_id", None) or str(run_id)
        return wf_id, str(t_run_id)

    async def dispatch_activity(self, task: ActivityTask) -> ActivityOutcome:
        """Run one node activity on the queue declared by its worker pool."""
        client = await self._get_client()
        timeout = timedelta(milliseconds=task.timeout_ms)
        try:
            result = await client.execute_activity(
                "flowpilot.execute_node",
                task.model_dump(mode="json"),
                task_queue=task_queue_for_pool(task.worker_pool),
                start_to_close_timeout=timeout,
                schedule_to_start_timeout=timedelta(seconds=30),
                schedule_to_close_timeout=timeout + timedelta(seconds=30),
                retry_policy=TemporalRetryPolicy(maximum_attempts=1),
            )
        except TemporalError as exc:
            return ActivityOutcome(
                succeeded=False,
                error=ErrorDetail(
                    code="WORKER_ACTIVITY_UNAVAILABLE",
                    message=f"Node worker activity failed: {type(exc).__name__}",
                    retryable=True,
                    node_id=task.node_id,
                ),
            )
        return ActivityOutcome.model_validate(result)

    async def signal_approval(
        self,
        *,
        temporal_workflow_id: str,
        signal: ApprovalSignal,
    ) -> None:
        client = await self._get_client()
        handle = client.get_workflow_handle(temporal_workflow_id)
        await handle.signal("approval_decision", signal.model_dump(mode="json"))

    async def cancel_workflow(self, *, temporal_workflow_id: str) -> None:
        client = await self._get_client()
        handle = client.get_workflow_handle(temporal_workflow_id)
        await handle.signal("cancel_run")
