"""Trim heavy analysis blobs from the stored research overview projection."""

from alembic import op


revision = "0023_overview_trim"
down_revision = "0022_single_workflow"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""
        CREATE OR REPLACE FUNCTION research_overview_v1(payload jsonb) RETURNS jsonb
        LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE SET search_path = pg_catalog AS $overview$
        WITH fields AS (
            SELECT payload->'discovery' AS discovery,
                   payload#>'{sourceReports,discovery}' AS report,
                   coalesce(jsonb_array_length(nullif(payload->'buyin', 'null'::jsonb)), 0) AS gmv_count,
                   coalesce(jsonb_array_length(nullif(payload->'settlement', 'null'::jsonb)), 0) AS settlement_count,
                   coalesce(nullif(payload->'acceptedIds', 'null'::jsonb), '[]'::jsonb) AS accepted,
                   coalesce((payload->>'reviewed')::boolean, false) AS reviewed
            WHERE payload->>'deletedAt' IS NULL
        ), counts AS (
            SELECT fields.*,
                   CASE WHEN discovery ? 'balancedReady' THEN
                     ARRAY[(discovery->>'highLikes')::bigint,
                           jsonb_array_length(nullif(discovery->'sample', 'null'::jsonb))::bigint]
                   ELSE (
                     SELECT ARRAY[high_likes,
                              least(high_likes, ((payload->>'sampleSize')::int + 1) / 2)
                              + least(ordinary, (payload->>'sampleSize')::int / 2)]
                     FROM (
                         SELECT count(*) FILTER (WHERE (v->>'likes')::bigint >= 5000) AS high_likes,
                                count(*) FILTER (WHERE (v->>'likes')::bigint < 5000) AS ordinary
                         FROM jsonb_array_elements(nullif(payload->'discoveryPool', 'null'::jsonb)) v
                     ) AS legacy
                   ) END AS sample_counts
            FROM fields
        )
        SELECT jsonb_build_object(
            'task', payload - ARRAY['discoveryPool', 'discovery', 'buyin', 'settlement', 'points', 'benchmarks',
                                    'removedIds', 'acceptedIds', 'lastImport', 'generation', 'sourceReports',
                                    'creationInputHash', 'settlementAnalysis', 'settlementPreview', 'scriptCandidateBatch',
                                    'analysisVideos', 'analysisIndependentTotal']::text[],
            'progress', jsonb_build_object(
                'sales', false,
                'partial_ranked', false,
                'discovery', coalesce(jsonb_array_length(nullif(payload->'discoveryPool', 'null'::jsonb)), 0) > 0
                    OR coalesce((discovery->>'total')::int, 0) > 0
                    OR coalesce(jsonb_array_length(nullif(report->'leads', 'null'::jsonb)), 0) > 0
                    OR (coalesce(nullif(report->>'successfulSourceUrl', ''), nullif(report->>'sourceUrl', '')) IS NOT NULL
                        AND (coalesce((report->>'searchSucceeded')::boolean, false)
                             OR coalesce(report->>'importedAt', '') <> ''
                             OR (NOT coalesce(report ? 'searchSucceeded', false)
                                 AND coalesce(report->>'collectedAt', '') <> ''
                                 AND coalesce(report->'warnings' = '[]'::jsonb, false))))
                    OR (coalesce(payload#>>'{lastImport,stage}', '') = 'discovery'
                        AND coalesce((payload#>>'{lastImport,received}')::int, 0) > 0)
                    OR greatest(gmv_count, settlement_count) > 0
                    OR coalesce(jsonb_array_length(nullif(payload->'points', 'null'::jsonb)), 0) > 0,
                'buyin', greatest(gmv_count, settlement_count),
                'points', coalesce(jsonb_array_length(nullif(payload->'points', 'null'::jsonb)), 0) > 0,
                'category', btrim(coalesce(payload->>'category', '')) <> '',
                'reviewed', reviewed AND jsonb_array_length(accepted) > 0,
                'generated', jsonb_array_length(accepted) > 0 AND
                    CASE WHEN payload ? 'scriptResults' THEN
                        jsonb_path_query_array(payload,
                            '$.scriptResults[*] ? (@.scriptId.type() == "string" && @.scriptId != "").benchmarkId') @> accepted
                    ELSE coalesce(payload->>'scriptId', '') <> '' END
            ),
            'metrics', jsonb_build_object(
                'videos', (discovery->>'total')::int,
                'formats', coalesce(nullif(discovery->'counts', 'null'::jsonb), '{}'::jsonb),
                'highLikes', sample_counts[1], 'sampled', sample_counts[2],
                'accepted', jsonb_array_length(accepted), 'reviewed', reviewed
            )
        ) FROM counts;
        $overview$
    """)
    # Recompute the stored generated column for every live task.
    op.execute("UPDATE product_research SET payload = payload WHERE payload->>'deletedAt' IS NULL")


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""
        CREATE OR REPLACE FUNCTION research_overview_v1(payload jsonb) RETURNS jsonb
        LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE SET search_path = pg_catalog AS $overview$
        WITH fields AS (
            SELECT payload->'discovery' AS discovery,
                   payload#>'{sourceReports,discovery}' AS report,
                   coalesce(jsonb_array_length(nullif(payload->'buyin', 'null'::jsonb)), 0) AS gmv_count,
                   coalesce(jsonb_array_length(nullif(payload->'settlement', 'null'::jsonb)), 0) AS settlement_count,
                   coalesce(nullif(payload->'acceptedIds', 'null'::jsonb), '[]'::jsonb) AS accepted,
                   coalesce((payload->>'reviewed')::boolean, false) AS reviewed
            WHERE payload->>'deletedAt' IS NULL
        ), counts AS (
            SELECT fields.*,
                   CASE WHEN discovery ? 'balancedReady' THEN
                     ARRAY[(discovery->>'highLikes')::bigint,
                           jsonb_array_length(nullif(discovery->'sample', 'null'::jsonb))::bigint]
                   ELSE (
                     SELECT ARRAY[high_likes,
                              least(high_likes, ((payload->>'sampleSize')::int + 1) / 2)
                              + least(ordinary, (payload->>'sampleSize')::int / 2)]
                     FROM (
                         SELECT count(*) FILTER (WHERE (v->>'likes')::bigint >= 5000) AS high_likes,
                                count(*) FILTER (WHERE (v->>'likes')::bigint < 5000) AS ordinary
                         FROM jsonb_array_elements(nullif(payload->'discoveryPool', 'null'::jsonb)) v
                     ) AS legacy
                   ) END AS sample_counts
            FROM fields
        )
        SELECT jsonb_build_object(
            'task', payload - ARRAY['discoveryPool', 'discovery', 'buyin', 'settlement', 'points', 'benchmarks',
                                    'removedIds', 'acceptedIds', 'lastImport', 'generation', 'sourceReports',
                                    'creationInputHash']::text[],
            'progress', jsonb_build_object(
                'sales', false,
                'partial_ranked', false,
                'discovery', coalesce(jsonb_array_length(nullif(payload->'discoveryPool', 'null'::jsonb)), 0) > 0
                    OR coalesce((discovery->>'total')::int, 0) > 0
                    OR coalesce(jsonb_array_length(nullif(report->'leads', 'null'::jsonb)), 0) > 0
                    OR (coalesce(nullif(report->>'successfulSourceUrl', ''), nullif(report->>'sourceUrl', '')) IS NOT NULL
                        AND (coalesce((report->>'searchSucceeded')::boolean, false)
                             OR coalesce(report->>'importedAt', '') <> ''
                             OR (NOT coalesce(report ? 'searchSucceeded', false)
                                 AND coalesce(report->>'collectedAt', '') <> ''
                                 AND coalesce(report->'warnings' = '[]'::jsonb, false))))
                    OR (coalesce(payload#>>'{lastImport,stage}', '') = 'discovery'
                        AND coalesce((payload#>>'{lastImport,received}')::int, 0) > 0)
                    OR greatest(gmv_count, settlement_count) > 0
                    OR coalesce(jsonb_array_length(nullif(payload->'points', 'null'::jsonb)), 0) > 0,
                'buyin', greatest(gmv_count, settlement_count),
                'points', coalesce(jsonb_array_length(nullif(payload->'points', 'null'::jsonb)), 0) > 0,
                'category', btrim(coalesce(payload->>'category', '')) <> '',
                'reviewed', reviewed AND jsonb_array_length(accepted) > 0,
                'generated', jsonb_array_length(accepted) > 0 AND
                    CASE WHEN payload ? 'scriptResults' THEN
                        jsonb_path_query_array(payload,
                            '$.scriptResults[*] ? (@.scriptId.type() == "string" && @.scriptId != "").benchmarkId') @> accepted
                    ELSE coalesce(payload->>'scriptId', '') <> '' END
            ),
            'metrics', jsonb_build_object(
                'videos', (discovery->>'total')::int,
                'formats', coalesce(nullif(discovery->'counts', 'null'::jsonb), '{}'::jsonb),
                'highLikes', sample_counts[1], 'sampled', sample_counts[2],
                'accepted', jsonb_array_length(accepted), 'reviewed', reviewed
            )
        ) FROM counts;
        $overview$
    """)
    op.execute("UPDATE product_research SET payload = payload WHERE payload->>'deletedAt' IS NULL")
