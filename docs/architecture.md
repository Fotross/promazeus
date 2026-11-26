# Promazeus Architecture and Project Flow

## 1. Purpose

Promazeus is a small Prometheus-style monitoring system for services that expose metrics in Prometheus text format. It accepts service definitions, scrapes each service on a configurable schedule, stores sensor samples, precomputes historical resolutions, and presents results through a built-in HTML UI and Grafana.

The design targets the challenge in `docs/maz-v1-task.en.md`:

- seven percentage sensors per device;
- one-second collection support;
- chart ranges from minutes to one year;
- reproducible Docker startup;
- smoke tests and load tests;
- a design that remains understandable and operable by a small team.

## 2. System at a glance

```text
┌──────────────────────┐
│ Device / service     │
│ /metrics endpoint    │
└──────────┬───────────┘
           │ Prometheus text scrape
           ▼
┌──────────────────────────────┐
│ Promazeus Go service         │
│                              │
│ HTTP API + HTML UI           │
│ service registry             │
│ one scraper goroutine/service │
│ parser + batched writes      │
│ background compactor         │
└──────────┬───────────────────┘
           │ SQL
           ▼
┌────────────────────────────────────────┐
│ TimescaleDB / PostgreSQL               │
│                                        │
│ services                               │
│ metric_samples hypertable               │
│ legacy 30-second rollups                │
│ 5-minute / hourly / daily aggregates    │
│ load-test and benchmark result tables   │
└──────────┬─────────────────────────────┘
           │ PostgreSQL datasource
           ▼
┌──────────────────────────────┐
│ Grafana                      │
│ overview                     │
│ statistics                   │
│ resolution inspection        │
│ load-test results            │
└──────────────────────────────┘
```

The repository also contains `demo-metrics`, a configurable local metrics source, and Python scripts for smoke testing, load testing, compaction testing, and long-range chart benchmarking.

For the short challenge response, see [`solution.md`](solution.md). Day-to-day procedures are in [`operations.md`](operations.md), and important technical decisions are recorded in [`adr/README.md`](adr/README.md).

## 3. Repository layout

| Path | Responsibility |
| --- | --- |
| `cmd/promazeus` | Main Go HTTP service, API, UI serving, scraper lifecycle, compactor startup |
| `cmd/promazeus/web/index.html` | Single-file service management UI |
| `cmd/demo-metrics` | Local Prometheus-compatible metrics simulator |
| `internal/metrics` | Prometheus text parser |
| `internal/store` | PostgreSQL access, service registry, sample writes, compaction |
| `migrations/application.sql` | Consolidated application schema, rollups, views, and continuous aggregates |
| `migrations/tests.sql` | Consolidated load-test and chart-benchmark result tables |
| `grafana/dashboards` | Provisioned Grafana dashboards |
| `grafana/provisioning` | Grafana datasource and dashboard provisioning |
| `scripts/start-stack.sh` | Local compilation, image build, migration replay, Compose startup |
| `scripts/smoke.py` | End-to-end ingestion and chart smoke test |
| `scripts/load.py` | Staged scraper and Grafana load test |
| `scripts/one_year_chart_test.py` | Long-range historical data and chart latency benchmark |
| `scripts/compaction_e2e.py` | Compaction behavior test |
| `docs/load-results` | Reproducible load-test reports and artifacts |

## 4. Startup flow

The normal command is:

```bash
bash scripts/start-stack.sh
```

The script performs these steps:

1. Checks that Docker and Go are installed.
2. Detects the Docker CPU architecture.
3. Cross-compiles `promazeus` and `demo-metrics` for Linux.
4. Builds the small `Dockerfile.runtime` image locally.
5. Runs `docker compose down` without removing volumes.
6. Starts TimescaleDB and waits for its health check.
7. Replays the consolidated application schema in `migrations/application.sql` with `ON_ERROR_STOP=1`.
8. Starts Promazeus, the simulator, and Grafana.
9. Waits for all Compose health checks and prints service status.

The first database initialization runs only `migrations/application.sql`, mounted at `/docker-entrypoint-initdb.d/001_application.sql`. Test result tables are kept separate in `migrations/tests.sql` and are applied automatically by load and chart-benchmark scripts. The explicit application replay makes upgrades to an existing volume reproducible and idempotent.

The application image is built locally instead of using a Go builder image. This avoids failures caused by Docker Hub builder-image resolution and lets later starts use cached external images with `--pull never`.

To pull external images once:

```bash
bash scripts/pull-images.sh
```

To intentionally remove all project data:

```bash
docker compose down -v --remove-orphans
bash scripts/start-stack.sh
```

This deletes the TimescaleDB and Grafana volumes.

## 5. Service registration and UI flow

The built-in UI is served by Promazeus at:

```text
http://localhost:8080
```

A user submits:

```json
{
  "name": "demo-sensors",
  "target_url": "http://demo-metrics:9100/metrics",
  "interval_seconds": 1
}
```

The API validates the name, URL, and interval. Intervals are whole seconds from 1 through 3600; the default is 15 seconds.

The service is stored in PostgreSQL with:

