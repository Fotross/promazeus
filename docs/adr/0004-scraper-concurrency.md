# ADR-0004: One Scraper Goroutine per Service

- Status: Accepted
- Date: 2026-11-23

## Context

The challenge needs understandable scheduling, configurable one-second collection, and reliable writes. A large fleet will eventually require bounded concurrency and backpressure, but the first implementation should make ownership and failure behavior obvious.

## Decision

Run one scraper goroutine per enabled service. Add startup jitter, use a fixed interval between subsequent scrapes, parse the response, and write samples synchronously in batches of up to 1,000 rows in one transaction. Retry through the next scheduled scrape rather than buffering indefinitely in memory.

## Consequences

The model is easy to reason about and prevents an unbounded global queue, but each goroutine has synchronous database latency in its critical path. At larger scale, shard services across processes or introduce a bounded worker pool and durable queue.

## Alternatives considered

A global unbounded queue was rejected because database outages could exhaust memory and hide backpressure. A worker pool was deferred until measurements justify its complexity and its scheduling semantics are specified.
