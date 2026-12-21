"""Isolate the legacy application registry and stage Minh An versions.

No automatic grants, account conversions or publication. A rollback preserves
the v2 tables in a separate schema for inspection, never silently reuses them.
"""

from uuid import uuid4

import sqlalchemy as sa
from alembic.script import ScriptDirectory

from alembic import op

revision = "0003_minhan"
down_revision = "0002_phase1"

TABLES = (
    "personas",
    "users",
    "sessions",
    "documents",
    "document_versions",
    "ragflow_mapping",
    "document_acl",
    "policy_state",
    "ingestion_jobs",
    "request_trace",
    "eval_runs",
)
FUNCTIONS = ("check_version_identity", "check_mapping_identity", "touch_user_updated_at")
GROUPS = "bucket IN ('G-ALL','G-NS','G-NS-QL','G-TC','G-TC-QL','G-IT','G-BGD','G-LOCK')"


def _move(source: str, target: str) -> None:
    # Only migration-owned identifiers. Leave alembic_version in public.
    for table in TABLES:
        op.execute(f"ALTER TABLE {source}.{table} SET SCHEMA {target}")
    for function in FUNCTIONS:
        op.execute(f"ALTER FUNCTION {source}.{function}() SET SCHEMA {target}")


def upgrade() -> None:
    op.execute("SET LOCAL search_path TO public")
    op.execute("CREATE SCHEMA archive_v1")
    _move("public", "archive_v1")
    # Reuse frozen DDL, including FK and immutability triggers, without
    # importing mutable application metadata or copying any v1 rows.
    config = op.get_context().config
    if config is None:
        raise RuntimeError("migration_config_required")
    scripts = ScriptDirectory.from_config(config)
    for name in ("0001_p1", "0002_phase1"):
        previous = scripts.get_revision(name)
        if previous is None:
            raise RuntimeError("missing_frozen_revision")
        previous.module.upgrade()
    for table, name, condition in (
        (
            "personas",
            "identity",
            "(persona_id,department,level) IN (('P-01','NS','T3'),('P-02','NS','T6'),('P-03','TC','T3'),('P-04','TC','T6'),('P-05','IT','T3'),('P-06','IT','T6'),('P-07','BGD','T8'),('P-08','NS','T1'))",
        ),
        ("documents", "department", "department IN ('NS','TC','IT','BGD','COMMON')"),
        ("documents", "bucket", GROUPS),
        ("ragflow_mapping", "bucket", GROUPS),
    ):
        key = op.f(f"ck_{table}_{name}")
        op.drop_constraint(key, table, type_="check")
        op.create_check_constraint(key, table, condition)
    for table in ("documents", "ragflow_mapping"):
        op.create_check_constraint(
            op.f(f"ck_{table}_locked"), table, "NOT active OR bucket <> 'G-LOCK'"
        )
    table = "document_versions"
    op.alter_column(table, "effective_from", nullable=True)
    op.add_column(table, sa.Column("version_label", sa.String(24), nullable=False))
    op.add_column(table, sa.Column("effective_status", sa.String(24), nullable=False))
    op.create_unique_constraint(
        "uq_document_versions_label", table, ["logical_id", "version_label"]
    )
    op.create_check_constraint(
        op.f("ck_document_versions_publication"),
        table,
        "NOT active OR (effective_status='CURRENT' AND effective_from IS NOT NULL AND effective_to IS NULL)",
    )
    op.create_check_constraint(
        op.f("ck_document_versions_status"),
        table,
        """(effective_status='CURRENT' AND effective_from IS NOT NULL AND effective_to IS NULL AND version_label IN ('1.0','2.0'))
        OR (effective_status='EXPIRED' AND version_label='1.0' AND effective_from IS NOT NULL AND effective_to IS NOT NULL)
        OR (effective_status='LOCKED_DRAFT' AND version_label='0.1' AND effective_from IS NULL)
        OR (effective_status='LEGAL_REVIEW_REQUIRED' AND version_label='original')""",
    )
    op.execute("""
        CREATE FUNCTION check_catalog_identity() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF (NEW.version_label, NEW.effective_status) IS DISTINCT FROM (OLD.version_label, OLD.effective_status) THEN
            RAISE EXCEPTION 'immutable catalog version' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END; $$
    """)
    op.execute(
        "CREATE TRIGGER immutable_catalog BEFORE UPDATE ON document_versions FOR EACH ROW EXECUTE FUNCTION check_catalog_identity()"
    )


def downgrade() -> None:
    op.execute("SET LOCAL search_path TO public")
    archive = "archive_minhan_" + uuid4().hex
    op.execute(f"CREATE SCHEMA {archive}")
    _move("public", archive)
    op.execute(f"ALTER FUNCTION public.check_catalog_identity() SET SCHEMA {archive}")
    _move("archive_v1", "public")
    op.execute("DROP SCHEMA archive_v1")