- an ID;
- a unique name;
- a target URL;
- `scrape_interval_seconds`;
- enabled state;
- last scrape timestamp;
- last error;
- creation timestamp.

Deleting a service deletes its samples and rollups through foreign-key cascade behavior.

## 6. Scraper lifecycle

Promazeus periodically reconciles the service table. For every enabled service it starts one goroutine. For every disabled or deleted service it stops the associated goroutine.

Each scraper:

1. Creates a cancellable context.
2. Waits for a random startup jitter from zero up to the configured interval.
3. Performs the first HTTP scrape.
4. Runs a ticker at the configured interval.
5. Sends an `Accept: text/plain; version=0.0.4` request.
6. Limits the response body to 10 MiB.
7. Parses Prometheus text samples.
8. Writes the samples and scrape status transactionally.
9. Repeats until the service is disabled or the process stops.

There is no global scraper pool. The current model is one goroutine per enabled service, which is simple and appropriate for the challenge scale. The HTTP client and database are shared safely across goroutines.

Startup jitter prevents all services registered or restarted together from scraping at exactly the same instant. It does not change the configured period between subsequent scrapes.

## 7. Ingestion and database writes

A scrape can contain multiple sensor samples. The store divides samples into batches of at most 1,000 rows and executes parameterized multi-row inserts. The batches and the service status update use one transaction.

A successful scrape writes:

```text
metric_samples
  ts
  service_id
  metric_name
  labels
  value
  sample_kind = raw
  resolution_seconds = 0
  sample_count = 1
```

A failed scrape writes no sample rows and records the error on the service. A failed batch or failed status update rolls back the entire scrape transaction.

`metric_samples` is a Timescale hypertable partitioned by time. The primary query index starts with service and metric identity and includes descending time. Metric names are limited to 70 characters. The limit is a validation rule; `VARCHAR(70)` does not materially reduce storage compared with `TEXT` in PostgreSQL.

## 8. Retention and compaction flow

Promazeus has two historical-reduction mechanisms.

### 8.1 Application compactor

The Go compactor periodically finds raw samples older than the configured cutover, groups them into a configured bucket, and writes:

- minimum value;
- maximum value;
- weighted average;
- original sample count.

The compactor then writes a materialized aggregate row and deletes the old raw rows in the same transaction. It uses a PostgreSQL advisory transaction lock so only one compaction run proceeds at a time.

Compose defaults:

```text
COMPACTION_ENABLED=true
COMPACTION_AFTER=1h
COMPACTION_BUCKET=30s
COMPACTION_INTERVAL=1m
```

The legacy detailed rollup is stored in `metric_samples_rollup`. Materialized aggregate rows are also represented in `metric_samples` with `sample_kind = aggregate` and `sample_count` equal to the number of original observations.

This is intentionally lossy historical downsampling. Recent data remains exact; old data is represented statistically.

### 8.2 Timescale continuous aggregates

Migration `009_hierarchical_metric_rollups.sql` creates three precomputed layers over raw samples:

```text
metric_samples_5m   5-minute buckets
metric_samples_1h   1-hour buckets
metric_samples_1d   1-day buckets
```

Each layer stores min, max, weighted average, and original sample count. It only aggregates rows marked `sample_kind = raw`, so materialized aggregate rows are not counted again.

Continuous-aggregate policies refresh recent windows automatically. Historical imports, such as the one-year benchmark, explicitly refresh the requested range before timing queries.

## 9. Grafana query flow

Grafana uses the PostgreSQL datasource named `timescaledb`.

The main overview query calls:

```sql
metric_samples_range($__timeFrom(), $__timeTo(), ${service_id})
```

The statistics dashboard calls:

```sql
metric_samples_statistics_range($__timeFrom(), $__timeTo(), ${service_id})
```

The range router selects the source before Grafana performs its final display grouping:

| Selected time range | Source |
| --- | --- |
| Up to 6 hours | Raw samples |
| More than 6 hours up to 7 days | 5-minute aggregate |
| More than 7 days up to 90 days | Hourly aggregate |
| More than 90 days | Daily aggregate |

This is the key long-range optimization. Grafana may display only 1,000 points, but a query can still be expensive if the database must scan every raw sample first. The router makes the database read a bounded historical representation instead.

The query interval selector controls display grouping. It does not change scrape frequency or create detail that was already discarded during compaction.

All averages use sample weighting:

```sql
SUM(value * sample_count) / NULLIF(SUM(sample_count), 0)
```

This prevents one aggregate bucket from being treated as if it represented only one observation.

### Dashboards

- `/d/promazeus` — sensor overview with range-aware source selection.
- `/d/promazeus-stats` — min, weighted average, max, original counts, and stored-bucket statistics.
- `/d/promazeus-resolution` — direct inspection of daily, hourly, and five-minute layers plus row counts.
- `/d/promazeus-load` — load-test charts, run selector, stage summaries, and one-year chart benchmark results.

Dashboards are file-provisioned. Grafana checks the dashboard directory periodically; restart Grafana if a change is not visible immediately.

