# ADR-0003: Hierarchical Historical Resolutions

- Status: Accepted with implementation guardrails
- Date: 2026-11-27
- Review: Three critique-and-defense rounds completed on 2026-11-27

## Context

A one-year, one-second chart cannot scan every raw sample during an interactive request. A display interval alone does not make the database scan cheap; the source rows must be reduced before the query.

The repository implements this decision across several layers:

- `migrations/application.sql` defines the raw hypertable, a 30-second compaction rollup, and five-minute, hourly, and daily continuous aggregates.
- `internal/store/store.go` compacts old raw samples transactionally and preserves weighted sample counts.
- The range-router functions select a resolution by requested range; Grafana calls those functions.
- `docs/architecture.md`, `docs/solution.md`, `README.md`, and `docs/operations.md` describe the same performance strategy and its operational limitations.

The first version deliberately optimizes for bounded query work and understandable SQL rather than exact historical reconstruction, distributed ingestion, or a PromQL-complete backend.

## Decision

Use hierarchical, label-preserving historical resolutions:

1. Keep recent raw samples for exact short-range charts.
2. Compact eligible history into 30-second min/max/average/count rows.
3. Maintain five-minute, hourly, and daily continuous aggregates with weighted averages and original sample counts.
4. Route each chart request to one bounded-resolution source based on its requested range.
5. Treat aggregate freshness as part of query correctness, not only as a latency concern. The system must either refresh the selected aggregate before serving a range or expose that the historical layer is not ready; it must not silently present an incomplete range as complete.
6. Preserve series identity by grouping on `service_id`, metric name, and the full label set.

The intended range policy is:

| Requested range | Source | Semantics |
| --- | --- | --- |
| Recent range while raw retention exists | Raw samples | Exact collected values |
| Up to 7 days | Five-minute aggregate | Lossy min/max/weighted average/count |
| Up to 90 days | Hourly aggregate | Lossy min/max/weighted average/count |
| More than 90 days | Daily aggregate | Lossy min/max/weighted average/count |

The exact boundary between raw and 30-second data is an operational parameter. It must be no later than the configured raw-retention boundary. In particular, the current Compose setting (`COMPACTION_AFTER=1h`) must not be paired with a router that assumes raw data exists for six hours. Before production use, either retain raw samples for the documented short-range window or route the older portion of that window to the 30-second rollup. A delayed or failed continuous-aggregate refresh must be observable and must not be hidden by a successful-looking chart response.

## Consequences

Long-range queries read bounded historical representations and preserve label-separated series. Historical data is lossy and cannot reconstruct every one-second value after compaction. Min/max and weighted average remain useful for trend and range charts, but they are not a substitute for raw event history.

The design adds database jobs, refresh-lag monitoring, and boundary tests to the operational surface. The compactor and continuous aggregates must be coordinated: aggregate refresh windows must cover data before raw deletion, and a recovery procedure must exist for a missed refresh. Query benchmarks are meaningful only after the selected aggregate has been materialized.

The approach remains intentionally single-node and SQL-visible. It does not provide high-scale distributed ingestion, PromQL compatibility, exact long-term history, or automatic failover. Those are explicit evolution points rather than hidden promises of this ADR.

## Alternatives considered

Scanning raw data and grouping only in Grafana was rejected because it moves the expensive work into every request. Prometheus block compaction alone was not sufficient for the SQL/Grafana query contract because it does not provide these application-level min/max/average rows. A single daily resolution was rejected because it would make shorter historical ranges too coarse. A metrics-native backend remains a valid future option when distributed ingestion, PromQL, or object-storage retention outweighs the value of SQL-native joins.

## Three-round engineering review

### Round 1 — system boundary and operational coherence

