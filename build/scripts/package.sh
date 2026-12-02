#!/usr/bin/env bash
set -euo pipefail

REPO=/work/repo
WORK=/work/tinyos
ROOTFS_TREE="$WORK/rootfs"
ROOTFS_IMAGE="$WORK/rootfs.img"
ESP_IMAGE="$WORK/esp.img"

prepare_rootfs() {
  rm -rf "$WORK"
  mkdir -p "$ROOTFS_TREE" "$REPO/result"
  tar --numeric-owner --xattrs --acls -xf "$REPO/result/rootfs.tar" -C "$ROOTFS_TREE"
  cp -a "$REPO/build/disk/overlay/." "$ROOTFS_TREE/"
  ln -sfn /run/systemd/resolve/stub-resolv.conf "$ROOTFS_TREE/etc/resolv.conf"
  rm -f "$ROOTFS_TREE/etc/systemd/system/network-online.target.wants/systemd-networkd-wait-online.service"
  rm -rf "$ROOTFS_TREE/usr/lib/tinyos"
}

create_filesystems() {
  truncate -s "${ROOTFS_IMAGE_SIZE:-24G}" "$ROOTFS_IMAGE"
  mkfs.ext4 -q -F -L writable -d "$ROOTFS_TREE" "$ROOTFS_IMAGE"
  truncate -s 1G "$ESP_IMAGE"
  mkfs.vfat -n SYSTEM-BOOT "$ESP_IMAGE"
}

create_disk() {
  systemd-repart \
    --empty=create \
    --size=auto \
    --dry-run=no \
    --json=pretty \
    --no-pager \
    --offline=yes \
    --definitions "$REPO/build/disk/repart.d" \
    "$WORK/tinyos.img"
}

publish_disk() {
  mv -f "$WORK/tinyos.img" "$REPO/result/tinyos.img"
  touch "$REPO/result/tinyos.img.sha256"
  chown "${HOST_UID:-0}:${HOST_GID:-0}" "$REPO/result/tinyos.img" "$REPO/result/tinyos.img.sha256"
}

main() {
  prepare_rootfs
  create_filesystems
  create_disk
  publish_disk
}

main "$@"
