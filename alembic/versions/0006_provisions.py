"""Separate derived evidence from immutable original mappings."""

from sqlalchemy import Column, ForeignKey, String, Text

from alembic import op

revision = "0006_provisions"
down_revision = "0005_law_qc"


def upgrade() -> None:
    op.create_table(
        "provision_mapping",
        Column(
            "job_key", String(128), ForeignKey("ingestion_jobs.idempotency_key"), primary_key=True
        ),
        Column("dataset_id", String(128), nullable=False),
        Column("document_id", String(128), nullable=False, unique=True),
        Column("source_name", Text, nullable=False),
        Column("chunk_pin", String(64)),
        Column("release_pin", String(64)),
    )


def downgrade() -> None:
    op.execute(
        "UPDATE ingestion_jobs SET stage='indexed_review' WHERE idempotency_key IN (SELECT job_key FROM provision_mapping WHERE release_pin IS NOT NULL)"
    )
    op.drop_table("provision_mapping")
