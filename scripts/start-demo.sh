#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
command -v python3 >/dev/null || { echo "Required tool is missing: python3" >&2; exit 1; }
bash scripts/start-stack.sh
python3 scripts/register_demo.py
