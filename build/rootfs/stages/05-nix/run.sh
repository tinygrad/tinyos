#!/usr/bin/env bash
set -euxo pipefail

curl --fail --location --retry 8 --retry-all-errors \
  --proto '=https' --tlsv1.2 \
  --output /tmp/nix-installer.sh \
  https://install.determinate.systems/nix/tag/v3.24.3
sh /tmp/nix-installer.sh install --no-confirm
rm -f /tmp/nix-installer.sh

ln -sfn /nix/var/nix/profiles/default/bin/nix /usr/local/bin/nix
/nix/var/nix/profiles/default/bin/nix --version
systemctl list-unit-files nix-daemon.service
SYSTEMD_OFFLINE=1 systemctl enable nix-daemon.service
