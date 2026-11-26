# Promazeus

Promazeus is a small Prometheus-style metrics scraper backed by TimescaleDB, with Grafana for visualization.

See [`docs/architecture.md`](docs/architecture.md) for the complete project flow, storage model, scraper lifecycle, Grafana query routing, test flows, design decisions, and operational limitations.

For the concise challenge response, see [`docs/solution.md`](docs/solution.md). Operational procedures are in [`docs/operations.md`](docs/operations.md), and architecture decisions are indexed in [`docs/adr/README.md`](docs/adr/README.md).

## Run

```bash
bash scripts/start-stack.sh
```

This startup path compiles the Go binaries locally and builds the scratch runtime image, so it does not pull `golang:1.23` from Docker Hub. Use it when Docker Hub returns `403 Forbidden` while resolving the builder image. It requires Docker and Go; TimescaleDB and Grafana images still need to be available locally or accessible from their registries.

Download the external runtime images once on a machine with registry access:

```bash
bash scripts/pull-images.sh
```

After that, `scripts/start-stack.sh` uses `docker compose --pull never` and reuses the local TimescaleDB and Grafana images. `pull_policy: missing` also prevents unnecessary pulls during normal Compose startup; `pull_policy: never` is used for the locally built Promazeus image.

Open:

- Promazeus UI: `http://localhost:8080`
- Grafana: `http://localhost:3000` (`admin` / `admin`)
- TimescaleDB: `localhost:5432` (`promazeus` / `promazeus`)

Add a service in the UI by providing its name and a URL that exposes Prometheus text-format metrics, such as `http://host.docker.internal:9100/metrics` when the target runs on the host. Promazeus scrapes it at the configured interval and stores each sample in the `metric_samples` TimescaleDB hypertable.

Scrape intervals accept whole seconds from **1 to 3600**. The default remains **15 seconds**.

Each scraper gets a random startup delay from zero up to its configured interval. This startup jitter spreads services registered or restarted together across the interval and avoids a scrape thundering herd. The configured interval remains the fixed period between subsequent scrapes.

Database writes are batched per scrape: each parameterized multi-row INSERT contains up to **1,000 samples**, rather than issuing an INSERT for every sample. All batches and the service's scrape-status update share one transaction and timestamp; a failed batch or status update rolls back the entire scrape. Writes remain synchronous in the service's scraper goroutine, with no cross-service queue or delayed background buffer.

The app also runs a background compactor. The application defaults are to group samples older than **12 hours** into **30-second** buckets containing minimum, maximum, average, and sample count, then delete the raw rows in the same transaction. The Compose development stack overrides this with `COMPACTION_AFTER=1h`, `COMPACTION_BUCKET=30s`, and `COMPACTION_INTERVAL=1m`. Compaction uses a PostgreSQL advisory lock to prevent overlap and processes eligible history atomically. Configure it with `COMPACTION_ENABLED`, `COMPACTION_AFTER`, `COMPACTION_BUCKET`, and `COMPACTION_INTERVAL`; durations use Go syntax such as `12h`, `30s`, and `5m`. Set `COMPACTION_ENABLED=false` to retain raw samples.

The application schema is consolidated in `migrations/application.sql`. Apply it to an existing database with:

```bash
docker compose exec -T timescaledb psql -U promazeus -d promazeus -v ON_ERROR_STOP=1 < migrations/application.sql
```

Test-only result tables are consolidated in `migrations/tests.sql`; load and benchmark scripts apply them automatically. To create them manually:

```bash
docker compose exec -T timescaledb psql -U promazeus -d promazeus -v ON_ERROR_STOP=1 < migrations/tests.sql
```

The compactor is intentionally a downsampler, not Prometheus TSDB block compaction: Prometheus compacts encoded blocks but does not normally replace individual samples with min/max/average rollups in its local storage. This design preserves exact recent data while bounding long-term row growth; rollups are lossy for queries that need every original sample.

Grafana's main chart calls the range router `metric_samples_range`, which selects raw samples or the appropriate five-minute, hourly, or daily aggregate before applying the final display grouping. Raw rows have `sample_kind = 'raw'`, `sample_count = 1`; compacted rows have `sample_kind = 'aggregate'`, `resolution_seconds` set to the bucket size, and `sample_count` equal to the number of original samples. The chart uses a weighted average (`SUM(value * sample_count) / SUM(sample_count)`) so an aggregate bucket is not incorrectly weighted like one raw sample. `metric_samples_integrated` remains available for compatibility and for queries that need min/max metadata; `metric_samples_rollup` remains the detailed statistics table.

