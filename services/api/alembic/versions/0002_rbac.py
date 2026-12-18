"""users, sessions, roles, permissions, auth events, casbin rules

Revision ID: 0002_rbac
Revises: 0001_baseline
Create Date: 2026-11-26
"""

from alembic import op

revision = "0002_rbac"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


UPGRADE = [
    """
    CREATE TABLE users (
        id text PRIMARY KEY,
        email text NOT NULL,
        name text NOT NULL,
        password_hash text NOT NULL,
        is_active boolean NOT NULL DEFAULT true,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        last_login_at timestamptz
    )
    """,
    "CREATE UNIQUE INDEX users_email_lower ON users (lower(email))",
    """
    CREATE TABLE sessions (
        id text PRIMARY KEY,
        user_id text NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_at timestamptz NOT NULL DEFAULT now(),
        expires_at timestamptz NOT NULL,
        user_agent text,
        ip text
    )
    """,
    "CREATE INDEX sessions_user_id ON sessions (user_id)",
    "CREATE INDEX sessions_expires_at ON sessions (expires_at)",
    """
    CREATE TABLE roles (
        name text PRIMARY KEY,
        description text NOT NULL DEFAULT '',
        builtin boolean NOT NULL DEFAULT false,
        created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE permissions (
        code text PRIMARY KEY,
        description text NOT NULL,
        group_name text NOT NULL
    )
    """,
    "CREATE INDEX permissions_group ON permissions (group_name)",
    """
    CREATE TABLE auth_events (
        id bigserial PRIMARY KEY,
        user_id text,
        action text NOT NULL,
        ip text,
        at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX auth_events_user_at ON auth_events (user_id, at DESC)",
    """
    CREATE TABLE casbin_rule (
        id bigserial PRIMARY KEY,
        ptype varchar(100),
        v0 varchar(100),
        v1 varchar(100),
        v2 varchar(100),
        v3 varchar(100),
        v4 varchar(100),
        v5 varchar(100)
    )
    """,
    "CREATE INDEX casbin_rule_lookup ON casbin_rule (ptype, v0, v1)",
]

DOWNGRADE = [
    "DROP TABLE IF EXISTS casbin_rule",
    "DROP TABLE IF EXISTS auth_events",
    "DROP TABLE IF EXISTS permissions",
    "DROP TABLE IF EXISTS roles",
    "DROP TABLE IF EXISTS sessions",
    "DROP TABLE IF EXISTS users",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
