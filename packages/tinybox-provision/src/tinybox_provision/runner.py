import json
import subprocess
from pathlib import Path

from tinybox_provision.bmc import DEFAULT_CREDENTIALS, apply_credentials, ensure_credentials
from tinybox_provision.errors import ProvisionError
from tinybox_provision.raid import atomic_text, execute_raid, inspect_raid, mount_is_configured

DEFAULT_INVENTORY = Path("/run/tinybox/hardware.json")
COMPLETION_MARKER = Path("/var/lib/tinybox/provision-complete")

def load_json(path, description):
  try:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict): raise ValueError("expected a JSON object")
    return value
  except (OSError, ValueError) as error:
    raise ProvisionError(f"cannot read {description}: {error}") from error

def unsupported(inventory):
  return {"status": "unsupported", "platform": inventory.get("status", {}).get("platform", "unknown")}

def provisioning_complete(inventory, runner, credentials_path, fstab_path, mountpoint_path, raid_plan=None):
  credentials_path = Path(credentials_path)
  if credentials_path.is_symlink() or not credentials_path.is_file():
    return False
  plan = raid_plan or inspect_raid(inventory, runner)
  return mount_is_configured(plan, fstab_path, mountpoint_path)

def notify_completion():
  try:
    from tinybox_display.client import send
    send("text", "Provisioning complete")
    return True
  except (ImportError, OSError):
    return False

def run_provision(
  inventory_path=DEFAULT_INVENTORY,
  credentials_path=DEFAULT_CREDENTIALS,
  user_id=2,
  fstab_path="/etc/fstab",
  mountpoint_path="/raid",
  state_path=COMPLETION_MARKER,
  runner=subprocess.run,
  bmc_runner=subprocess.run,
  notify=notify_completion,
):
  state_path = Path(state_path)
  if state_path.exists():
    return {"status": "already complete", "completion_displayed": False}

  inventory = load_json(inventory_path, "hardware inventory")
  if inventory.get("status", {}).get("platform") != "known":
    return unsupported(inventory)

  raid_plan = inspect_raid(inventory, runner)
  password, created = ensure_credentials(credentials_path)

  try:
    bmc_result = apply_credentials(password, user_id, bmc_runner)
  except ProvisionError:
    if created:
      try:
        Path(credentials_path).unlink()
      except FileNotFoundError:
        pass
    raise

  raid_result = execute_raid(raid_plan, inventory, runner, fstab_path, mountpoint_path)
  if not provisioning_complete(inventory, runner, credentials_path, fstab_path, mountpoint_path):
    raise ProvisionError("provisioning did not reach a complete state")

  atomic_text(state_path, "")
  completion_displayed = notify()

  return {
    "status": "complete",
    "completion_displayed": completion_displayed,
    "operations": {
      "bmc-credentials": {"credentials": "created" if created else "reused", "result": bmc_result},
      "raid": {"profile": raid_plan.profile, "result": raid_result},
    },
  }
