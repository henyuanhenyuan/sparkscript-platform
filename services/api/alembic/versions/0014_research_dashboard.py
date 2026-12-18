"""Index research cohorts and preserve script attribution after a new revision."""
from alembic import op

revision = "0014_research_dashboard"
down_revision = "0013_research_events"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE product_research ADD COLUMN created_at timestamptz")
    op.execute("UPDATE product_research SET created_at=(payload->>'createdAt')::timestamptz")
    op.execute("ALTER TABLE product_research ALTER COLUMN created_at SET NOT NULL")
    op.execute("ALTER TABLE product_research ALTER COLUMN created_at SET DEFAULT now()")
    op.execute("CREATE INDEX research_created ON product_research(created_at)")
    op.execute("""
        CREATE TABLE research_script_links (
            script_id text PRIMARY KEY REFERENCES scripts(id) ON DELETE CASCADE,
            task_id text NOT NULL REFERENCES product_research(id) ON DELETE CASCADE
        )
    """)
    op.execute("CREATE INDEX research_scripts_by_task ON research_script_links(task_id)")
    op.execute("""
        INSERT INTO research_script_links(script_id, task_id)
        SELECT s.id, r.id FROM product_research r JOIN scripts s ON s.id=r.payload->>'scriptId'
        ON CONFLICT DO NOTHING
    """)


def downgrade():
    op.execute("DROP TABLE research_script_links")
    op.execute("ALTER TABLE product_research DROP COLUMN created_at")
