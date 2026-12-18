"""Scope assistant messages to their owning user to prevent cross-user conversation disclosure.

Revision ID: 0024_assistant_user_scope
Revises: 0023_overview_trim
Create Date: 2026-12-18
"""

from alembic import op

revision = "0024_assistant_user_scope"
down_revision = "0023_overview_trim"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("ALTER TABLE assistant_messages ADD COLUMN IF NOT EXISTS user_id text")
    op.execute(
        "CREATE INDEX IF NOT EXISTS assistant_messages_user_conversation "
        "ON assistant_messages (user_id, conversation_id, created_at)"
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP INDEX IF EXISTS assistant_messages_user_conversation")
    op.execute("ALTER TABLE assistant_messages DROP COLUMN IF EXISTS user_id")
