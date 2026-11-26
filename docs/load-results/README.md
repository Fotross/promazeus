# Local Load-Test Results

## Environment and Workload

- Docker: 11 CPUs, 8,217,825,280 bytes of memory, ARM64.
- Seven simulated percentage gauges per service, scraped every five seconds.
- Initial ramp: 10, 50, 100, and 250 services, each observed for approximately 30 seconds after a seven-second warm-up.
- Diagnostic repeat: 250 services, observed for approximately 20 seconds after warm-up.
- Four concurrent Grafana time-series queries per observation, followed by Docker resource snapshots.
- Timestamps and run IDs use UTC.

## Measured Results

| Run | Services | Expected samples/s | Mean observed samples/s | Chart p95 (ms) | Chart errors | Maximum observed services with a scrape error |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Initial ramp | 10 | 14 | 14.6 | 19.9 | 0 | 0 |
| Initial ramp | 50 | 70 | 69.8 | 22.1 | 0 | 0 |
| Initial ramp | 100 | 140 | 135.6 | 20.0 | 0 | 0 |
| Initial ramp | 250 | 350 | 302.6 | 22.5 | 0 | 13 |
| Diagnostic repeat | 250 | 350 | 301.8 | 20.8 | 0 | 0 |

Observed throughput is the arithmetic mean of the interval rate observations. Short windows and the five-second scrape cycle cause fluctuations; some interval rates exceed the nominal expected rate. Chart p95 is calculated across the successful requests in each stage (16 per initial stage, 12 in the repeat). These are small samples, not a long-running latency distribution.

The initial run's 250-service stage showed intermittent scrape errors, so the ramp stopped. Error statuses had cleared by the subsequent diagnostic inspection. The repeat showed no observed scrape errors, but throughput remained below its nominal rate. The evidence does not identify a definitive bottleneck or establish a maximum supported service count. Simulator/host-network behavior, scheduler timing, and database write costs need separate profiling before attributing the shortfall.

## Grafana Verification

- Load results dashboard: `http://localhost:3000/d/promazeus-load`
- Sensor dashboard: `http://localhost:3000/d/promazeus`
- Credentials: `admin` / `admin`

The six original load-test charts were executed through Grafana's datasource API in time-series mode and returned nonempty data covering 19 observations. The current dashboard also includes a persisted stage-summary table and a load-run selector. The sensor panel returned seven numeric series for a retained test service. This verifies dashboard configuration and query data, not browser screenshot rendering.

The two runs retained 34,328 metric samples across 500 test service records. Test targets are disabled after completion so that stopping the simulator does not leave recurring scrape traffic. Select a `load-...` service in the sensor dashboard and use the test's time range. The load dashboard defaults to the last hour; after that, select an absolute range around `2026-11-20 20:47–20:52 UTC` to revisit this test.

New runs are persisted in TimescaleDB as `load_test_runs`, `load_test_stage_results`, and `load_test_observations`. The dashboard's **Load test run** selector filters all charts and the stage-summary table by run. The JSON and CSV files remain local, portable artifacts; Grafana reads the database records so results are visible after the load script exits.

The one-year chart benchmark is separate because it creates a much larger dataset. `python3 scripts/one_year_chart_test.py --yes` inserts three disabled services at one-second cadence for 365 days and seven metrics, then measures the Grafana raw overview query for each service. The expected raw row count is 662,256,000. It stores one result per service in `chart_benchmark_results`; the load dashboard exposes those timings. Start with `--days 1` and use `--cleanup` while validating the flow.

The chart query is now range-aware: it selects raw, 5-minute, hourly, or daily continuous aggregates before Grafana performs the final display grouping. The benchmark refreshes all three historical aggregate views before timing the query, so it measures the intended long-range path rather than an unmaterialized raw scan.

## Artifacts

- Initial ramp: `load-20261120T204704Z/results.json` and `load-20261120T204704Z/observations.csv`
- Grafana verification: `load-20261120T204704Z/grafana-verification.json`
- Diagnostic repeat: `load-20261120T205009Z/results.json` and `load-20261120T205009Z/observations.csv`

Each JSON report includes per-container Docker CPU and memory snapshots. The simulator shares the same host. Resource snapshots are taken after query batches and can miss brief peaks. This test does not verify one-year historical chart latency, production durability, or sustained maximum capacity.

## Reproduce

With the Compose stack running:

```bash
python3 -u scripts/load.py --stages 10,50,100,250 --duration 30 --scrape-interval 1
```

The script requires Python 3 and the Docker CLI. It applies `migrations/tests.sql` if needed, records the run before starting, writes every observation and completed stage summary during execution, and marks the run completed with its JSON report. It retains samples and disables its registered targets when done. The Grafana load dashboard reads the resulting tables directly.
