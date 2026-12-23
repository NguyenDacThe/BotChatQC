"""Distinguish completed locked indexes from retrievable versions."""

from alembic import op

revision = "0004_locked"
down_revision = "0003_minhan"


def change(extra: str) -> None:
    name = op.f("ck_ingestion_jobs_stage")
    op.drop_constraint(name, "ingestion_jobs", type_="check")
    op.create_check_constraint(
        name,
        "ingestion_jobs",
        "stage IN ('planned','uploaded','parsing','quarantined','verified','failed'" + extra + ")",
    )


def upgrade() -> None:
    change(", 'indexed_locked'")


def downgrade() -> None:
    op.execute("UPDATE ingestion_jobs SET stage='quarantined' WHERE stage='indexed_locked'")
    change("")
