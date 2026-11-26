#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
for tool in docker go; do
    command -v "$tool" >/dev/null || { echo "Required tool is missing: $tool" >&2; exit 1; }
done

architecture=$(docker info --format '{{.Architecture}}')
case "$architecture" in
    aarch64|arm64) architecture=arm64 ;;
    x86_64|amd64) architecture=amd64 ;;
    *) echo "Unsupported Docker architecture: $architecture" >&2; exit 1 ;;
esac

build_dir=$(mktemp -d)
trap 'rm -rf "$build_dir"' EXIT
certificate_file=${SSL_CERT_FILE:-/etc/ssl/cert.pem}
if [ ! -f "$certificate_file" ]; then
    certificate_file=/etc/ssl/certs/ca-certificates.crt
fi
cp "$certificate_file" "$build_dir/ca-certificates.crt"
CGO_ENABLED=0 GOOS=linux GOARCH="$architecture" go build -o "$build_dir/promazeus" ./cmd/promazeus
CGO_ENABLED=0 GOOS=linux GOARCH="$architecture" go build -o "$build_dir/demo-metrics" ./cmd/demo-metrics
docker build -f "$PWD/Dockerfile.runtime" -t promazeus-promazeus "$build_dir"

docker compose down
docker compose up -d --no-build --pull never --wait timescaledb
docker compose exec -T timescaledb psql -U promazeus -d promazeus -v ON_ERROR_STOP=1 < migrations/application.sql
docker compose up -d --no-build --pull never --wait
docker compose ps
