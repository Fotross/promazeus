import argparse
import concurrent.futures
import csv
import datetime
import json
import math
import os
import pathlib
import statistics
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from smoke import APP_URL, GRAFANA_URL, request


METRICS = [
    "cpu_usage_percent", "memory_usage_percent", "disk_usage_percent",
    "disk_activity_percent", "network_receive_percent",
    "network_transmit_percent", "fan_speed_percent",
]


def sql(statement):
    return subprocess.check_output([
        "docker", "compose", "exec", "-T", "timescaledb", "psql",
        "-U", "promazeus", "-d", "promazeus", "-v", "ON_ERROR_STOP=1",
        "-At", "-c", statement,
    ], text=True).strip()


def sql_literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def ensure_result_schema():
    sql((pathlib.Path(__file__).resolve().parents[1] / "migrations/tests.sql").read_text())


class Simulator(ThreadingHTTPServer):
    request_queue_size = 1024
    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        device = self.path.rsplit("/", 1)[-1]
        if not device.isdigit():
            self.send_error(404)
            return
        text = "".join(
            f'# TYPE {name} gauge\n{name}{{device="device-{device}"}} '
            f'{50 + 45 * math.sin(time.time() / 9 + int(device) + offset):.3f}\n'
            for offset, name in enumerate(METRICS)
        )
        body = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


def chart(service_id):
    started = time.perf_counter()
    result = request(GRAFANA_URL + "/api/ds/query", "POST", {
        "from": str(int((time.time() - 3600) * 1000)),
        "to": str(int(time.time() * 1000)),
        "queries": [{
            "refId": "A", "datasource": {"type": "postgres", "uid": "timescaledb"},
            "format": "time_series",
            "rawSql": "SELECT $__timeGroupAlias(ts, '1m'), "
                      "metric_name || ' ' || labels::text AS metric, "
                      "SUM(value * sample_count) / NULLIF(SUM(sample_count), 0) AS value "
                      f"FROM metric_samples WHERE $__timeFilter(ts) AND service_id = {service_id} "
                      "GROUP BY 1, metric_name, labels ORDER BY 1",
        }],
    }, grafana=True)["results"]["A"]
    if result.get("error") or not result.get("frames"):
        raise RuntimeError(str(result))
    if not any(frame["data"]["values"] and frame["data"]["values"][0] for frame in result["frames"]):
        raise RuntimeError("Grafana chart returned no points")
    return (time.perf_counter() - started) * 1000


def percentile(values, fraction):
    return sorted(values)[max(0, math.ceil(len(values) * fraction) - 1)]


