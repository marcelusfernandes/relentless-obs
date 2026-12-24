#!/usr/bin/env bash
# Build a release tarball of HEAD plus the pointer JSON an operator uploads to S3.
# Bundles are cut from a reviewed main SHA. This script does not upload anything.
#
# Board UI: the web app's build output (ui/web/dist) is git-ignored, so CI runs
# `npm ci && npm run build` in ui/web first and this script appends ui/web/dist to
# the git archive. Owner, group, mode, order and mtime (the commit time) are fixed,
# so the same build of the same SHA gives the same bytes. When ui/web/package.json
# is tracked and the build is missing, the script fails instead of shipping a
# release without its front.
set -euo pipefail
out=${1:-dist}
web=ui/web
mkdir -p "$out"
sha=$(git rev-parse HEAD)
tar="$out/obs-${sha}.tar.gz"
if git cat-file -e "HEAD:${web}/package.json" 2>/dev/null; then
  if [ ! -f "${web}/dist/index.html" ]; then
    echo "pack-release: ${web}/dist/index.html is missing; run 'npm ci && npm run build' in ${web} first" >&2
    exit 1
  fi
  if [ -n "$(find "${web}/dist" ! -type f ! -type d -print -quit)" ]; then
    echo "pack-release: ${web}/dist may hold only files and directories" >&2
    exit 1
  fi
  stamp=$(git show -s --format=%ct HEAD)
  plain=$(mktemp)
  trap 'rm -f "$plain"' EXIT
  git archive --format=tar -o "$plain" HEAD
  tar --append -f "$plain" --format=gnu --sort=name --mtime="@${stamp}" \
    --owner=0 --group=0 --numeric-owner --mode='u=rwX,go=rX' "${web}/dist"
  gzip -n -9 -c "$plain" > "$tar"
  echo "pack-release: appended ${web}/dist"
else
  git archive --format=tar.gz -o "$tar" HEAD
fi
digest=$(sha256sum "$tar" | awk '{print $1}')
base=$(basename "$tar")
printf '%s  %s\n' "$digest" "$base" > "$out/obs-${sha}.sha256"
python3 -c 'import json,sys; json.dump({"sha":sys.argv[1],"sha256":sys.argv[2]}, open(sys.argv[3],"w"))' \
  "$sha" "$digest" "$out/current"
(
  cd "$out"
  sha256sum -c "obs-${sha}.sha256"
)
echo "pack-release: $tar"
echo "pack-release: pointer $out/current"
