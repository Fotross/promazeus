-- Source: migrations/007_load_test_results.sql
CREATE TABLE IF NOT EXISTS load_test_runs (
    run_id TEXT PRIMARY KEY,
    started_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ,
    hardware TEXT NOT NULL,
    stages TEXT NOT NULL,
    duration_seconds INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    result JSONB
);

CREATE TABLE IF NOT EXISTS load_test_stage_results (
    run_id TEXT NOT NULL REFERENCES load_test_runs(run_id) ON DELETE CASCADE,
    services INTEGER NOT NULL,
    interval_seconds INTEGER NOT NULL,
    expected_samples_per_second DOUBLE PRECISION NOT NULL,
    mean_samples_per_second DOUBLE PRECISION NOT NULL,
    chart_p95_ms DOUBLE PRECISION,
    chart_requests INTEGER NOT NULL,
    chart_errors INTEGER NOT NULL,
    max_scrape_errors INTEGER NOT NULL,
    PRIMARY KEY (run_id, services)
);

CREATE TABLE IF NOT EXISTS load_test_observations (
    ts TIMESTAMPTZ NOT NULL,
    run_id TEXT NOT NULL REFERENCES load_test_runs(run_id) ON DELETE CASCADE,
    services INTEGER NOT NULL,
    write_rate DOUBLE PRECISION NOT NULL,
    query_p95_ms DOUBLE PRECISION NOT NULL,
    scrape_errors INTEGER NOT NULL,
    query_errors INTEGER NOT NULL,
    cpu_percent DOUBLE PRECISION NOT NULL,
    memory_percent DOUBLE PRECISION NOT NULL
);

CREATE INDEX IF NOT EXISTS load_test_observations_run_time_idx
    ON load_test_observations (run_id, ts DESC);
CREATE INDEX IF NOT EXISTS load_test_stage_results_services_idx
    ON load_test_stage_results (services, run_id);

-- Source: migrations/008_chart_benchmark_results.sql
CREATE TABLE IF NOT EXISTS chart_benchmark_results (
    benchmark_id TEXT NOT NULL,
    service_id BIGINT NOT NULL REFERENCES services(id) ON DELETE CASCADE,
    query_name TEXT NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ NOT NULL,
    range_days INTEGER NOT NULL,
    scrape_interval_seconds INTEGER NOT NULL,
    metric_count INTEGER NOT NULL,
    sample_rows BIGINT NOT NULL,
    response_ms DOUBLE PRECISION NOT NULL,
    result_rows INTEGER NOT NULL,
    status TEXT NOT NULL,
    error TEXT,
    PRIMARY KEY (benchmark_id, service_id, query_name)
);

CREATE INDEX IF NOT EXISTS chart_benchmark_results_finished_idx
    ON chart_benchmark_results (finished_at DESC, benchmark_id);