The range router currently uses raw samples through **6 hours**, five-minute aggregates through **7 days**, hourly aggregates through **90 days**, and daily aggregates beyond **90 days**. Because the Compose example deletes raw samples after **1 hour**, it is a development configuration for exercising compaction, not a complete production retention policy: a range that spans older-than-one-hour data and still routes to raw can be incomplete. For a reliable deployment, align `COMPACTION_AFTER` with the raw-query boundary or add a 30-second-rollup fallback, and monitor continuous-aggregate refresh lag before treating historical charts as complete. Aggregated history is intentionally lossy.

### Grafana dashboards

- **Promazeus Metrics Overview** (`/d/promazeus`): uses the range router to read the bounded-resolution source for the selected time range, preserving label-separated series and weighting raw and aggregate samples by `sample_count`. Time buckets adapt to the selected range with a 30-second minimum and a 1,000-point target. Increase the minimum interval if you configure a larger compaction bucket; finer display intervals cannot restore discarded raw samples.
- **Promazeus Rollup Statistics** (`/d/promazeus-stats`): reads only `metric_samples_rollup`. It shows historical minimum/weighted average/maximum, original sample counts, original samples per stored rollup row, and a per-series summary. Row reduction is not a disk compression ratio. This dashboard deliberately excludes recent uncompacted data; select a range containing compacted history. Its default is the last 24 hours.
- **Promazeus Load Test Results** (`/d/promazeus-load`): still reads `load_test_observations`; its schema is unchanged. Run a load test first to create/populate that table. Load-test chart queries and throughput accounting now use sample weights so compaction does not appear as lost ingestion.

The overview and statistics dashboards link to each other while preserving the selected service and time range. File provisioning checks for dashboard changes every 30 seconds; restart only Grafana if needed with `docker compose restart grafana`. No dashboard query needs the compatibility view. Existing databases should replay the idempotent `migrations/application.sql`; aggregate min/max values come from a left join to rollup statistics, with a value fallback if the statistics row is missing.

All three dashboards include a **Query interval** selector with `auto` and fixed intervals from `1s` to `1d` (default `30s`). It controls chart grouping, not scrape frequency, dashboard refresh, or the stored compaction resolution. Metrics charts retain sample-weighted averages; the statistics summary table still covers the entire selected time range. Load-test charts show averages of observation snapshots per interval and run, except errors, which show maximum observed counts. Averaging latency observations does not calculate a new p95 over the combined interval. Selecting `1s` cannot restore raw detail already compacted into larger buckets. Dashboard links preserve the interval selection. Use `python3 scripts/check_dashboards.py --interval 1s` to check metric queries at a particular interval against the live stack.

The consolidated application file includes the one-second interval change and is safe to replay on existing volumes:

```bash
docker compose exec -T timescaledb psql -U promazeus -d promazeus -v ON_ERROR_STOP=1 < migrations/application.sql
```

The Grafana datasource and the `Promazeus Metrics Overview` dashboard are provisioned automatically. Select a registered service in the dashboard and adjust the time range to explore its metrics.

## Persistent Demo Metrics

To recreate only this project's containers, apply migrations, and register the demo automatically while preserving stored data:

```bash
bash scripts/start-demo.sh
```

This helper requires a running Docker daemon, Go, and Python 3. It calls `scripts/start-stack.sh`, cross-compiles locally, and builds a minimal runtime image without pulling a Go builder image. TimescaleDB and Grafana images must already be cached or accessible from the registry. It does not remove Docker volumes or touch other projects. The final verification checks that all seven metrics are available through Grafana and the sample count keeps increasing.

Compose includes a `demo-metrics` service that continuously exposes seven changing simulated sensor percentages at `http://localhost:9100/metrics`. These values are for demonstration, not real hardware readings. The demo container restarts unless explicitly stopped.

Register it in the UI using the name `demo-sensors`, target URL `http://demo-metrics:9100/metrics`, and interval `1` second. For example:

```bash
curl -X POST http://localhost:8080/api/services \
  -H 'Content-Type: application/json' \
  -d '{"name":"demo-sensors","target_url":"http://demo-metrics:9100/metrics","interval_seconds":1}'
```

Registration is persisted in TimescaleDB; Promazeus resumes scraping registered services after restart. Select `demo-sensors` in Grafana's metrics dashboard to see live sensor data. The service stays running independently of the terminal or load-test scripts. Register it only once; duplicate names are rejected.

## Project layout

