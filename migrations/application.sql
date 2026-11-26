-- Source: migrations/001_init.sql
CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE IF NOT EXISTS services (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    target_url TEXT NOT NULL,
    scrape_interval_seconds INTEGER NOT NULL DEFAULT 15 CHECK (scrape_interval_seconds BETWEEN 1 AND 3600),
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    last_scrape_at TIMESTAMPTZ,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS metric_samples (
    ts TIMESTAMPTZ NOT NULL,
    service_id BIGINT NOT NULL REFERENCES services(id) ON DELETE CASCADE,
    metric_name VARCHAR(70) NOT NULL,
    labels JSONB NOT NULL DEFAULT '{}'::jsonb,
    value DOUBLE PRECISION NOT NULL
);

SELECT create_hypertable('metric_samples', 'ts', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS metric_samples_service_metric_ts_idx ON metric_samples (service_id, metric_name, ts DESC);

-- Source: migrations/002_allow_one_second_interval.sql
BEGIN;

ALTER TABLE services DROP CONSTRAINT IF EXISTS services_scrape_interval_seconds_check;
ALTER TABLE services ADD CONSTRAINT services_scrape_interval_seconds_check
    CHECK (scrape_interval_seconds BETWEEN 1 AND 3600);

COMMIT;

-- Source: migrations/003_metric_rollups.sql
CREATE TABLE IF NOT EXISTS metric_samples_rollup (
    bucket_start TIMESTAMPTZ NOT NULL,
    service_id BIGINT NOT NULL REFERENCES services(id) ON DELETE CASCADE,
    metric_name VARCHAR(70) NOT NULL,
    labels JSONB NOT NULL DEFAULT '{}'::jsonb,
    min_value DOUBLE PRECISION NOT NULL,
    max_value DOUBLE PRECISION NOT NULL,
    avg_value DOUBLE PRECISION NOT NULL,
    sample_count BIGINT NOT NULL,
    PRIMARY KEY (bucket_start, service_id, metric_name, labels)
);

SELECT create_hypertable('metric_samples_rollup', 'bucket_start', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS metric_samples_rollup_service_metric_bucket_idx
    ON metric_samples_rollup (service_id, metric_name, bucket_start DESC);

-- Source: migrations/004_metric_samples_view.sql
DO $migration$
DECLARE
    metric_name_type TEXT;
BEGIN
    SELECT format_type(atttypid, atttypmod)
    INTO metric_name_type
    FROM pg_attribute
    WHERE attrelid = to_regclass('metric_samples_integrated')
      AND attname = 'metric_name'
      AND NOT attisdropped;

    EXECUTE format($view$
CREATE OR REPLACE VIEW metric_samples_integrated AS
SELECT
    ts,
    service_id,
    CAST(metric_name AS %1$s) AS metric_name,
    labels,
    value,
    value AS min_value,
    value AS max_value,
    1::BIGINT AS sample_count,
    FALSE AS is_rollup
FROM metric_samples
UNION ALL
SELECT
    bucket_start AS ts,
    service_id,
    CAST(metric_name AS %1$s) AS metric_name,
    labels,
    avg_value AS value,
    min_value,
    max_value,
    sample_count,
    TRUE AS is_rollup
FROM metric_samples_rollup
$view$, COALESCE(metric_name_type, 'text'));
END;
$migration$;

-- Source: migrations/005_materialized_metric_samples.sql
ALTER TABLE metric_samples
    ADD COLUMN IF NOT EXISTS sample_kind TEXT NOT NULL DEFAULT 'raw',
    ADD COLUMN IF NOT EXISTS resolution_seconds INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS sample_count BIGINT NOT NULL DEFAULT 1;

ALTER TABLE metric_samples
    DROP CONSTRAINT IF EXISTS metric_samples_sample_kind_check;

ALTER TABLE metric_samples
    ADD CONSTRAINT metric_samples_sample_kind_check
    CHECK (sample_kind IN ('raw', 'aggregate'));

CREATE INDEX IF NOT EXISTS metric_samples_service_time_kind_idx
    ON metric_samples (service_id, ts DESC, sample_kind);

INSERT INTO metric_samples
    (ts, service_id, metric_name, labels, value, sample_kind, resolution_seconds, sample_count)
SELECT r.bucket_start, r.service_id, r.metric_name, r.labels, r.avg_value,
       'aggregate',
       EXTRACT(EPOCH FROM COALESCE(
           (SELECT time_interval
            FROM timescaledb_information.dimensions
            WHERE hypertable_schema = 'public'
              AND hypertable_name = 'metric_samples_rollup'
              AND column_name = 'bucket_start'),
           INTERVAL '30 seconds'))::INTEGER,
       r.sample_count
FROM metric_samples_rollup r
WHERE NOT EXISTS (
    SELECT 1
    FROM metric_samples m
    WHERE m.ts = r.bucket_start
      AND m.service_id = r.service_id
      AND m.metric_name = r.metric_name
      AND m.labels = r.labels
      AND m.sample_kind = 'aggregate'
);

-- Source: migrations/006_integrated_view_raw_filter.sql
CREATE UNIQUE INDEX IF NOT EXISTS metric_samples_aggregate_identity_idx
    ON metric_samples (ts, service_id, metric_name, labels)
    WHERE sample_kind = 'aggregate';

DO $migration$
DECLARE
    metric_name_type TEXT;
BEGIN
    SELECT format_type(atttypid, atttypmod)
    INTO metric_name_type
    FROM pg_attribute
    WHERE attrelid = to_regclass('metric_samples_integrated')
      AND attname = 'metric_name'
      AND NOT attisdropped;

    EXECUTE format($view$
CREATE OR REPLACE VIEW metric_samples_integrated AS
SELECT
    ts,
    service_id,
    CAST(metric_name AS %1$s) AS metric_name,
    labels,
    value,
    value AS min_value,
    value AS max_value,
    sample_count,
    FALSE AS is_rollup
FROM metric_samples
WHERE sample_kind = 'raw'
UNION ALL
SELECT
    m.ts,
    m.service_id,
    CAST(m.metric_name AS %1$s) AS metric_name,
    m.labels,
    m.value,
    COALESCE(r.min_value, m.value) AS min_value,
    COALESCE(r.max_value, m.value) AS max_value,
    m.sample_count,
    TRUE AS is_rollup
FROM metric_samples m
LEFT JOIN metric_samples_rollup r
    ON r.bucket_start = m.ts
   AND r.service_id = m.service_id
   AND r.metric_name = m.metric_name
   AND r.labels = m.labels
WHERE m.sample_kind = 'aggregate'
$view$, COALESCE(metric_name_type, 'text'));
END;
$migration$;

-- Source: migrations/009_hierarchical_metric_rollups.sql
CREATE MATERIALIZED VIEW IF NOT EXISTS metric_samples_5m
WITH (timescaledb.continuous) AS
SELECT
    time_bucket(INTERVAL '5 minutes', ts) AS bucket_start,
    service_id,
    metric_name,
    labels,
    min(value) AS min_value,
    max(value) AS max_value,
    sum(value * sample_count) / NULLIF(sum(sample_count), 0) AS avg_value,
    sum(sample_count)::BIGINT AS sample_count
FROM metric_samples
WHERE sample_kind = 'raw'
GROUP BY 1, service_id, metric_name, labels
WITH NO DATA;

CREATE MATERIALIZED VIEW IF NOT EXISTS metric_samples_1h
WITH (timescaledb.continuous) AS
SELECT
    time_bucket(INTERVAL '1 hour', ts) AS bucket_start,
    service_id,
    metric_name,
    labels,
    min(value) AS min_value,
    max(value) AS max_value,
    sum(value * sample_count) / NULLIF(sum(sample_count), 0) AS avg_value,
    sum(sample_count)::BIGINT AS sample_count
FROM metric_samples
WHERE sample_kind = 'raw'
GROUP BY 1, service_id, metric_name, labels
WITH NO DATA;

CREATE MATERIALIZED VIEW IF NOT EXISTS metric_samples_1d
WITH (timescaledb.continuous) AS
SELECT
    time_bucket(INTERVAL '1 day', ts) AS bucket_start,
    service_id,
    metric_name,
    labels,
    min(value) AS min_value,
    max(value) AS max_value,
    sum(value * sample_count) / NULLIF(sum(sample_count), 0) AS avg_value,
    sum(sample_count)::BIGINT AS sample_count
FROM metric_samples
WHERE sample_kind = 'raw'
GROUP BY 1, service_id, metric_name, labels
WITH NO DATA;

SELECT add_continuous_aggregate_policy('metric_samples_5m',
    start_offset => INTERVAL '2 days', end_offset => INTERVAL '30 seconds',
    schedule_interval => INTERVAL '1 minute', if_not_exists => TRUE);
SELECT add_continuous_aggregate_policy('metric_samples_1h',
    start_offset => INTERVAL '14 days', end_offset => INTERVAL '5 minutes',
    schedule_interval => INTERVAL '5 minutes', if_not_exists => TRUE);
SELECT add_continuous_aggregate_policy('metric_samples_1d',
    start_offset => INTERVAL '7 days', end_offset => INTERVAL '1 hour',
    schedule_interval => INTERVAL '1 hour', if_not_exists => TRUE);

CREATE OR REPLACE FUNCTION metric_samples_range(
    range_start TIMESTAMPTZ,
    range_end TIMESTAMPTZ,
    requested_service_id BIGINT
)
RETURNS TABLE (
    ts TIMESTAMPTZ,
    service_id BIGINT,
    metric_name TEXT,
    labels JSONB,
    value DOUBLE PRECISION,
    sample_count BIGINT
)
LANGUAGE plpgsql
STABLE
AS $function$
BEGIN
    IF range_end - range_start <= INTERVAL '6 hours' THEN
        RETURN QUERY
        SELECT m.ts, m.service_id, CAST(m.metric_name AS TEXT), m.labels, m.value, m.sample_count
        FROM metric_samples m
        WHERE m.ts >= range_start AND m.ts <= range_end
          AND m.sample_kind = 'raw'
          AND m.service_id = requested_service_id;
    ELSIF range_end - range_start <= INTERVAL '7 days' THEN
        RETURN QUERY
        SELECT r.bucket_start, r.service_id, CAST(r.metric_name AS TEXT), r.labels, r.avg_value, r.sample_count
        FROM metric_samples_5m r
        WHERE r.bucket_start >= range_start AND r.bucket_start <= range_end
          AND r.service_id = requested_service_id;
    ELSIF range_end - range_start <= INTERVAL '90 days' THEN
        RETURN QUERY
        SELECT r.bucket_start, r.service_id, CAST(r.metric_name AS TEXT), r.labels, r.avg_value, r.sample_count
        FROM metric_samples_1h r
        WHERE r.bucket_start >= range_start AND r.bucket_start <= range_end
          AND r.service_id = requested_service_id;
    ELSE
        RETURN QUERY
        SELECT r.bucket_start, r.service_id, CAST(r.metric_name AS TEXT), r.labels, r.avg_value, r.sample_count
        FROM metric_samples_1d r
        WHERE r.bucket_start >= range_start AND r.bucket_start <= range_end
          AND r.service_id = requested_service_id;
    END IF;
END
$function$;

CREATE OR REPLACE FUNCTION metric_samples_statistics_range(
    range_start TIMESTAMPTZ,
    range_end TIMESTAMPTZ,
    requested_service_id BIGINT
)
RETURNS TABLE (
    bucket_start TIMESTAMPTZ,
    service_id BIGINT,
    metric_name TEXT,
    labels JSONB,
    min_value DOUBLE PRECISION,
    max_value DOUBLE PRECISION,
    avg_value DOUBLE PRECISION,
    sample_count BIGINT
)
LANGUAGE plpgsql
STABLE
AS $function$
BEGIN
    IF range_end - range_start <= INTERVAL '6 hours' THEN
        RETURN QUERY
        SELECT m.ts, m.service_id, CAST(m.metric_name AS TEXT), m.labels, m.value, m.value, m.value, m.sample_count
        FROM metric_samples m
        WHERE m.ts >= range_start AND m.ts <= range_end
          AND m.sample_kind = 'raw'
          AND m.service_id = requested_service_id;
    ELSIF range_end - range_start <= INTERVAL '7 days' THEN
        RETURN QUERY SELECT r.bucket_start, r.service_id, CAST(r.metric_name AS TEXT), r.labels,
            r.min_value, r.max_value, r.avg_value, r.sample_count
        FROM metric_samples_5m r
        WHERE r.bucket_start >= range_start AND r.bucket_start <= range_end
          AND r.service_id = requested_service_id;
    ELSIF range_end - range_start <= INTERVAL '90 days' THEN
        RETURN QUERY SELECT r.bucket_start, r.service_id, CAST(r.metric_name AS TEXT), r.labels,
            r.min_value, r.max_value, r.avg_value, r.sample_count
        FROM metric_samples_1h r
        WHERE r.bucket_start >= range_start AND r.bucket_start <= range_end
          AND r.service_id = requested_service_id;
    ELSE
        RETURN QUERY SELECT r.bucket_start, r.service_id, CAST(r.metric_name AS TEXT), r.labels,
            r.min_value, r.max_value, r.avg_value, r.sample_count
        FROM metric_samples_1d r
        WHERE r.bucket_start >= range_start AND r.bucket_start <= range_end
          AND r.service_id = requested_service_id;
    END IF;
END
$function$;

-- Source: migrations/010_metric_name_limit.sql
DO $migration$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'metric_samples'::regclass
          AND conname = 'metric_samples_metric_name_length_check'
    ) THEN
        ALTER TABLE metric_samples
            ADD CONSTRAINT metric_samples_metric_name_length_check
            CHECK (char_length(metric_name) <= 70) NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'metric_samples_rollup'::regclass
          AND conname = 'metric_samples_rollup_metric_name_length_check'
    ) THEN
        ALTER TABLE metric_samples_rollup
            ADD CONSTRAINT metric_samples_rollup_metric_name_length_check
            CHECK (char_length(metric_name) <= 70) NOT VALID;
    END IF;
END
$migration$;
