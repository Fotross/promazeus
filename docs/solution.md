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

## Main design

Each enabled service owns one scraper goroutine. The goroutine waits for startup jitter, fetches the Prometheus endpoint, parses samples, and writes up to 1,000 rows per parameterized batch in one transaction. The design is intentionally simple and easy to reason about; a large deployment would shard service ownership or use a bounded worker pool.

Raw samples are stored in the TimescaleDB `metric_samples` hypertable. Old data is compacted into 30-second min/max/average/count rows. Timescale continuous aggregates provide five-minute, hourly, and daily historical layers. The Grafana range router selects the bounded source before display bucketing, so a one-year request does not scan one-second raw data.

## Data volume and storage estimate

At one-second cadence, one device produces:

```text
7 metrics × 60 × 60 × 24 × 365 = 220,752,000 raw samples/year
```

For `N` devices, multiply that count by `N`. A planning estimate of **150–300 bytes per raw sample**, including the table tuple, labels, and the primary query index but excluding WAL, replicas, free space, and backups, gives:

| Fleet | Raw samples/year | Planning storage |
| ---: | ---: | ---: |
| 1 device | 220.8M | 33–66 GB |
| 100 devices | 22.1B | 3.3–6.6 TB |
| 10,000 devices | 2.21T | 331–662 TB |

These are capacity-planning numbers, not a billing quote. The JSON labels and indexes make the real value workload-dependent. Before production capacity is approved, run `scripts/compression-benchmark.sql` on representative labels and measure heap, index, WAL, replica, and backup growth separately. Retaining only compacted historical data or using a metrics-native backend changes the estimate materially.

## Performance approach

The long-range path is optimized by reducing rows before Grafana queries them:

| Range | Query source |
| --- | --- |
| Up to 6 hours | Raw samples |
| 6 hours–7 days | Five-minute aggregate |
| 7–90 days | Hourly aggregate |
| More than 90 days | Daily aggregate |

Aggregate averages are weighted by their original sample counts. The chart benchmark measures the complete Grafana request path, including Grafana HTTP handling, PostgreSQL execution, and result serialization. It is not a claim that every production one-year chart will remain under one second without capacity testing.

## Assumptions and deliberate omissions

- Devices expose an HTTP endpoint in Prometheus text format and can be reached from the Promazeus container.
- All seven values are percentages from 0 through 100; the current parser accepts general numeric samples but does not enforce this domain.
- Development deployments use one tenant, trusted users, and local credentials.
- At-least-once collection is acceptable; a failed database write leaves the raw scrape to be retried on the next interval.
- Historical aggregate rows are lossy; exact one-second history is retained only while raw rows remain.
- Authentication, authorization, alert rules, HA, distributed scraping, durable queues, and multi-region recovery are intentionally not implemented in this challenge version.

## Growth plan: four people, three months

1. **Ingestion and reliability:** replace one-goroutine-per-service ownership with sharded scraper workers, bounded concurrency, backpressure, retry policy, and per-shard health metrics.
2. **Storage and query:** benchmark TimescaleDB with representative labels, tune chunking/compression, separate metadata from metric ingestion, and evaluate VictoriaMetrics or another remote-write backend for the 10,000-device volume.
3. **Operations:** add authentication, secrets, backups, dashboards for Promazeus itself, alert routing, deployment automation, and failure-injection tests.
4. **Product and validation:** improve device search and multi-select UX, add API contract tests, run capacity tests on production-like hardware, and document SLOs and recovery procedures.

The team would not build a custom charting engine, a custom time-series database, or a distributed workflow system in three months. Those are higher-risk diversions from ingestion reliability and query scalability.

## Migration plan

Use dual writes or a durable ingestion boundary before changing stores. First provision the new backend and backfill historical data in timestamp chunks with checksums and per-series counts. Then enable dual writes, compare write counts and sampled query results, and keep the old backend authoritative until the comparison window passes. Switch Grafana and read APIs behind a feature flag, monitor error rate and latency, and retain the old store for rollback. Stop dual writes only after the retention and recovery requirements are met. A migration without a queue or dual-write boundary risks data loss during cutover.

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
