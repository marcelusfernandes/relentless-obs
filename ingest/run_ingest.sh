#!/usr/bin/env bash
# Opens 5432 to this box's egress IP(s) only for the duration of the ingest, then revokes. Egress IP rotates, so retry adding newly seen IPs. Never prints secrets.
set -uo pipefail
cd "$(dirname "$0")"
# Concurrency guard: scheduled routine + manual runs must never overlap (they would race on the SG rule, Langfuse scores and Postgres upserts).
# Non-blocking: if another run holds the lock this one exits 0 immediately (the running one already does the work).
exec 9>/tmp/relentless-obs-ingest.lock
if ! flock -n 9; then echo "[run_ingest] another run is in progress (lock /tmp/relentless-obs-ingest.lock); skipping" >&2; exit 0; fi
# Config comes from the environment; optionally load it from ENV_FILE (default: ../.env, see .env.example).
ENV_FILE=${ENV_FILE:-../.env}
if [ -f "$ENV_FILE" ]; then set -a; . "$ENV_FILE"; set +a; fi
export AWS_PAGER=
: "${AWS_PROFILE:?set AWS_PROFILE}" "${AWS_REGION:?set AWS_REGION}" "${OBS_SG_ID:?set OBS_SG_ID}" "${PG_HOST:?set PG_HOST}"
SG="$OBS_SG_ID"
# Step 1: refresh Langfuse scores (resolved/cost/turns/...) from current GitHub+Langfuse state. The dashboard reads these scores,
# so ingesting without them yields stale/partial metrics. If the scorer fails we ABORT (nothing is ingested, port 5432 never opened).
# Set SKIP_SCORER=1 to bypass explicitly.
if [ -z "${SKIP_SCORER:-}" ]; then
  echo "[run_ingest] scoring (score_dogfood.py)..."
  SC_LOG=$(mktemp)
  if ! python3 ../scorer/score_dogfood.py > "$SC_LOG" 2>&1; then
    echo "[run_ingest] ERROR: scorer failed; aborting before ingest. Last lines:" >&2; tail -5 "$SC_LOG" >&2; rm -f "$SC_LOG"; exit 2
  fi
  tail -2 "$SC_LOG"; rm -f "$SC_LOG"
fi
echo "[run_ingest] ingesting..."
IPS=""
cleanup() { for ip in $IPS; do aws ec2 revoke-security-group-ingress --group-id $SG --ip-permissions "IpProtocol=tcp,FromPort=5432,ToPort=5432,IpRanges=[{CidrIp=$ip/32}]" >/dev/null 2>&1; done; }
trap cleanup EXIT
rc=1
for attempt in 1 2 3 4 5 6; do
  for i in 1 2 3 4; do
    ip=$(curl -s -m 5 https://checkip.amazonaws.com | tr -d '[:space:]')
    [[ "$ip" =~ ^[0-9.]+$ ]] || continue
    case " $IPS " in *" $ip "*) ;; *) IPS="$IPS $ip"; aws ec2 authorize-security-group-ingress --group-id $SG --ip-permissions "IpProtocol=tcp,FromPort=5432,ToPort=5432,IpRanges=[{CidrIp=$ip/32,Description=ingest-tmp}]" >/dev/null 2>&1;; esac
  done
  sleep 3
  python3 ingest.py ${OBS_CACHE:+--obs-cache "$OBS_CACHE"} "$@" 2>&1 | tail -3; rc=${PIPESTATUS[0]}
  [ $rc -eq 0 ] && break
done
exit $rc
