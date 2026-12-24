#!/usr/bin/env bash
# Read s3://$OBS_RELEASE_BUCKET/$OBS_RELEASE_PREFIX/current, verify the bundle,
# swap /opt/obs/current, and restart only the hook, the worker and the board ui
# (the ui only when its database role passes the check; otherwise it stays stopped).
# The one-time bootstrap (no /opt/obs/.bootstrapped) dumps Postgres first, then
# starts the stack. It never runs `docker compose down` and never deletes volumes.
set -eEuo pipefail

ROOT=${OBS_ROOT:-/opt/obs}
if [ -f "${OBS_CONFIG:-$ROOT/config.env}" ]; then
  set -a
  # shellcheck disable=SC1090
  . "${OBS_CONFIG:-$ROOT/config.env}"
  set +a
fi
BUCKET=${OBS_RELEASE_BUCKET:?set OBS_RELEASE_BUCKET}
PREFIX=${OBS_RELEASE_PREFIX:-obs}
REGION=${AWS_REGION:-us-east-2}
LOG=${OBS_DEPLOY_LOG:-/var/log/obs-deploy.log}
SYSTEMD_DIR=${OBS_SYSTEMD_DIR:-/etc/systemd/system}

log() {
  mkdir -p "$(dirname "$LOG")"
  printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" | tee -a "$LOG" >&2
}

# Every compose invocation goes through here so a volume delete cannot sneak in.
compose() {
  local arg
  for arg in "$@"; do
    case "$arg" in
      down|rm|kill)
        log "refusing destructive compose subcommand: $arg"
        exit 99
        ;;
      -v|--volumes)
        log "refusing volume-deleting compose flag: $arg"
        exit 99
        ;;
    esac
  done
  docker compose -p obs --project-directory "$ROOT/compose" "$@"
}

verify_sha256() {
  local file="$1" expected="$2" actual
  actual=$(sha256sum "$file" | awk '{print $1}')
  if [ "$actual" != "$expected" ]; then
    log "sha256 mismatch: pointer=${expected} actual=${actual}; refusing to install"
    return 1
  fi
  log "sha256 ok"
}

parse_pointer() {
  python3 -c '
import json, sys
d = json.load(open(sys.argv[1]))
sha = str(d["sha"]).strip().lower()
digest = str(d["sha256"]).strip().lower()
hexd = set("0123456789abcdef")
if len(sha) != 40 or any(c not in hexd for c in sha):
    raise SystemExit("pointer sha must be 40 hex characters")
if len(digest) != 64 or any(c not in hexd for c in digest):
    raise SystemExit("pointer sha256 must be 64 hex characters")
print(sha)
print(digest)
' "$1"
}

current_sha() {
  if [ -L "$ROOT/current" ]; then
    basename "$(readlink "$ROOT/current")"
  fi
}

swap_current() {
  local sha="$1"
  ln -sfn "releases/${sha}" "$ROOT/current.next"
  mv -Tf "$ROOT/current.next" "$ROOT/current"
}

refresh_host() {
  if [ "${OBS_SKIP_IMDS:-}" = 1 ]; then
    return 0
  fi
  local token ip host
  token=$(curl -s -m 2 -X PUT "http://169.254.169.254/latest/api/token" -H "X-aws-ec2-metadata-token-ttl-seconds: 60" || true)
  if [ -z "$token" ]; then
    return 0
  fi
  ip=$(curl -s -m 2 -H "X-aws-ec2-metadata-token: ${token}" "http://169.254.169.254/latest/meta-data/public-ipv4" || true)
  if [[ "$ip" =~ ^[0-9.]+$ ]]; then
    host="$(printf '%s' "$ip" | tr . -).sslip.io"
    if grep -q '^HOST=' "$ROOT/config.env"; then
      sed -i "s/^HOST=.*/HOST=${host}/" "$ROOT/config.env"
    else
      printf 'HOST=%s\n' "$host" >> "$ROOT/config.env"
    fi
    log "HOST set from the instance public address"
  fi
}

