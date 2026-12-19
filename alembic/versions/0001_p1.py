"""Initial application schema."""

import sqlalchemy as sa

from alembic import op

revision = "0001_p1"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("logical_id", sa.String(length=16), nullable=False),
        sa.Column("department", sa.String(length=8), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("bucket", sa.String(length=24), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("current_version_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "bucket IN ('vc-all', 'vc-hr-team', 'vc-fin-team', 'vc-it-team', 'vc-hr-manager', 'vc-fin-manager', 'vc-it-manager', 'vc-director')",
            name=op.f("ck_documents_bucket"),
        ),
        sa.CheckConstraint(
            "department IN ('HR', 'FIN', 'IT', 'COMMON')", name=op.f("ck_documents_department")
        ),
        sa.CheckConstraint(
            "kind IN ('PUBLIC_LAW', 'SYNTHETIC_INTERNAL')", name=op.f("ck_documents_kind")
        ),
        sa.CheckConstraint(
            "NOT active OR current_version_id IS NOT NULL",
            name=op.f("ck_documents_current_version"),
        ),
        sa.PrimaryKeyConstraint("logical_id", name=op.f("pk_documents")),
    )
    op.create_table(
        "personas",
        sa.Column("persona_id", sa.String(length=24), nullable=False),
        sa.Column("department", sa.String(length=8), nullable=False),
        sa.Column("level", sa.String(length=12), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.CheckConstraint(
            "(persona_id = 'HR_EMP' AND department = 'HR' AND level = 'EMPLOYEE') OR (persona_id = 'HR_MANAGER' AND department = 'HR' AND level = 'MANAGER') OR (persona_id = 'FIN_EMP' AND department = 'FIN' AND level = 'EMPLOYEE') OR (persona_id = 'FIN_MANAGER' AND department = 'FIN' AND level = 'MANAGER') OR (persona_id = 'IT_EMP' AND department = 'IT' AND level = 'EMPLOYEE') OR (persona_id = 'IT_MANAGER' AND department = 'IT' AND level = 'MANAGER') OR (persona_id = 'DIRECTOR' AND department = 'EXEC' AND level = 'DIRECTOR')",
            name=op.f("ck_personas_identity"),
        ),
        sa.PrimaryKeyConstraint("persona_id", name=op.f("pk_personas")),
    )
    op.create_table(
        "policy_state",
        sa.Column("singleton", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("corpus_version", sa.String(length=64), nullable=False),
        sa.Column("as_of", sa.Date(), nullable=False),
        sa.CheckConstraint("epoch > 0", name=op.f("ck_policy_state_epoch")),
        sa.CheckConstraint("singleton = 1", name=op.f("ck_policy_state_singleton")),
        sa.PrimaryKeyConstraint("singleton", name=op.f("pk_policy_state")),
    )
    op.create_table(
        "document_acl",
        sa.Column("logical_id", sa.String(length=16), nullable=False),
        sa.Column("persona_id", sa.String(length=24), nullable=False),
        sa.Column("allowed", sa.Boolean(), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.CheckConstraint("epoch > 0", name=op.f("ck_document_acl_epoch")),
        sa.ForeignKeyConstraint(
            ["logical_id"], ["documents.logical_id"], name=op.f("fk_document_acl_logical_id")
        ),
        sa.ForeignKeyConstraint(
            ["persona_id"], ["personas.persona_id"], name=op.f("fk_document_acl_persona_id")
        ),
        sa.PrimaryKeyConstraint("logical_id", "persona_id", name=op.f("pk_document_acl")),
    )
    op.create_table(
        "document_versions",
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("logical_id", sa.String(length=16), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("source_relative_path", sa.Text(), nullable=False),
        sa.Column("config_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("active", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.CheckConstraint(
            "config_fingerprint ~ '^[0-9a-f]{64}$'", name=op.f("ck_document_versions_profile")
        ),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_document_versions_sha256")),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_to > effective_from",
            name=op.f("ck_document_versions_effective_interval"),
        ),
        sa.ForeignKeyConstraint(
            ["logical_id"], ["documents.logical_id"], name=op.f("fk_document_versions_logical_id")
        ),
        sa.PrimaryKeyConstraint("version_id", name=op.f("pk_document_versions")),
        sa.UniqueConstraint(
            "logical_id", "sha256", "config_fingerprint", name="uq_document_versions_content"
        ),
        sa.UniqueConstraint(
            "logical_id", "version_id", name="uq_document_versions_logical_version"
        ),
    )
    op.create_table(
        "users",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("persona_id", sa.String(length=24), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.CheckConstraint("password_hash LIKE '$argon2id$%'", name=op.f("ck_users_argon2id")),
        sa.ForeignKeyConstraint(
            ["persona_id"], ["personas.persona_id"], name=op.f("fk_users_persona_id")
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_users")),
        sa.UniqueConstraint("username", name=op.f("uq_users_username")),
    )
    op.create_table(
        "ingestion_jobs",
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("stage", sa.String(length=24), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "stage IN ('planned', 'uploaded', 'parsing', 'quarantined', 'verified', 'failed')",
            name=op.f("ck_ingestion_jobs_stage"),
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["document_versions.version_id"],
            name=op.f("fk_ingestion_jobs_version_id"),
        ),
        sa.PrimaryKeyConstraint("job_id", name=op.f("pk_ingestion_jobs")),
        sa.UniqueConstraint("idempotency_key", name=op.f("uq_ingestion_jobs_idempotency_key")),
    )
    op.create_table(
        "ragflow_mapping",
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("dataset_id", sa.String(length=128), nullable=False),
        sa.Column("document_id", sa.String(length=128), nullable=False),
        sa.Column("bucket", sa.String(length=24), nullable=False),
        sa.Column("source_name", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.CheckConstraint(
            "btrim(dataset_id) <> '' AND btrim(document_id) <> '' AND btrim(source_name) <> ''",
            name=op.f("ck_ragflow_mapping_ids"),
        ),
        sa.CheckConstraint(
            "bucket IN ('vc-all', 'vc-hr-team', 'vc-fin-team', 'vc-it-team', 'vc-hr-manager', 'vc-fin-manager', 'vc-it-manager', 'vc-director')",
            name=op.f("ck_ragflow_mapping_bucket"),
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["document_versions.version_id"],
            name=op.f("fk_ragflow_mapping_version_id"),
        ),
        sa.PrimaryKeyConstraint("version_id", name=op.f("pk_ragflow_mapping")),
        sa.UniqueConstraint("document_id", name=op.f("uq_ragflow_mapping_document_id")),
    )
    op.create_table(
        "sessions",
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_sessions_hash")),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], name=op.f("fk_sessions_user_id")),
        sa.PrimaryKeyConstraint("token_hash", name=op.f("pk_sessions")),
    )
    op.create_index(op.f("ix_sessions_user_id"), "sessions", ["user_id"], unique=False)
    op.create_foreign_key(
        "fk_documents_current_version",
        "documents",
        "document_versions",
        ["logical_id", "current_version_id"],
        ["logical_id", "version_id"],
    )
    op.execute("""
        CREATE FUNCTION check_version_identity() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF (NEW.version_id, NEW.logical_id, NEW.sha256, NEW.source_relative_path,
                NEW.config_fingerprint, NEW.effective_from, NEW.effective_to) IS DISTINCT FROM
               (OLD.version_id, OLD.logical_id, OLD.sha256, OLD.source_relative_path,
                OLD.config_fingerprint, OLD.effective_from, OLD.effective_to) THEN
                RAISE EXCEPTION 'version identity is immutable' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER immutable_version_identity BEFORE UPDATE ON document_versions
        FOR EACH ROW EXECUTE FUNCTION check_version_identity()
    """)
    op.execute("""
        CREATE FUNCTION check_mapping_identity() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF (NEW.version_id, NEW.dataset_id, NEW.document_id, NEW.bucket, NEW.source_name)
               IS DISTINCT FROM
               (OLD.version_id, OLD.dataset_id, OLD.document_id, OLD.bucket, OLD.source_name) THEN
                RAISE EXCEPTION 'mapping identity is immutable' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER immutable_mapping_identity BEFORE UPDATE ON ragflow_mapping
        FOR EACH ROW EXECUTE FUNCTION check_mapping_identity()
    """)


def downgrade() -> None:
    op.drop_constraint("fk_documents_current_version", "documents", type_="foreignkey")
    op.drop_index(op.f("ix_sessions_user_id"), table_name="sessions")
    op.drop_table("sessions")
    op.drop_table("ragflow_mapping")
    op.execute("DROP FUNCTION check_mapping_identity()")
    op.drop_table("ingestion_jobs")
    op.drop_table("users")
    op.drop_table("document_versions")
    op.execute("DROP FUNCTION check_version_identity()")
    op.drop_table("document_acl")
    op.drop_table("policy_state")
    op.drop_table("personas")
    op.drop_table("documents")
