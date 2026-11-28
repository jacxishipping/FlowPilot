from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from flowpilot_api.app import create_app
from flowpilot_api.config import Settings
from flowpilot_api.db.stores import SqlAlchemyEventSink, SqlAlchemyExecutionStore
from flowpilot_schema import EventType, ExecutionEvent, RunStatus, WorkflowRun


def _production_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "environment": "production",
        "database_url": "postgresql+asyncpg://flowpilot_app:strong-password@db/flowpilot",
        "master_key": "M" * 40,
        "session_secret": "S" * 40,
        "webhook_signing_secret": "W" * 40,
        "stripe_webhook_secret": "T" * 40,
        "cors_origins": "https://studio.example.com",
    }
    values.update(overrides)
    return Settings(**values)


def test_production_settings_reject_unsafe_defaults() -> None:
    with pytest.raises(ValidationError, match="Production secrets"):
        Settings(environment="production")


@pytest.mark.parametrize(
    "override",
    [
        {"cors_origins": "http://studio.example.com"},
        {"cors_origin_regex": "^https://.*$"},
        {"auto_create_tables": True},
        {"allow_private_networks": True},
        {"database_url": "sqlite+aiosqlite:///./production.db"},
    ],
)
def test_production_settings_reject_unsafe_runtime_options(override: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _production_settings(**override)


@pytest.mark.asyncio
async def test_liveness_is_separate_from_database_readiness(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            database_url=f"sqlite+aiosqlite:///{tmp_path / 'health.db'}",
            auto_create_tables=True,
        )
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
    ):
        live = await client.get("/health/live")
        ready = await client.get("/health/ready")
        assert live.status_code == 200
        assert live.json()["status"] == "ok"
        assert ready.status_code == 200
        assert ready.json()["checks"]["database"] == "ok"

        original_engine = app.state.db_engine

        class BrokenEngine:
            @asynccontextmanager
            async def connect(self) -> Any:
                raise OperationalError("SELECT 1", {}, RuntimeError("database unavailable"))
                yield None

        app.state.db_engine = BrokenEngine()
        unavailable = await client.get("/health/ready")
        app.state.db_engine = original_engine

        assert unavailable.status_code == 503
        assert unavailable.json()["checks"]["database"] == "failed"


@pytest.mark.asyncio
async def test_persisted_events_are_ordered_across_engine_instances(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            database_url=f"sqlite+aiosqlite:///{tmp_path / 'events.db'}",
            auto_create_tables=True,
        )
    )
    async with app.router.lifespan_context(app):
        org_id = uuid4()
        run = WorkflowRun(
            organization_id=org_id,
            workflow_id=uuid4(),
            workflow_version_id=uuid4(),
        )
        store = SqlAlchemyExecutionStore(app.state.session_factory)
        await store.save_run(run)

        first_sink = SqlAlchemyEventSink(app.state.session_factory)
        second_sink = SqlAlchemyEventSink(app.state.session_factory)
        first = await first_sink.emit(
            ExecutionEvent(
                sequence=1,
                run_id=run.id,
                organization_id=org_id,
                event_type=EventType.RUN_STARTED,
            )
        )
        second = await second_sink.emit(
            ExecutionEvent(
                sequence=1,
                run_id=run.id,
                organization_id=org_id,
                event_type=EventType.RUN_SUCCEEDED,
            )
        )
        assert (first.sequence, second.sequence) == (1, 2)

        run.status = RunStatus.CANCELED
        await store.save_run(run)
        await store.update_temporal_metadata(
            run.id,
            organization_id=org_id,
            temporal_workflow_id=f"flowpilot-run-{run.id}",
            temporal_run_id="temporal-run-id",
        )
        stale_worker_copy = run.model_copy(update={"status": RunStatus.RUNNING})
        await store.save_run(stale_worker_copy)
        persisted = await store.get_run(run.id, org_id)
        assert persisted is not None
        assert persisted.status == RunStatus.CANCELED
        assert persisted.temporal_workflow_id == f"flowpilot-run-{run.id}"
        assert persisted.temporal_run_id == "temporal-run-id"
