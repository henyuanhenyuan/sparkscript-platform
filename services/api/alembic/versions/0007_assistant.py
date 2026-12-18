"""assistant conversations

Revision ID: 0007_assistant
Revises: 0006_creators_collections
Create Date: 2026-11-27
"""

from alembic import op

revision = "0007_assistant"
down_revision = "0006_creators_collections"
branch_labels = None
depends_on = None


UPGRADE = [
    """
    CREATE TABLE assistant_messages (
        id text PRIMARY KEY,
        conversation_id text NOT NULL,
        role text NOT NULL,
        content text NOT NULL,
        context text NOT NULL DEFAULT '{}',
        created_at text NOT NULL
    )
    """,
    "CREATE INDEX assistant_messages_conversation ON assistant_messages (conversation_id, created_at)",
]

DOWNGRADE = [
    "DROP TABLE IF EXISTS assistant_messages",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
