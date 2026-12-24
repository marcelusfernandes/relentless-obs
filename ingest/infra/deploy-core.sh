#!/usr/bin/env bash
# The deploy logic; deploy-pull.sh (the small file systemd runs) only starts this.
# Read s3://$OBS_RELEASE_BUCKET/$OBS_RELEASE_PREFIX/current, verify the bundle,
# swap /opt/obs/current, and restart only the hook, the worker and the board ui
# (the ui only when its database role passes the check; otherwise it stays stopped).
# The one-time bootstrap (no /opt/obs/.bootstrapped) dumps Postgres first, then
# starts the stack. It never runs `docker compose down` and never deletes volumes.
#
# The target release decides how it is applied: once its bundle is verified, a
# deploy-core.sh that differs from this one is run in place of this one
# (OBS_DEPLOY_HANDOFF stops a second hand-off). A release without deploy-core.sh
# (an older one) gets its own deploy-pull.sh, after the ui is stopped and obs_ui's
# sign-in is turned off, because that release's compose file may not define the ui.
#
# $ROOT/ui-checked holds the SHA whose ui passed its database role check and was
# started. While it differs from applied-sha, every run checks the role again (a
# fixed grant, or a release applied by an older installer that never checked).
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

# Read-only, before PUBLIC loses CONNECT/TEMPORARY: login roles that are not
# superusers (obs_ui excluded) per database, and open sessions. Logged and kept in
# backups/; a role whose CONNECT on another database came only from PUBLIC is named.
# Never stops the deploy.
public_audit() {
  local script="$1" stamp dir out key line
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  dir="${OBS_BACKUP_DIR:-/var/backups/obs}"
  install -d -m 0700 "$dir"
  out="$dir/ui-db-audit-${sha:-unknown}-${stamp}.txt"
  if ! python3 -I "$script" --audit \
      | docker exec -i obs-postgres-1 sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -At -F " "' > "$out" 2>/dev/null; then
    log "database audit failed; going on"
    return 0
  fi
  while IFS= read -r line || [ -n "$line" ]; do
    log "audit ${line}"
  done < "$out"
  while read -r line; do
    log "audit: login role ${line% *} loses CONNECT on database ${line#* } (it came from PUBLIC)"
  done < <(awk 'NF == 6 && $6 == "t" { print $1 " " $2 }' "$out")
  key="backups/ui-db-audit-${sha:-unknown}-${stamp}.txt"
  if aws s3 cp "$out" "s3://${BUCKET}/${PREFIX}/${key}" --region "$REGION" >/dev/null; then
    log "database audit uploaded ${key}"
  else
    log "database audit upload failed for ${key}; deploy continues"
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
  public_audit "$script"
  # PUBLIC's CONNECT/TEMPORARY go first (ui_db_role.py --restrict-public): the check
  # below refuses obs_ui while PUBLIC has them, and the host has no shell for a
  # manual step. Metabase and the services sign in as the stack superuser.
  if err=$( { { python3 -I "$script" --restrict-public && python3 -I "$script" --password-file "$pwfile"; } \
      | docker exec -i obs-postgres-1 sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -q' >/dev/null; } 2>&1 ); then
    rm -f "$ROOT/ui-login-pending"
    log "ui database role ok"
    return 0
  fi
  reason=$(printf '%s\n' "$err" | grep -o 'obs_ui refused: .*' | head -n 1 | cut -c1-400 || true)
  log "ui database role failed: ${reason:-psql error (details not logged)}"
  return 1
}

stack_psql() {
  docker exec -i obs-postgres-1 sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -q -At'
}

# Its own step, needing neither ui_db_role.py nor the password file: obs_ui loses
# LOGIN (committed), its sessions end, then the role is read back and the result
# logged. Never fails the deploy by itself; the ui is already stopped.
ui_login_off() {
  local state
  if ! postgres_running; then
    log "obs_ui sign-in: postgres not running, so nobody can sign in"
    return 0
  fi
  printf '%s\n' \
    "DO \$obs_ui_off\$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'obs_ui' AND rolcanlogin) THEN ALTER ROLE obs_ui NOLOGIN; END IF; END \$obs_ui_off\$;" \
    "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE usename = 'obs_ui' AND pid <> pg_backend_pid();" \
    | stack_psql >/dev/null 2>&1 || true
  state=$(printf '%s\n' "SELECT coalesce((SELECT rolcanlogin::text FROM pg_roles WHERE rolname = 'obs_ui'), 'absent');" \
    | stack_psql 2>/dev/null | tail -n 1 || true)
  case "$state" in
    false|absent)
      rm -f "$ROOT/ui-login-pending"
      log "obs_ui sign-in is off (read back: ${state})"
      ;;
    *)
      # Pending until a read-back says off (or the role passes): every run tries again.
      touch "$ROOT/ui-login-pending"
      log "obs_ui sign-in could not be confirmed off (read back: ${state:-no answer}); the ui stays stopped; pending, tried again next run"
      ;;
  esac
  return 0
}

compose_has_ui() {
  [ -f "$ROOT/compose/docker-compose.yml" ] && grep -q '^  ui:' "$ROOT/compose/docker-compose.yml"
}

# Called when the role step failed, before anything else is restarted: the ui stops
# first (no `rm`, nothing deleted), then obs_ui's sign-in is turned off on its own.
# The board answers with a proxy error until a run passes the check. Returns
# non-zero only when the ui could not be stopped (the deploy then fails and retries).
keep_ui_stopped() {
  local stopped=0
  rm -f "$ROOT/ui-checked"
  if ! compose_has_ui || compose stop ui; then
    stopped=1
  fi
  ui_login_off
  if [ "$stopped" != 1 ]; then
    log "could not stop the ui"
    return 1
  fi
  log "the ui is not started until the database role check passes; the rest of the stack runs"
}

