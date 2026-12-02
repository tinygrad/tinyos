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
    "-nographic",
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
      child.expect(r"tiny@tinybox:.*\$ ")
      checks = rf"""
set -e
root_source=$(findmnt -n -o SOURCE /)
partition_size=$(blockdev --getsize64 "$root_source")
filesystem_size=$(df -B1 --output=size / | tail -n 1)
test "$partition_size" -gt "{expected_min}"
test "$filesystem_size" -gt "{expected_min}"
nix --version
nix store ping
test "$(systemctl is-enabled tinybox-provision.service)" = enabled
test "$(systemctl show tinybox-provision.service --property=ActiveState --value)" = inactive
test "$(systemctl show tinybox-provision.service --property=Result --value)" = success
test "$(tinybox-provision | jq -r .status)" = unsupported
test ! -e /root/.bmc_password
test ! -e /var/lib/tinybox/provision-state.json
printf 'ROOT_PARTITION_BYTES=%s\nROOT_FILESYSTEM_BYTES=%s\n' "$partition_size" "$filesystem_size"
echo TINYOS_BOOT_"OK"
"""
      child.sendline("sudo -n bash -c " + shlex.quote(checks))
      child.expect("TINYOS_BOOT_OK", timeout=60)
      child.expect(r"tiny@tinybox:.*\$ ")
      child.sendline("sudo poweroff")
      child.expect(pexpect.EOF, timeout=60)
  except Exception as error:
    child.close(force=True)
    raise SystemExit(f"boot test failed: {error}; see {LOG}") from error
  finally:
    if child.isalive():
      child.close(force=True)
  print(f"PASS: offline boot, login, storage growth, and stateless provisioning ({LOG})")


if __name__ == "__main__":
  main()
