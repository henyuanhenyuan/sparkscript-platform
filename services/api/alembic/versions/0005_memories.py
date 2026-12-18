"""team memories

Revision ID: 0005_memories
Revises: 0004_knowledge
Create Date: 2026-11-26
"""

from alembic import op

revision = "0005_memories"
down_revision = "0004_knowledge"
branch_labels = None
depends_on = None


UPGRADE = [
    """
    CREATE TABLE memories (
        id text PRIMARY KEY,
        scope text NOT NULL,
        scope_value text NOT NULL DEFAULT '',
        title text NOT NULL,
        content text NOT NULL,
        status text NOT NULL DEFAULT 'active',
        revision integer NOT NULL DEFAULT 1,
        author_name text NOT NULL,
        created_at text NOT NULL,
        updated_at text NOT NULL,
        UNIQUE (scope, scope_value, title)
    )
    """,
    "CREATE INDEX memories_scope ON memories (scope, scope_value, status)",
]

DOWNGRADE = [
    "DROP TABLE IF EXISTS memories",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
