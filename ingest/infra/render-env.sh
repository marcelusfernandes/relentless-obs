#!/usr/bin/env bash
# Fetch the logical secrets and write one env file per service (mode 0600).
# hook: webhook secret + database. worker: database, read-only GitHub token, Langfuse, judge.
# ui: its own read-only database role (obs_ui, never the stack credential), the read-only
# GitHub token, the board login app (client id/secret) and the deciders' numeric account ids.
# The obs_ui password is generated once on the host into $ROOT/ui-db.password (0600) and
# never leaves it; deploy-pull.sh hands Postgres only its SCRAM verifier (ui_db_role.py).
# Never prints secret values. Names come from /opt/obs/config.env.
# The board login secret is optional: when it cannot be read, hook and worker still
# deploy, and the ui service starts unconfigured (503 on api/* and auth/*).
set -euo pipefail
ROOT=${OBS_ROOT:-/opt/obs}
CONFIG=${OBS_CONFIG:-$ROOT/config.env}
HOOK_OUT=${OBS_HOOK_SECRETS_FILE:-$ROOT/secrets.hook.env}
WORKER_OUT=${OBS_WORKER_SECRETS_FILE:-$ROOT/secrets.worker.env}
UI_OUT=${OBS_UI_SECRETS_FILE:-$ROOT/secrets.ui.env}
UI_DB_PASSWORD_FILE=${OBS_UI_DB_PASSWORD_FILE:-$ROOT/ui-db.password}
if [ ! -f "$CONFIG" ]; then
  echo "render-env: missing $CONFIG" >&2
  exit 1
fi
set -a
# shellcheck disable=SC1090
. "$CONFIG"
set +a
REGION=${AWS_REGION:-us-east-2}
: "${OBS_SECRET_ID:?set OBS_SECRET_ID}"
: "${LANGFUSE_SECRET_ID:?set LANGFUSE_SECRET_ID}"
: "${GITHUB_TOKEN_SECRET_ID:?set GITHUB_TOKEN_SECRET_ID}"
: "${GITHUB_WEBHOOK_SECRET_ID:?set GITHUB_WEBHOOK_SECRET_ID}"
# Added with the board UI. config.env of an existing host does not have it, hence the default.
GITHUB_OAUTH_SECRET_ID=${GITHUB_OAUTH_SECRET_ID:-relentless-obs/github-oauth}

fetch() {
  aws secretsmanager get-secret-value --secret-id "$1" --region "$REGION" --query SecretString --output text
}

STACK_JSON=$(fetch "$OBS_SECRET_ID")
LF_JSON=$(fetch "$LANGFUSE_SECRET_ID")
GH_JSON=$(fetch "$GITHUB_TOKEN_SECRET_ID")
WH_JSON=$(fetch "$GITHUB_WEBHOOK_SECRET_ID")
if ! OAUTH_JSON=$(fetch "$GITHUB_OAUTH_SECRET_ID" 2>/dev/null); then
  OAUTH_JSON=""
  echo "render-env: board login secret not readable; the ui service stays unconfigured" >&2
fi
umask 077
if [ ! -s "$UI_DB_PASSWORD_FILE" ]; then
  tmp_pw=$(mktemp "$UI_DB_PASSWORD_FILE.XXXXXX")
  python3 -c 'import secrets, sys; sys.stdout.write(secrets.token_urlsafe(32))' > "$tmp_pw"
  chmod 600 "$tmp_pw"
  mv -f "$tmp_pw" "$UI_DB_PASSWORD_FILE"
  echo "render-env: generated the ui database password file" >&2
fi
chmod 600 "$UI_DB_PASSWORD_FILE"
export STACK_JSON LF_JSON GH_JSON WH_JSON OAUTH_JSON HOOK_OUT WORKER_OUT UI_OUT UI_DB_PASSWORD_FILE
python3 - <<'PY'
import json, os, re, sys

def load(raw):
    raw = (raw or "").strip()
    if not raw:
        return {}
    try:
        val = json.loads(raw)
    except json.JSONDecodeError:
        return {"_raw": raw}
    return val if isinstance(val, dict) else {"_raw": str(val)}

def pick(obj, *keys):
    for key in keys:
        val = obj.get(key)
        if val:
            return str(val)
    return ""