- `cmd/promazeus`: HTTP API, scraper scheduler, and embedded management UI
- `internal/metrics`: Prometheus text-format parser
- `internal/store`: PostgreSQL/TimescaleDB persistence
- `migrations`: database schema and hypertable setup
- `grafana`: datasource and dashboard provisioning
- `docker-compose.yml`: application, TimescaleDB, and Grafana services

## API

- `GET /api/services` lists registered services.
- `POST /api/services` registers `{ "name": "...", "target_url": "...", "interval_seconds": 15 }`.
- `DELETE /api/services/:id` removes a service and its samples.
- `GET /healthz` checks database connectivity.

## Testing

```bash
go test ./...
python3 -m unittest discover -s scripts -p 'test_*.py' -v
python3 scripts/smoke.py
```

Dashboard regression tests use in-memory SQLite fixtures with Grafana time macros and PostgreSQL casts adapted for SQLite. They check the dashboard SQL's weighted arithmetic, extrema, counts, service/label separation, mixed raw/aggregate buckets, empty results, and compatibility-view behavior. They do not replace PostgreSQL/Grafana execution tests.

View migrations `004` and `006` preserve the existing `metric_name` column type (including any varchar length) rather than inferring a different type from the source tables. New views use `text`. If startup previously failed with a view-column type mismatch, rerun `bash scripts/start-stack.sh`; there is no need to drop the view or remove database volumes.

To test repeated view migrations against PostgreSQL, including existing varchar columns and dependent views, run the following with TimescaleDB running. The test uses an isolated schema inside rolled-back transactions:

```bash
RUN_POSTGRES_TESTS=1 PSQL='docker compose exec -T timescaledb psql -U promazeus -d promazeus' python3 -m unittest discover -s scripts -p 'test_view_migrations.py' -v
```

To verify every provisioned metric-dashboard query against the running Grafana/TimescaleDB stack without modifying data:

```bash
python3 scripts/check_dashboards.py
python3 scripts/check_dashboards.py --service-id 1 --hours 24
```

Run the reproducible one-second-cadence load test with `python3 -u scripts/load.py --stages 10,50,100,250 --duration 30`. Use `--scrape-interval N` to test another cadence. Results are stored in `load_test_runs`, `load_test_stage_results`, and `load_test_observations`, and appear in the `Promazeus Load Test Results` dashboard. The dashboard provides a **Load test run** selector, write-rate, chart-latency, resource, error, and persisted stage-summary panels. JSON/CSV copies are also written under `docs/load-results/<run-id>/`.

Run the one-year chart benchmark with `python3 scripts/one_year_chart_test.py --yes`. It seeds three disabled services with one year of one-second samples for all seven sensors (about 662,256,000 rows), measures the Grafana overview query for each service, and stores timings in `chart_benchmark_results`. The script requires `--yes` because this is a very large insert; use `--days 1` for a rehearsal and `--cleanup` to remove benchmark services and cascaded samples afterward. Response times appear in the load-test dashboard's **One-year Grafana chart response time** table.

Long-range charts use Prometheus-style precomputed resolutions: raw samples up to 6 hours, 5-minute data up to 7 days, hourly data up to 90 days, and daily data beyond 90 days. Timescale continuous-aggregate policies refresh recent windows automatically; the benchmark explicitly refreshes its historical range before measuring. Use `--skip-refresh` only when the rollups have already been refreshed. Keep the compaction cutover aligned with the raw-query boundary, or use a rollup fallback for the portion that is older than the raw retention window.

The new `Promazeus Metric Resolutions` dashboard (`/d/promazeus-resolution`) exposes the daily, hourly, and five-minute layers directly and shows rows stored per resolution. The Metrics Overview and Rollup Statistics dashboards link to it.

Metric names are limited to 70 characters for validation. The fresh schema uses `VARCHAR(70)`; existing hypertables receive a non-blocking `NOT VALID` check constraint through the idempotent `migrations/application.sql`, avoiding a full table rewrite. PostgreSQL stores short `TEXT` and `VARCHAR(n)` values using the same variable-length representation, so this limit protects data quality but is not a storage optimization. Actual storage reduction would require dictionary-encoding metric names.

The checker defaults to `demo-sensors` if registered, otherwise the first service. It fails on stale provisioned SQL or query errors and reports result counts for all overview/statistics panels. Empty statistics are valid before eligible data has been compacted. Connection settings use the same `APP_URL`, `GRAFANA_URL`, and `GRAFANA_CREDENTIALS` variables as the smoke test.

Run the smoke test after starting Docker Compose. It requires Python 3 and no extra packages. It temporarily exposes seven gauge metrics on the host, registers a service, verifies repeated scraping and exact stored values through Grafana's datasource API, executes the dashboard query, and deletes its test service and samples afterward. Docker must be able to reach the host at `host.docker.internal`; override `TARGET_HOST` if your environment uses another address.

