import json
import subprocess
from pathlib import Path

from tinybox_provision.bmc import DEFAULT_CREDENTIALS, apply_credentials, ensure_credentials
from tinybox_provision.errors import ProvisionError
from tinybox_provision.raid import execute_raid, inspect_raid

DEFAULT_INVENTORY = Path("/run/tinybox/hardware.json")

def load_json(path, description):
  try:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict): raise ValueError("expected a JSON object")
    return value
  except (OSError, ValueError) as error:
    raise ProvisionError(f"cannot read {description}: {error}") from error

def unsupported(inventory):
  return {"status": "unsupported", "platform": inventory.get("status", {}).get("platform", "unknown")}

def run_provision(
  inventory_path=DEFAULT_INVENTORY,
  credentials_path=DEFAULT_CREDENTIALS,
  user_id=2,
  fstab_path="/etc/fstab",
  mountpoint_path="/raid",
  runner=subprocess.run,
  bmc_runner=subprocess.run,
):
  inventory = load_json(inventory_path, "hardware inventory")
  if inventory.get("status", {}).get("platform") != "known":
    return unsupported(inventory)
  raid_plan = inspect_raid(inventory, runner)
  password, created = ensure_credentials(credentials_path)
  bmc_result = apply_credentials(password, user_id, bmc_runner)
  raid_result = execute_raid(raid_plan, inventory, runner, fstab_path, mountpoint_path)
  return {
    "status": "complete",
    "operations": {
      "bmc-credentials": {"credentials": "created" if created else "reused", "result": bmc_result},
      "raid": {"profile": raid_plan.profile, "result": raid_result},
    },
  }
