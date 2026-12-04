#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=build/build.lock
source "$ROOT/build/build.lock"
TINYOS_RUNTIME_SOURCE="${TINYOS_RUNTIME_SOURCE:-git}"
BASE_PATH="build/downloads/$UBUNTU_BASE_FILE"
RESULT="$ROOT/result"
PACKAGER_IMAGE=tinyos-image-builder

mkdir -p "$ROOT/build/downloads" "$RESULT"

download_base() {
  local path="$ROOT/$BASE_PATH"
  if [ -f "$path" ] && echo "$UBUNTU_BASE_SHA256  $path" | sha256sum --check --status; then
    return
  fi
  rm -f "$path"
  echo "Downloading $UBUNTU_BASE_URL"
  curl --fail --location --continue-at - --retry 8 --retry-all-errors \
    --output "$path" "$UBUNTU_BASE_URL"
  echo "$UBUNTU_BASE_SHA256  $path" | sha256sum --check
}

download_verified() {
  local url="$1" path="$2" expected="$3"
  if [ -f "$path" ] && echo "$expected  $path" | sha256sum --check --status; then
    return
  fi
  rm -f "$path"
  echo "Downloading $url"
  curl --fail --location --continue-at - --retry 8 --retry-all-errors \
    --output "$path" "$url"
  echo "$expected  $path" | sha256sum --check
}

download_firmware() {
  download_verified "$BMC_FIRMWARE_URL" "$ROOT/build/downloads/$BMC_FIRMWARE_FILE" "$BMC_FIRMWARE_SHA256"
  download_verified "$BIOS_FIRMWARE_URL" "$ROOT/build/downloads/$BIOS_FIRMWARE_FILE" "$BIOS_FIRMWARE_SHA256"
}

resolve_source() {
  case "$TINYOS_RUNTIME_SOURCE" in
    local)
      SOURCE_COMMIT="$(git -C "$ROOT" rev-parse HEAD)"
      ;;
    git)
      if [ -z "${TINYOS_GIT_COMMIT:-}" ]; then
        TINYOS_GIT_COMMIT="$(git ls-remote "$TINYOS_GIT_REPOSITORY" "refs/heads/$TINYOS_GIT_BRANCH" | awk 'NR == 1 { print $1 }')"
      fi
      if [ -z "$TINYOS_GIT_COMMIT" ]; then
        echo "Could not resolve $TINYOS_GIT_REPOSITORY branch $TINYOS_GIT_BRANCH" >&2
        exit 1
      fi
      SOURCE_COMMIT="$TINYOS_GIT_COMMIT"
      ;;
    *)
      echo "TINYOS_RUNTIME_SOURCE must be local or git" >&2
      exit 2
      ;;
  esac
}

build_rootfs() {
  resolve_source
  download_base
  download_firmware
  rm -f "$RESULT/rootfs.tar"
  docker buildx build \
    --file "$ROOT/build/rootfs/Dockerfile" \
    --target tinyos-export \
    --platform linux/amd64 \
    --network="${TINYOS_BUILD_NETWORK:-default}" \
    --provenance=false \
    --progress="${PROGRESS:-auto}" \
    --build-arg "UBUNTU_BASE_IMAGE=$BASE_PATH" \
    --build-arg "UBUNTU_BASE_VERSION=$UBUNTU_BASE_VERSION" \
    --build-arg "APT_REFRESH=${APT_REFRESH:-0}" \
    --build-arg "GIT_HASH=$SOURCE_COMMIT" \
    --build-arg "BMC_FIRMWARE_FILE=$BMC_FIRMWARE_FILE" \
    --build-arg "BIOS_FIRMWARE_FILE=$BIOS_FIRMWARE_FILE" \
    --build-arg "TINYOS_PYTHON_VERSION=$TINYOS_PYTHON_VERSION" \
    --build-arg "TINYOS_RUNTIME_SOURCE=$TINYOS_RUNTIME_SOURCE" \
    --build-arg "TINYOS_GIT_REPOSITORY=$TINYOS_GIT_REPOSITORY" \
    --build-arg "TINYOS_GIT_BRANCH=$TINYOS_GIT_BRANCH" \
    --build-arg "TINYOS_GIT_COMMIT=$SOURCE_COMMIT" \
    --output "type=tar,dest=$RESULT/rootfs.tar" \
    "$ROOT"
}

run_packager() {
  local script="$1"
  shift
  docker run --rm "$@" \
    -e HOST_UID="$(id -u)" -e HOST_GID="$(id -g)" \
    -v "$ROOT:/work/repo" \
    -w /work/repo \
    "$PACKAGER_IMAGE" "/work/repo/build/scripts/$script"
}

package_image() {
  if [ ! -f "$RESULT/rootfs.tar" ]; then
    build_rootfs
  fi
  docker build -f "$ROOT/build/disk/Dockerfile" -t "$PACKAGER_IMAGE" "$ROOT/build/disk"
  run_packager package.sh
  run_packager finalize-grub.sh --privileged
}

main() {
  case "${1:-all}" in
    rootfs) build_rootfs ;;
    package) package_image ;;
    all)
      build_rootfs
      package_image
      ;;
    *)
      echo "usage: $0 [rootfs|package|all]" >&2
      exit 2
      ;;
  esac
}

main "$@"
