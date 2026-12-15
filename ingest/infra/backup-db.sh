#!/usr/bin/env bash
# pg_dump the dashboard database and upload it under the backups/ prefix.
# Refuses to print credentials. Exit 1 when Postgres is up but the upload fails,
# so a missing backup is visible as a failed timer (and as a missing S3 object).
set -euo pipefail
ROOT=${OBS_ROOT:-/opt/obs}
CONFIG=${OBS_CONFIG:-$ROOT/config.env}
if [ -f "$CONFIG" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$CONFIG"
  set +a
fi
: "${OBS_RELEASE_BUCKET:?set OBS_RELEASE_BUCKET}"
PREFIX=${OBS_RELEASE_PREFIX:-obs}
REGION=${AWS_REGION:-us-east-2}
cid=$(docker ps -q --filter name='^obs-postgres-1$' || true)
if [ -z "$cid" ]; then
  echo "backup-db: postgres container is not running; nothing to dump" >&2
  exit 0
fi
stamp=$(date -u +%Y%m%dT%H%M%SZ)
install -d -m 0700 /var/backups/obs
out="/var/backups/obs/pg-${stamp}.sql.gz"
docker exec obs-postgres-1 sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' | gzip -c > "$out"
aws s3 cp "$out" "s3://${OBS_RELEASE_BUCKET}/${PREFIX}/backups/pg-${stamp}.sql.gz" --region "$REGION"
echo "backup-db: uploaded backups/pg-${stamp}.sql.gz ($(wc -c < "$out") bytes)" >&2