# Copy to a new file, then rename: a script that is running keeps reading its own
# (old) file instead of the new bytes at its old offset.
put_file() {
  local src="$1" dst="$2" mode="$3" tmp
  tmp="${dst}.new.$$"
  cp "$src" "$tmp"
  chmod "$mode" "$tmp"
  mv -f "$tmp" "$dst"
}

sync_units() {
  local src="${1:-$ROOT/current/ingest/infra}" name
  install -d "$ROOT/bin"
  for name in deploy-pull.sh deploy-core.sh render-env.sh backup-db.sh row-counts.sh; do
    put_file "$src/$name" "$ROOT/bin/$name" 755
  done
  put_file "$src/row-counts.sql" "$ROOT/bin/row-counts.sql" 644
  if [ -n "${OBS_SYSTEMD_DIR:-}" ] || [ -w /etc/systemd/system ]; then
    install -d "$SYSTEMD_DIR"
    for name in obs-deploy.service obs-deploy.timer obs-backup.service obs-backup.timer; do
      put_file "$src/$name" "$SYSTEMD_DIR/$name" 644
    done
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
    UI_OK=1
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
    UI_OK=1
  else
    # The ui stops (and obs_ui's sign-in goes off) before hook and worker restart,
    # so a failure there cannot leave the old ui serving.
    keep_ui_stopped
    compose up -d --no-deps --force-recreate hook worker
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

# Same SHA as applied-sha, but its ui never passed the check (refused, a file was
# missing, or an older installer applied it): check the role again and start the
# ui, or keep it stopped. Nothing else is restarted.
recheck_ui() {
  local sha="$1"
  if ! compose_has_ui; then
    log "already applied ${sha}; nothing to do"
    return 0
  fi
  log "release ${sha} is applied but its ui has not passed the database role check; checking again"
  sync_units "$ROOT/current/ingest/infra"
  if ui_db_role; then
    compose up -d --no-deps --force-recreate ui
    printf '%s\n' "$sha" > "$ROOT/ui-checked"
    log "ui started for ${sha}"
  else
    keep_ui_stopped
  fi
}

# Before an older release (no deploy-core.sh) is applied by its own installer.
hand_off_to_older() {
  local sha="$1" dest="$2"
  log "release ${sha} has no deploy-core.sh; stopping the ui, then running that release's own installer"
  if compose_has_ui; then
    compose stop ui
  fi
  rm -f "$ROOT/ui-checked"
  ui_login_off
  OBS_DEPLOY_HANDOFF="$sha" exec bash "$dest/ingest/infra/deploy-pull.sh"
}

main() {
  install -d "$ROOT/releases" "$ROOT/compose" "$ROOT/bin"
  # A hand-off keeps the lock it inherited on fd 9.
  if [ -z "${OBS_DEPLOY_HANDOFF:-}" ] || ! { : >&9; } 2>/dev/null; then
    exec 9>"$ROOT/deploy.lock"
  fi
  if ! flock -n 9; then
    log "another deploy is in progress; skipping"
    exit 0
  fi
  refresh_host
  if [ -f "$ROOT/ui-login-pending" ]; then
    log "obs_ui sign-in still pending off from an earlier run; turning it off again"
    ui_login_off
  fi
  local tmp sha digest applied checked tar dest self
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
    checked=""
    if [ -f "$ROOT/ui-checked" ]; then
      checked=$(tr -d '[:space:]' < "$ROOT/ui-checked")
    fi
    if [ "$checked" = "$sha" ]; then
      log "already applied ${sha}; nothing to do"
    else
      recheck_ui "$sha"
    fi
    exit 0
  fi
  tar="$ROOT/releases/${sha}.tar.gz"
  if [ -n "${OBS_DEPLOY_HANDOFF:-}" ] && [ -f "$tar" ] && verify_sha256 "$tar" "$digest" 2>/dev/null; then
    log "bundle already downloaded and verified"
  else
    aws s3 cp "s3://${BUCKET}/${PREFIX}/releases/${sha}.tar.gz" "$tar" --region "$REGION"
    if ! verify_sha256 "$tar" "$digest"; then
      rm -f "$tar"
      exit 1
    fi
  fi
  if ! assert_safe_tar "$tar"; then
    rm -f "$tar"
    exit 1
  fi
  dest="$ROOT/releases/${sha}"
  rm -rf "$dest"
  mkdir -p "$dest"
  tar --no-same-owner -xzf "$tar" -C "$dest"
  if [ -z "${OBS_DEPLOY_HANDOFF:-}" ]; then
    self=$(readlink -f "${BASH_SOURCE[0]}")
    if [ ! -f "$dest/ingest/infra/deploy-core.sh" ]; then
      hand_off_to_older "$sha" "$dest"
    elif ! cmp -s "$dest/ingest/infra/deploy-core.sh" "$self"; then
      log "applying ${sha} with that release's deploy logic"
      OBS_DEPLOY_HANDOFF="$sha" exec bash "$dest/ingest/infra/deploy-core.sh"
    fi
  fi
  sync_units "$dest/ingest/infra"
  OLD_TARGET=""
  if [ -L "$ROOT/current" ]; then
    OLD_TARGET=$(readlink "$ROOT/current")
  fi
  SWAPPED=0
  UI_OK=0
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
  if [ "$UI_OK" = 1 ]; then
    printf '%s\n' "$sha" > "$ROOT/ui-checked"
  fi
  log "deployed ${sha}"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
