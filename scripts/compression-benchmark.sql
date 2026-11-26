\set ON_ERROR_STOP on
\pset pager off
\timing on
\if :{?sample_limit}
\else
\set sample_limit 500000
\endif

SET statement_timeout = '120s';
SET lock_timeout = '5s';

\echo 'Live database version, size, hypertable settings, and chunk sizes'
SELECT version();
SELECT extversion FROM pg_extension WHERE extname = 'timescaledb';
SELECT pg_database_size(current_database()) AS database_bytes,
       pg_size_pretty(pg_database_size(current_database())) AS database_size;
SELECT * FROM timescaledb_information.hypertables
WHERE hypertable_schema = 'public' AND hypertable_name = 'metric_samples';
SELECT * FROM timescaledb_information.dimensions
WHERE hypertable_schema = 'public' AND hypertable_name = 'metric_samples';
SELECT * FROM hypertable_detailed_size('public.metric_samples');
SELECT * FROM chunks_detailed_size('public.metric_samples');
SELECT count(*) AS samples, min(ts) AS oldest, max(ts) AS newest,
       count(DISTINCT (service_id, metric_name, labels)) AS distinct_series
FROM public.metric_samples;
SELECT job_id, proc_name, schedule_interval, config
FROM timescaledb_information.jobs
WHERE hypertable_schema = 'public' AND hypertable_name = 'metric_samples';

\echo 'Benchmark: bounded snapshot, matching indexes/chunk interval, no live-table changes'
BEGIN ISOLATION LEVEL REPEATABLE READ;
SELECT 'promazeus_compression_bench_' || pg_backend_pid() AS benchmark_schema \gset
SELECT format('%I.metric_samples', :'benchmark_schema') AS benchmark_table \gset
SELECT time_interval::text AS chunk_interval
FROM timescaledb_information.dimensions
WHERE hypertable_schema = 'public' AND hypertable_name = 'metric_samples'
  AND column_name = 'ts' \gset
CREATE SCHEMA :"benchmark_schema";
CREATE TABLE :"benchmark_schema".metric_samples
  (LIKE public.metric_samples INCLUDING DEFAULTS INCLUDING INDEXES);
SELECT create_hypertable(:'benchmark_table', 'ts',
                        chunk_time_interval => :'chunk_interval'::interval,
                        create_default_indexes => false);
INSERT INTO :"benchmark_schema".metric_samples (ts, service_id, metric_name, labels, value)
SELECT ts, service_id, metric_name, labels, value
FROM public.metric_samples ORDER BY ts DESC LIMIT :sample_limit;
ANALYZE :"benchmark_schema".metric_samples;
SELECT count(*) AS copied_samples,
       COALESCE(sum(hashtextextended(jsonb_build_array(ts, service_id, metric_name, labels, value)::text, 0)::numeric), 0) AS fingerprint,
       count(*) > 0 AS has_samples
FROM :"benchmark_schema".metric_samples \gset
\if :has_samples
\else
\echo 'No samples to benchmark; rolling back.'
ROLLBACK;
\quit 1
\endif
SELECT :copied_samples::bigint AS copied_samples,
       min(ts) AS oldest, max(ts) AS newest,
       count(DISTINCT (service_id, metric_name, labels)) AS distinct_series
FROM :"benchmark_schema".metric_samples;
SELECT service_id AS benchmark_service FROM :"benchmark_schema".metric_samples
GROUP BY service_id ORDER BY count(*) DESC, service_id LIMIT 1 \gset

\echo 'Rowstore dashboard query: three warm-cache EXPLAIN ANALYZE runs'
SELECT format($query$
EXPLAIN (ANALYZE, BUFFERS)
SELECT date_trunc('minute', ts), metric_name, labels, avg(value)
FROM %s WHERE service_id = %L GROUP BY 1, metric_name, labels ORDER BY 1
$query$, :'benchmark_table', :benchmark_service)
FROM generate_series(1, 3) \gexec

ALTER TABLE :"benchmark_schema".metric_samples SET (
  timescaledb.compress,
  timescaledb.compress_segmentby = 'service_id,metric_name',
  timescaledb.compress_orderby = 'ts DESC'
);
\echo 'Compression timing: the following statement compresses every snapshot chunk'
SELECT count(compress_chunk(chunk)) AS compressed_chunks
FROM show_chunks(:'benchmark_table') AS chunk;
ANALYZE :"benchmark_schema".metric_samples;

\echo 'Chunk storage totals include heap, indexes and TOAST, not WAL or database catalogs'
SELECT :copied_samples::bigint AS samples,
       total_chunks, number_compressed_chunks,
       before_compression_total_bytes AS before_bytes,
       after_compression_total_bytes AS after_bytes,
       pg_size_pretty(before_compression_total_bytes) AS before_size,
       pg_size_pretty(after_compression_total_bytes) AS after_size,
       round(before_compression_total_bytes::numeric / NULLIF(after_compression_total_bytes, 0), 2) AS compression_ratio,
       round(100 * (1 - after_compression_total_bytes::numeric / NULLIF(before_compression_total_bytes, 0)), 2) AS saved_percent,
       round(before_compression_total_bytes::numeric / :copied_samples, 2) AS before_bytes_per_sample,
       round(after_compression_total_bytes::numeric / :copied_samples, 2) AS after_bytes_per_sample
FROM hypertable_compression_stats(:'benchmark_table');

SELECT count(*) = :copied_samples::bigint
       AND COALESCE(sum(hashtextextended(jsonb_build_array(ts, service_id, metric_name, labels, value)::text, 0)::numeric), 0) = :fingerprint::numeric
       AS snapshot_matches
FROM :"benchmark_schema".metric_samples \gset
\if :snapshot_matches
\echo 'Row count and order-independent data fingerprint match after compression.'
\else
\echo 'ERROR: snapshot verification failed; rolling back.'
ROLLBACK;
\quit 1
\endif

\echo 'Compressed dashboard query: three warm-cache EXPLAIN ANALYZE runs'
SELECT format($query$
EXPLAIN (ANALYZE, BUFFERS)
SELECT date_trunc('minute', ts), metric_name, labels, avg(value)
FROM %s WHERE service_id = %L GROUP BY 1, metric_name, labels ORDER BY 1
$query$, :'benchmark_table', :benchmark_service)
FROM generate_series(1, 3) \gexec

ROLLBACK;
\echo 'Benchmark rolled back. No benchmark tables or compression policies retained.'
