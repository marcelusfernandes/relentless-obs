#!/bin/bash
# One-time (and idempotent) host bootstrap. Installed by build-user-data.sh as
# cloud-init user-data. Does not recreate volumes and does not publish Postgres.
# The deploy timer is what pulls releases after this script has run once.
set -euo pipefail
exec > >(tee -a /var/log/obs-userdata.log) 2>&1
export DEBIAN_FRONTEND=noninteractive
export PATH="/snap/bin:${PATH}"

need=0
for cmd in docker jq python3 gzip curl; do
  command -v "$cmd" >/dev/null 2>&1 || need=1
done
docker compose version >/dev/null 2>&1 || need=1
if [ "$need" = 1 ]; then
  apt-get update -y
  apt-get install -y docker.io docker-compose-v2 unzip curl jq python3 gzip ca-certificates
fi
systemctl enable --now docker

if [ ! -f /swapfile ]; then
  fallocate -l 2G /swapfile
  chmod 600 /swapfile
  mkswap /swapfile
fi
swapon /swapfile || true
grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
command -v aws >/dev/null 2>&1 || snap install aws-cli --classic || true

install -d -m 0755 /opt/obs/bin /opt/obs/releases /opt/obs/compose /var/backups/obs

if [ ! -f /opt/obs/config.env ]; then
  umask 077
  cat > /opt/obs/config.env <<'CFG'
AWS_REGION=us-east-2
OBS_RELEASE_BUCKET=RELEASE_BUCKET
OBS_RELEASE_PREFIX=obs
OBS_SECRET_ID=relentless-obs/stack
LANGFUSE_SECRET_ID=relentless-obs/langfuse
GITHUB_TOKEN_SECRET_ID=relentless-obs/github-readonly
GITHUB_WEBHOOK_SECRET_ID=relentless-obs/github-webhook
GITHUB_OAUTH_SECRET_ID=relentless-obs/github-oauth
GITHUB_REPO=OWNER/REPO
JUDGE_MODEL=PROVIDER/MODEL_ID
CFG
  chmod 600 /opt/obs/config.env
fi

if [ ! -x /opt/obs/bin/deploy-pull.sh ]; then
  echo "user-data: /opt/obs/bin/deploy-pull.sh is missing; build user-data with ingest/infra/build-user-data.sh" >&2
  exit 1
fi
chmod 755 /opt/obs/bin/*.sh || true

if [ -d /opt/obs/systemd ]; then
  cp /opt/obs/systemd/obs-deploy.service /etc/systemd/system/obs-deploy.service
  cp /opt/obs/systemd/obs-deploy.timer /etc/systemd/system/obs-deploy.timer
  cp /opt/obs/systemd/obs-backup.service /etc/systemd/system/obs-backup.service
  cp /opt/obs/systemd/obs-backup.timer /etc/systemd/system/obs-backup.timer
fi
systemctl daemon-reload
systemctl enable obs-deploy.timer obs-backup.timer
systemctl restart obs-deploy.timer || true
systemctl restart obs-backup.timer || true
/opt/obs/bin/deploy-pull.sh
