#!/bin/sh
set -eu
if [ -n "${BWS_ACCESS_TOKEN:-}" ]; then
  if [ -n "${BWS_PROJECT_ID:-}" ]; then
    exec bws run --project-id "$BWS_PROJECT_ID" -- exec python -m worker.entrypoints.worker
  fi
  exec bws run -- exec python -m worker.entrypoints.worker
fi
exec python -m worker.entrypoints.worker
