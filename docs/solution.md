# Promazeus Solution Brief

## Purpose and scope

Promazeus collects seven percentage sensors from device endpoints that expose Prometheus text-format metrics, stores the samples, and serves charts for ranges from five minutes through one year. This document is the short challenge-facing summary; [`architecture.md`](architecture.md) contains the implementation-level flow.

The repository provides the Go service, a configurable demo exporter, a single-file management UI, Docker Compose startup, Grafana dashboards, smoke tests, compaction tests, and load/long-range benchmark scripts.

## Requirements and current implementation

| Requirement | Implementation |
| --- | --- |
| Go service | `cmd/promazeus`, with the parser and persistence code under `internal/` |
| Seven sensors | Prometheus metric names are accepted generically; the demo exporter emits seven percentage gauges |
| Configurable devices | `POST /api/services` registers a target and one-second-to-one-hour scrape interval |
| Search and selection | The embedded HTML UI filters registered services and selects a chart target |
| Multi-sensor chart | Grafana overview groups by metric name and labels on one percentage axis |
| Five minutes to one year | Grafana time range plus raw, five-minute, hourly, and daily query layers |
| One-command startup | `bash scripts/start-stack.sh` builds local binaries, applies `migrations/application.sql`, and starts Compose |
| Reproducible tests | `scripts/smoke.py`, `scripts/compaction_e2e.py`, and `scripts/load.py` |

## Choice of storage system and rationale

Use PostgreSQL with the TimescaleDB extension. PostgreSQL stores service metadata relationally, including names, target URLs, scrape settings, health state, and lifecycle timestamps. TimescaleDB stores metric samples in hypertables and provides time-bucket functions and continuous aggregates for historical resolutions. This keeps metadata, samples, cleanup, and aggregate queries in one transactional system and lets Grafana use its PostgreSQL datasource directly.

VictoriaMetrics or another Prometheus-native backend would be a stronger choice for very large distributed ingestion, PromQL compatibility, long retention, and object-storage-oriented operation. It is intentionally not the first implementation here: the system must demonstrate parsing, batching, compaction, aggregate correctness, and range-aware SQL queries. The storage decision and its migration path are recorded in [ADR-0002](adr/0002-timescaledb-storage.md).

## Main design

Each enabled service owns one scraper goroutine. The goroutine waits for startup jitter, fetches the Prometheus endpoint, parses samples, and writes up to 1,000 rows per parameterized batch in one transaction. The design is intentionally simple and easy to reason about; a large deployment would shard service ownership or use a bounded worker pool.

Raw samples are stored in the TimescaleDB `metric_samples` hypertable. Old data is compacted into 30-second min/max/average/count rows. Timescale continuous aggregates provide five-minute, hourly, and daily historical layers. The Grafana range router selects the bounded source before display bucketing, so a one-year request does not scan one-second raw data.

## Data volume and storage estimate

At one-second cadence, one device produces:

```text
7 metrics × 60 × 60 × 24 × 365 = 220,752,000 raw samples/year
```

For `N` devices, multiply that count by `N`. A working planning estimate of **150–300 decimal bytes per raw sample**, including the table tuple, JSONB labels, and the two application indexes on `metric_samples` (`service_id, metric_name, ts` and `service_id, ts, sample_kind`) but excluding WAL, replicas, free space, and backups, gives:

| Fleet | Raw samples/year | Planning storage |
| ---: | ---: | ---: |
| 1 device | 220.8M | 33–66 GB |
| 100 devices | 22.1B | 3.3–6.6 TB |
| 1,000 devices | 220.8B | 33.1–66.2 TB |
| 10,000 devices | 2.21T | 331–662 TB |

These are calculated raw-retention planning numbers, not a measured capacity result or billing quote. The values use decimal units: for example, `220,752,000 × 1,000 × 150–300` bytes is approximately **33.1–66.2 TB**, or **30.1–60.3 TiB**, before operational headroom. JSONB label size, metric-name length, PostgreSQL page fill, index growth, TimescaleDB chunk metadata, and TOAST make the real value workload-dependent. The estimate also excludes `metric_samples_rollup`, the five-minute/hourly/daily continuous aggregates, and any compression savings or overhead.

