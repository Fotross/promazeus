#!/usr/bin/env python3
"""Seed long-range samples and measure a Grafana chart query for one service."""

import argparse
import datetime
import json
import math
import os
import subprocess
import time
import uuid

from smoke import GRAFANA_URL, authorization, request


METRICS = (
    "cpu_usage_percent", "memory_usage_percent", "disk_usage_percent",
    "disk_activity_percent", "network_receive_percent",
    "network_transmit_percent", "fan_speed_percent",
)


def sql(statement):
    return subprocess.check_output([
        "docker", "compose", "exec", "-T", "timescaledb", "psql",
        "-U", "promazeus", "-d", "promazeus", "-v", "ON_ERROR_STOP=1",
        "-At", "-c", statement,
    ], text=True).strip()


def literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def sample_count(days, service_count, interval_seconds, metric_count):
    return math.ceil(days * 24 * 60 * 60 / interval_seconds) * service_count * metric_count


def grafana_query(raw_sql, from_ms, to_ms, timeout_seconds=180):
    started = time.perf_counter()
    body = json.dumps({
        "from": str(from_ms), "to": str(to_ms),
        "queries": [{
            "refId": "A", "datasource": {"type": "postgres", "uid": "timescaledb"},
            "format": "time_series", "rawSql": raw_sql,
            "intervalMs": 86400000, "maxDataPoints": 1000,
        }],
    }).encode()
    import urllib.request
    req = urllib.request.Request(
        GRAFANA_URL + "/api/ds/query", data=body,
        headers={"Content-Type": "application/json", "Authorization": authorization},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_seconds) as response:
        payload = json.loads(response.read())
    elapsed_ms = (time.perf_counter() - started) * 1000
    result = payload["results"]["A"]
    if result.get("error"):
        raise RuntimeError(str(result["error"]))
    rows = sum(len(frame["data"]["values"][0]) for frame in result.get("frames", []) if frame["data"]["values"])
    return elapsed_ms, rows


def ensure_benchmark_schema():
    migration = os.path.join(os.path.dirname(__file__), "..", "migrations", "tests.sql")
    sql(open(migration, encoding="utf-8").read())


def insert_services(benchmark_id, count, interval_seconds):
    rows = []
    for index in range(count):
        name = f"{benchmark_id}-{index + 1:02d}"
        row = sql(
            "INSERT INTO services (name, target_url, scrape_interval_seconds, enabled) VALUES ("
            + ",".join([literal(name), literal("http://127.0.0.1/one-year-benchmark"), str(interval_seconds), "FALSE"])
            + ") RETURNING id"
        )
        rows.append(int(row.splitlines()[0].strip()))
    return rows


def seed_samples(service_ids, days, interval_seconds, metric_names, chunk_days):
    start = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
    end = datetime.datetime.now(datetime.timezone.utc)
    start_text = start.isoformat()
    end_text = end.isoformat()
    ids = ",".join(str(service_id) for service_id in service_ids)
    metric_sql = "ARRAY[" + ",".join(literal(metric) for metric in metric_names) + "]::text[]"
    chunk = datetime.timedelta(days=chunk_days)
    cursor = start
    total = 0
    while cursor < end:
        chunk_end = min(cursor + chunk, end)
        query = f"""
            INSERT INTO metric_samples
                (ts, service_id, metric_name, labels, value, sample_kind, resolution_seconds, sample_count)
            SELECT ticks.ts, services.id, metrics.metric_name,
                   jsonb_build_object('device', services.name),
                   50 + 45 * sin(EXTRACT(EPOCH FROM ticks.ts) / 9 + services.id + metrics.ordinal),
                   'raw', 0, 1
            FROM generate_series(
                {literal(cursor.isoformat())}::timestamptz,
                {literal(chunk_end.isoformat())}::timestamptz - interval '1 second',
                make_interval(secs => {interval_seconds})
            ) AS ticks(ts)
            CROSS JOIN (SELECT id, name FROM services WHERE id IN ({ids})) AS services
            CROSS JOIN unnest({metric_sql}) WITH ORDINALITY AS metrics(metric_name, ordinal)
        """
        sql(query)
        count = sample_count((chunk_end - cursor).total_seconds() / 86400, len(service_ids), interval_seconds, len(metric_names))
        total += int(count)
        print(f"Seeded through {chunk_end.isoformat()} ({total:,} rows)", flush=True)
        cursor = chunk_end
    return start, end, total


def refresh_historical_rollups(start, end):
    for view_name in ("metric_samples_5m", "metric_samples_1h", "metric_samples_1d"):
        print(f"Refreshing {view_name} for historical range", flush=True)
        sql(
            "CALL refresh_continuous_aggregate("
            + literal(view_name) + ", " + literal(start.isoformat()) + "::timestamptz, "
            + literal(end.isoformat()) + "::timestamptz)"
        )


