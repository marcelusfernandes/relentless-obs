FROM python:3.12-slim

# gh release asset names use Docker's TARGETARCH (amd64, arm64).
ARG TARGETARCH
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && curl -fsSL "https://github.com/cli/cli/releases/download/v2.62.0/gh_2.62.0_linux_${TARGETARCH}.tar.gz" \
        | tar -xz -C /usr/local --strip-components=1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

WORKDIR /opt/obs/current
ENV PYTHONPATH=/opt/obs/current
ENV PYTHONUNBUFFERED=1