**Engineering Manager critique.** The decision was directionally correct but too narrow. The ADR described resolution choices without naming the freshness contract, raw-retention boundary, fallback behavior, or ownership of refresh failures. The documentation also used “legacy 30-second rollups” and “hierarchical aggregates” without clearly distinguishing the rollup used by compaction from the continuous aggregates used by chart routing. The implementation routes short ranges to raw data while Compose compacts after one hour; that makes the documented six-hour raw path unsafe for older points in the range. The operations runbook says to monitor refreshes but does not define what must be monitored.

**Developer / Principal Software Engineer defense.** The core choice is still the lowest-risk way to meet the challenge: SQL-visible aggregates, bounded reads, Grafana compatibility, and no second query system. The one-hour setting is a development default, not a claim that raw data is retained for six hours. The implementation already has the right primitives—transactional compaction, continuous aggregates, weighted counts, range-router functions, and benchmark refreshes. The defect is an undocumented contract mismatch, not a reason to discard hierarchical resolution.

**Outcome.** Retain the decision, explicitly make freshness and the raw-retention boundary correctness requirements, and require either aligned retention or rollup fallback before production use.

### Round 2 — correctness, resolution boundaries, and data loss

**Engineering Manager critique.** The design is lossy, and a range router can cross a boundary where the selected aggregate is not yet populated or where a failed scrape creates gaps. Returning only averages can also hide spikes unless min/max are exposed to the chart path. The ADR should state whether labels remain separate, how averages are combined, and whether the system promises exactness or only bounded historical summaries. Without those statements, the benchmark could pass while user-visible history is incomplete or misleading.

**Developer / Principal Software Engineer defense.** The schema groups by the complete label set, stores min/max/average/count, and computes averages with original sample counts; it therefore avoids the common error of averaging averages equally. The statistics router exposes min/max, while the chart router intentionally returns a representative average. The challenge explicitly permits lossy history, and exact raw data is preserved only within the configured retention period. Making those semantics explicit is more valuable than adding a complex multi-source merge for the first version.

**Outcome.** Keep representative averages for chart series, preserve min/max/count for statistics and validation, document lossiness and label identity, and require readiness/freshness checks rather than silently merging incomplete layers.

### Round 3 — scale, operability, and evolution

**Engineering Manager critique.** One scraper goroutine and synchronous database writes are understandable but impose a per-service latency ceiling. Continuous aggregates, local credentials, an unpinned Timescale image, and Compose-only deployment are also production risks. The documentation gives capacity estimates and SLOs, but the ADR does not state the scale limit or exit criteria. A future team could mistake this challenge topology for a production-ready monitoring platform.

**Developer / Principal Software Engineer defense.** The repository intentionally chooses a small, testable baseline. One goroutine avoids an unbounded queue; transactional batches provide clear failure semantics; Compose makes the acceptance path reproducible; and the storage ADR already identifies VictoriaMetrics or another Prometheus-native backend as the scale migration. Adding a worker pool, queue, HA, authentication, or a custom chart engine now would increase failure modes without improving the stated challenge acceptance path. The correct response is to record explicit limits and migration triggers, not to over-engineer the first version.

**Outcome.** Accept the baseline for the challenge and trusted local deployments only. Treat distributed scraping, durable buffering, authentication, pinned production images, backup/restore drills, refresh-lag alerting, and capacity validation as release gates for any wider deployment.

## Final outcome

The three review rounds reaffirm the architectural decision: hierarchical, precomputed resolutions are the right approach for bounded long-range chart queries in this repository. The decision is accepted with the following non-negotiable implementation invariants:

- The selected source must cover the complete requested interval, or the response must report that historical data is not ready.
- Raw-retention settings and the raw-query boundary must be aligned; the current one-hour Compose default requires either a shorter raw route or 30-second-rollup fallback for older short-range data.
- Continuous-aggregate refresh lag and failures must be observable before production rollout.
- Aggregate calculations must preserve label identity and use original sample counts for weighted averages.
- The documented lossiness, scale limits, and migration triggers remain part of the decision, not incidental caveats.

This ADR therefore keeps the original decision, narrows its production claim, and turns the previously implicit correctness and operational assumptions into explicit acceptance criteria.