stack = load(os.environ.get("STACK_JSON", ""))
lf = load(os.environ.get("LF_JSON", ""))
gh = load(os.environ.get("GH_JSON", ""))
wh = load(os.environ.get("WH_JSON", ""))
oauth = load(os.environ.get("OAUTH_JSON", ""))
host = os.environ.get("HOST", "").strip()
vals = [
    ("PG_USER", pick(stack, "PG_USER")),
    ("PG_PASSWORD", pick(stack, "PG_PASSWORD")),
    ("PG_DB", pick(stack, "PG_DB")),
    ("PG_HOST", "postgres"),
    ("LANGFUSE_PUBLIC_KEY", pick(lf, "LANGFUSE_PUBLIC_KEY")),
    ("LANGFUSE_SECRET_KEY", pick(lf, "LANGFUSE_SECRET_KEY")),
    ("LANGFUSE_HOST", pick(lf, "LANGFUSE_HOST") or "https://us.cloud.langfuse.com"),
    ("GH_TOKEN", pick(gh, "GH_TOKEN", "token") or gh.get("_raw", "")),
    ("GITHUB_WEBHOOK_SECRET", pick(wh, "GITHUB_WEBHOOK_SECRET", "secret") or wh.get("_raw", "")),
    ("OPENROUTER_API_KEY", pick(lf, "OPENROUTER_API_KEY") or pick(stack, "OPENROUTER_API_KEY")),
    ("GITHUB_REPO", os.environ.get("GITHUB_REPO", "") or pick(stack, "GITHUB_REPO")),
    ("JUDGE_MODEL", os.environ.get("JUDGE_MODEL", "") or pick(stack, "JUDGE_MODEL")),
    ("JUDGE_ENABLED", os.environ.get("JUDGE_ENABLED", "false") or "false"),
    ("GITHUB_OAUTH_CLIENT_ID", pick(oauth, "GITHUB_OAUTH_CLIENT_ID", "client_id")),
    ("GITHUB_OAUTH_CLIENT_SECRET", pick(oauth, "GITHUB_OAUTH_CLIENT_SECRET", "client_secret")),
    ("UI_DECIDER_IDS", os.environ.get("UI_DECIDER_IDS", "") or pick(oauth, "UI_DECIDER_IDS")),
    ("UI_PUBLIC_ORIGIN", os.environ.get("UI_PUBLIC_ORIGIN", "") or ("https://board." + host if host else "")),
]
required = (
    "PG_USER", "PG_PASSWORD", "PG_DB", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY",
    "GH_TOKEN", "GITHUB_WEBHOOK_SECRET", "GITHUB_REPO",
)
have = dict(vals)
missing = [key for key in required if not have.get(key)]
if missing:
    sys.exit("render-env: missing values after secret fetch: " + ", ".join(missing))
optional_ui = ("GITHUB_OAUTH_CLIENT_ID", "GITHUB_OAUTH_CLIENT_SECRET", "UI_DECIDER_IDS", "UI_PUBLIC_ORIGIN")
have["UI_DECIDER_IDS"] = ",".join(p for p in re.split(r"[\s,]+", have.get("UI_DECIDER_IDS") or "") if p)
if pick(oauth, "UI_DECIDER_LOGINS") and not have["UI_DECIDER_IDS"]:
    print("render-env: UI_DECIDER_LOGINS is no longer read; put numeric account ids in UI_DECIDER_IDS", file=sys.stderr)
with open(os.environ["UI_DB_PASSWORD_FILE"]) as fh:
    ui_db_password = fh.read().strip()
if not re.fullmatch(r"[A-Za-z0-9_-]{32,}", ui_db_password):
    sys.exit("render-env: the ui database password file is malformed")
for key, val in vals:
    val = have.get(key) or ""
    if "\n" in val or "\r" in val:
        if key in optional_ui:
            # A broken board login secret must not stop the hook and worker deploy.
            print("render-env: %s is not a single line; the ui service stays unconfigured" % key, file=sys.stderr)
            have[key] = ""
            continue
        sys.exit("render-env: %s must be a single line" % key)
hook_names = ("PG_USER", "PG_PASSWORD", "PG_DB", "PG_HOST", "GITHUB_REPO", "GITHUB_WEBHOOK_SECRET")
worker_names = (
    "PG_USER", "PG_PASSWORD", "PG_DB", "PG_HOST", "GITHUB_REPO", "GH_TOKEN",
    "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST",
    "OPENROUTER_API_KEY", "JUDGE_MODEL", "JUDGE_ENABLED",
)
ui_names = (
    "PG_USER", "PG_PASSWORD", "PG_DB", "PG_HOST", "GITHUB_REPO", "GH_TOKEN",
    "GITHUB_OAUTH_CLIENT_ID", "GITHUB_OAUTH_CLIENT_SECRET", "UI_DECIDER_IDS", "UI_PUBLIC_ORIGIN",
)
# The ui never gets the stack credential (superuser, also used by Metabase).
ui_override = {"PG_USER": "obs_ui", "PG_PASSWORD": ui_db_password}

def write_file(path, names, override=None):
    with open(path, "w") as fh:
        for name in names:
            val = (override or {}).get(name) or have.get(name) or ""
            if val:
                fh.write("%s=%s\n" % (name, val))
    os.chmod(path, 0o600)

write_file(os.environ["HOOK_OUT"], hook_names)
write_file(os.environ["WORKER_OUT"], worker_names)
write_file(os.environ["UI_OUT"], ui_names, ui_override)
print("render-env: wrote hook, worker and ui env files")
PY
