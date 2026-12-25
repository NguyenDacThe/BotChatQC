"""Persist source proof for new citations only. No inferred legacy dates."""

from sqlalchemy import Column, Date, String

from alembic import op

revision = "0010_citation_origin"
down_revision = "0009_acl_sessions"


def upgrade() -> None:
    op.add_column("citation_sources", Column("reference_date", Date))
    op.add_column("citation_sources", Column("chunk_id", String(128)))
    op.add_column("citation_sources", Column("witness", String(64)))


def downgrade() -> None:
    for name in ("witness", "chunk_id", "reference_date"):
        op.drop_column("citation_sources", name)
