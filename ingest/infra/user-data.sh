#!/bin/bash
set -euxo pipefail
exec > >(tee -a /var/log/obs-userdata.log) 2>&1
export DEBIAN_FRONTEND=noninteractive
TOKEN=$(curl -s -X PUT http://169.254.169.254/latest/api/token -H 'X-aws-ec2-metadata-token-ttl-seconds: 300')
IP=$(curl -s -H "X-aws-ec2-metadata-token: $TOKEN" http://169.254.169.254/latest/meta-data/public-ipv4)
apt-get update -y
apt-get install -y docker.io docker-compose-v2 unzip curl jq
systemctl enable --now docker
fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile && echo '/swapfile none swap sw 0 0' >> /etc/fstab
snap install aws-cli --classic || true
export PATH=/snap/bin:$PATH
mkdir -p /opt/obs && cd /opt/obs
cat > docker-compose.yml <<'COMPOSE_EOF'
services:
  postgres:
    image: postgres:16-alpine
    restart: unless-stopped
    environment:
      POSTGRES_USER: ${PG_USER}
      POSTGRES_PASSWORD: ${PG_PASSWORD}
      POSTGRES_DB: ${PG_DB}
    ports: ["5432:5432"]
    volumes: ["pgdata:/var/lib/postgresql/data", "./init-metabase-db.sql:/docker-entrypoint-initdb.d/10-metabase.sql:ro"]
    healthcheck: {test: ["CMD-SHELL","pg_isready -U ${PG_USER} -d ${PG_DB}"], interval: 5s, retries: 20}
  metabase:
    image: metabase/metabase:latest
    restart: unless-stopped
    depends_on: {postgres: {condition: service_healthy}}
    environment:
      JAVA_OPTS: "-Xmx1024m"
      MB_DB_TYPE: postgres
      MB_DB_DBNAME: metabase
      MB_DB_PORT: 5432
      MB_DB_USER: ${PG_USER}
      MB_DB_PASS: ${PG_PASSWORD}
      MB_DB_HOST: postgres
      MB_SITE_URL: https://${HOST}
  caddy:
    image: caddy:2-alpine
    restart: unless-stopped
    ports: ["80:80","443:443"]
    command: caddy reverse-proxy --from ${HOST} --to metabase:3000
    volumes: ["caddy_data:/data"]
volumes: {pgdata: {}, caddy_data: {}}
COMPOSE_EOF
cat > init-metabase-db.sql <<'SQL_EOF'
CREATE DATABASE metabase;
SQL_EOF
SECRET=$(aws secretsmanager get-secret-value --secret-id "${OBS_SECRET_ID:-relentless-obs/stack}" --region "${AWS_REGION:-us-east-2}" --query SecretString --output text)
umask 077
{ echo "$SECRET" | jq -r '"PG_USER=\(.PG_USER)\nPG_PASSWORD=\(.PG_PASSWORD)\nPG_DB=\(.PG_DB)"'; echo "HOST=$(echo $IP | tr . -).sslip.io"; } > .env
docker compose up -d