copy_compose_files() {
  local src="${1:-$ROOT/current/ingest/infra}"
  local new_caddy="" old_caddy=""
  install -d "$ROOT/compose"
  new_caddy=$(sha256sum "$src/Caddyfile" | awk '{print $1}')
  if [ -f "$ROOT/compose/Caddyfile" ]; then
    old_caddy=$(sha256sum "$ROOT/compose/Caddyfile" | awk '{print $1}')
  fi
  cp "$src/docker-compose.yml" "$ROOT/compose/docker-compose.yml"
  cp "$src/Caddyfile" "$ROOT/compose/Caddyfile"
  cp "$src/init-metabase-db.sql" "$ROOT/compose/init-metabase-db.sql"
  cp "$src/Dockerfile" "$ROOT/compose/Dockerfile"
  if [ "$new_caddy" != "$old_caddy" ]; then
    echo changed
  else
    echo unchanged
  fi
}

write_compose_dotenv() {
  local host secrets_src
  umask 077
  : > "$ROOT/compose/.env"
  secrets_src="$ROOT/secrets.hook.env"
  if [ ! -f "$secrets_src" ]; then
    secrets_src="$ROOT/secrets.env"
  fi
  grep -E '^(PG_USER|PG_PASSWORD|PG_DB)=' "$secrets_src" >> "$ROOT/compose/.env"
  host=$(grep '^HOST=' "$ROOT/config.env" | tail -n 1 | cut -d= -f2- || true)
  if [ -z "$host" ]; then
    log "HOST is not set in config.env; refusing to start caddy"
    exit 1
  fi
  printf 'HOST=%s\n' "$host" >> "$ROOT/compose/.env"
  chmod 600 "$ROOT/compose/.env"
}

postgres_running() {
  docker ps -q --filter name='^obs-postgres-1$' | grep -q .
}

pre_bootstrap_dump() {
  if ! postgres_running; then
    log "no existing postgres container; skip pre-bootstrap dump"
    return 0
  fi
  local stamp out
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  install -d -m 0700 /var/backups/obs
  out="/var/backups/obs/pre-bootstrap-${stamp}.sql.gz"
  log "pg_dump before bootstrap"
  docker exec obs-postgres-1 sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' | gzip -c > "$out"
  if ! aws s3 cp "$out" "s3://${BUCKET}/${PREFIX}/backups/pre-bootstrap-${stamp}.sql.gz" --region "$REGION"; then
    log "pre-bootstrap pg_dump upload failed; refusing to touch containers"
    exit 1
  fi
  log "pre-bootstrap dump uploaded"
}

row_counts() {
  local label="$1" when stamp out sql key
  if ! postgres_running; then
    log "row counts (${label}): postgres not running"
    return 0
  fi
  case "$label" in
    before*|pre*) when=pre ;;
    after*|post*) when=post ;;
    *) when=pre ;;
  esac
  sql="$ROOT/bin/row-counts.sql"
  if [ ! -f "$sql" ]; then
    log "row counts (${label}) skipped; sql missing"
    return 0
  fi
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  install -d -m 0700 "${OBS_BACKUP_DIR:-/var/backups/obs}"
  out="${OBS_BACKUP_DIR:-/var/backups/obs}/rowcounts-${sha}-${when}-${stamp}.txt"
  if ! docker exec -i obs-postgres-1 sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -At -F " "' < "$sql" > "$out"; then
    log "row counts (${label}) skipped"
    return 0
  fi
  log "row counts (${label})"
  while IFS= read -r line || [ -n "$line" ]; do
    log "count ${line}"
  done < "$out"
  key="backups/rowcounts-${sha}-${when}-${stamp}.txt"
  if ! aws s3 cp "$out" "s3://${BUCKET}/${PREFIX}/${key}" --region "$REGION"; then
    log "row count upload failed for ${key}; deploy continues"
  else
    log "row counts uploaded ${key}"
  fi
}

