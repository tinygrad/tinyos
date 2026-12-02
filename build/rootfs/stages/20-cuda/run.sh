#!/usr/bin/env bash
set -euxo pipefail

export DEBIAN_FRONTEND=noninteractive

curl --fail --location --retry 8 --retry-all-errors --output /tmp/cuda-keyring.deb \
  https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/x86_64/cuda-keyring_1.1-1_all.deb
dpkg -i /tmp/cuda-keyring.deb

apt-get update
apt-get install -yq --no-install-recommends cuda-toolkit-12-8
ldconfig
