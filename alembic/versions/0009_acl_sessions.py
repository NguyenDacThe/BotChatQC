"""Invalidate previous logins on publication of a new ACL epoch."""

from alembic import op

revision = "0009_acl_sessions"
down_revision = "0008_citation_sources"


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION invalidate_acl_sessions() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP <> 'UPDATE' OR OLD.epoch IS DISTINCT FROM NEW.epoch THEN
                UPDATE sessions SET revoked_at = clock_timestamp() WHERE revoked_at IS NULL;
            END IF;
            RETURN NULL;
        END $$""")
    op.execute("""
        CREATE TRIGGER acl_sessions AFTER INSERT OR UPDATE OF epoch OR DELETE ON policy_state
        FOR EACH ROW EXECUTE FUNCTION invalidate_acl_sessions()""")
    # Legacy tokens have no trustworthy issuance epoch.
    op.execute("UPDATE sessions SET revoked_at = clock_timestamp() WHERE revoked_at IS NULL")


def downgrade() -> None:
    op.execute("DROP TRIGGER acl_sessions ON policy_state")
    op.execute("DROP FUNCTION invalidate_acl_sessions()")
