#!/usr/bin/env bash
set -euo pipefail

apply_overlay() {
  local overlay="$1"
  if [ -d "$overlay" ]; then
    cp -a "$overlay/." /
  fi
}

stage="$1"
apply_overlay "$stage/overlay"
bash "$stage/run.sh"
