"""Retain per-run SSE events and at most one live run per research task."""

from alembic import op

revision = "0013_research_events"
down_revision = "0012_embedding_space"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE research_runs (
            id text PRIMARY KEY, task_id text NOT NULL REFERENCES product_research(id),
            user_id text NOT NULL, action text NOT NULL, revision bigint NOT NULL,
            status text NOT NULL CHECK(status IN ('queued','running','completed','error')),
            error text, created_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz,
            heartbeat timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE UNIQUE INDEX research_one_run ON research_runs(task_id) WHERE status IN ('queued','running')")
    op.execute("CREATE INDEX research_run_history ON research_runs(task_id,user_id,created_at DESC)")
    op.execute("""
        CREATE TABLE research_run_events (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            run_id text NOT NULL REFERENCES research_runs(id) ON DELETE CASCADE,
            event text NOT NULL, payload jsonb NOT NULL
        )
    """)
    op.execute("CREATE INDEX research_run_event_stream ON research_run_events(run_id, id)")


def downgrade():
    op.execute("DROP TABLE research_run_events")
    op.execute("DROP TABLE research_runs")
