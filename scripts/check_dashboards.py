import argparse
import json
from pathlib import Path
import time

from smoke import APP_URL, GRAFANA_URL, request


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description="Read-only verification of provisioned metric dashboards through Grafana")
    parser.add_argument("--service-id", type=int)
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--interval", default="30s", choices="1s 5s 10s 30s 1m 5m 15m 30m 1h 6h 12h 1d".split())
    args = parser.parse_args()
    if args.hours < 1 or args.service_id is not None and args.service_id < 1:
        parser.error("Use positive values for --hours and --service-id")
    service_id = args.service_id
    if service_id is None:
        services = request(APP_URL + "/api/services")
        if not services:
            parser.error("Register a service first, or supply --service-id")
        service = next((item for item in services if item["name"] == "demo-sensors"), services[0])
        service_id = int(service["id"])
    now_ms = int(time.time() * 1000)
    for filename in ("metrics-overview.json", "metrics-statistics.json", "metrics-resolution.json"):
        local = json.loads((ROOT / "grafana/dashboards" / filename).read_text())
        remote = request(GRAFANA_URL + "/api/dashboards/uid/" + local["uid"], grafana=True)["dashboard"]
        panels = {panel["id"]: panel for panel in remote["panels"]}
        for panel in local["panels"]:
            installed = {target["refId"]: target["rawSql"] for target in panels.get(panel["id"], {}).get("targets", [])}
            for target in panel["targets"]:
                if installed.get(target["refId"]) != target["rawSql"]:
                    raise RuntimeError("Stale provisioned query: " + local["uid"] + "/" + str(panel["id"]) + "; wait for file provisioning or restart Grafana")
            queries = [{
                "refId": target["refId"],
                "datasource": {"type": "postgres", "uid": "timescaledb"},
                "rawSql": target["rawSql"].replace("${service_id}", str(service_id)).replace("${bucket_interval}", args.interval),
                "format": target["format"], "intervalMs": 60000, "maxDataPoints": 1000,
            } for target in panel["targets"]]
            results = request(GRAFANA_URL + "/api/ds/query", "POST", {
                "from": str(now_ms - args.hours * 3600000), "to": str(now_ms), "queries": queries,
            }, grafana=True)["results"]
            for target in queries:
                result = results[target["refId"]]
                if result.get("error") or result.get("status", 200) != 200:
                    raise RuntimeError(f"{local['uid']}/{panel['title']}/{target['refId']}: {result}")
                row_count = sum(len(frame["data"]["values"][0]) for frame in result.get("frames", []) if frame["data"]["values"])
                print(f"PASS: {local['title']} / {panel['title']} / {target['refId']}: {row_count} rows", flush=True)
    print("PASS: all metric dashboard queries execute through Grafana; empty rollup results are valid before compaction", flush=True)


if __name__ == "__main__":
    main()
