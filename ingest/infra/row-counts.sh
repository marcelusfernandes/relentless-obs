#!/usr/bin/env bash
# Print dashboard row counts via the local Postgres container. No host port is opened.
set -euo pipefail
here=$(dirname "$0")
sql=""
for candidate in "$here/row-counts.sql" "$here/../infra/row-counts.sql" /opt/obs/current/ingest/infra/row-counts.sql; do
  if [ -f "$candidate" ]; then
    sql=$candidate
    break
  fi
done
if [ -z "$sql" ]; then
  echo "row-counts: sql file not found" >&2
  exit 1
fi
docker exec -i obs-postgres-1 sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1' < "$sql"