def record(benchmark_id, service_id, query_name, started, days, interval_seconds, metric_count, sample_rows, response_ms, result_rows, error=None):
    finished = datetime.datetime.now(datetime.timezone.utc)
    values = [benchmark_id, service_id, query_name, started.isoformat(), finished.isoformat(), days, interval_seconds, metric_count, sample_rows, response_ms, result_rows, "error" if error else "ok", error or ""]
    sql("INSERT INTO chart_benchmark_results VALUES (" + ",".join([
        literal(values[0]), str(values[1]), literal(values[2]), literal(values[3]), literal(values[4]),
        str(values[5]), str(values[6]), str(values[7]), str(values[8]), str(values[9]), str(values[10]), literal(values[11]), literal(values[12]),
    ]) + ") ON CONFLICT (benchmark_id, service_id, query_name) DO UPDATE SET "
        "finished_at=EXCLUDED.finished_at, response_ms=EXCLUDED.response_ms, result_rows=EXCLUDED.result_rows, status=EXCLUDED.status, error=EXCLUDED.error")


def main():
    parser = argparse.ArgumentParser(description="Seed three services with one year of one-second samples and benchmark Grafana")
    parser.add_argument("--services", type=int, default=3)
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--interval", type=int, default=1)
    parser.add_argument("--metrics", default=",".join(METRICS))
    parser.add_argument("--chunk-days", type=int, default=7)
    parser.add_argument("--skip-refresh", action="store_true", help="skip historical continuous-aggregate refresh")
    parser.add_argument("--yes", action="store_true", help="confirm the potentially very large insert")
    parser.add_argument("--cleanup", action="store_true", help="delete benchmark services and their samples after measuring")
    args = parser.parse_args()
    metric_names = tuple(item.strip() for item in args.metrics.split(",") if item.strip())
    rows = sample_count(args.days, args.services, args.interval, len(metric_names))
    if args.services < 1 or args.days < 1 or args.interval < 1 or not metric_names or args.chunk_days < 1:
        parser.error("services, days, interval, metrics, and chunk-days must be positive")
    if not args.yes:
        print(f"This will insert approximately {rows:,} rows ({args.services} services, {args.days} days, {args.interval}s, {len(metric_names)} metrics). Re-run with --yes.")
        return

    ensure_benchmark_schema()
    benchmark_id = "year-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    service_ids = insert_services(benchmark_id, args.services, args.interval)
    started, ended, inserted = seed_samples(service_ids, args.days, args.interval, metric_names, args.chunk_days)
    if not args.skip_refresh:
        refresh_historical_rollups(started, ended)
    from_ms, to_ms = int(started.timestamp() * 1000), int(ended.timestamp() * 1000)
    print(f"Benchmark {benchmark_id}: services={service_ids}, rows={inserted:,}", flush=True)
    dashboard_sql = (
        "SELECT $__timeGroupAlias(ts, '1d'), metric_name || ' ' || labels::text AS metric, "
        "SUM(value * sample_count) / NULLIF(SUM(sample_count), 0) AS value "
        "FROM metric_samples_range($__timeFrom(), $__timeTo(), SERVICE_ID) WHERE $__timeFilter(ts) "
        "GROUP BY 1, metric_name, labels ORDER BY 1, 2"
    )
    for service_id in service_ids:
        query_started = datetime.datetime.now(datetime.timezone.utc)
        try:
            response_ms, result_rows = grafana_query(dashboard_sql.replace("SERVICE_ID", str(service_id)), from_ms, to_ms)
            record(benchmark_id, service_id, "overview_raw_1d", query_started, args.days, args.interval, len(metric_names), inserted // len(service_ids), response_ms, result_rows)
            print(f"service {service_id}: Grafana overview response {response_ms:.1f} ms, {result_rows} rows", flush=True)
        except Exception as error:
            record(benchmark_id, service_id, "overview_raw_1d", query_started, args.days, args.interval, len(metric_names), inserted // len(service_ids), 0, 0, str(error))
            print(f"service {service_id}: Grafana query failed: {error}", flush=True)
    print(json.dumps({"benchmark_id": benchmark_id, "service_ids": service_ids, "rows": inserted, "from": started.isoformat(), "to": ended.isoformat()}, indent=2))
    if args.cleanup:
        sql("DELETE FROM services WHERE id IN (" + ",".join(map(str, service_ids)) + ")")
        print("Removed benchmark services and cascaded samples", flush=True)


if __name__ == "__main__":
    main()
