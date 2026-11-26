# ADR-0006: Prometheus Text as the Device Contract

- Status: Accepted
- Date: 2026-11-23

## Context

Devices need a low-friction way to expose seven gauges, and the challenge allows a simulator and service endpoints to live in the same repository. A protocol already supported by common exporters reduces custom agent work.

## Decision

Accept HTTP endpoints that return Prometheus text exposition. Parse metric names, labels, and numeric values in Go; store the original label set with each sample. The simulator emits the seven percentage gauges and can be reached from the Compose network or host.

## Consequences

Existing exporters can be integrated without a Promazeus-specific SDK. The system inherits the limitations of pull scraping: targets must be reachable, scrape timeouts produce gaps, and push-only devices need an adapter or gateway.

## Alternatives considered

A custom JSON ingestion API was rejected because it would require device-specific integration and lose compatibility with existing exporters. OpenTelemetry was not selected for the initial challenge because the required contract is a small Prometheus-compatible gauge set.
