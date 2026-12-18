"""store epoch milliseconds in bigint

SQLite integers are 64-bit; PostgreSQL integer is 32-bit. The existing
workbench stores Date.now() milliseconds in these columns, so they must be
bigint for parity.

Revision ID: 0003_epoch_bigint
Revises: 0002_rbac
Create Date: 2026-11-26
"""

from alembic import op

revision = "0003_epoch_bigint"
down_revision = "0002_rbac"
branch_labels = None
depends_on = None


UPGRADE = [
    "ALTER TABLE login_attempts ALTER COLUMN window_started_at TYPE bigint",
    "ALTER TABLE rewrite_jobs ALTER COLUMN available_at TYPE bigint",
    "ALTER TABLE rewrite_jobs ALTER COLUMN lease_until TYPE bigint",
]

DOWNGRADE = [
    "ALTER TABLE rewrite_jobs ALTER COLUMN lease_until TYPE integer",
    "ALTER TABLE rewrite_jobs ALTER COLUMN available_at TYPE integer",
    "ALTER TABLE login_attempts ALTER COLUMN window_started_at TYPE integer",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
