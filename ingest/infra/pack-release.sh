#!/usr/bin/env bash
# Build a release tarball of HEAD plus the pointer JSON an operator uploads to S3.
# Bundles are cut from a reviewed main SHA. This script does not upload anything.
set -euo pipefail
out=${1:-dist}
mkdir -p "$out"
sha=$(git rev-parse HEAD)
tar="$out/obs-${sha}.tar.gz"
git archive --format=tar.gz -o "$tar" HEAD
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
