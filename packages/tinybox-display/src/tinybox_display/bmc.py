import re
import shlex
import subprocess
from pathlib import Path

DEFAULT_CREDENTIALS = Path("/root/.bmc_password")

def read_bmc_password(path=DEFAULT_CREDENTIALS):
  path = Path(path)
  if path.is_symlink(): return None
  try:
    fields = shlex.split(path.read_text(encoding="utf-8"), comments=True, posix=True)
  except (OSError, ValueError):
    return None
  if len(fields) != 1 or not fields[0].startswith("BMC_PASSWORD="):
    return None
  password = fields[0].removeprefix("BMC_PASSWORD=")
  return password if password and len(password) <= 64 and "\x00" not in password else None

def bmc_ip(runner=subprocess.run):
  try:
    result = runner(["ipmitool", "lan", "print"], capture_output=True, text=True, check=False, timeout=3)
  except (OSError, subprocess.TimeoutExpired):
    return "N/A"
  if result.returncode != 0: return "N/A"
  match = re.search(r"^IP Address\s*:\s*(\S+)", result.stdout, re.MULTILINE)
  return match.group(1) if match else "N/A"
