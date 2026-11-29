"""Persist evaluation suites and in-app operations alerts.

Revision ID: 0005_release_alerts
Revises: 0004_fail_closed_rls
"""

from __future__ import annotations

from alembic import op

from flowpilot_api.db.models import Base

revision = "0005_release_alerts"
down_revision = "0004_fail_closed_rls"
branch_labels = None
depends_on = None

FEATURE_TABLES = (
    "workflow_eval_suites",
    "workflow_eval_suite_runs",
    "operational_alert_rules",
    "operational_alerts",
)


def upgrade() -> None:
    bind = op.get_bind()
    tables = [Base.metadata.tables[name] for name in FEATURE_TABLES]
    Base.metadata.create_all(bind=bind, tables=tables, checkfirst=True)
    if bind.dialect.name != "postgresql":
        return

    for table_name in FEATURE_TABLES:
        org_match = (
            "organization_id = "
            "NULLIF(current_setting('app.current_org_id', true), '')::uuid"
        )
        op.execute(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table_name} FORCE ROW LEVEL SECURITY")
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation_{table_name} ON {table_name}")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation_{table_name}
            ON {table_name}
            USING ({org_match})
            WITH CHECK ({org_match})
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    for table_name in reversed(FEATURE_TABLES):
        if bind.dialect.name == "postgresql":
            op.execute(f"DROP POLICY IF EXISTS tenant_isolation_{table_name} ON {table_name}")
        Base.metadata.tables[table_name].drop(bind=bind, checkfirst=True)
