"""Real PostgreSQL RLS + pgvector integration test (runs in CI with pgvector:pg16 container).

Set FLOWPILOT_TEST_POSTGRES_URL=postgresql+asyncpg://flowpilot:flowpilot@localhost:5432/flowpilot
to execute against a live PostgreSQL instance with pgvector and FORCE ROW LEVEL SECURITY.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from flowpilot_agents import deterministic_embed
from flowpilot_api.db.models import (
    KnowledgeChunkModel,
    KnowledgeDocumentModel,
    ProjectModel,
    WorkflowModel,
    WorkflowTriggerModel,
    WorkflowVersionModel,
)
from flowpilot_api.db.session import set_tenant_rls_context
from flowpilot_api.db.stores import SqlAlchemyEventSink, SqlAlchemyExecutionStore
from flowpilot_api.parity_routes import (
    build_data_table_service,
    build_knowledge_search_service,
)
from flowpilot_engine import WorkflowExecutionEngine
from flowpilot_nodes_core import create_default_registry
from flowpilot_scheduler import TriggerScheduler
from flowpilot_schema import EdgeDefinition, NodeDefinition, WorkflowDefinition, WorkflowGraph

PG_URL = os.environ.get("FLOWPILOT_TEST_POSTGRES_URL", "")


@pytest.mark.skipif(not PG_URL, reason="FLOWPILOT_TEST_POSTGRES_URL not configured")
@pytest.mark.asyncio
async def test_real_postgres_rls_and_pgvector_cosine_search() -> None:
    engine = create_async_engine(PG_URL, future=True)
    try:
        async with engine.begin() as conn:
            # Verify pgvector extension is installed and vector column exists
            ext = (
                await conn.execute(
                    text("SELECT extname FROM pg_extension WHERE extname = 'vector'")
                )
            ).scalar_one_or_none()
            assert ext == "vector"

            # Verify FORCE ROW LEVEL SECURITY is enabled on workflows & credentials
            rls_rows = (
                await conn.execute(
                    text(
                        "SELECT relname, relrowsecurity, relforcerowsecurity "
                        "FROM pg_class WHERE relname IN "
                        "('workflows', 'credentials', 'agent_memory')"
                    )
                )
            ).all()
            assert len(rls_rows) == 3
            for _name, rls_on, force_rls in rls_rows:
                assert rls_on is True
                assert force_rls is True

            role_flags = (
                await conn.execute(
                    text(
                        "SELECT rolsuper, rolbypassrls FROM pg_roles "
                        "WHERE rolname = current_user"
                    )
                )
            ).one()
            assert role_flags.rolsuper is False
            assert role_flags.rolbypassrls is False

            org_a = uuid4()
            org_b = uuid4()
            user_id = uuid4()
            await conn.execute(
                text(
                    "INSERT INTO organizations (id, name, slug, plan, created_at) "
                    "VALUES (:id, :name, :slug, 'free', NOW())"
                ),
                [
                    {"id": org_a, "name": "PG Org A", "slug": f"pg-a-{org_a.hex[:8]}"},
                    {"id": org_b, "name": "PG Org B", "slug": f"pg-b-{org_b.hex[:8]}"},
                ],
            )
            await conn.execute(
                text("SELECT set_config('app.current_org_id', :org_id, true)"),
                {"org_id": str(org_a)},
            )
            workspace_a_id = uuid4()
            await conn.execute(
                text(
                    "INSERT INTO workspaces (id, organization_id, name, description, created_at) "
                    "VALUES (:id, :org, 'WS A', '', NOW())"
                ),
                {"id": workspace_a_id, "org": org_a},
            )
            await conn.execute(
                text(
                    "INSERT INTO users "
                    "(id, email, full_name, password_hash, is_active, created_at) "
                    "VALUES (:id, :email, '', 'test-hash', TRUE, NOW())"
                ),
                {"id": user_id, "email": f"pg-{user_id.hex}@example.test"},
            )
            member_id = uuid4()
            await conn.execute(
                text(
                    "INSERT INTO organization_members "
                    "(id, organization_id, user_id, role, created_at) "
                    "VALUES (:id, :org, :user_id, 'member', NOW())"
                ),
                {"id": member_id, "org": org_a, "user_id": user_id},
            )

            # Missing tenant context must deny reads rather than reveal every tenant.
            await conn.execute(
                text("SELECT set_config('app.current_org_id', '', true)")
            )
            unscoped_count = (
                await conn.execute(text("SELECT count(*) FROM workspaces"))
            ).scalar_one()
            assert unscoped_count == 0

            # Identity lookups may read a user's memberships across orgs, but cannot mutate them.
            await conn.execute(
                text("SELECT set_config('app.current_user_id', :user_id, true)"),
                {"user_id": str(user_id)},
            )
            await conn.execute(
                text("SELECT set_config('app.current_org_id', :org_id, true)"),
                {"org_id": str(org_b)},
            )
            visible_membership = (
                await conn.execute(
                    text("SELECT count(*) FROM organization_members WHERE user_id = :user_id"),
                    {"user_id": user_id},
                )
            ).scalar_one()
            assert visible_membership == 1
            deleted_membership = await conn.execute(
                text("DELETE FROM organization_members WHERE id = :member_id"),
                {"member_id": member_id},
            )
            assert deleted_membership.rowcount == 0

            # app.current_org_id = org_b must hide org_a rows.
            await conn.execute(
                text("SELECT set_config('app.current_org_id', :org_id, true)"),
                {"org_id": str(org_b)},
            )
            org_b_seen = (
                await conn.execute(
                    text("SELECT count(*) FROM workspaces WHERE organization_id = :org_a"),
                    {"org_a": org_a},
                )
            ).scalar_one()
            assert org_b_seen == 0

            # Switch context to org_a -> must see 1 row!
            await conn.execute(
                text("SELECT set_config('app.current_org_id', :org_id, true)"),
                {"org_id": str(org_a)},
            )
            org_a_seen = (
                await conn.execute(
                    text("SELECT count(*) FROM workspaces WHERE organization_id = :org_a"),
                    {"org_a": org_a},
                )
            ).scalar_one()
            assert org_a_seen == 1
            org_a_membership = (
                await conn.execute(
                    text("SELECT count(*) FROM organization_members WHERE id = :member_id"),
                    {"member_id": member_id},
                )
            ).scalar_one()
            assert org_a_membership == 1

            # Verify pgvector <=> cosine distance operator works natively
            dist = (
                await conn.execute(
                    text("SELECT ('[1,0,0]'::vector <=> '[0,1,0]'::vector) AS cosine_dist")
                )
            ).scalar_one()
            assert abs(float(dist) - 1.0) < 1e-6

        # API-created helper sessions must bind the tenant before reading or writing.
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        data_table = build_data_table_service(session_factory)
        inserted = await data_table(
            org_a,
            "rls_probe",
            "insert",
            {"tenant": "a"},
            None,
        )
        assert inserted["data"] == {"tenant": "a"}
        org_a_rows = await data_table(org_a, "rls_probe", "select", None, None)
        org_b_rows = await data_table(org_b, "rls_probe", "select", None, None)
        assert org_a_rows["count"] == 1
        assert org_b_rows["count"] == 0

        document_id = uuid4()
        content = "Tenant-scoped knowledge search works under row security."
        async with session_factory() as session:
            await set_tenant_rls_context(session, org_a)
            session.add(
                KnowledgeDocumentModel(
                    id=document_id,
                    organization_id=org_a,
                    title="RLS probe",
                    chunk_count=1,
                )
            )
            await session.flush()
            session.add(
                KnowledgeChunkModel(
                    organization_id=org_a,
                    document_id=document_id,
                    content=content,
                    embedding_json=deterministic_embed(content),
                )
            )
            await session.commit()
        knowledge_search = build_knowledge_search_service(session_factory)
        assert (await knowledge_search(org_a, "tenant-scoped knowledge"))[0]["content"] == content
        assert await knowledge_search(org_b, "tenant-scoped knowledge") == []

        # The cross-tenant background scheduler scopes each tenant before reading triggers.
        project_id, workflow_id, version_id, trigger_id = (uuid4() for _ in range(4))
        schedule_minute = uuid4().int % 60
        schedule_hour = uuid4().int % 24
        definition = WorkflowDefinition(
            organization_id=org_a,
            name="RLS scheduler probe",
            graph=WorkflowGraph(
                nodes=[
                    NodeDefinition(id="trigger", type="core.manual_trigger"),
                    NodeDefinition(
                        id="set",
                        type="core.set_data",
                        config={"values": {"ok": True}},
                    )
                ],
                edges=[EdgeDefinition(id="edge", source="trigger", target="set")],
            ),
        )
        async with session_factory() as session:
            await set_tenant_rls_context(session, org_a)
            session.add(
                ProjectModel(
                    id=project_id,
                    organization_id=org_a,
                    workspace_id=workspace_a_id,
                    name="Scheduler probe",
                )
            )
            await session.flush()
            session.add(
                WorkflowModel(
                    id=workflow_id,
                    organization_id=org_a,
                    project_id=project_id,
                    name=definition.name,
                    draft_definition=definition.model_dump(mode="json"),
                    active_version_id=version_id,
                    is_active=True,
                )
            )
            await session.flush()
            session.add(
                WorkflowVersionModel(
                    id=version_id,
                    organization_id=org_a,
                    workflow_id=workflow_id,
                    version_number=1,
                    definition_json=definition.model_dump(mode="json"),
                    content_hash="a" * 64,
                )
            )
            session.add(
                WorkflowTriggerModel(
                    id=trigger_id,
                    organization_id=org_a,
                    workflow_id=workflow_id,
                    trigger_type="schedule",
                    config={"cron": f"{schedule_minute} {schedule_hour} * * *"},
                    enabled=True,
                )
            )
            await session.commit()

        engine_store = SqlAlchemyExecutionStore(session_factory)
        execution_engine = WorkflowExecutionEngine(
            registry=create_default_registry(),
            store=engine_store,
            event_sink=SqlAlchemyEventSink(session_factory),
        )
        scheduler = TriggerScheduler(session_factory=session_factory, engine=execution_engine)
        schedule_time = datetime(
            2026,
            11,
            28,
            schedule_hour,
            schedule_minute,
            tzinfo=UTC,
        )
        scheduled_ids = await scheduler.tick(now=schedule_time)
        replayed_ids = await scheduler.tick(now=schedule_time)
        assert len(scheduled_ids) == 1
        assert replayed_ids == scheduled_ids
    finally:
        await engine.dispose()
