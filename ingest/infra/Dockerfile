FROM python:3.12-slim

# gh is pinned by version and the sha256 of the official release tarball.
ARG TARGETARCH
ARG GH_VERSION=2.103.0
COPY ingest/infra/gh-checksums.sha256 /tmp/gh-checksums.txt
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && file="gh_${GH_VERSION}_linux_${TARGETARCH}.tar.gz" \
    && curl -fsSL -o "/tmp/${file}" "https://github.com/cli/cli/releases/download/v${GH_VERSION}/${file}" \
    && (cd /tmp && sha256sum -c --ignore-missing /tmp/gh-checksums.txt) \
    && tar -xz -C /usr/local --strip-components=1 -f "/tmp/${file}" \
    && rm -rf /var/lib/apt/lists/* /tmp/gh-checksums.txt "/tmp/${file}"

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

WORKDIR /opt/obs/current
ENV PYTHONPATH=/opt/obs/current
ENV PYTHONUNBUFFERED=1
