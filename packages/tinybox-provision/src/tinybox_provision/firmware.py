import subprocess
from pathlib import Path

from tinybox_provision.errors import ProvisionError

SUPPORTED_BOARD = "GENOAD24QM32-2L2T/BCM"
SCRIPTS = Path(__file__).with_name("firmware")

def _run_script(name, runner):
  try:
    result = runner(
      ["bash", str(SCRIPTS / name)],
      capture_output=True,
      text=True,
      check=False,
      timeout=7200,
    )
  except (OSError, subprocess.TimeoutExpired) as error:
    raise ProvisionError(f"{name} failed: {error}") from error
  output = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part and part.strip())
  return result.returncode, output

def _run_required(name, runner, allow=()):
  code, output = _run_script(name, runner)
  if code not in {0, *allow}:
    detail = output.splitlines()[-1] if output else f"exit {code}"
    raise ProvisionError(f"{name} failed: {detail}")
  return code, output

def update_firmware(inventory, runner=subprocess.run):
  if inventory.get("platform") != "g5" or inventory.get("motherboard") != SUPPORTED_BOARD:
    raise ProvisionError("no firmware policy for this motherboard")
  _, bmc_output = _run_required("update-bmc.sh", runner)
  bios_code, bios_output = _run_required("update-bios.sh", runner, allow=(75,))
  firmware = {
    "bmc": "current" if "already up to date" in bmc_output else "updated",
    "bios": "current" if "already up to date" in bios_output else "staged",
  }
  if bios_code == 75:
    _run_required("restart-via-bmc.sh", runner)
    return {"status": "restart required", "firmware": firmware}
  firmware["bios"] = "updated" if firmware["bios"] == "staged" else firmware["bios"]
  return {"status": "complete", "firmware": firmware}
