import time

from smoke import APP_URL, query, request


def wait_for(description, action):
    last_error = None
    for attempt in range(60):
        try:
            return action()
        except (OSError, RuntimeError) as error:
            last_error = error
            time.sleep(1)
    raise RuntimeError(f"Timed out waiting for {description}: {last_error}")


def main():
    wait_for("Promazeus", lambda: request(APP_URL + "/healthz"))
    services = request(APP_URL + "/api/services")
    service = next((item for item in services if item["name"] == "demo-sensors"), None)
    target = "http://demo-metrics:9100/metrics"
    if service is None:
        service = request(APP_URL + "/api/services", "POST", {
            "name": "demo-sensors", "target_url": target, "interval_seconds": 1,
        })
    if service["target_url"] != target or service["interval_seconds"] != 1 or not service["enabled"]:
        raise RuntimeError("An existing demo-sensors registration has different settings; update it before retrying")
    service_id = int(service["id"])

    def read_samples():
        samples = query(f"SELECT COALESCE(SUM(sample_count), 0), count(DISTINCT metric_name) FROM metric_samples WHERE service_id = {service_id}")
        if samples[1][0] != 7:
            raise RuntimeError("Waiting for all seven sensor metrics")
        return samples[0][0]

    before = wait_for("Grafana and first demo scrape", read_samples)

    def check_growth():
        after = read_samples()
        if after <= before:
            raise RuntimeError("Waiting for the next scrape")
        return after

    after = wait_for("continued demo scraping", check_growth)
    print(f"demo-sensors registered as service {service_id}, scraped every 1 second")
    print(f"PASS: seven metrics readable through Grafana; samples increased {before} -> {after}")
    print("Metrics endpoint: http://localhost:9100/metrics")
    print(f"Grafana: http://localhost:3000/d/promazeus?var-service_id={service_id}&from=now-5m&to=now")
    print("The demo container remains running after this command exits.")


if __name__ == "__main__":
    main()
