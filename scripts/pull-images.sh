#!/usr/bin/env bash
set -euo pipefail

docker pull timescale/timescaledb:latest-pg16
docker pull grafana/grafana:11.5.2

echo "Base images downloaded. Future starts can use --pull never."
