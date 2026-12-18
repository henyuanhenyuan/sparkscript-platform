"""pipeline runs, review decisions, worker audit cache

Revision ID: 0009_pipeline
Revises: 0008_tags_ref
Create Date: 2026-11-30
"""

from alembic import op

revision = "0009_pipeline"
down_revision = "0008_tags_ref"
branch_labels = None
depends_on = None


UPGRADE = [
    """
    CREATE TABLE review_decisions (
        id text PRIMARY KEY,
        target_type text NOT NULL,
        target_id text NOT NULL,
        stage text NOT NULL,
        verdict text NOT NULL CHECK (verdict IN ('pass', 'reject')),
        reason text NOT NULL,
        actor text NOT NULL DEFAULT '',
        metadata text NOT NULL DEFAULT '{}',
        created_at text NOT NULL
    )
    """,
    "CREATE INDEX review_decisions_target ON review_decisions (target_type, target_id)",
    "CREATE INDEX review_decisions_created ON review_decisions (created_at)",
    """
    CREATE TABLE task_pipeline_runs (
        id text PRIMARY KEY,
        task_id text NOT NULL UNIQUE,
        current_step text,
        revision bigint NOT NULL DEFAULT 1,
        created_at text NOT NULL,
        updated_at text NOT NULL
    )
    """,
    "CREATE INDEX task_pipeline_runs_updated ON task_pipeline_runs (updated_at)",
    """
    CREATE TABLE task_pipeline_steps (
        id text PRIMARY KEY,
        run_id text NOT NULL,
        task_id text NOT NULL,
        step text NOT NULL,
        status text NOT NULL,
        ai_output text,
        reason text,
        actor text,
        started_at text,
        updated_at text,
        UNIQUE (task_id, step)
    )
    """,
    "CREATE INDEX task_pipeline_steps_task ON task_pipeline_steps (task_id)",
    """
    CREATE TABLE audit_cache (
        key text PRIMARY KEY,
        value text NOT NULL,
        created_at text NOT NULL
    )
    """,
]

DOWNGRADE = [
    "DROP TABLE IF EXISTS audit_cache",
    "DROP TABLE IF EXISTS task_pipeline_steps",
    "DROP TABLE IF EXISTS task_pipeline_runs",
    "DROP TABLE IF EXISTS review_decisions",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
