"""remove permissions for deleted backup and Feishu features

Revision ID: 0010_trim_perms
Revises: 0009_pipeline
Create Date: 2026-12-01
"""

from alembic import op

revision = "0010_trim_perms"
down_revision = "0009_pipeline"
branch_labels = None
depends_on = None


CODES = ("owner.import", "feishu.bridge", "backup.run", "restore.run")


def upgrade() -> None:
    op.execute(
        "DELETE FROM casbin_rule WHERE v1 IN ('owner.import', 'feishu.bridge', 'backup.run', 'restore.run')"
    )
    op.execute(
        "DELETE FROM permissions WHERE code IN ('owner.import', 'feishu.bridge', 'backup.run', 'restore.run')"
    )


def downgrade() -> None:
    # Removed permissions are not restored automatically; re-seed from an older revision if needed.
    pass
