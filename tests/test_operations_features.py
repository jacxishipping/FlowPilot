"""End-to-end checks for release, evaluation, schedule, and alert operations."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from flowpilot_api import Settings, create_app
from flowpilot_engine import (
    ActivityOutcome,
    ActivityTask,
    InMemoryEventSink,
    InMemoryExecutionStore,
    PayloadManager,
    WorkflowExecutionEngine,
)
from flowpilot_nodes_core import create_default_registry
from flowpilot_scheduler import TriggerScheduler
from flowpilot_schema import (
    EventType,
    ExecutionEvent,
    NodeDefinition,
    NodePolicy,
    PayloadRef,
    WorkerPool,
    WorkflowDefinition,
    WorkflowGraph,
    WorkflowVersion,
)


@pytest.mark.asyncio
async def test_operations_apis_persist_suites_promotions_schedules_and_alerts(
    tmp_path: Path,
) -> None:
    def mocked_http(_request: httpx.Request) -> httpx.Response:
        if _request.url.host == "failure.example.test":
            return httpx.Response(500, json={"error": "expected test failure"})
        return httpx.Response(200, json={"ok": True})

    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'operations.db').as_posix()}",
        auto_create_tables=True,
        master_key="operations-test-master-key",
        session_secret="operations-test-session-secret",
    )
    app = create_app(settings, http_transport=httpx.MockTransport(mocked_http))
    async with app.router.lifespan_context(app), AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        bootstrap = await client.post(
            "/api/v1/auth/bootstrap",
            json={
                "email": "ops@example.test",
                "organization_name": "Operations Test",
                "organization_slug": "operations-test",
            },
        )
        assert bootstrap.status_code == 201
        identity = bootstrap.json()
        headers = {"Authorization": f"Bearer {identity['api_key']}"}
        source_credential = await client.post(
            "/api/v1/credentials",
            headers=headers,
            json={
                "name": "Development HTTP",
                "credential_type": "http_auth",
                "secrets": {"token": "development-token"},
            },
        )
        target_credential = await client.post(
            "/api/v1/credentials",
            headers=headers,
            json={
                "name": "Staging HTTP",
                "credential_type": "http_auth",
                "secrets": {"token": "staging-token"},
            },
        )
        assert source_credential.status_code == target_credential.status_code == 201
        source_credential_id = source_credential.json()["id"]

        workflow = await client.post(
            "/api/v1/workflows",
            headers=headers,
            json={
                "project_id": identity["project_id"],
                "name": "Operations flow",
                "graph": {
                    "nodes": [
                        {"id": "start", "type": "core.manual_trigger"},
                        {
                            "id": "request",
                            "type": "core.http_request",
                            "config": {
                                "method": "GET",
                                "url": "https://operations.example.test/",
                            },
                            "credentials": {"auth": source_credential_id},
                            "policy": {"allowed_domains": ["operations.example.test"]},
                        },
                        {
                            "id": "answer",
                            "type": "core.set_data",
                            "config": {"values": {"answer": 42}},
                        },
                    ],
                    "edges": [
                        {"id": "e1", "source": "start", "target": "request"},
                        {"id": "e2", "source": "request", "target": "answer"},
                    ],
                },
            },
        )
        assert workflow.status_code == 201
        workflow_id = workflow.json()["id"]
        published = await client.post(
            f"/api/v1/workflows/{workflow_id}/publish",
            headers=headers,
            json={"changelog": "initial", "activate": True},
        )
        assert published.status_code == 201
        version_id = published.json()["id"]

        suite = await client.post(
            f"/api/v1/workflows/{workflow_id}/eval-suites",
            headers=headers,
            json={
                "name": "Smoke tests",
                "cases": [
                    {
                        "name": "answer is stable",
                        "expected_status": "SUCCEEDED",
                        "assertions": ["nodes.answer.output.answer == 42"],
                    }
                ],
            },
        )
        assert suite.status_code == 201
        suite_id = suite.json()["id"]
        assert len((await client.get(
            f"/api/v1/workflows/{workflow_id}/eval-suites", headers=headers
        )).json()) == 1

        suite_run = await client.post(
            f"/api/v1/workflows/{workflow_id}/eval-suites/{suite_id}/run",
            headers=headers,
            json={"workflow_version_id": version_id},
        )
        assert suite_run.status_code == 201
        assert suite_run.json()["passed"] is True
        assert suite_run.json()["passed_cases"] == 1
        history = await client.get(
            f"/api/v1/workflows/{workflow_id}/eval-suites/{suite_id}/runs", headers=headers
        )
        assert history.status_code == 200
        assert len(history.json()) == 1

        environment = await client.post(
            "/api/v1/environments",
            headers=headers,
            json={"project_id": identity["project_id"], "name": "staging"},
        )
        assert environment.status_code == 201
        credential_map = await client.patch(
            f"/api/v1/environments/{environment.json()['id']}/credential-map",
            headers=headers,
            json={"credential_map": {source_credential_id: target_credential.json()["id"]}},
        )
        assert credential_map.status_code == 200
        bindings = await client.get(
            f"/api/v1/workflows/{workflow_id}/versions/1/credential-bindings",
            headers=headers,
        )
        assert bindings.status_code == 200
        assert bindings.json()["credential_bindings"][0]["credential_id"] == source_credential_id
        promotion = await client.post(
            f"/api/v1/workflows/{workflow_id}/promote",
            headers=headers,
            json={
                "source_version_number": 1,
                "target_environment_id": environment.json()["id"],
                "changelog": "promote smoke version",
            },
        )
        assert promotion.status_code == 201
        assert promotion.json()["version_number"] == 2
        assert promotion.json()["remapped_credentials"] == 1

        schedule = await client.post(
            f"/api/v1/workflows/{workflow_id}/schedules",
            headers=headers,
            json={
                "cron": "0 9 * * 1-5",
                "timezone": "America/New_York",
                "misfire_policy": "latest",
            },
        )
        assert schedule.status_code == 201
        assert schedule.json()["next_run_at"]
        preview = await client.post(
            "/api/v1/schedules/preview",
            headers=headers,
            json={"cron": "0 9 * * 1-5", "timezone": "UTC"},
        )
        assert preview.status_code == 200
        assert preview.json()["next_run_at"]
        paused = await client.patch(
            f"/api/v1/workflows/{workflow_id}/schedules/{schedule.json()['id']}",
            headers=headers,
            json={"enabled": False},
        )
        assert paused.status_code == 200
        assert paused.json()["enabled"] is False

        slow_rule = await client.post(
            "/api/v1/alerts/rules",
            headers=headers,
            json={
                "name": "Slow workflow runs",
                "workflow_id": workflow_id,
                "alert_type": "slow_run",
                "threshold": 0.00001,
            },
        )
        assert slow_rule.status_code == 201
        successful_run = await client.post(
            f"/api/v1/workflows/{workflow_id}/runs",
            headers=headers,
            json={"trigger_input": {}, "trigger_type": "manual"},
        )
        assert successful_run.status_code == 201
        slow_alerts = await client.get("/api/v1/alerts", headers=headers)
        assert any(
            item["rule_id"] == slow_rule.json()["id"]
            for item in slow_alerts.json()
        )

        rule = await client.post(
            "/api/v1/alerts/rules",
            headers=headers,
            json={"name": "Failed workflow runs", "alert_type": "run_failed"},
        )
        assert rule.status_code == 201
        failure_workflow = await client.post(
            "/api/v1/workflows",
            headers=headers,
            json={
                "project_id": identity["project_id"],
                "name": "Expected failure",
                "graph": {
                    "nodes": [
                        {"id": "start", "type": "core.manual_trigger"},
                        {
                            "id": "request",
                            "type": "core.http_request",
                            "config": {
                                "method": "GET",
                                "url": "https://failure.example.test/",
                            },
                            "policy": {
                                "allowed_domains": ["failure.example.test"],
                                "retry": {"max_attempts": 1},
                            },
                        },
                    ],
                    "edges": [{"id": "e1", "source": "start", "target": "request"}],
                },
            },
        )
        assert failure_workflow.status_code == 201
        failure_id = failure_workflow.json()["id"]
        failure_publish = await client.post(
            f"/api/v1/workflows/{failure_id}/publish",
            headers=headers,
            json={"changelog": "failure test", "activate": True},
        )
        assert failure_publish.status_code == 201
        failed_run = await client.post(
            f"/api/v1/workflows/{failure_id}/runs",
            headers=headers,
            json={"trigger_input": {}, "trigger_type": "manual"},
        )
        assert failed_run.status_code == 201
        assert failed_run.json()["status"] == "FAILED"

        usage_rule = await client.post(
            "/api/v1/alerts/rules",
            headers=headers,
            json={
                "name": "Custom usage",
                "alert_type": "usage_threshold",
                "threshold": 3,
                "metric": "custom_units",
                "window_minutes": 60,
            },
        )
        assert usage_rule.status_code == 201
        event_time = datetime.now(UTC)
        for offset, quantity in enumerate((3, 1)):
            await app.state.event_sink.emit(
                ExecutionEvent(
                    sequence=offset + 1,
                    run_id=UUID(failed_run.json()["id"]),
                    organization_id=UUID(identity["organization_id"]),
                    event_type=EventType.USAGE_RECORDED,
                    timestamp=event_time + timedelta(seconds=offset),
                    payload={"metric": "custom_units", "quantity": quantity, "unit": "unit"},
                )
            )
        alerts = await client.get("/api/v1/alerts", headers=headers)
        assert alerts.status_code == 200
        assert any("failed" in item["message"].lower() for item in alerts.json())
        usage_alerts = [
            item
            for item in alerts.json()
            if item["rule_id"] == usage_rule.json()["id"]
        ]
        assert len(usage_alerts) == 1
        assert usage_alerts[0]["details"]["observed"] == 3

        # The scheduler returns the current match for idempotent re-polls and applies latest
        # catch-up semantics after an outage, while skip ignores older matching buckets.
        now = datetime(2026, 11, 25, 12, 12, tzinfo=UTC)
        assert TriggerScheduler._scheduled_minute(
            "*/5 * * * *",
            current_minute=now,
            previous_check="2026-11-25T12:00:30+00:00",
            timezone_name="UTC",
            misfire_policy="latest",
        ) == datetime(2026, 11, 25, 12, 10, tzinfo=UTC)
        assert TriggerScheduler._scheduled_minute(
            "*/5 * * * *",
            current_minute=now,
            previous_check="2026-11-25T12:00:30+00:00",
            timezone_name="UTC",
            misfire_policy="skip",
        ) is None


def test_cron_day_of_month_and_weekday_use_standard_or_semantics() -> None:
    from flowpilot_schema import cron_matches

    # Monday, January 4, 2027 matches the weekday field even though it is not day one.
    assert cron_matches("0 0 1 * 1", datetime(2027, 1, 4, tzinfo=UTC))
    current_minute = datetime(2026, 11, 25, 12, 12, tzinfo=UTC)
    assert TriggerScheduler._scheduled_minute(
        "* * * * *",
        current_minute=current_minute,
        previous_check="2026-11-25T12:12:30+00:00",
        timezone_name="UTC",
        misfire_policy="latest",
    ) is None
    assert TriggerScheduler._scheduled_minute(
        "* * * * *",
        current_minute=current_minute,
        previous_check="2026-11-25T12:12:30+00:00",
        timezone_name="UTC",
        misfire_policy="latest",
        previous_scheduled="2026-11-25T12:12:00+00:00",
    ) == current_minute


@pytest.mark.asyncio
async def test_node_worker_pool_override_is_dispatched_to_its_temporal_queue() -> None:
    organization_id = uuid4()
    workflow = WorkflowDefinition(
        organization_id=organization_id,
        name="Routed node",
        graph=WorkflowGraph(
            nodes=[
                NodeDefinition(id="start", type="core.manual_trigger"),
                NodeDefinition(
                    id="answer",
                    type="core.set_data",
                    config={"values": {"answer": 42}},
                    policy=NodePolicy(
                        worker_pool=WorkerPool.CODE,
                        allowed_domains=["api.example.test"],
                    ),
                ),
            ],
            edges=[{"id": "e1", "source": "start", "target": "answer"}],
        ),
    )

    class RecordingDispatcher:
        def __init__(self) -> None:
            self.tasks: list[ActivityTask] = []

        async def dispatch_activity(self, task: ActivityTask) -> ActivityOutcome:
            self.tasks.append(task)
            return ActivityOutcome(
                succeeded=True,
                output_ref=PayloadRef(inline={"answer": 42}),
            )

    dispatcher = RecordingDispatcher()
    engine = WorkflowExecutionEngine(
        registry=create_default_registry(),
        store=InMemoryExecutionStore(),
        event_sink=InMemoryEventSink(),
        payload_manager=PayloadManager(),
        services={"node_activity_dispatcher": dispatcher},
    )
    run = await engine.start_run(
        WorkflowVersion.from_definition(workflow, version_number=1),
        organization_id=organization_id,
    )
    assert str(run.status) == "SUCCEEDED"
    assert {task.node_id: task.worker_pool for task in dispatcher.tasks} == {
        "start": WorkerPool.WORKFLOW,
        "answer": WorkerPool.CODE,
    }
    assert dispatcher.tasks[-1].allowed_domains == ["api.example.test"]

    class RecordingTemporalClient:
        task_queue: str | None = None

        async def execute_activity(
            self,
            _name: str,
            _payload: dict[str, Any],
            **kwargs: Any,
        ) -> dict[str, Any]:
            self.task_queue = kwargs["task_queue"]
            return ActivityOutcome(
                succeeded=True,
                output_ref=PayloadRef(inline={"answer": 42}),
            ).model_dump(mode="json")

    temporal_client = RecordingTemporalClient()
    from flowpilot_api.temporal_dispatch import TemporalDispatchClient

    temporal_dispatch = TemporalDispatchClient(address="unused", client=temporal_client)
    task = ActivityTask(
        run_id=uuid4(),
        organization_id=organization_id,
        workflow_id=workflow.id,
        workflow_version_id=uuid4(),
        node_id="answer",
        node_type="core.set_data",
        worker_pool=WorkerPool.CODE,
        resolved_config_ref=PayloadRef(inline={"values": {"answer": 42}}),
        allowed_domains=["api.example.test"],
    )
    result = await temporal_dispatch.dispatch_activity(task)
    assert result.succeeded
    assert temporal_client.task_queue == "flowpilot-code-workers"
