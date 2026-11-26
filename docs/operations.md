# Operations Runbook

## Start and verify

```bash
bash scripts/start-stack.sh
docker compose ps
python3 scripts/smoke.py
```

The stack exposes Promazeus on `http://localhost:8080`, Grafana on `http://localhost:3000`, and TimescaleDB on `localhost:5432`. Development Grafana credentials are `admin` / `admin`.

## Normal checks

- `GET /healthz` confirms application-to-database connectivity.
- `docker compose ps` should show TimescaleDB, Promazeus, Grafana, and demo metrics healthy.
- Run `python3 scripts/check_dashboards.py` after dashboard or SQL changes.
- Review Grafana load-test and resolution dashboards after a benchmark.

## Safe restart versus reset

To restart without deleting data:

```bash
bash scripts/start-stack.sh
```

To deliberately delete all local application data, including Grafana state:

```bash
docker compose down -v --remove-orphans
bash scripts/start-stack.sh
```

Never use the volume-removal command as a routine restart or on a production volume.

## Backups and recovery

The Compose setup is not a backup system. For a real deployment, back up PostgreSQL metadata and metric data, retain WAL/archive logs, and test restoration. Before a schema or backend migration, capture a consistent backup and record the source and destination high-water timestamps. Restore into an isolated database, run smoke and dashboard checks, and compare service counts, sample counts, and per-series checksums.

## Common failures

### Docker image resolution fails

Use cached images and the local runtime build path:

```bash
bash scripts/pull-images.sh
bash scripts/start-stack.sh
```

The application image is built locally, so normal startup does not need the Go builder image from Docker Hub.

### Grafana returns HTTP 400

Check the provisioned dashboard SQL and the range-router functions:

```bash
python3 scripts/check_dashboards.py
docker compose logs --tail=100 grafana timescaledb
```

Replay the idempotent application schema after migration changes:

```bash
docker compose exec -T timescaledb psql -U promazeus -d promazeus \
  -v ON_ERROR_STOP=1 < migrations/application.sql
```

### Disk pressure

Stop large benchmarks, inspect Docker storage, and check the database volume before deleting anything. Long-range one-second tests are intentionally large; use `--days 1` and `--cleanup` for rehearsals. Do not delete production data as a disk-pressure response without an approved retention procedure.

### Scrape errors

Confirm that the target URL is reachable from the Promazeus container, that the endpoint returns Prometheus text, and that the target is not overloaded. A scrape error is retried on the next interval; it does not create a synthetic sample.

## Incident priorities

Page for database or application unavailability, sustained write failures, data corruption or loss, backup failure, or disk exhaustion risk. Ticket or notify for isolated target failures, intermittent scrape timeouts, delayed aggregate refresh, and individual slow chart requests.

## Change checklist

1. Run unit and dashboard tests.
2. Run the smoke test against a clean or disposable stack.
3. Apply schema changes through `migrations/application.sql` and test-only tables through `migrations/tests.sql`.
4. Confirm Grafana provisioning and range-router behavior.
5. Record the change, rollback command, and observed metrics.
