import base64
import json
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


APP_URL = os.environ.get("APP_URL", "http://localhost:8080")
GRAFANA_URL = os.environ.get("GRAFANA_URL", "http://localhost:3000")
credentials = os.environ.get("GRAFANA_CREDENTIALS", "admin:admin")
interval_seconds = int(os.environ.get("SCRAPE_INTERVAL_SECONDS", "1"))
authorization = "Basic " + base64.b64encode(credentials.encode()).decode()
values = {
    "cpu_usage_percent": 42.5,
    "memory_usage_percent": 61,
    "disk_usage_percent": 73,
    "disk_activity_percent": 12,
    "network_receive_percent": 8,
    "network_transmit_percent": 5,
    "fan_speed_percent": 55,
}


def request(url, method="GET", data=None, grafana=False):
    headers = {"Content-Type": "application/json"}
    if grafana:
        headers["Authorization"] = authorization
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=15) as response:
        content = response.read()
        return json.loads(content) if content else None


class MetricsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/metrics":
            self.send_error(404)
            return
        text = "".join(
            f'# TYPE {name} gauge\n{name}{{device="smoke-device"}} {value}\n'
            for name, value in values.items()
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.end_headers()
        self.wfile.write(text.encode())

    def log_message(self, format, *args):
        pass


def query(sql):
    result = request(
        GRAFANA_URL + "/api/ds/query",
        method="POST",
        grafana=True,
        data={
            "from": str(int((time.time() - 3600) * 1000)),
            "to": str(int(time.time() * 1000)),
            "queries": [{
                "refId": "A",
                "datasource": {"type": "postgres", "uid": "timescaledb"},
                "rawSql": sql,
                "format": "table",
                "intervalMs": 60000,
                "maxDataPoints": 1000,
            }],
        },
    )["results"]["A"]
    if result.get("error"):
        raise RuntimeError(result["error"])
    return result["frames"][0]["data"]["values"]


def main():
    request(APP_URL + "/healthz")
    health = request(GRAFANA_URL + "/api/datasources/uid/timescaledb/health", grafana=True)
    assert health["status"] == "OK", health
    dashboard = request(GRAFANA_URL + "/api/dashboards/uid/promazeus", grafana=True)
    assert dashboard["dashboard"]["panels"], "Dashboard has no panels"
    print("PASS: API, Grafana, provisioned datasource, and dashboard")
    server = ThreadingHTTPServer(("0.0.0.0", 0), MetricsHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    target_host = os.environ.get("TARGET_HOST", "host.docker.internal")
    service_id = None
    try:
        service = request(APP_URL + "/api/services", "POST", {
            "name": "smoke-" + uuid.uuid4().hex[:10],
            "target_url": f"http://{target_host}:{server.server_port}/metrics",
            "interval_seconds": interval_seconds,
        })
        service_id = int(service["id"])
        assert service["interval_seconds"] == interval_seconds, service
        print(f"PASS: service registration (id={service_id})")
        for attempt in range(30):
            services = request(APP_URL + "/api/services")
            current = next(item for item in services if item["id"] == service_id)
            if current.get("last_scrape_at") and not current.get("last_error"):
                break
            time.sleep(1)
        else:
            raise AssertionError(f"Scraping did not succeed: {current}")
        samples = query(
            "SELECT metric_name, SUM(value * sample_count) / NULLIF(SUM(sample_count), 0) AS value FROM metric_samples "
            f"WHERE service_id = {service_id} GROUP BY metric_name ORDER BY metric_name"
        )
        assert dict(zip(samples[0], samples[1])) == values, samples
        print("PASS: all seven metric values stored and read through Grafana")
        before = query(f"SELECT COALESCE(SUM(sample_count), 0) FROM metric_samples WHERE service_id = {service_id}")[0][0]
        time.sleep(interval_seconds + 1)
        after = query(f"SELECT COALESCE(SUM(sample_count), 0) FROM metric_samples WHERE service_id = {service_id}")[0][0]
        assert after > before, (before, after)
        print(f"PASS: periodic scraping ({before} -> {after} samples)")
        chart_sql = dashboard["dashboard"]["panels"][0]["targets"][0]["rawSql"]
        chart = query(chart_sql.replace("${service_id}", str(service_id)).replace("${bucket_interval}", "1s"))
        assert chart and chart[0], chart
        print("PASS: dashboard SQL returns chart data")
    finally:
        if service_id is not None:
            request(APP_URL + f"/api/services/{service_id}", "DELETE")
            assert query(f"SELECT count(*) FROM metric_samples WHERE service_id = {service_id}")[0][0] == 0
            print("PASS: service deletion and sample cleanup")
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
