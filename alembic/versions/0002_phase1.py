"""Add account timestamps, component fingerprints and bounded QC metadata."""

import sqlalchemy as sa

from alembic import op

revision = "0002_phase1"
down_revision = "0001_p1"
branch_labels = None
depends_on = None


def _version_trigger(components: bool) -> None:
    compare_components = (
        "OR (NEW.parser_fingerprint, NEW.embedding_fingerprint) IS DISTINCT FROM "
        "(OLD.parser_fingerprint, OLD.embedding_fingerprint)"
        if components
        else ""
    )
    op.execute(f"""
        CREATE OR REPLACE FUNCTION check_version_identity() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF (NEW.version_id, NEW.logical_id, NEW.sha256, NEW.source_relative_path,
                NEW.config_fingerprint, NEW.effective_from, NEW.effective_to) IS DISTINCT FROM
               (OLD.version_id, OLD.logical_id, OLD.sha256, OLD.source_relative_path,
                OLD.config_fingerprint, OLD.effective_from, OLD.effective_to)
               {compare_components} THEN
                RAISE EXCEPTION 'version identity is immutable' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$
    """)


def upgrade() -> None:
    for table, column in (
        ("users", "created_at"),
        ("users", "updated_at"),
        ("sessions", "created_at"),
    ):
        op.add_column(
            table,
            sa.Column(
                column, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
            ),
        )
    op.execute("""
        CREATE FUNCTION touch_user_updated_at() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.updated_at = clock_timestamp();
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER users_touch_updated_at BEFORE UPDATE ON users
        FOR EACH ROW EXECUTE FUNCTION touch_user_updated_at()
    """)
    op.add_column("document_versions", sa.Column("parser_fingerprint", sa.String(64)))
    op.add_column("document_versions", sa.Column("embedding_fingerprint", sa.String(64)))
    op.create_check_constraint(
        op.f("ck_document_versions_component_profiles"),
        "document_versions",
        "(parser_fingerprint IS NULL AND embedding_fingerprint IS NULL) OR "
        "(parser_fingerprint IS NOT NULL AND embedding_fingerprint IS NOT NULL "
        "AND parser_fingerprint ~ '^[0-9a-f]{64}$' AND embedding_fingerprint ~ '^[0-9a-f]{64}$')",
    )
    _version_trigger(components=True)
    op.add_column("ingestion_jobs", sa.Column("error_code", sa.String(48)))
    op.create_check_constraint(
        op.f("ck_ingestion_jobs_time_order"),
        "ingestion_jobs",
        "finished_at IS NULL OR finished_at >= started_at",
    )
    op.create_check_constraint(
        op.f("ck_ingestion_jobs_error_code"),
        "ingestion_jobs",
        "error_code IS NULL OR error_code ~ '^[a-z][a-z0-9_]{0,47}$'",
    )
    op.create_table(
        "request_trace",
        sa.Column("request_id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid()),
        sa.Column("profile_id", sa.String(40), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("total_ms", sa.Integer(), nullable=False),
        sa.Column("auth_ms", sa.Integer()),
        sa.Column("retrieval_ms", sa.Integer()),
        sa.Column("generation_ms", sa.Integer()),
        sa.Column("verification_ms", sa.Integer()),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("cost_usd", sa.Numeric(14, 8)),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="SET NULL"),
        sa.CheckConstraint(
            "outcome IN ('ok', 'error', 'declined', 'unavailable', 'timeout')", name="outcome"
        ),
        sa.CheckConstraint(
            "total_ms >= 0 AND auth_ms >= 0 AND retrieval_ms >= 0 "
            "AND generation_ms >= 0 AND verification_ms >= 0",
            name="duration",
        ),
        sa.CheckConstraint(
            "(input_tokens IS NULL AND output_tokens IS NULL) OR "
            "(input_tokens IS NOT NULL AND output_tokens IS NOT NULL "
            "AND input_tokens >= 0 AND output_tokens >= 0)",
            name="usage",
        ),
        sa.CheckConstraint("cost_usd >= 0 AND cost_usd <> 'NaN'::numeric", name="cost"),
    )
    op.create_table(
        "eval_runs",
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("split", sa.String(16), nullable=False),
        sa.Column("git_revision", sa.String(64)),
        sa.Column("corpus_version", sa.String(64), nullable=False),
        sa.Column("model_profile", sa.String(40), nullable=False),
        sa.Column("config_fingerprint", sa.String(64), nullable=False),
        sa.Column("result_count", sa.Integer(), nullable=False),
        sa.Column("artifact_ref", sa.String(256), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("split IN ('synthetic_smoke', 'dev', 'holdout')", name="split"),
        sa.CheckConstraint("config_fingerprint ~ '^[0-9a-f]{64}$'", name="fingerprint"),
        sa.CheckConstraint("result_count >= 0", name="result_count"),
        sa.CheckConstraint(
            "artifact_ref ~ '^artifacts/(local|reports)/[a-zA-Z0-9_./-]+$' "
            "AND position('..' in artifact_ref) = 0",
            name="artifact_path",
        ),
    )


def downgrade() -> None:
    op.drop_table("eval_runs")
    op.drop_table("request_trace")
    for name in ("error_code", "time_order"):
        op.drop_constraint(op.f(f"ck_ingestion_jobs_{name}"), "ingestion_jobs", type_="check")
    op.drop_column("ingestion_jobs", "error_code")
    _version_trigger(components=False)
    op.drop_constraint(
        op.f("ck_document_versions_component_profiles"), "document_versions", type_="check"
    )
    op.drop_column("document_versions", "embedding_fingerprint")
    op.drop_column("document_versions", "parser_fingerprint")
    op.execute("DROP TRIGGER users_touch_updated_at ON users")
    op.execute("DROP FUNCTION touch_user_updated_at()")
    op.drop_column("sessions", "created_at")
    op.drop_column("users", "updated_at")
    op.drop_column("users", "created_at")
