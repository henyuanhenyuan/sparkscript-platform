"""Versioned human script verdicts and resumable model-rewrite events."""
from alembic import op

revision = "0017_script_human_review"
down_revision = "0016_script_documents"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE script_human_reviews (
        id text PRIMARY KEY, script_id text NOT NULL REFERENCES scripts(id) ON DELETE CASCADE,
        version integer NOT NULL, decision text NOT NULL CHECK(decision IN ('approve','reject')),
        reason text NOT NULL, actor_id text NOT NULL, actor_name text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(script_id,version))""")
    op.execute("""CREATE TABLE script_human_rewrites (
        id text PRIMARY KEY, script_id text NOT NULL REFERENCES scripts(id) ON DELETE CASCADE,
        base_version integer NOT NULL, new_version integer, review_id text NOT NULL REFERENCES script_human_reviews(id),
        actor_id text NOT NULL, instructions text NOT NULL, status text NOT NULL CHECK(status IN ('running','done','error')),
        message text NOT NULL, heartbeat timestamptz NOT NULL DEFAULT now(), created_at timestamptz NOT NULL DEFAULT now())""")
    op.execute("CREATE UNIQUE INDEX script_human_rewrites_active ON script_human_rewrites(script_id) WHERE status='running'")
    op.execute("CREATE INDEX script_human_rewrites_recent ON script_human_rewrites(script_id,created_at DESC)")
    op.execute("""CREATE TABLE script_human_rewrite_events (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, run_id text NOT NULL REFERENCES script_human_rewrites(id) ON DELETE CASCADE,
        event text NOT NULL, payload jsonb NOT NULL)""")
    op.execute("CREATE INDEX script_human_rewrite_events_run ON script_human_rewrite_events(run_id,id)")


def downgrade():
    op.execute("DROP TABLE script_human_rewrite_events")
    op.execute("DROP TABLE script_human_rewrites")
    op.execute("DROP TABLE script_human_reviews")
