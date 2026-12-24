#!/usr/bin/env bash
# What obs-deploy.service runs (/opt/obs/bin/deploy-pull.sh). It only starts the
# deploy logic in deploy-core.sh: next to this file, else in /opt/obs/bin, else in
# the current release.
#
# Keep this file small (tests/test_deploy.py checks it). Installers up to 3e18ccb
# copy the new deploy-pull.sh over themselves while bash is still reading them by
# offset; a file shorter than theirs (10963 bytes) ends there instead of running
# what lies at that offset (exit 127). Later installers rename a new copy into place.
set -euo pipefail
ROOT=${OBS_ROOT:-/opt/obs}
here=$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")
# Last resort: a release tree an installer up to 3e18ccb verified and unpacked,
# then left behind when its apply failed and it put back the old current.
for core in "$here/deploy-core.sh" "$ROOT/bin/deploy-core.sh" "$ROOT/current/ingest/infra/deploy-core.sh" \
            $(ls -1t "$ROOT"/releases/*/ingest/infra/deploy-core.sh 2>/dev/null); do
  if [ -f "$core" ]; then
    exec bash "$core" "$@"
  fi
done
echo "deploy-pull: deploy-core.sh not found next to $0, in $ROOT/bin, $ROOT/current or $ROOT/releases" >&2
exit 1
