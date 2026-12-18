"""script tags and feedback reference video

Revision ID: 0008_tags_ref
Revises: 0007_assistant
Create Date: 2026-11-30
"""

from alembic import op

revision = "0008_tags_ref"
down_revision = "0007_assistant"
branch_labels = None
depends_on = None


UPGRADE = [
    "ALTER TABLE scripts ADD COLUMN IF NOT EXISTS tags text NOT NULL DEFAULT '[]'",
    "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS reference_url text NOT NULL DEFAULT ''",
]

DOWNGRADE = [
    "ALTER TABLE feedback DROP COLUMN IF EXISTS reference_url",
    "ALTER TABLE scripts DROP COLUMN IF EXISTS tags",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
