"""Index Chinese keywords alongside the existing knowledge vectors."""

from alembic import op

revision = "0020_knowledge_hybrid"
down_revision = "0019_review_directions"
branch_labels = None
depends_on = None


def upgrade():
    # ``simple`` does not segment Chinese. Emit overlapping Han bigrams and keep
    # alphanumeric runs whole so queries such as 316L match the original model.
    op.execute("""
        CREATE FUNCTION knowledge_lexemes(value text) RETURNS text
        LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
            SELECT coalesce(string_agg(
                CASE WHEN part[1] ~ '^[a-z0-9]' THEN part[1]
                     ELSE substr(part[1], pos, 2) END,
                ' ' ORDER BY segment, pos), '')
            FROM regexp_matches(lower(normalize(value, NFKC) COLLATE "C"),
                                '([a-z0-9]+|[㐀-䶿一-鿿𠀀-𪛟]+)', 'g')
                WITH ORDINALITY AS words(part, segment)
            CROSS JOIN LATERAL generate_series(1,
                CASE WHEN part[1] ~ '^[a-z0-9]' THEN 1
                     ELSE greatest(char_length(part[1]) - 1, 1) END
            ) AS offsets(pos)
        $$
    """)
    op.execute("""
        ALTER TABLE knowledge_documents ADD COLUMN search_terms tsvector GENERATED ALWAYS AS (
            setweight(to_tsvector('pg_catalog.simple', knowledge_lexemes(title)), 'A') ||
            setweight(to_tsvector('pg_catalog.simple', knowledge_lexemes(content)), 'D')
        ) STORED
    """)
    op.execute("CREATE INDEX knowledge_documents_search_terms ON knowledge_documents USING gin (search_terms)")


def downgrade():
    op.execute("DROP INDEX knowledge_documents_search_terms")
    op.execute("ALTER TABLE knowledge_documents DROP COLUMN search_terms")
    op.execute("DROP FUNCTION knowledge_lexemes(text)")
