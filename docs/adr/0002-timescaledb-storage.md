# ADR-0002: TimescaleDB for Metadata and Samples

- Status: Accepted
- Date: 2026-11-23

## Context

Promazeus needs relational service metadata, foreign-key cleanup, transactional writes, time-series indexing, and SQL-visible aggregate queries. The initial system is a compact single-repository implementation rather than a distributed metrics platform.

VictoriaMetrics would be a strong choice for a production-scale Prometheus-compatible metrics backend. It would address several future challenges better than this initial TimescaleDB design, including very high ingestion rates, distributed storage, long retention, and native PromQL-oriented querying. The challenge is also intended to demonstrate the implementation of ingestion, batching, retention, aggregation, and chart-query optimization rather than only integrating an existing metrics backend.

## Decision

Use PostgreSQL with the TimescaleDB extension. Store services in ordinary tables and samples in hypertables. Use SQL transactions for batched ingestion, Timescale continuous aggregates for historical resolutions, and Grafana's PostgreSQL datasource.

Keep service metadata relational and store a stable `service_id` in every metric row instead of repeating the service name. The service name and target URL are stored once in `services`; samples reference that row through a foreign key. This reduces repeated string storage, keeps service renames out of historical sample rows, and provides reliable cascade cleanup when a service is deleted.

## Consequences

The design is simple to inspect, supports relational joins and transactional cleanup, and avoids a second metadata store. A numeric `BIGINT` service reference is smaller and more stable than repeating a variable-length service name in every sample, although indexes and labels still contribute materially to storage. The service must join metadata when it needs the display name.

This choice intentionally keeps important time-series behavior in the service and database layer: parsing, scheduling, batched transactions, compaction, continuous aggregates, weighted averages, and range-aware queries. It demonstrates the engineering tradeoffs directly while preserving a clear migration path to VictoriaMetrics later. Very large fleets may outgrow this topology; VictoriaMetrics or another Prometheus-native backend becomes more attractive when distributed ingestion, PromQL, or object-storage retention dominates.

## Alternatives considered

VictoriaMetrics was not selected for this challenge because it would solve more of the metrics-storage problem out of the box and would move the implementation focus away from the service's ingestion and aggregation design. It remains the preferred candidate for a future high-scale migration, with PostgreSQL retained for service metadata if needed. Prometheus remote storage is also a strong scale candidate but would require a separate metadata path and a different query contract. Plain PostgreSQL was rejected because hypertables and continuous aggregates provide useful time-series behavior with little extra application code.
