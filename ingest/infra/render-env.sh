#!/usr/bin/env bash
# Fetch the four logical secrets and write /opt/obs/secrets.env (mode 0600).
# Never prints secret values. Names come from /opt/obs/config.env.
set -euo pipefail
ROOT=${OBS_ROOT:-/opt/obs}
CONFIG=${OBS_CONFIG:-$ROOT/config.env}
OUT=${OBS_SECRETS_FILE:-$ROOT/secrets.env}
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

fetch() {
  aws secretsmanager get-secret-value --secret-id "$1" --region "$REGION" --query SecretString --output text
}

STACK_JSON=$(fetch "$OBS_SECRET_ID")
LF_JSON=$(fetch "$LANGFUSE_SECRET_ID")
GH_JSON=$(fetch "$GITHUB_TOKEN_SECRET_ID")
WH_JSON=$(fetch "$GITHUB_WEBHOOK_SECRET_ID")
umask 077
export STACK_JSON LF_JSON GH_JSON WH_JSON OUT_PATH="$OUT"
python3 - <<'PY'
import json, os, sys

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
]
required = (
    "PG_USER", "PG_PASSWORD", "PG_DB", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY",
    "GH_TOKEN", "GITHUB_WEBHOOK_SECRET", "GITHUB_REPO",
)
have = dict(vals)
missing = [key for key in required if not have.get(key)]
if missing:
    sys.exit("render-env: missing values after secret fetch: " + ", ".join(missing))
for key, val in vals:
    if "\n" in val or "\r" in val:
        sys.exit("render-env: %s must be a single line" % key)
path = os.environ["OUT_PATH"]
with open(path, "w") as fh:
    for key, val in vals:
        if val:
            fh.write("%s=%s\n" % (key, val))
os.chmod(path, 0o600)
print("render-env: wrote %d keys" % sum(1 for _, val in vals if val))
PY
