#!/bin/sh
# Self-hosted cn-astroturf-mapper worker with secrets from Bitwarden Secrets Manager.
#
# The Bitwarden project named by BWS_PROJECT_ID holds secrets whose keys are the env var names:
#   MISTRAL_API_KEY  workspace API key the worker connects with
#   X_MD_API_KEY     x.md API key
# The machine-account access token is read from BWS_ACCESS_TOKEN_FILE (default
# /etc/cn-worker/bws-token, mode 600); `bws run` removes it from the worker's environment.
set -eu

TOKEN_FILE="${BWS_ACCESS_TOKEN_FILE:-/etc/cn-worker/bws-token}"
: "${BWS_PROJECT_ID:?set BWS_PROJECT_ID to the Bitwarden project holding MISTRAL_API_KEY and X_MD_API_KEY}"
[ -r "$TOKEN_FILE" ] || { echo "Bitwarden access token file $TOKEN_FILE is missing or unreadable" >&2; exit 1; }

export DEPLOYMENT_NAME="${DEPLOYMENT_NAME:-cn-astroturf-mapper-vm}"
export X_MD_BASE_URL="${X_MD_BASE_URL:-https://xmd.drake-t.workers.dev}"
export CN_INDEX_DIR="${CN_INDEX_DIR:-/data/cn-index}"
export CN_DUCKDB_MEMORY="${CN_DUCKDB_MEMORY:-16GB}"
export CN_DUCKDB_THREADS="${CN_DUCKDB_THREADS:-4}"
export CN_MAX_SHARDS="${CN_MAX_SHARDS:-512}"
export CN_LOOKBACK_DAYS="${CN_LOOKBACK_DAYS:-10}"

WORKER_DIR="$(cd "$(dirname "$0")/../../workflows/cn-astroturf-mapper/worker" && pwd)"
PYTHON="${PYTHON:-$WORKER_DIR/.venv/bin/python}"
export PYTHONPATH="$WORKER_DIR/src"
cd "$WORKER_DIR"

export BWS_ACCESS_TOKEN
BWS_ACCESS_TOKEN="$(cat "$TOKEN_FILE")"
exec bws run --project-id "$BWS_PROJECT_ID" -- exec "$PYTHON" -m worker.entrypoints.worker
