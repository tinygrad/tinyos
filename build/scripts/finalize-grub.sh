#!/usr/bin/env bash
set -euo pipefail

REPO=/work/repo
WORK=/work/tinyos
MOUNT="$WORK/mnt"
LOOP=""
ROOT_DEVICE=""

cleanup() {
  sync
  umount -R "$MOUNT/proc" 2>/dev/null || true
  umount -R "$MOUNT/sys" 2>/dev/null || true
  umount -R "$MOUNT/dev" 2>/dev/null || true
  umount "$MOUNT/boot/efi" 2>/dev/null || true
  umount "$MOUNT" 2>/dev/null || true
  if [ -n "$LOOP" ]; then
    kpartx -d "$LOOP" 2>/dev/null || true
    losetup --detach "$LOOP" 2>/dev/null || true
  fi
}

attach_disk() {
  LOOP=$(losetup --find --show "$REPO/result/tinyos.img")
  local part_name
  part_name=$(basename "$LOOP")
  ROOT_DEVICE="/dev/mapper/${part_name}p2"
  kpartx -a -v "$LOOP"

  mkdir -p "$MOUNT"
  mount "$ROOT_DEVICE" "$MOUNT"
  mkdir -p "$MOUNT/boot/efi"
  mount "/dev/mapper/${part_name}p1" "$MOUNT/boot/efi"
  mount -t proc proc "$MOUNT/proc"
  mount --rbind /dev "$MOUNT/dev"
  mount --rbind /sys "$MOUNT/sys"
}

configure_grub() {
  chroot "$MOUNT" grub-install --target=x86_64-efi --efi-directory=/boot/efi --bootloader-id=ubuntu --no-nvram

  local root_uuid part_uuid
  root_uuid=$(blkid -s UUID -o value "$ROOT_DEVICE")
  part_uuid=$(blkid -s PARTUUID -o value "$ROOT_DEVICE")
  mkdir -p "$MOUNT/dev/disk/by-uuid" "$MOUNT/dev/disk/by-partuuid"
  ln -sfn "$ROOT_DEVICE" "$MOUNT/dev/disk/by-uuid/$root_uuid"
  ln -sfn "$ROOT_DEVICE" "$MOUNT/dev/disk/by-partuuid/$part_uuid"

  chroot "$MOUNT" update-grub
  rm -f "$MOUNT/dev/disk/by-uuid/$root_uuid" "$MOUNT/dev/disk/by-partuuid/$part_uuid"
  if grep -qE 'loopback|/work/tinyos|/dev/mapper/' "$MOUNT/boot/grub/grub.cfg"; then
    echo 'Generated GRUB configuration contains build-device paths' >&2
    exit 1
  fi
}

install_boot_files() {
  local shim="$MOUNT/usr/lib/shim/shimx64.efi.signed"
  if [ -f "${shim}.latest" ]; then
    shim="${shim}.latest"
  fi
  install -m 0644 "$MOUNT/usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed" "$MOUNT/boot/efi/EFI/ubuntu/grubx64.efi"
  install -m 0644 "$shim" "$MOUNT/boot/efi/EFI/BOOT/BOOTX64.EFI"
  install -m 0644 "$MOUNT/usr/lib/shim/fbx64.efi" "$MOUNT/boot/efi/EFI/BOOT/fbx64.efi"
  install -m 0644 "$MOUNT/usr/lib/shim/mmx64.efi" "$MOUNT/boot/efi/EFI/BOOT/mmx64.efi"
  install -m 0644 "$MOUNT/usr/lib/shim/BOOTX64.CSV" "$MOUNT/boot/efi/EFI/ubuntu/BOOTX64.CSV"
  install -m 0644 "$MOUNT/usr/lib/shim/mmx64.efi" "$MOUNT/boot/efi/EFI/ubuntu/mmx64.efi"
  install -m 0644 "$shim" "$MOUNT/boot/efi/EFI/ubuntu/shimx64.efi"
  test -f "$MOUNT/boot/grub/x86_64-efi/core.efi"
  cp -a --no-preserve=ownership "$REPO/build/disk/esp/." "$MOUNT/boot/efi/"
}

clean_image() {
  rm -f "$MOUNT/etc/growroot-grown" "$MOUNT/var/lib/cloud/instance/root-grown"
  : > "$MOUNT/etc/machine-id"
}

main() {
  trap cleanup EXIT
  attach_disk
  configure_grub
  install_boot_files
  clean_image
  cleanup
  trap - EXIT
  (cd "$REPO/result" && sha256sum tinyos.img > tinyos.img.sha256)
}

main "$@"
