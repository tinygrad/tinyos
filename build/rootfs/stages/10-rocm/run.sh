#!/usr/bin/env bash
set -euxo pipefail

export DEBIAN_FRONTEND=noninteractive

mkdir -p /etc/apt/keyrings
curl --fail --location --retry 8 --retry-all-errors --output /tmp/amdrocm.gpg \
  https://repo.amd.com/rocm/packages-multi-arch/gpg/rocm.gpg
curl --fail --location --retry 8 --retry-all-errors --output /tmp/radeon.gpg \
  https://repo.radeon.com/rocm/rocm.gpg.key
gpg --batch --yes --dearmor -o /etc/apt/keyrings/amdrocm.gpg /tmp/amdrocm.gpg
gpg --batch --yes --dearmor -o /etc/apt/keyrings/rocm.gpg /tmp/radeon.gpg

apt-get update
apt-get install -yq --no-install-recommends amdrocm-core-sdk7.14-gfx1201
ldconfig
