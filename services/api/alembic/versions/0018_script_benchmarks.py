"""Remember exactly which benchmark and source text produced each research draft."""
from alembic import op

revision = "0018_script_benchmarks"
down_revision = "0017_script_human_review"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE research_script_links ADD COLUMN benchmark_id text, ADD COLUMN source_snapshot jsonb")
    op.execute("CREATE INDEX research_scripts_by_benchmark ON research_script_links(benchmark_id) WHERE benchmark_id IS NOT NULL")


def downgrade():
    op.execute("ALTER TABLE research_script_links DROP COLUMN source_snapshot, DROP COLUMN benchmark_id")
