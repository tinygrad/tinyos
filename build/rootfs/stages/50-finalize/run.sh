#!/usr/bin/env bash
set -euxo pipefail

kernel="$(find /boot -maxdepth 1 -type f -name 'vmlinuz-*' -printf '%f\n' | sort -V | tail -n 1)"
test -n "$kernel"
kernel_version="${kernel#vmlinuz-}"
if [ ! -e "/boot/initrd.img-${kernel_version}" ]; then
  update-initramfs -c -k "$kernel_version"
else
  update-initramfs -u -k "$kernel_version"
fi

rm -f /etc/ssh/ssh_host_*_key /etc/ssh/ssh_host_*_key.pub
rm -f /var/lib/tinybox/ssh-host-keys-generated

printf '%s\n' \
  "TINYOS_IMAGE_VERSION=${IMAGE_VERSION}" \
  "TINYOS_UBUNTU_BASE=${UBUNTU_BASE_VERSION}" \
  "TINYOS_SOURCE_COMMIT=${GIT_HASH}" \
  "TINYOS_ROOTFS_BUILDER=buildkit" \
  "TINYOS_DISK_PACKAGER=systemd-repart" \
  > /etc/tinybox-release

rm -rf /tmp/tinyos /.dockerenv
rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*
