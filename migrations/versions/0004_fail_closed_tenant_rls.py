"""Make tenant row-security policies fail closed without authenticated context.

Revision ID: 0004_fail_closed_rls
Revises: 0003_locks_mfa_roles
"""

from __future__ import annotations

from alembic import op
from sqlalchemy import inspect

from flowpilot_api.db.models import TENANT_SCOPED_TABLES

revision = "0004_fail_closed_rls"
down_revision = "0003_locks_mfa_roles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    existing_tables = set(inspect(bind).get_table_names())
    for table_name in TENANT_SCOPED_TABLES:
        if table_name not in existing_tables:
            continue
        org_match = (
            "organization_id = "
            "NULLIF(current_setting('app.current_org_id', true), '')::uuid"
        )
        if table_name == "organization_members":
            read_match = (
                "user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid"
            )
        elif table_name == "api_keys":
            read_match = (
                "key_hash = NULLIF(current_setting('app.current_api_key_hash', true), '')"
            )
        else:
            read_match = "FALSE"

        lookup_policy = f"tenant_identity_lookup_{table_name}"
        op.execute(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table_name} FORCE ROW LEVEL SECURITY")
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation_{table_name} ON {table_name}")
        op.execute(f"DROP POLICY IF EXISTS {lookup_policy} ON {table_name}")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation_{table_name}
            ON {table_name}
            USING ({org_match})
            WITH CHECK ({org_match})
            """
        )
        if table_name in {"organization_members", "api_keys"}:
            op.execute(
                f"""
                CREATE POLICY {lookup_policy}
                ON {table_name}
                FOR SELECT
                USING ({read_match})
                """
            )


def downgrade() -> None:
    # Keep the fail-closed policies in place on downgrade; weakening tenant isolation is unsafe.
    pass