def main():
    parser = argparse.ArgumentParser(description="Bounded end-to-end scraper load test")
    parser.add_argument("--stages", default="10,50,100,250")
    parser.add_argument("--duration", type=int, default=30)
    parser.add_argument("--scrape-interval", type=int, default=1)
    args = parser.parse_args()
    stages = [int(value) for value in args.stages.split(",")]
    if sorted(set(stages)) != stages or stages[0] < 1 or stages[-1] > 1000 or args.duration < 10 or args.scrape_interval < 1:
        parser.error("Use increasing stages between 1 and 1000, duration >= 10 seconds, and scrape interval >= 1 second")
    request(APP_URL + "/healthz")
    run_id = datetime.datetime.now(datetime.timezone.utc).strftime("load-%Y%m%dT%H%M%SZ")
    destination = pathlib.Path("docs/load-results") / run_id
    destination.mkdir(parents=True)
    machine = subprocess.check_output([
        "docker", "info", "--format", "CPUs={{.NCPU}} MemoryBytes={{.MemTotal}} Architecture={{.Architecture}}",
    ], text=True).strip()
    ensure_result_schema()
    sql("INSERT INTO load_test_runs (run_id, started_at, hardware, stages, duration_seconds) VALUES (" + ",".join([
        sql_literal(run_id), "CURRENT_TIMESTAMP", sql_literal(machine),
        sql_literal(",".join(map(str, stages))), str(args.duration),
    ]) + ")")
    server = Simulator(("0.0.0.0", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    target_host = os.environ.get("TARGET_HOST", "host.docker.internal")
    service_ids = []
    observations, summaries, resources = [], [], []
    print(f"Run {run_id}: {machine}", flush=True)
    try:
        for total in stages:
            for device in range(len(service_ids), total):
                service = request(APP_URL + "/api/services", "POST", {
                    "name": f"{run_id}-{device:04d}",
                    "target_url": f"http://{target_host}:{server.server_port}/metrics/{device}",
                    "interval_seconds": args.scrape_interval,
                })
                service_ids.append(int(service["id"]))
            warmup = max(3, args.scrape_interval * 2 + 1)
            print(f"Stage {total}: warming up for {warmup} seconds", flush=True)
            time.sleep(warmup)
            id_list = ",".join(map(str, service_ids))
            count_sql = f"SELECT COALESCE(SUM(sample_count), 0) FROM metric_samples WHERE service_id IN ({id_list})"
            previous_count = int(sql(count_sql))
            previous_time = time.monotonic()
            stage_start = previous_time
            latencies, rates = [], []
            query_errors, max_scrape_errors = 0, 0
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                while time.monotonic() - stage_start < args.duration:
                    time.sleep(5)
                    current_count = int(sql(count_sql))
                    current_time = time.monotonic()
                    rate = (current_count - previous_count) / (current_time - previous_time)
                    previous_count, previous_time = current_count, current_time
                    rates.append(rate)
                    batch_latencies = []
                    batch_errors = 0
                    for future in [pool.submit(chart, service_ids[index % total]) for index in range(4)]:
                        try:
                            batch_latencies.append(future.result())
                        except Exception as error:
                            print(f"Query error: {error}", flush=True)
                            batch_errors += 1
                    latencies.extend(batch_latencies)
                    query_errors += batch_errors
                    scrape_errors = int(sql(f"SELECT count(*) FROM services WHERE id IN ({id_list}) AND last_error IS NOT NULL"))
                    max_scrape_errors = max(max_scrape_errors, scrape_errors)
                    stats = subprocess.check_output([
                        "docker", "stats", "--no-stream", "--format", "{{json .}}",
                        *[f"promazeus-{name}-1" for name in ["promazeus", "timescaledb", "grafana"]],
                    ], text=True)
                    containers = [json.loads(line) for line in stats.splitlines()]
                    resources.append({"ts": time.time(), "services": total, "containers": containers})
                    cpu = sum(float(item["CPUPerc"].rstrip("%")) for item in containers)
                    memory = sum(float(item["MemPerc"].rstrip("%")) for item in containers)
                    p95 = percentile(batch_latencies, .95) if batch_latencies else 0
                    observation = {
                        "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                        "run_id": run_id, "services": total, "write_rate": rate,
                        "query_p95_ms": p95, "scrape_errors": scrape_errors,
                        "query_errors": batch_errors, "cpu_percent": cpu, "memory_percent": memory,
                    }
                    if scrape_errors:
                        observation["scrape_error_details"] = sql(
                            "SELECT COALESCE(json_agg(details), '[]'::json) FROM ("
                            f"SELECT id, last_error FROM services WHERE id IN ({id_list}) "
                            "AND last_error IS NOT NULL LIMIT 10) details"
                        )
                        print("  Scrape errors: " + observation["scrape_error_details"], flush=True)
                    observations.append(observation)
                    sql("INSERT INTO load_test_observations VALUES (" + ",".join([
                        f"'{observation['ts']}'", f"'{run_id}'", str(total), str(rate), str(p95),
                        str(scrape_errors), str(batch_errors), str(cpu), str(memory),
                    ]) + ")")
                    print(f"  {total} services: {rate:.1f} samples/s, chart p95 {p95:.1f} ms, scrape errors {scrape_errors}", flush=True)
            summary = {
                "services": total, "interval_seconds": args.scrape_interval,
                "expected_samples_per_second": total * 7 / args.scrape_interval,
                "mean_samples_per_second": statistics.mean(rates),
                "chart_p95_ms": percentile(latencies, .95) if latencies else None,
                "chart_requests": len(latencies) + query_errors,
                "chart_errors": query_errors, "max_scrape_errors": max_scrape_errors,
            }
            summaries.append(summary)
            sql("INSERT INTO load_test_stage_results VALUES (" + ",".join([
                sql_literal(run_id), str(summary["services"]), str(summary["interval_seconds"]),
                str(summary["expected_samples_per_second"]), str(summary["mean_samples_per_second"]),
                "NULL" if summary["chart_p95_ms"] is None else str(summary["chart_p95_ms"]),
                str(summary["chart_requests"]), str(summary["chart_errors"]), str(summary["max_scrape_errors"]),
            ]) + ") ON CONFLICT (run_id, services) DO UPDATE SET "
                "interval_seconds = EXCLUDED.interval_seconds, expected_samples_per_second = EXCLUDED.expected_samples_per_second, "
                "mean_samples_per_second = EXCLUDED.mean_samples_per_second, chart_p95_ms = EXCLUDED.chart_p95_ms, "
                "chart_requests = EXCLUDED.chart_requests, chart_errors = EXCLUDED.chart_errors, "
                "max_scrape_errors = EXCLUDED.max_scrape_errors")
            if query_errors or max_scrape_errors or statistics.mean(rates) < total * 7 / args.scrape_interval * .85:
                print("Stopping ramp: errors or throughput below 85% of expected", flush=True)
                break
    finally:
        if service_ids:
            sql("UPDATE services SET enabled = false WHERE id IN (" + ",".join(map(str, service_ids)) + ")")
            time.sleep(6)
        server.shutdown()
        server.server_close()
        report = {
            "run_id": run_id, "hardware": machine, "duration_per_stage_seconds": args.duration,
            "summaries": summaries, "observations": observations, "resources": resources,
            "service_ids": service_ids,
            "limitations": f"Short local test, seven gauge metrics per service, {args.scrape_interval}-second scrapes, four concurrent chart requests per observation. Not a maximum-capacity or one-year-history benchmark. Host-side Python simulator shares machine resources. CPU/memory snapshots are collected after each query batch, not continuously.",
        }
        sql("UPDATE load_test_runs SET finished_at = CURRENT_TIMESTAMP, status = "
            + sql_literal("completed" if not report.get("error") else "failed")
            + ", result = " + sql_literal(json.dumps(report)) + "::jsonb WHERE run_id = " + sql_literal(run_id))
        (destination / "results.json").write_text(json.dumps(report, indent=2) + "\n")
        if observations:
            with (destination / "observations.csv").open("w", newline="") as output:
                columns = list(dict.fromkeys(key for observation in observations for key in observation))
                writer = csv.DictWriter(output, fieldnames=columns)
                writer.writeheader()
                writer.writerows(observations)
        print(json.dumps({"results": str(destination), "summaries": summaries}, indent=2), flush=True)


if __name__ == "__main__":
    main()
