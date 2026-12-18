"""Persist independent product research runs without rewriting historical tasks."""

from alembic import op

revision = "0011_research"
down_revision = "0010_trim_perms"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE product_research (
            id text PRIMARY KEY,
            revision bigint NOT NULL,
            payload jsonb NOT NULL,
            updated_at timestamptz NOT NULL
        )
    """)
    op.execute("CREATE INDEX product_research_updated ON product_research (updated_at DESC, id)")


def downgrade() -> None:
    op.execute("DROP TABLE product_research")
