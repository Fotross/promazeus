import base64
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid


ROOT = Path(__file__).resolve().parents[1]


def run(command, **kwargs):
    kwargs.setdefault("check", True)
    return subprocess.run(command, cwd=ROOT, text=True, **kwargs)


def request(url, data=None, grafana=False, method=None):
    headers = {"Content-Type": "application/json"}
    if grafana:
        headers["Authorization"] = "Basic " + base64.b64encode(b"admin:admin").decode()
    body = json.dumps(data).encode() if data is not None else None
    with urllib.request.urlopen(
        urllib.request.Request(url, data=body, headers=headers, method=method), timeout=20
    ) as response:
        content = response.read()
        return json.loads(content) if content else None


def wait_for(description, predicate, timeout=40):
    deadline = time.monotonic() + timeout
    last_error = None
    while time.monotonic() < deadline:
        try:
            result = predicate()
        except (urllib.error.URLError, TimeoutError) as error:
            last_error = error
            result = False
        if result:
            print("PASS:", description, flush=True)
            return result
        time.sleep(0.5)
    raise AssertionError(f"Timed out: {description}; last connection error: {last_error}")


def main():
    project = "promazeus-e2e-" + uuid.uuid4().hex[:10]
    image = project + ":test"
    architecture = run(["docker", "info", "--format", "{{.Architecture}}"], capture_output=True).stdout.strip()
    architecture = {"aarch64": "arm64", "arm64": "arm64", "x86_64": "amd64", "amd64": "amd64"}[architecture]
    with tempfile.TemporaryDirectory(prefix=project + "-") as directory:
        directory = Path(directory)
        environment = dict(os.environ, CGO_ENABLED="0", GOOS="linux", GOARCH=architecture,
                           GOCACHE="/tmp/promazeus-gocache", GOPROXY="off")
        for binary in ("promazeus", "demo-metrics"):
            run(["go", "build", "-o", str(directory / binary), "./cmd/" + binary], env=environment)
        certificate = next(path for path in (
            Path(os.environ.get("SSL_CERT_FILE", "/etc/ssl/cert.pem")),
            Path("/etc/ssl/certs/ca-certificates.crt"),
        ) if path.is_file())
        shutil.copyfile(certificate, directory / "ca-certificates.crt")
        run(["docker", "build", "-f", str(ROOT / "Dockerfile.runtime"), "-t", image, str(directory)])
        database_env = {"POSTGRES_DB": "promazeus", "POSTGRES_USER": "promazeus", "POSTGRES_PASSWORD": "promazeus"}
        compose_config = {
            "services": {
                "timescaledb": {
                    "image": "timescale/timescaledb:latest-pg16",
                    "environment": database_env,
                    "volumes": [str(ROOT / "migrations/application.sql") + ":/docker-entrypoint-initdb.d/001_application.sql:ro", "db:/var/lib/postgresql/data"],
                    "healthcheck": {"test": ["CMD-SHELL", "pg_isready -U promazeus -d promazeus"], "interval": "1s", "timeout": "5s", "retries": 60},
                },
                "demo-metrics": {"image": image, "entrypoint": ["/demo-metrics"]},
                "promazeus": {
                    "image": image,
                    "environment": {
                        "DATABASE_URL": "postgres://promazeus:promazeus@timescaledb:5432/promazeus?sslmode=disable",
                        "HTTP_ADDR": ":8080", "COMPACTION_ENABLED": "true", "COMPACTION_AFTER": "12h",
                        "COMPACTION_BUCKET": "30s", "COMPACTION_INTERVAL": "1s",
                    },
                    "ports": ["127.0.0.1::8080"],
                    "depends_on": {"timescaledb": {"condition": "service_healthy"}},
                },
                "grafana": {
                    "image": "grafana/grafana:11.5.2",
                    "environment": {"GF_SECURITY_ADMIN_USER": "admin", "GF_SECURITY_ADMIN_PASSWORD": "admin"},
                    "ports": ["127.0.0.1::3000"],
                    "volumes": [str(ROOT / "grafana/provisioning") + ":/etc/grafana/provisioning:ro",
                                str(ROOT / "grafana/dashboards") + ":/var/lib/grafana/dashboards:ro"],
                    "depends_on": {"timescaledb": {"condition": "service_healthy"}},
                },
            },
            "volumes": {"db": {}},
        }
        config_path = directory / "compose.json"
        config_path.write_text(json.dumps(compose_config))
        compose = ["docker", "compose", "-p", project, "-f", str(config_path)]

        def sql(statement):
            result = run(compose + ["exec", "-T", "timescaledb", "psql", "-XAt", "-U", "promazeus",
                                    "-d", "promazeus", "-v", "ON_ERROR_STOP=1", "-c", statement], capture_output=True)
            return result.stdout.strip()

        def scalar(statement):
            return int(sql(statement))

        def endpoint(service, port):
            address = run(compose + ["port", service, str(port)], capture_output=True).stdout.strip()
            return "http://" + address

        def rows(statement):
            return json.loads(sql("SELECT COALESCE(json_agg(result), '[]'::json) FROM (" + statement + ") result"))

        try:
            run(compose + ["up", "-d", "--wait", "--wait-timeout", "120"])
            app_url = endpoint("promazeus", 8080)
            grafana_url = endpoint("grafana", 3000)
            wait_for("API health", lambda: request(app_url + "/healthz") is None)
            wait_for("Grafana datasource health", lambda: request(
                grafana_url + "/api/datasources/uid/timescaledb/health", grafana=True
            ).get("status") == "OK")
            service = request(app_url + "/api/services", {
                "name": project, "target_url": "http://demo-metrics:9100/metrics", "interval_seconds": 1,
            })
            service_id = int(service["id"])
            scope = f"service_id = {service_id}"
            wait_for("live exporter -> scraper -> TimescaleDB", lambda: scalar(
                f"SELECT count(DISTINCT metric_name) FROM metric_samples WHERE {scope}"
            ) == 7)
            sql(f"""
                INSERT INTO metric_samples (ts, service_id, metric_name, labels, value)
                SELECT date_trunc('minute', now() - interval '13 hours') + offset_seconds * interval '1 second',
                       {service_id}, 'e2e_old', jsonb_build_object('device', device), value
                FROM (VALUES (1, 'a', 10.0), (2, 'a', 20.0), (3, 'a', 30.0), (31, 'a', 90.0),
                             (1, 'b', -5.0), (31, 'b', 5.0), (32, 'b', 15.0)) AS seeded(offset_seconds, device, value);
                INSERT INTO metric_samples (ts, service_id, metric_name, labels, value)
                VALUES (now(), {service_id}, 'e2e_recent', '{{}}', 1000),
                       (now(), {service_id}, 'e2e_recent', '{{}}', 2000);
            """)
            wait_for("background worker collapses old data", lambda: scalar(
                f"SELECT count(*) FROM metric_samples_rollup WHERE {scope} AND metric_name = 'e2e_old'"
            ) == 4)
            assert scalar(f"SELECT count(*) FROM metric_samples WHERE {scope} AND metric_name = 'e2e_old' AND sample_kind = 'raw'") == 0
            assert scalar(f"SELECT count(*) FROM metric_samples WHERE {scope} AND metric_name = 'e2e_old' AND sample_kind = 'aggregate'") == 4
            assert scalar(f"SELECT count(*) FROM metric_samples WHERE {scope} AND metric_name = 'e2e_recent'") == 2
            expected = [
                {"device": "a", "min_value": 10, "max_value": 30, "avg_value": 20, "sample_count": 3},
                {"device": "a", "min_value": 90, "max_value": 90, "avg_value": 90, "sample_count": 1},
                {"device": "b", "min_value": -5, "max_value": -5, "avg_value": -5, "sample_count": 1},
                {"device": "b", "min_value": 5, "max_value": 15, "avg_value": 10, "sample_count": 2},
            ]
            rollup_sql = ("SELECT labels->>'device' AS device, min_value, max_value, avg_value, sample_count "
                          f"FROM metric_samples_rollup WHERE {scope} AND metric_name = 'e2e_old' ORDER BY device, bucket_start")
            actual = rows(rollup_sql)
            assert actual == expected, (actual, expected)
            print("PASS: exact min/max/average/count, label separation, raw deletion, recent preservation", flush=True)
            time.sleep(2.5)
            assert rows(rollup_sql) == expected, "Repeated compaction changed rollups"
            print("PASS: repeated compaction is idempotent", flush=True)

            dashboard = request(grafana_url + "/api/dashboards/uid/promazeus", grafana=True)["dashboard"]
            chart_sql = dashboard["panels"][0]["targets"][0]["rawSql"].replace("${service_id}", str(service_id))
            result = request(grafana_url + "/api/ds/query", {
                "from": str(int((time.time() - 14 * 3600) * 1000)), "to": str(int(time.time() * 1000)),
                "queries": [{"refId": "A", "datasource": {"type": "postgres", "uid": "timescaledb"},
                             "rawSql": chart_sql, "format": "table", "intervalMs": 60000, "maxDataPoints": 1000}],
            }, grafana=True)["results"]["A"]
            assert not result.get("error"), result
            chart_rows = []
            for frame in result.get("frames", []):
                chart_rows.extend(dict(zip([field["name"] for field in frame["schema"]["fields"]], values))
                                  for values in zip(*frame["data"]["values"]))
            for device, average in [("a", 37.5), ("b", 5)]:
                matches = [row for row in chart_rows if row.get("metric") == 'e2e_old {"device": "' + device + '"}']
                assert len(matches) == 1 and math.isclose(matches[0]["value"], average), (device, average, matches)
            assert any(row.get("metric", "").startswith("e2e_recent ") for row in chart_rows), chart_rows
            print("PASS: provisioned Grafana chart displays weighted historical rollups and recent raw data", flush=True)

            sql(f"""
                INSERT INTO metric_samples (ts, service_id, metric_name, labels, value)
                SELECT bucket_start + interval '4 seconds', service_id, metric_name, labels, 50
                FROM metric_samples_rollup WHERE {scope} AND metric_name = 'e2e_old'
                  AND labels->>'device' = 'a' ORDER BY bucket_start LIMIT 1;
            """)
            wait_for("late sample is consumed", lambda: scalar(
                f"SELECT count(*) FROM metric_samples WHERE {scope} AND metric_name = 'e2e_old' AND sample_kind = 'raw'"
            ) == 0)
            expected[0].update(max_value=50, avg_value=27.5, sample_count=4)
            assert rows(rollup_sql) == expected, (rows(rollup_sql), expected)
            print("PASS: late samples merge with existing rollups without losing history", flush=True)

            sql(f"""
                CREATE FUNCTION public.e2e_reject_rollup() RETURNS trigger LANGUAGE plpgsql AS $function$
                BEGIN RAISE EXCEPTION 'e2e injected rollup failure'; END; $function$;
                CREATE TRIGGER e2e_reject_rollup BEFORE INSERT ON metric_samples_rollup
                FOR EACH ROW EXECUTE FUNCTION public.e2e_reject_rollup();
                INSERT INTO metric_samples (ts, service_id, metric_name, labels, value)
                VALUES (now() - interval '14 hours', {service_id}, 'e2e_retry', '{{}}', 7);
            """)
            time.sleep(2.5)
            assert scalar(f"SELECT count(*) FROM metric_samples WHERE {scope} AND metric_name = 'e2e_retry'") == 1
            logs = run(compose + ["logs", "--no-color", "promazeus"], capture_output=True).stdout
            assert "e2e injected rollup failure" in logs, logs
            sql("DROP TRIGGER e2e_reject_rollup ON metric_samples_rollup; DROP FUNCTION public.e2e_reject_rollup();")
            wait_for("worker retries after failure without losing raw data", lambda: scalar(
                f"SELECT count(*) FROM metric_samples_rollup WHERE {scope} AND metric_name = 'e2e_retry'"
            ) == 1)
            assert scalar(f"SELECT count(*) FROM metric_samples WHERE {scope} AND metric_name = 'e2e_retry' AND sample_kind = 'raw'") == 0

            request(app_url + f"/api/services/{service_id}", method="DELETE")
            for table in ("metric_samples", "metric_samples_rollup"):
                assert scalar(f"SELECT count(*) FROM {table} WHERE {scope}") == 0
            print("PASS: service deletion cascades to raw and rolled-up data", flush=True)
            run(["python3", "scripts/smoke.py"], env=dict(os.environ, APP_URL=app_url, GRAFANA_URL=grafana_url))
            print("PASS: compaction E2E suite completed using isolated Docker project " + project, flush=True)
        except BaseException:
            run(compose + ["logs", "--no-color", "--tail", "80", "promazeus", "timescaledb"], check=False)
            raise
        finally:
            run(compose + ["down", "-v", "--remove-orphans"], check=False)
            run(["docker", "image", "rm", image], check=False)


if __name__ == "__main__":
    main()
