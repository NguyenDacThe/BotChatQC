"""Revoke legacy tokens and invalidate sessions on identity changes."""

from alembic import op

revision = "0007_session_revoke"
down_revision = "0006_provisions"


def upgrade() -> None:
    # Account and persona rows are locked during login. Changes must invalidate
    # already issued tokens even on clock rollback or a subsequent reactivation.
    op.execute("""
        CREATE FUNCTION invalidate_sessions() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_TABLE_NAME = 'users' THEN
                UPDATE sessions SET revoked_at = clock_timestamp()
                WHERE user_id = OLD.user_id AND revoked_at IS NULL;
            ELSE
                UPDATE sessions SET revoked_at = clock_timestamp()
                WHERE revoked_at IS NULL AND user_id IN
                    (SELECT user_id FROM users WHERE persona_id = OLD.persona_id);
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("""
        CREATE TRIGGER user_sessions AFTER UPDATE ON users
        FOR EACH ROW EXECUTE FUNCTION invalidate_sessions()""")
    op.execute("""
        CREATE TRIGGER persona_sessions AFTER UPDATE OF active ON personas
        FOR EACH ROW WHEN (OLD.active IS DISTINCT FROM NEW.active)
        EXECUTE FUNCTION invalidate_sessions()""")
    op.execute(
        "UPDATE sessions SET revoked_at = clock_timestamp() WHERE revoked_at IS NULL AND expires_at > clock_timestamp()"
    )


def downgrade() -> None:
    # A rollback must never resurrect a revoked token.
    op.execute("DROP TRIGGER persona_sessions ON personas")
    op.execute("DROP TRIGGER user_sessions ON users")
    op.execute("DROP FUNCTION invalidate_sessions()")
