"""knowledge documents with pgvector embeddings

Revision ID: 0004_knowledge
Revises: 0003_epoch_bigint
Create Date: 2026-11-26
"""

from alembic import op

revision = "0004_knowledge"
down_revision = "0003_epoch_bigint"
branch_labels = None
depends_on = None


UPGRADE = [
    "CREATE EXTENSION IF NOT EXISTS vector",
    """
    CREATE TABLE knowledge_documents (
        id text PRIMARY KEY,
        kind text NOT NULL,
        source_id text NOT NULL,
        chunk_index integer NOT NULL DEFAULT 0,
        title text NOT NULL,
        content text NOT NULL,
        metadata text NOT NULL,
        content_hash text NOT NULL,
        embedding vector(1024),
        updated_at text NOT NULL,
        UNIQUE (kind, source_id, chunk_index)
    )
    """,
    "CREATE INDEX knowledge_documents_kind ON knowledge_documents (kind)",
    "CREATE INDEX knowledge_documents_embedding ON knowledge_documents USING hnsw (embedding vector_cosine_ops)",
]

DOWNGRADE = [
    "DROP TABLE IF EXISTS knowledge_documents",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
