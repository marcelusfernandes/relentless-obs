-- Dashboard tables. Run in Metabase before and after a deploy or the one-time bootstrap.
-- Counts of these five relations must match; refresh_requests and ingest_runs are new and are not compared.
SELECT 'issues' AS rel, count(*) FROM issues
UNION ALL SELECT 'prs', count(*) FROM prs
UNION ALL SELECT 'runs', count(*) FROM runs
UNION ALL SELECT 'scores', count(*) FROM scores
UNION ALL SELECT 'traces', count(*) FROM traces
ORDER BY 1;
