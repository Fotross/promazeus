# Architecture Decision Records

These records capture decisions that materially affect system behavior. The detailed implementation flow is in [`../architecture.md`](../architecture.md); the challenge-facing summary is in [`../solution.md`](../solution.md).

| ADR | Decision |
| --- | --- |
| [0001](0001-go-compose.md) | Use Go and Docker Compose as the baseline runtime |
| [0002](0002-timescaledb-storage.md) | Use TimescaleDB/PostgreSQL for metadata and samples |
| [0003](0003-resolution-aggregation.md) | Use hierarchical aggregates and range-aware query routing |
| [0004](0004-scraper-concurrency.md) | Start with one scraper goroutine per service and synchronous batched writes |
| [0005](0005-grafana-and-embedded-ui.md) | Use Grafana for charts and serve a single-file management UI from Go |
| [0006](0006-prometheus-exposition-format.md) | Accept Prometheus text exposition as the device contract |