## 10. Demo flow

The demo service exposes seven percentage metrics at:

```text
http://localhost:9100/metrics
```

Register it automatically with:

```bash
bash scripts/start-demo.sh
```

The complete flow is:

```text
start stack
  → start demo metrics
  → register demo-sensors
  → Promazeus waits with jitter
  → scrape every configured second
  → parse seven metrics
  → batch insert transaction
  → Grafana queries the selected resolution
```

## 11. Test flows

### Smoke test

```bash
python3 scripts/smoke.py
```

The smoke test verifies:

1. Promazeus health.
2. Grafana datasource health.
3. Provisioned dashboard availability.
4. Service registration.
5. Successful scraping.
6. All seven metric values in TimescaleDB through Grafana.
7. Periodic sample growth.
8. Dashboard chart query execution.
9. Service deletion and sample cascade cleanup.

The script directly calls Grafana's datasource API, so it replaces dashboard variables such as `${service_id}` and `${bucket_interval}` itself.

### Compaction end-to-end test

```bash
python3 scripts/compaction_e2e.py
```

This validates old raw samples, rollup creation, materialized aggregate rows, raw-row removal, and dashboard-visible aggregate behavior.

### Load test

```bash
python3 -u scripts/load.py \
  --stages 10,50,100,250 \
  --duration 30 \
  --scrape-interval 1
```

The load runner creates simulator-backed services, measures ingestion rate, performs concurrent Grafana chart requests, samples Docker CPU and memory, persists observations and stage summaries, disables test services, and writes JSON/CSV artifacts under `docs/load-results/<run-id>/`.

Persistent tables:

```text
load_test_runs
load_test_stage_results
load_test_observations
```

### One-year chart benchmark

```bash
python3 scripts/one_year_chart_test.py --days 1 --yes --cleanup
```

For the full workload:

```bash
python3 scripts/one_year_chart_test.py --yes
```

The full default creates three services, seven metrics, one-second samples, and approximately 662 million raw rows. It refreshes the continuous aggregates, then measures the Grafana overview query for each service and stores results in `chart_benchmark_results`.

Use `--skip-refresh` only if the historical aggregate layers are already populated. Use `--cleanup` to delete benchmark services and their cascaded metric data.

## 12. Why these technologies

### Go

Go provides a small deployable binary, predictable concurrency, standard HTTP support, and straightforward cancellation. One scraper goroutine per service is easy to inspect and test.

### Prometheus exposition format

The source contract is familiar and widely supported. Existing services and simulators can expose metrics without a Promazeus-specific agent protocol.

### TimescaleDB

TimescaleDB keeps PostgreSQL's SQL, transactions, foreign keys, and operational tooling while adding time-series hypertables and continuous aggregates. This is useful because Promazeus has both relational service metadata and high-volume time-series data.

The design does not claim TimescaleDB is the only valid choice. VictoriaMetrics or another Prometheus-native system would be attractive for very high scale or native PromQL. TimescaleDB was selected here because the challenge needs a compact repository, SQL-visible data, transactional ingestion, and integrated benchmark queries.

### Grafana

Grafana provides dashboards, time-range controls, PostgreSQL datasource support, variables, links, and a datasource API that can be exercised by automated tests. Building a charting system from scratch would add UI and query infrastructure unrelated to the ingestion challenge.

### Docker Compose

Compose gives one-command local startup, persistent named volumes, health checks, isolated networking, and reproducible service names. The local runtime image avoids dependence on Docker Hub's Go builder image during normal development.

## 13. Important limitations

- The current scraper model is one goroutine per service; very large fleets need a bounded worker pool or sharded scraper processes.
- Scrapes write synchronously to PostgreSQL. A durable ingestion queue is needed when database outages must not block scraper progress.
- Application compaction processes eligible history in a transaction and should be bounded into smaller windows for very large installations.
- The one-year benchmark is a large write and disk workload; it should be run with spare Docker storage.
- Historical aggregates are lossy and cannot restore raw one-second detail.
- Grafana response time includes Grafana HTTP, datasource, PostgreSQL planning/execution, and result serialization. It is not a pure database benchmark.
- The current UI is intentionally simple and does not provide authentication or multi-tenant authorization.
- PostgreSQL and Grafana credentials in Compose are development credentials.
- The Docker Compose deployment is a local/reproducible environment, not a highly available production topology.

## 14. Production evolution

For a larger deployment:

1. Keep PostgreSQL for service configuration and operational metadata.
2. Move metric ingestion behind a durable queue or remote-write-compatible agent.
3. Shard scraper ownership across multiple Promazeus instances.
4. Use a Prometheus-native backend such as VictoriaMetrics when PromQL scale, distributed ingestion, or object-storage retention becomes more important than SQL joins.
5. Keep the range-resolution contract regardless of backend: recent exact data and bounded historical resolutions.
6. Add authentication, tenant isolation, secret management, backups, and alerting.
7. Separate benchmark workloads from production metric storage.

The most important invariant is not the database brand. It is that long-range charts query precomputed bounded-resolution data instead of scanning every one-second sample during a user request.
