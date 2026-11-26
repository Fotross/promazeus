# ADR-0001: Go Service and Docker Compose Baseline

- Status: Accepted
- Date: 2026-11-23

## Context

The challenge requires Go and a single-command startup in a reproducible repository. The first version must be easy to run locally and easy to replace with a production deployment later.

## Decision

Implement the service and simulator in Go. Use Docker Compose for the local application, TimescaleDB, Grafana, and simulator topology. Build the Go binaries locally into a small runtime image and use health checks and named volumes.

## Consequences

The repository has a small deployment surface and deterministic service names. Compose is not treated as a highly available production orchestrator; production can reuse the binaries and containers in a stronger scheduler.

## Alternatives considered

Kubernetes was rejected for the challenge because it adds operational complexity without improving the local acceptance path. A scripting-language scraper was rejected because Go is an explicit requirement and the scraper is concurrency-sensitive.