For an illustrative storage-only estimate, applying **$0.10–$0.30 per decimal GB-month** to the uncompressed 1,000-device range gives approximately **$3,300–$19,900 per month**, or **$40,000–$239,000 per year**. This excludes compute, IOPS, WAL, replicas, backups, egress, support, managed-service overhead, and aggregate storage. It is a sensitivity calculation, not a current provider quote. Run `scripts/compression-benchmark.sql` on representative labels and measure heap, index, WAL, replica, aggregate, and backup growth separately before approving production capacity. Retaining only compacted historical data or using a metrics-native backend changes the estimate materially.

The estimates intentionally show why one-second raw retention for a 1,000-device fleet is not the long-term production design. A production rollout should define the exact-retention window, aggregate retention, compression policy, and capacity headroom before committing to this topology.

## Efficient one-year chart

A one-year, one-second chart must not scan one-second rows during an interactive request. The system precomputes bounded-resolution data and routes the request before Grafana applies its final display grouping:

| Requested range | Query source |
| --- | --- |
| Up to 6 hours | Raw samples |
| More than 6 hours up to 7 days | Five-minute aggregate |
| More than 7 days up to 90 days | Hourly aggregate |
| More than 90 days | Daily aggregate |

Aggregate averages use the original `sample_count`, so a five-minute or hourly bucket is not incorrectly weighted as one raw sample. Labels remain separate series, and statistics retain minimum, maximum, and count information. Continuous-aggregate refresh lag must be monitored; a chart must not be treated as complete when its selected historical layer is not ready. The compaction cutover must also align with the raw-query boundary, or the older part of a short-range query needs a 30-second-rollup fallback. The aggregation and routing decision is recorded in [ADR-0003](adr/0003-resolution-aggregation.md).

## Performance approach

The long-range path is optimized by reducing rows before Grafana queries them:

| Range | Query source |
| --- | --- |
| Up to 6 hours | Raw samples |
| 6 hours–7 days | Five-minute aggregate |
| 7–90 days | Hourly aggregate |
| More than 90 days | Daily aggregate |

Aggregate averages are weighted by their original sample counts. The chart benchmark measures the complete Grafana request path, including Grafana HTTP handling, PostgreSQL execution, and result serialization. It is not a claim that every production one-year chart will remain under one second without capacity testing.

## Assumptions, constraints, and deliberate omissions

- Devices expose an HTTP endpoint in Prometheus text format and can be reached from the Promazeus container.
- All seven values are percentages from 0 through 100; the current parser accepts general numeric samples but does not enforce this domain.
- Development deployments use one tenant, trusted users, and local credentials.
- At-least-once collection is acceptable; a failed database write leaves the raw scrape to be retried on the next interval.
- Historical aggregate rows are lossy; exact one-second history is retained only while raw rows remain.
- Authentication, authorization, alert rules, HA, distributed scraping, durable queues, and multi-region recovery are intentionally not implemented in this challenge version.

The implementation is a single-region, trusted-user baseline. It uses one scraper goroutine per enabled service, synchronous batched writes, at-least-once collection, lossy historical aggregates, and Docker Compose rather than an HA scheduler. The repository intentionally does not build a custom time-series database, custom charting engine, durable workflow system, multi-tenant security model, or cross-region recovery system. These constraints keep the acceptance path understandable and make the future scale boundaries explicit.

## ADR coverage

Every significant technical choice is documented alongside the source code in [`docs/adr/`](adr/README.md):

