import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from tinybox_provision.errors import ProvisionError

SUPPORTED_BOARD = "GENOAD24QM32-2L2T/BCM"
SCRIPTS = Path(__file__).with_name("firmware")
DEFAULT_FIRMWARE_DIR = Path("/usr/share/tinybox/firmware")
POLICY_PATH = SCRIPTS / "policy.json"

def _environment(firmware_dir):
  return {**os.environ, "TINYBOX_FIRMWARE_DIR": str(firmware_dir)}

def _run_streaming_script(name, firmware_dir):
  try:
    process = subprocess.Popen(
      ["bash", str(SCRIPTS / name)],
      stdout=subprocess.PIPE,
      stderr=subprocess.STDOUT,
      text=True,
      bufsize=1,
      env=_environment(firmware_dir),
    )
  except OSError as error:
    raise ProvisionError(f"{name} failed: {error}") from error
  output = []
  def forward_output():
    with process.stdout:
      for line in process.stdout:
        output.append(line)
        sys.stderr.write(line)
        sys.stderr.flush()
  reader = threading.Thread(target=forward_output)
  reader.start()
  try:
    returncode = process.wait(timeout=7200)
  except BaseException as error:
    process.kill()
    process.wait()
    reader.join()
    if isinstance(error, subprocess.TimeoutExpired):
      raise ProvisionError(f"{name} failed: {error}") from error
    raise
  reader.join()
  return returncode, "".join(output).strip()

def _run_script(name, runner, firmware_dir, stream=False):
  if stream:
    return _run_streaming_script(name, firmware_dir)
  try:
    result = runner(
      ["bash", str(SCRIPTS / name)],
      capture_output=True,
      text=True,
      check=False,
      timeout=7200,
      env=_environment(firmware_dir),
    )
  except (OSError, subprocess.TimeoutExpired) as error:
    raise ProvisionError(f"{name} failed: {error}") from error
  output = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part and part.strip())
  return result.returncode, output

def _run_required(name, runner, firmware_dir, stream=False, allow=()):
  code, output = _run_script(name, runner, firmware_dir, stream)
  if code not in {0, *allow}:
    detail = output.splitlines()[-1] if output else f"exit {code}"
    raise ProvisionError(f"{name} failed: {detail}")
  return code, output
def _cleanup_firmware(firmware_dir):
  try:
    policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    for name in ("bmc", "bios"):
      (firmware_dir / policy[name]["image"]).unlink(missing_ok=True)
    if firmware_dir == DEFAULT_FIRMWARE_DIR:
      (firmware_dir / "manifest.json").unlink(missing_ok=True)
  except (OSError, ValueError) as error:
    raise ProvisionError(f"firmware update completed but image cleanup failed: {error}") from error

def update_firmware(inventory, runner=subprocess.run, firmware_dir=None, stream=False):
  if inventory.get("platform") != "g5" or inventory.get("motherboard") != SUPPORTED_BOARD:
    raise ProvisionError("no firmware policy for this motherboard")
  if firmware_dir is None:
    firmware_dir = Path(os.environ.get("TINYBOX_FIRMWARE_DIR", DEFAULT_FIRMWARE_DIR))
  else:
    firmware_dir = Path(firmware_dir)
  _, bmc_output = _run_required("update-bmc.sh", runner, firmware_dir, stream)
  bios_code, bios_output = _run_required("update-bios.sh", runner, firmware_dir, stream, allow=(75,))
  firmware = {
    "bmc": "current" if "already up to date" in bmc_output else "updated",
    "bios": "current" if "already up to date" in bios_output else "staged",
  }
  if bios_code == 75:
    return {"status": "restart required", "firmware": firmware}
  firmware["bios"] = "updated" if firmware["bios"] == "staged" else firmware["bios"]
  _cleanup_firmware(firmware_dir)
  return {"status": "complete", "firmware": firmware}