Run the full compaction end-to-end suite with:

```bash
python3 -u scripts/compaction_e2e.py
```

It requires Docker, Go, Python 3, and cached TimescaleDB/Grafana images. It builds the current Go source locally and creates an isolated Compose project with its own database volume and dynamically allocated localhost ports. The worker retains the `12h` age and `30s` bucket settings but runs every second. The suite checks real scraping, exact historical aggregates and label separation, preservation of recent samples, repeated compaction, weighted historical charts through Grafana, merging late data, rollback/retry after an injected database error, and cascade cleanup. It then runs the standard smoke suite. Its containers, volume, and runtime image are removed afterward; the existing project is not restarted or modified.

The smoke test uses a one-second scrape interval by default; set `SCRAPE_INTERVAL_SECONDS` to test another interval.

The smoke test defaults to `http://localhost:8080`, Grafana at `http://localhost:3000`, and credentials `admin:admin`. Override `APP_URL`, `GRAFANA_URL`, or `GRAFANA_CREDENTIALS` if needed.

### Load testing and Grafana results

```bash
python3 -u scripts/load.py --stages 10,50,100,250 --duration 30
```

This bounded test simulates seven changing percentage gauges per service, scraped every five seconds. It increases the number of registered services in stages, measures actual sample growth in TimescaleDB, and makes four concurrent chart requests through Grafana per observation. It also samples Docker CPU and memory consumption for the application, database, and Grafana. The ramp stops early if a stage reports scrape/query errors or mean ingestion falls below 85% of its expected rate.

Open Grafana's **Promazeus Load Test Results** dashboard (`http://localhost:3000/d/promazeus-load`) for ingestion rate, chart-query latency, CPU, memory, service count, and observed errors. Open **Promazeus Metrics Overview** (`http://localhost:3000/d/promazeus`) and select a `load-...` service to see its seven sensor series. Set the time range to include the test run; the dashboards default to recent history.

Raw measurements, per-container resource snapshots, and per-stage summaries are saved under `docs/load-results/<run-id>/`. Observations are also stored in the `load_test_observations` database table. Test services are disabled after the run to stop scraping, while their samples remain available for charts. They remain in the service list; removing them through the UI deletes their samples.

This is a short local workload, not a maximum-capacity measurement or validation of one-year chart performance. The Python simulator shares the host hardware, and CPU/memory snapshots taken after each query batch can miss brief peaks. Per-stage p95 latency is calculated across all successful requests; the Grafana latency panel shows p95 within each four-request observation.

### Storage size and compression benchmark

```bash
docker compose exec -T timescaledb psql -X -U promazeus -d promazeus \
  -v ON_ERROR_STOP=1 -f - < scripts/compression-benchmark.sql
```

This reports the live TimescaleDB version, database size, hypertable/chunk storage sizes, sample count, series count, chunk interval, and scheduled jobs. The repository's migrations do not enable compression; the live settings in the report are authoritative for an existing database.

The benchmark copies up to the latest **500,000 samples** into a separate transactional schema with matching indexes and chunk interval. It compresses only that copy, segmented by `service_id,metric_name` and ordered by `ts DESC`, and reports before/after chunk bytes, compression ratio, percentage saved, bytes per sample, and elapsed compression time. It checks row counts and an order-independent data fingerprint, then runs three `EXPLAIN (ANALYZE, BUFFERS)` dashboard-style queries before and after compression. The first query primes the cache; use subsequent execution times as warm-cache observations, not cold-disk latency. Compression can also change cache residency.

All benchmark objects are rolled back, including on SQL errors when the connection closes. No live compression settings or retention policies change, but the copy/compression still consumes temporary disk, WAL, CPU, and I/O. Run during a quiet period with spare disk space. Each statement has a two-minute timeout and five-second lock timeout. The live exact count/series queries scan the existing data and may time out on large datasets. Override the copy limit with `-v sample_limit=100000`; small or sparse snapshots may compress poorly and do not predict long-term ratios. A size increase is reported as negative savings.

Reported compression sizes cover chunk heap, indexes, and TOAST, not total database usage, WAL, or filesystem volume size. The benchmark uses the supported legacy compression APIs for compatibility across TimescaleDB versions; newer releases also expose columnstore APIs. The two are not separate layers of compression. Insertion batching reduces statement overhead but does not enable compression.

To reset all local data, stop the stack and remove its named volumes:

```bash
docker compose down -v
```
