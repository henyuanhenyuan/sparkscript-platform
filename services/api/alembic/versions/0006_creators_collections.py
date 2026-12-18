"""creator and collection libraries

Revision ID: 0006_creators_collections
Revises: 0005_memories
Create Date: 2026-11-27
"""

from alembic import op

revision = "0006_creators_collections"
down_revision = "0005_memories"
branch_labels = None
depends_on = None


UPGRADE = [
    """
    CREATE TABLE creators (
        id text PRIMARY KEY,
        name text NOT NULL,
        status text NOT NULL DEFAULT 'active',
        revision integer NOT NULL DEFAULT 1,
        payload text NOT NULL DEFAULT '{}',
        created_at text NOT NULL,
        updated_at text NOT NULL,
        UNIQUE (name)
    )
    """,
    "CREATE INDEX creators_status ON creators (status, updated_at)",
    """
    CREATE TABLE collections (
        id text PRIMARY KEY,
        kind text NOT NULL,
        status text NOT NULL DEFAULT 'active',
        source_url text NOT NULL DEFAULT '',
        published_on text NOT NULL DEFAULT '',
        revision integer NOT NULL DEFAULT 1,
        payload text NOT NULL DEFAULT '{}',
        created_at text NOT NULL,
        updated_at text NOT NULL
    )
    """,
    """
    CREATE UNIQUE INDEX collections_video_source ON collections (source_url)
    WHERE kind = 'video' AND source_url <> ''
    """,
    "CREATE INDEX collections_kind_status ON collections (kind, status, published_on)",
]

DOWNGRADE = [
    "DROP TABLE IF EXISTS collections",
    "DROP TABLE IF EXISTS creators",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
