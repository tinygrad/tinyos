#!/usr/bin/env bash
set -euxo pipefail

cleanup() {
  rm -f /usr/sbin/policy-rc.d
}
trap cleanup EXIT

# install packages
rm -f /etc/apt/sources.list
apt-get update
apt-get full-upgrade -yq
xargs -a "$(dirname "${BASH_SOURCE[0]}")/packages.txt" apt-get install -yq --no-install-recommends

# add user
useradd -m -s /bin/bash tiny
cp -a /etc/skel/. /home/tiny/
touch /home/tiny/.before_firstsetup
printf '%s\n' 'if [ -f "$HOME/.before_firstsetup" ]; then tinybox-firstsetup; fi' >> /home/tiny/.profile
echo 'tiny:tiny' | chpasswd
usermod -aG sudo,adm,audio,cdrom,dialout,floppy,plugdev,video,render tiny
chown -R tiny:tiny /home/tiny
chmod 0700 /home/tiny/.ssh
chmod 0600 /home/tiny/.ssh/authorized_keys

# update locale
locale-gen en_US.UTF-8
update-locale LANG=en_US.UTF-8

# systemd services
SYSTEMD_OFFLINE=1 systemctl enable ssh.service systemd-resolved.service systemd-networkd.service systemd-timesyncd.service serial-getty@ttyS0.service serial-getty@ttyS1.service
SYSTEMD_OFFLINE=1 systemctl disable systemd-networkd-wait-online.service || true

# clear machine-id
: > /etc/machine-id
