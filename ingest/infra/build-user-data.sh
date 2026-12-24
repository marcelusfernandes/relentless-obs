#!/usr/bin/env bash
# Write a cloud-init MIME document to stdout. Defaults are placeholders.
# The operator runs this on a laptop, reviews the output, and passes it to
# modify-instance-attribute. Do not commit the generated document.
set -euo pipefail
cd "$(dirname "$0")"
BUCKET=${OBS_RELEASE_BUCKET:-RELEASE_BUCKET}
PREFIX=${OBS_RELEASE_PREFIX:-obs}
REGION=${AWS_REGION:-us-east-2}
REPO=${GITHUB_REPO:-OWNER/REPO}
MODEL=${JUDGE_MODEL:-PROVIDER/MODEL_ID}
STACK_ID=${OBS_SECRET_ID:-relentless-obs/stack}
LF_ID=${LANGFUSE_SECRET_ID:-relentless-obs/langfuse}
GH_ID=${GITHUB_TOKEN_SECRET_ID:-relentless-obs/github-readonly}
WH_ID=${GITHUB_WEBHOOK_SECRET_ID:-relentless-obs/github-webhook}
OAUTH_ID=${GITHUB_OAUTH_SECRET_ID:-relentless-obs/github-oauth}

python3 - "$BUCKET" "$PREFIX" "$REGION" "$REPO" "$MODEL" "$STACK_ID" "$LF_ID" "$GH_ID" "$WH_ID" "$OAUTH_ID" <<'PY'
import base64, pathlib, sys
bucket, prefix, region, repo, model, stack_id, lf_id, gh_id, wh_id, oauth_id = sys.argv[1:11]
here = pathlib.Path(".")
config = """AWS_REGION=%s
OBS_RELEASE_BUCKET=%s
OBS_RELEASE_PREFIX=%s
OBS_SECRET_ID=%s
LANGFUSE_SECRET_ID=%s
GITHUB_TOKEN_SECRET_ID=%s
GITHUB_WEBHOOK_SECRET_ID=%s
GITHUB_OAUTH_SECRET_ID=%s
GITHUB_REPO=%s
JUDGE_MODEL=%s
""" % (region, bucket, prefix, stack_id, lf_id, gh_id, wh_id, oauth_id, repo, model)
files = [
    ("/opt/obs/config.env", config.encode(), "0600"),
    ("/opt/obs/bin/deploy-pull.sh", (here / "deploy-pull.sh").read_bytes(), "0755"),
    ("/opt/obs/bin/deploy-core.sh", (here / "deploy-core.sh").read_bytes(), "0755"),
    ("/opt/obs/bin/render-env.sh", (here / "render-env.sh").read_bytes(), "0755"),
    ("/opt/obs/bin/backup-db.sh", (here / "backup-db.sh").read_bytes(), "0755"),
    ("/opt/obs/bin/row-counts.sh", (here / "row-counts.sh").read_bytes(), "0755"),
    ("/opt/obs/bin/row-counts.sql", (here / "row-counts.sql").read_bytes(), "0644"),
    ("/opt/obs/systemd/obs-deploy.service", (here / "obs-deploy.service").read_bytes(), "0644"),
    ("/opt/obs/systemd/obs-deploy.timer", (here / "obs-deploy.timer").read_bytes(), "0644"),
    ("/opt/obs/systemd/obs-backup.service", (here / "obs-backup.service").read_bytes(), "0644"),
    ("/opt/obs/systemd/obs-backup.timer", (here / "obs-backup.timer").read_bytes(), "0644"),
]
print("Content-Type: multipart/mixed; boundary=\"OBS_BOUNDARY\"")
print("MIME-Version: 1.0")
print()
print("--OBS_BOUNDARY")
print('Content-Type: text/cloud-config; charset="us-ascii"')
print()
print("#cloud-config")
print("cloud_final_modules:")
print("  - [scripts-user, always]")
print("write_files:")
for path, blob, mode in files:
    print("  - path: %s" % path)
    print("    encoding: b64")
    print("    permissions: '%s'" % mode)
    print("    content: %s" % base64.b64encode(blob).decode())
print("--OBS_BOUNDARY")
print('Content-Type: text/cloud-boothook; charset="us-ascii"')
print()
print("#!/bin/bash")
print("echo \"obs boothook $(date -u +%Y-%m-%dT%H:%M:%SZ)\" >> /var/log/obs-userdata.log")
print("if [ -x /opt/obs/bin/deploy-pull.sh ]; then")
print("  /opt/obs/bin/deploy-pull.sh || true")
print("fi")
print("--OBS_BOUNDARY")
print('Content-Type: text/x-shellscript; charset="us-ascii"')
print()
sys.stdout.write((here / "user-data.sh").read_text())
if not (here / "user-data.sh").read_text().endswith("\n"):
    print()
print("--OBS_BOUNDARY--")
PY