# The board ui signs in to Postgres as obs_ui (SELECT on the board tables only),
# not as the stack role. ui_db_role.py's SQL turns obs_ui's LOGIN off, then in one
# transaction restricts the role, checks its effective privileges (PUBLIC's and
# inherited ones included) and gives LOGIN back with the password from
# $ROOT/ui-db.password (written by render-env.sh; only the SCRAM verifier reaches
# psql). Returns non-zero when Postgres is not running, a file is missing, or the
# check refuses the role; the caller then keeps the ui stopped and the rest of the
# stack runs. Only the "obs_ui refused: ..." line is logged, never the SQL.
ui_db_role() {
  local script="$ROOT/current/ingest/infra/ui_db_role.py"
  local pwfile="${OBS_UI_DB_PASSWORD_FILE:-$ROOT/ui-db.password}"
  local i err reason
  if ! postgres_running; then
    log "ui database role: postgres not running"
    return 1
  fi
  if [ ! -f "$script" ] || [ ! -s "$pwfile" ]; then
    log "ui database role: script or password file missing"
    return 1
  fi
  for i in $(seq 1 30); do
    if docker exec obs-postgres-1 sh -c 'pg_isready -q -U "$POSTGRES_USER" -d "$POSTGRES_DB"' >/dev/null 2>&1; then
      break
    fi
    sleep 2
  done
  if err=$( { python3 -I "$script" --password-file "$pwfile" \
      | docker exec -i obs-postgres-1 sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -q' >/dev/null; } 2>&1 ); then
    log "ui database role ok"
    return 0
  fi
  reason=$(printf '%s\n' "$err" | grep -o 'obs_ui refused: .*' | head -n 1 | cut -c1-400 || true)
  log "ui database role failed: ${reason:-psql error (details not logged)}"
  return 1
}

# Called after the role step failed: the ui stays stopped (no `rm`, nothing deleted)
# and the board answers with a proxy error until a deploy passes the check.
keep_ui_stopped() {
  compose stop ui
  log "the ui is not started until the database role check passes; the rest of the stack runs"
}

sync_units() {
  local src="${1:-$ROOT/current/ingest/infra}"
  install -d "$ROOT/bin"
  cp "$src/deploy-pull.sh" "$ROOT/bin/deploy-pull.sh"
  cp "$src/render-env.sh" "$ROOT/bin/render-env.sh"
  cp "$src/backup-db.sh" "$ROOT/bin/backup-db.sh"
  cp "$src/row-counts.sh" "$ROOT/bin/row-counts.sh"
  cp "$src/row-counts.sql" "$ROOT/bin/row-counts.sql"
  chmod 755 "$ROOT/bin/"*.sh
  if [ -n "${OBS_SYSTEMD_DIR:-}" ] || [ -w /etc/systemd/system ]; then
    install -d "$SYSTEMD_DIR"
    cp "$src/obs-deploy.service" "$SYSTEMD_DIR/obs-deploy.service"
    cp "$src/obs-deploy.timer" "$SYSTEMD_DIR/obs-deploy.timer"
    cp "$src/obs-backup.service" "$SYSTEMD_DIR/obs-backup.service"
    cp "$src/obs-backup.timer" "$SYSTEMD_DIR/obs-backup.timer"
    if [ "${OBS_SKIP_SYSTEMCTL:-}" != 1 ]; then
      systemctl daemon-reload || true
      systemctl enable obs-deploy.timer obs-backup.timer || true
    fi
  fi
}

apply_bootstrap() {
  copy_compose_files >/dev/null
  pre_bootstrap_dump
  row_counts before-bootstrap
  bash "$ROOT/bin/render-env.sh"
  write_compose_dotenv
  compose build hook
  # First apply may recreate the postgres container to drop the published port.
  # The named volume pgdata is not removed. There is no `down` and no `-v`.
  compose up -d postgres metabase caddy hook worker
  if ui_db_role; then
    compose up -d --no-deps ui
  else
    keep_ui_stopped
  fi
  row_counts after-bootstrap
  touch "$ROOT/.bootstrapped"
  log "bootstrap complete; later deploys restart only hook, worker and ui"
}

apply_release() {
  local caddy_status
  row_counts before-apply
  caddy_status=$(copy_compose_files)
  bash "$ROOT/bin/render-env.sh"
  write_compose_dotenv
  compose build hook
  if ui_db_role; then
    compose up -d --no-deps --force-recreate hook worker ui
  else
    compose up -d --no-deps --force-recreate hook worker
    keep_ui_stopped
  fi
  row_counts after-apply
  if [ "$caddy_status" = "changed" ]; then
    log "caddy config changed; reloading"
    compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile
  else
    log "caddy config unchanged"
  fi
}

assert_safe_tar() {
  local tarfile="$1" entry
  while IFS= read -r entry || [ -n "$entry" ]; do
    entry="${entry%$'\r'}"
    entry="${entry%/}"
    case "$entry" in
      ''|'.'|'./') continue ;;
    esac
    case "$entry" in
      /*|..|../*|*/..|*/../*)
        log "refusing unsafe archive path"
        return 1
        ;;
    esac
  done < <(tar -tzf "$tarfile")
}

note_history() {
  local sha="$1"
  touch "$ROOT/release-history"
  grep -vx "$sha" "$ROOT/release-history" > "$ROOT/release-history.next" || true
  printf '%s\n' "$sha" >> "$ROOT/release-history.next"
  tail -n 3 "$ROOT/release-history.next" > "$ROOT/release-history"
  rm -f "$ROOT/release-history.next"
}

# Keep the three most recently applied trees and tarballs. Anything else is removed.
prune_old() {
  local base
  [ -f "$ROOT/release-history" ] || return 0
  for d in "$ROOT"/releases/*/; do
    [ -d "$d" ] || continue
    base=$(basename "$d")
    if ! grep -qx "$base" "$ROOT/release-history"; then
      rm -rf "$d"
    fi
  done
  for tarfile in "$ROOT"/releases/*.tar.gz; do
    [ -f "$tarfile" ] || continue
    base=$(basename "$tarfile" .tar.gz)
    if ! grep -qx "$base" "$ROOT/release-history"; then
      rm -f "$tarfile"
    fi
  done
}

rollback_swap() {
  local rc=$?
  trap - ERR
  if [ "${SWAPPED:-}" = 1 ]; then
    if [ -n "${OLD_TARGET:-}" ]; then
      ln -sfn "$OLD_TARGET" "$ROOT/current.next"
      mv -Tf "$ROOT/current.next" "$ROOT/current"
    else
      rm -f "$ROOT/current"
    fi
    log "apply failed; current symlink restored"
  fi
  exit "$rc"
}

main() {
  install -d "$ROOT/releases" "$ROOT/compose" "$ROOT/bin"
  exec 9>"$ROOT/deploy.lock"
  if ! flock -n 9; then
    log "another deploy is in progress; skipping"
    exit 0
  fi
  refresh_host
  local tmp sha digest applied tar dest
  tmp=$(mktemp)
  aws s3 cp "s3://${BUCKET}/${PREFIX}/current" "$tmp" --region "$REGION"
  {
    read -r sha
    read -r digest
  } < <(parse_pointer "$tmp")
  rm -f "$tmp"
  applied=""
  if [ -f "$ROOT/applied-sha" ]; then
    applied=$(tr -d '[:space:]' < "$ROOT/applied-sha")
  fi
  if [ "$applied" = "$sha" ]; then
    log "already applied ${sha}; nothing to do"
    exit 0
  fi
  tar="$ROOT/releases/${sha}.tar.gz"
  aws s3 cp "s3://${BUCKET}/${PREFIX}/releases/${sha}.tar.gz" "$tar" --region "$REGION"
  if ! verify_sha256 "$tar" "$digest"; then
    rm -f "$tar"
    exit 1
  fi
  if ! assert_safe_tar "$tar"; then
    rm -f "$tar"
    exit 1
  fi
  dest="$ROOT/releases/${sha}"
  rm -rf "$dest"
  mkdir -p "$dest"
  tar --no-same-owner -xzf "$tar" -C "$dest"
  sync_units "$dest/ingest/infra"
  OLD_TARGET=""
  if [ -L "$ROOT/current" ]; then
    OLD_TARGET=$(readlink "$ROOT/current")
  fi
  SWAPPED=0
  trap rollback_swap ERR
  swap_current "$sha"
  SWAPPED=1
  if [ ! -f "$ROOT/.bootstrapped" ]; then
    apply_bootstrap
  else
    apply_release
  fi
  trap - ERR
  note_history "$sha"
  prune_old
  printf '%s\n' "$sha" > "$ROOT/applied-sha"
  log "deployed ${sha}"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
