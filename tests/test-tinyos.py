#!/usr/bin/env python3
import os
import pexpect
import shlex
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULT = ROOT / "result"
IMAGE = Path(os.environ.get("TINYOS_IMAGE", str(RESULT / "tinyos.img")))
OVERLAY = RESULT / "boot.qcow2"
LOG = RESULT / "boot.log"

def ovmf_firmware():
  for directory in (Path("/usr/share/OVMF"), Path("/usr/share/edk2/x86_64"), Path("/usr/share/qemu")):
    for suffix in (".fd", "_4M.fd"):
      code = directory / f"OVMF_CODE{suffix}"
      variables = directory / f"OVMF_VARS{suffix}"
      if code.is_file() and variables.is_file():
        return code, variables
  raise SystemExit("OVMF firmware not found; run through make test-tinyos or install ovmf")

def main():
  if not IMAGE.is_file():
    raise SystemExit(f"missing {IMAGE}; run bash build/scripts/build.sh all first")
  if OVERLAY.exists():
    OVERLAY.unlink()
  disk_size = IMAGE.stat().st_size + 3 * 1024**3
  expected_min = IMAGE.stat().st_size + 1024**3
  subprocess.run([
    "qemu-img", "create", "-f", "qcow2", "-F", "raw", "-b", str(IMAGE), str(OVERLAY), f"{disk_size}b"
  ], check=True)

  code, firmware_variables = ovmf_firmware()
  variables = RESULT / "OVMF_VARS.fd"
  shutil.copyfile(firmware_variables, variables)

  acceleration = "kvm" if os.access("/dev/kvm", os.R_OK | os.W_OK) else "tcg"
  command = [
    "qemu-system-x86_64",
    "-machine", f"q35,accel={acceleration}",
    "-m", "4096",
    "-smp", "2",
    "-drive", f"if=pflash,format=raw,readonly=on,file={code}",
    "-drive", f"if=pflash,format=raw,file={variables}",
    "-drive", f"file={OVERLAY},format=qcow2,if=virtio",
    "-nic", "none",
    "-display", "none", "-serial", "null", "-serial", "stdio", "-monitor", "none",
    "-no-reboot",
  ]
  child = pexpect.spawn(command[0], command[1:], cwd=ROOT, encoding="utf-8", codec_errors="replace", timeout=180)
  try:
    with LOG.open("w") as log:
      child.logfile_read = log
      child.expect("tinybox login:")
      child.sendline("tiny")
      child.expect("Password:")
      child.sendline("tiny")
      child.expect("Current timezone is")
      child.expect(r"\[y/N\]:")
      child.sendline("")
      child.expect("SSH key source")
      child.sendline("")
      child.expect("Update packages now?")
      child.sendline("")
      child.expect("First setup complete.")
      child.expect(r"tiny@tinybox:.*\$ ")
      checks = rf"""
set -e
root_source=$(findmnt -n -o SOURCE /)
partition_size=$(blockdev --getsize64 "$root_source")
filesystem_size=$(df -B1 --output=size / | tail -n 1)
test "$partition_size" -gt "{expected_min}"
test "$filesystem_size" -gt "{expected_min}"
grep -qw iommu=on /proc/cmdline
grep -qw amd_iommu=force_isolation /proc/cmdline
test -f /etc/ssh/ssh_host_ed25519_key
test -f /var/lib/tinybox/ssh-host-keys-generated
test "$(systemctl is-active ssh.service)" = active
test "$(cat /etc/modules-load.d/vfio-pci.conf)" = "vfio-pci"
test "$(cat /etc/modprobe.d/vfio-pci.conf)" = "options vfio-pci disable_idle_d3=1"
test -d /sys/module/vfio_pci
test "$(cat /sys/module/vfio_pci/parameters/disable_idle_d3)" = "1"
nix --version
nix store ping
test "$(jq -r '.schema_version' /run/tinybox/hardware.json)" = 2
test "$(jq -r '.storage.status' /run/tinybox/hardware.json)" = none
test "$(jq -r '.storage.boot_device' /run/tinybox/hardware.json)" = vda
test "$(jq -r '.status.display' /run/tinybox/hardware.json)" = none
jq -c '{{schema_version,status,unknown_fields,unsupported_fields,policy}}' /run/tinybox/hardware.json
test "$(tinybox-validate --report /tmp/validation.json --quick-report /tmp/quick.json --stress-report /tmp/stress.json | jq -r .status)" = fail
test "$(jq -r '.stage' /tmp/validation.json)" = validation
test "$(jq -r '.quick.components.inventory.status' /tmp/validation.json)" = fail
test "$(jq -r '.stress' /tmp/validation.json)" = null
test "$(systemctl is-enabled tinybox-provision.service)" = enabled
test "$(systemctl show tinybox-provision.service --property=ActiveState --value)" = inactive
test "$(systemctl show tinybox-provision.service --property=Result --value)" = success
test "$(tinybox-provision | jq -r .status)" = unsupported
test "$(tinybox-provision raid | jq -r .status)" = unsupported
test ! -e /root/.bmc_password
test ! -e /var/lib/tinybox/provision-complete
test ! -e /home/tiny/.before_firstsetup
! grep -q tinybox-firstsetup /home/tiny/.profile
test -f /home/tiny/.bashrc
grep -q BASH_VERSION /home/tiny/.profile
grep -q HOME/.bashrc /home/tiny/.profile
printf 'ROOT_PARTITION_BYTES=%s\nROOT_FILESYSTEM_BYTES=%s\n' "$partition_size" "$filesystem_size"
echo TINYOS_BOOT_"OK"
"""
      chunks = [""]
      for line in checks.splitlines(keepends=True):
        if len(chunks[-1]) + len(line) > 1800:
          chunks.append("")
        chunks[-1] += line
      for index, chunk in enumerate(chunks):
        child.sendline("sudo -n bash -c " + shlex.quote(chunk))
        if index < len(chunks) - 1:
          child.expect(r"tiny@tinybox:.*\$ ")
        else:
          child.expect("TINYOS_BOOT_OK", timeout=60)
          child.expect(r"tiny@tinybox:.*\$ ")
      child.sendline("getcap /usr/bin/ping | grep -q 'cap_net_raw=ep' && ping -c 1 -W 2 127.0.0.1 && echo UNPRIVILEGED_PING_\"OK\"")
      child.expect("UNPRIVILEGED_PING_OK", timeout=30)
      child.expect(r"tiny@tinybox:.*\$ ")
      child.sendline("sudo -n tinybox-firstsetup-revert")
      child.expect("First-login setup state restored.", timeout=60)
      child.expect(r"tiny@tinybox:.*\$ ")
      child.sendline("test -f /home/tiny/.before_firstsetup && grep -q tinybox-firstsetup /home/tiny/.profile && grep -q ssh-ed25519 /home/tiny/.ssh/authorized_keys && echo FIRSTSETUP_REVERT_OK")
      child.expect("FIRSTSETUP_REVERT_OK")
      child.sendline("sudo poweroff")
      child.expect(pexpect.EOF, timeout=60)
  except Exception as error:
    child.close(force=True)
    raise SystemExit(f"boot test failed: {error}; see {LOG}") from error
  finally:
    if child.isalive():
      child.close(force=True)
  print(f"PASS: offline boot, first setup/revert, storage growth, and completion marker ({LOG})")


if __name__ == "__main__":
  main()
