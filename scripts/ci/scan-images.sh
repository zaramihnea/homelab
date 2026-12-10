#!/usr/bin/env bash
# usage: scan-images.sh <images.txt> <out-dir>
# Trivy-scans each image (HIGH/CRITICAL, fixable only) into <out-dir>/<n>.json.
# A pull that fails (rate limit, auth) is recorded in <out-dir>/failed.txt rather
# than failing the run.
set -uo pipefail
list=$1 out=$2
mkdir -p "$out"
: > "$out/failed.txt"
cfg=$(dirname "$0")/trivy.yaml
n=0
while read -r img; do
  [ -z "$img" ] && continue
  n=$((n + 1))
  echo "::group::$img"
  if ! trivy image --config "$cfg" --format json -o "$out/$n.json" "$img"; then
    echo "$img" >> "$out/failed.txt"
    rm -f "$out/$n.json"
  fi
  echo "::endgroup::"
done < "$list"
