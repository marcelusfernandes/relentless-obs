#!/usr/bin/env bash
# Manual one-shot. Runs on the Docker network (PG_HOST=postgres from the worker
# container, or whatever PG_HOST is in the environment). Does not open a
# security-group port and does not call AWS.
set -euo pipefail
cd "$(dirname "$0")/.."
ENV_FILE=${ENV_FILE:-.env}
if [ -f "$ENV_FILE" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$ENV_FILE"
  set +a
fi
: "${PG_HOST:?set PG_HOST}"
exec python3 -m ingest.worker --once "$@"
