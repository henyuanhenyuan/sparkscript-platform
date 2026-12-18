"""Allow review of generated camera directions while preserving quotation and manual locks."""
from alembic import op

revision = "0019_review_directions"
down_revision = "0018_script_benchmarks"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        WITH generated AS (
            SELECT s.id, m.key, m.value::jsonb AS locks, s.segments::jsonb AS parts
            FROM scripts s
            JOIN app_meta m ON m.key='sentence_locks:'||s.id
            WHERE EXISTS (SELECT FROM research_script_links l WHERE l.script_id=s.id
                          AND l.source_snapshot ? 'standardScript')
        ), removable AS (
            SELECT g.id, g.key, jsonb_agg(entry ORDER BY pos) AS entries
            FROM generated g CROSS JOIN LATERAL jsonb_array_elements(g.locks) WITH ORDINALITY a(entry,pos)
            WHERE entry->'benchmarkQuote'='true'::jsonb AND entry->>'name'='首尾分镜'
              AND EXISTS (SELECT FROM jsonb_array_elements(g.parts) p
                          WHERE p->>'id'=entry->>'segmentId' AND p->>'sectionId' IN ('opening','closing')
                            AND p->>'sourceKind' IN ('image','direction') AND coalesce(p->>'speech','')=''
                            AND coalesce(p->>'benchmarkBoundary','')='')
            GROUP BY g.id, g.key
        ), backup AS (
            INSERT INTO app_meta(key,value)
            SELECT 'review_direction_locks_v19:'||id,entries::text FROM removable
        )
        UPDATE app_meta m SET value=coalesce((
            SELECT jsonb_agg(entry ORDER BY pos) FROM jsonb_array_elements(m.value::jsonb) WITH ORDINALITY a(entry,pos)
            WHERE NOT EXISTS (SELECT FROM jsonb_array_elements(r.entries) removed WHERE removed=entry)
        ),'[]'::jsonb)::text
        FROM removable r WHERE m.key=r.key
    """)


def downgrade():
    op.execute("""
        WITH backup AS (
            DELETE FROM app_meta WHERE starts_with(key,'review_direction_locks_v19:')
            RETURNING substr(key,length('review_direction_locks_v19:')+1) AS sid,value::jsonb AS entries
        )
        UPDATE app_meta m SET value=(m.value::jsonb || coalesce((
            SELECT jsonb_agg(archived)
            FROM jsonb_array_elements(b.entries) archived
            WHERE NOT EXISTS (SELECT FROM jsonb_array_elements(m.value::jsonb) current_lock
                              WHERE current_lock->>'segmentId'=archived->>'segmentId')
        ),'[]'::jsonb))::text
        FROM backup b WHERE m.key='sentence_locks:'||b.sid
    """)
