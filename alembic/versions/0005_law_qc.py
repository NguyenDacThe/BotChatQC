"""Keep readable legal sources staged separately from failed OCR."""

from alembic import op

revision = "0005_law_qc"
down_revision = "0004_locked"


def change(extra: str) -> None:
    name = op.f("ck_ingestion_jobs_stage")
    op.drop_constraint(name, "ingestion_jobs", type_="check")
    op.create_check_constraint(
        name,
        "ingestion_jobs",
        "stage IN ('planned','uploaded','parsing','quarantined','verified','failed','indexed_locked'"
        + extra
        + ")",
    )


def upgrade() -> None:
    change(", 'indexed_review'")


def downgrade() -> None:
    op.execute("UPDATE ingestion_jobs SET stage='quarantined' WHERE stage='indexed_review'")
    change("")
