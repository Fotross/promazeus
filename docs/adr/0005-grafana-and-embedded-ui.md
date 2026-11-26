# ADR-0005: Grafana for Charts and Embedded HTML for Management

- Status: Accepted
- Date: 2026-11-23

## Context

The system needs a simple device-management UI and operational charts, while the challenge prioritizes ingestion and long-range query design over frontend infrastructure.

## Decision

Serve one HTML management page from the Go service for service registration, search, selection, and deletion. Use Grafana for time-series dashboards, variables, links, PostgreSQL queries, and automated datasource testing.

## Consequences

The repository avoids a separate frontend build and gains mature charting and dashboard provisioning. The UI is intentionally basic and has no production authentication or multi-tenant authorization; those are required before exposure beyond a trusted development network.

## Alternatives considered

A custom charting frontend was rejected because it duplicates Grafana capabilities and increases maintenance. A full SPA was rejected because the required management interactions fit in one embedded HTML file.