| ADR | Decision |
| --- | --- |
| [0001](adr/0001-go-compose.md) | Go service and Docker Compose baseline |
| [0002](adr/0002-timescaledb-storage.md) | TimescaleDB/PostgreSQL for metadata and samples |
| [0003](adr/0003-resolution-aggregation.md) | Hierarchical aggregates and range-aware query routing |
| [0004](adr/0004-scraper-concurrency.md) | One scraper goroutine per service with synchronous batched writes; no unbounded queue |
| [0005](adr/0005-grafana-and-embedded-ui.md) | Grafana for charts and embedded HTML for management |
| [0006](adr/0006-prometheus-exposition-format.md) | Prometheus text exposition as the device contract |

New changes that alter storage, ingestion, queueing/backpressure, query resolution, external interfaces, or deployment topology should add or update an ADR in the same directory.

## Growth Plan: 3–4 people, 10 months, 1,000 devices

1. **Months 1–2 — foundations:** establish service ownership, CI, API contracts, schema migration discipline, baseline dashboards, and representative load-test fixtures.
2. **Months 3–4 — ingestion:** replace one-goroutine-per-service ownership with sharded workers, bounded concurrency, backpressure, retry policy, scrape timeouts, and per-shard health metrics. Assign two engineers to ingestion and reliability, with one engineer supporting test automation.
3. **Months 5–6 — storage:** benchmark TimescaleDB with representative labels, tune chunking/compression, define raw and aggregate retention, add refresh-lag instrumentation, and validate capacity at staged fleet sizes up to 1,000 devices. Assign one engineer to storage/query work and one to capacity automation.
4. **Months 7–8 — operations:** add authentication, secrets management, backups, restore drills, Promazeus self-monitoring, alert routing, deployment automation, and failure-injection tests. Share ownership across the team with a rotating operational reviewer.
5. **Months 9–10 — hardening:** run production-like soak tests, validate SLOs, document runbooks, rehearse migration and rollback, and complete a go/no-go review for the selected backend.

The team would intentionally not build a custom charting engine, custom time-series database, distributed workflow/orchestration system, multi-region active-active platform, or a full PromQL implementation. Use Grafana, TimescaleDB, and a managed scheduler/queue where appropriate. If capacity tests show that distributed ingestion or retention dominates, begin the VictoriaMetrics or equivalent migration rather than extending the single-node design indefinitely.

## Migration Plan

Use a durable ingestion boundary or dual writes before changing stores. First provision the new backend and schema, then backfill historical data in timestamp chunks with per-series counts, timestamps, checksums, and min/max/weighted-average comparisons. Enable dual writes for new samples and reconcile both stores continuously; keep the old backend authoritative until the comparison window passes.

Switch Grafana and read APIs behind a feature flag or routing layer. Perform the cutover without stopping scrapers, monitor write errors, query latency, freshness, and reconciliation lag, and retain the old store as the rollback source. If the new backend fails validation, flip reads back and continue draining/reconciling the dual-write stream. Stop dual writes only after the agreed retention and recovery requirements are met. This sequence avoids planned downtime; the durable boundary and reconciliation checks prevent data loss during the transition.

## Operations

Initial service goals for a single-region deployment:

- API and health endpoint availability: 99.9% monthly.
- Recent chart query p95: under 500 ms for a normal service and 1,000 display points.
- Historical chart query p95: under 1 second after aggregate refresh and capacity tuning.
- Successful scrape rate: at least 99.5% for reachable targets.
- Recovery point objective: 15 minutes with scheduled backups or WAL archiving.
- Recovery time objective: 1 hour for a restore of the local deployment.

Wake someone up for database unavailability, sustained ingestion failure, data loss indicators, failed backups, disk exhaustion risk, or historical chart latency breaching the agreed SLO for a sustained window. Do not page for one unreachable device, a single scrape timeout, a delayed noncritical aggregate refresh, or a one-off chart request; notify or batch these into a daytime operational queue.

## AI assistance disclosure

AI assistance was used to inspect the repository, draft documentation, review consistency, and suggest testable operational guidance. Code and SQL changes were reviewed against the repository, validated with the available unit tests and Compose configuration checks, and corrected when live smoke testing exposed the PostgreSQL function return-type mismatch. Performance, capacity, and cost figures in this document are explicitly planning estimates unless backed by a recorded benchmark artifact.
