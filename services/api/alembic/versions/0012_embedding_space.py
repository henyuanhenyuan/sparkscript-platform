"""Track the encoder that produced each stored vector."""

from alembic import op

revision = "0012_embedding_space"
down_revision = "0011_research"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE knowledge_documents ADD COLUMN embedding_space text")
    op.execute("CREATE INDEX knowledge_space_kind ON knowledge_documents (embedding_space, kind)")


def downgrade() -> None:
    op.execute("DROP INDEX knowledge_space_kind")
    op.execute("ALTER TABLE knowledge_documents DROP COLUMN embedding_space")
