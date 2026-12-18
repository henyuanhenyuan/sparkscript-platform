"""baseline schema mirrored from db/schema.ts and drizzle/0000-0006

Revision ID: 0001_baseline
Revises:
Create Date: 2026-11-26

JSON-bearing columns stay TEXT on purpose: restore snapshots and audit receipts
are hashed over exact bytes. Do not convert them in place.
"""

from alembic import op

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


UPGRADE = [
    """
    CREATE TABLE app_meta (
        key text PRIMARY KEY,
        value text NOT NULL
    )
    """,
    """
    CREATE TABLE scripts (
        id text PRIMARY KEY,
        title text NOT NULL,
        creator text NOT NULL,
        product text NOT NULL,
        status text NOT NULL,
        version integer NOT NULL,
        segments text NOT NULL,
        "references" text NOT NULL,
        facts text NOT NULL,
        created_at text NOT NULL,
        updated_at text NOT NULL,
        mutation_key text
    )
    """,
    """
    CREATE TABLE script_versions (
        id text PRIMARY KEY,
        script_id text NOT NULL REFERENCES scripts(id),
        number integer NOT NULL,
        segments text NOT NULL,
        summary text NOT NULL,
        author_name text NOT NULL,
        created_at text NOT NULL
    )
    """,
    "CREATE UNIQUE INDEX script_versions_script_number ON script_versions (script_id, number)",
    """
    CREATE TABLE feedback (
        id text PRIMARY KEY,
        script_id text NOT NULL REFERENCES scripts(id),
        segment_id text NOT NULL,
        base_version integer NOT NULL,
        original_text text NOT NULL,
        proposed_text text NOT NULL,
        proposed_visual text NOT NULL,
        reason text NOT NULL,
        tags text NOT NULL,
        author_name text NOT NULL,
        author_session_id text NOT NULL,
        status text NOT NULL,
        revision integer NOT NULL,
        created_at text NOT NULL,
        updated_at text NOT NULL,
        resolution text
    )
    """,
    "CREATE INDEX feedback_script_status ON feedback (script_id, status)",
    """
    CREATE TABLE reviews (
        id text PRIMARY KEY,
        script_id text NOT NULL REFERENCES scripts(id),
        author_name text NOT NULL,
        author_session_id text NOT NULL,
        status text NOT NULL,
        feedback_ids text NOT NULL,
        created_at text NOT NULL,
        completed_at text,
        summary text
    )
    """,
    "CREATE INDEX reviews_status_created ON reviews (status, created_at)",
    """
    CREATE TABLE rules (
        id text PRIMARY KEY,
        title text NOT NULL,
        detail text NOT NULL,
        example text
    )
    """,
    """
    CREATE TABLE login_attempts (
        key text PRIMARY KEY,
        attempts integer NOT NULL,
        window_started_at integer NOT NULL
    )
    """,
    """
    CREATE TABLE product_tasks (
        id text PRIMARY KEY,
        revision integer NOT NULL,
        payload text NOT NULL,
        created_at text NOT NULL,
        updated_at text NOT NULL
    )
    """,
    "CREATE INDEX product_tasks_updated ON product_tasks (updated_at)",
    """
    CREATE TABLE hooks (
        id text PRIMARY KEY,
        revision integer NOT NULL,
        status text NOT NULL,
        title text NOT NULL,
        source_url text NOT NULL,
        payload text NOT NULL,
        created_at text NOT NULL,
        updated_at text NOT NULL
    )
    """,
    "CREATE UNIQUE INDEX hooks_source_url ON hooks (source_url)",
    "CREATE INDEX hooks_status_updated ON hooks (status, updated_at)",
    """
    CREATE TABLE script_checks (
        script_id text NOT NULL REFERENCES scripts(id),
        version integer NOT NULL,
        summary text NOT NULL,
        checked_at text NOT NULL
    )
    """,
    "CREATE UNIQUE INDEX script_checks_script_version ON script_checks (script_id, version)",
    """
    CREATE TABLE script_confirmations (
        script_id text NOT NULL REFERENCES scripts(id),
        version integer NOT NULL,
        name text NOT NULL,
        confirmed_at text NOT NULL
    )
    """,
    "CREATE UNIQUE INDEX script_confirmations_script_version ON script_confirmations (script_id, version)",
    """
    CREATE TABLE script_status_events (
        id text PRIMARY KEY,
        script_id text NOT NULL REFERENCES scripts(id),
        version integer NOT NULL,
        action text NOT NULL,
        previous_status text NOT NULL,
        next_status text NOT NULL,
        author_name text NOT NULL,
        created_at text NOT NULL
    )
    """,
    "CREATE INDEX script_status_events_script_version ON script_status_events (script_id, version)",
    """
    CREATE TABLE rewrite_jobs (
        script_id text PRIMARY KEY REFERENCES scripts(id),
        status text NOT NULL DEFAULT 'queued',
        attempts integer NOT NULL DEFAULT 0,
        available_at integer NOT NULL DEFAULT 0,
        lease_token text,
        lease_until integer NOT NULL DEFAULT 0,
        last_error text,
        updated_at text NOT NULL
    )
    """,
    """
    CREATE FUNCTION enqueue_rewrite_job() RETURNS trigger AS $$
    BEGIN
        INSERT INTO rewrite_jobs (script_id, status, attempts, available_at, lease_until, updated_at)
        VALUES (NEW.script_id, 'queued', 0, 0, 0, NEW.updated_at)
        ON CONFLICT (script_id) DO UPDATE SET
            status = CASE WHEN rewrite_jobs.status = 'running' THEN 'running' ELSE 'queued' END,
            attempts = CASE WHEN rewrite_jobs.status = 'running' THEN rewrite_jobs.attempts ELSE 0 END,
            available_at = 0,
            last_error = NULL,
            updated_at = EXCLUDED.updated_at;
        RETURN NEW;
    END;
    $$ LANGUAGE plpgsql
    """,
    """
    CREATE TRIGGER feedback_auto_rewrite_insert
    AFTER INSERT ON feedback
    FOR EACH ROW WHEN (NEW.status = 'submitted')
    EXECUTE FUNCTION enqueue_rewrite_job()
    """,
    """
    CREATE TRIGGER feedback_auto_rewrite_update
    AFTER UPDATE OF status ON feedback
    FOR EACH ROW WHEN (NEW.status = 'submitted' AND OLD.status <> 'submitted')
    EXECUTE FUNCTION enqueue_rewrite_job()
    """,
    """
    CREATE FUNCTION requeue_on_restore() RETURNS trigger AS $$
    BEGIN
        IF NOT (OLD.status = 'rejected' AND NEW.status <> 'rejected') THEN
            RETURN NEW;
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM feedback WHERE script_id = NEW.id AND status = 'submitted'
        ) THEN
            RETURN NEW;
        END IF;
        INSERT INTO rewrite_jobs (script_id, status, attempts, available_at, lease_token, lease_until, last_error, updated_at)
        VALUES (NEW.id, 'queued', 0, 0, NULL, 0, NULL, NEW.updated_at)
        ON CONFLICT (script_id) DO UPDATE SET
            status = 'queued',
            attempts = 0,
            available_at = 0,
            lease_token = NULL,
            lease_until = 0,
            last_error = NULL,
            updated_at = EXCLUDED.updated_at;
        RETURN NEW;
    END;
    $$ LANGUAGE plpgsql
    """,
    """
    CREATE TRIGGER script_restore_rewrite_queue
    AFTER UPDATE OF status ON scripts
    FOR EACH ROW EXECUTE FUNCTION requeue_on_restore()
    """,
]

DOWNGRADE = [
    "DROP TRIGGER IF EXISTS script_restore_rewrite_queue ON scripts",
    "DROP FUNCTION IF EXISTS requeue_on_restore()",
    "DROP TRIGGER IF EXISTS feedback_auto_rewrite_update ON feedback",
    "DROP TRIGGER IF EXISTS feedback_auto_rewrite_insert ON feedback",
    "DROP FUNCTION IF EXISTS enqueue_rewrite_job()",
    "DROP TABLE IF EXISTS rewrite_jobs",
    "DROP TABLE IF EXISTS script_status_events",
    "DROP TABLE IF EXISTS script_confirmations",
    "DROP TABLE IF EXISTS script_checks",
    "DROP TABLE IF EXISTS hooks",
    "DROP TABLE IF EXISTS product_tasks",
    "DROP TABLE IF EXISTS login_attempts",
    "DROP TABLE IF EXISTS rules",
    "DROP TABLE IF EXISTS reviews",
    "DROP TABLE IF EXISTS feedback",
    "DROP TABLE IF EXISTS script_versions",
    "DROP TABLE IF EXISTS scripts",
    "DROP TABLE IF EXISTS app_meta",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
