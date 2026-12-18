"""Retain editable script metadata alongside each version's original segments."""

from alembic import op

revision = "0016_script_documents"
down_revision = "0015_fixed_roles"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE script_versions ADD COLUMN metadata_snapshot jsonb")
    op.execute("ALTER TABLE scripts ADD COLUMN library_origin text CHECK(library_origin='manual')")


def downgrade():
    op.execute("ALTER TABLE scripts DROP COLUMN library_origin")
    op.execute("ALTER TABLE script_versions DROP COLUMN metadata_snapshot")
