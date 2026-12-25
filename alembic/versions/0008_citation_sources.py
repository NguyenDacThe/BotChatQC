"""Bind published citation lookups to a session, request and immutable source."""

from sqlalchemy import Boolean, Column, ForeignKey, String, Text, Uuid

from alembic import op

revision = "0008_citation_sources"
down_revision = "0007_session_revoke"


def upgrade() -> None:
    op.create_table(
        "citation_sources",
        Column("citation_id", Uuid, primary_key=True),
        Column(
            "request_id",
            Uuid,
            ForeignKey("request_trace.request_id", ondelete="CASCADE"),
            nullable=False,
        ),
        Column(
            "token_hash",
            String(64),
            ForeignKey("sessions.token_hash", ondelete="CASCADE"),
            nullable=False,
        ),
        Column(
            "version_id",
            Uuid,
            ForeignKey("document_versions.version_id", ondelete="CASCADE"),
            nullable=False,
        ),
        Column("locator", Text, nullable=False),
        Column("historical", Boolean, nullable=False),
        Column("release_pin", String(64), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("citation_sources")
