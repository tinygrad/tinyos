import json
import fcntl
import subprocess
from pathlib import Path

from tinybox_provision.bmc import DEFAULT_CREDENTIALS, apply_credentials, ensure_credentials
from tinybox_provision.errors import ProvisionError
from tinybox_provision.raid import atomic_text, execute_raid, inspect_raid, mount_is_configured
from tinybox_provision.result import notify_result
from tinybox_validation.quick import atomic_json, run_quick_validation
from tinybox_validation.stress import DEFAULT_DURATION, DEFAULT_INTERVAL, run_sustained_validation
from tinybox_validation.progress import emit, provisioning_progress
from tinybox_provision.logs import upload_provisioning_logs
from tinybox_provision.hostkeys import ensure_ssh_host_keys

DEFAULT_INVENTORY = Path("/run/tinybox/hardware.json")
COMPLETION_MARKER = Path("/var/lib/tinybox/provision-complete")
DEFAULT_LOCK = Path("/run/tinybox/provision.lock")
DEFAULT_QUICK_REPORT = Path("/var/lib/tinybox/quick-validation.json")
DEFAULT_STRESS_REPORT = Path("/var/lib/tinybox/sustained-stress.json")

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

def require_validation_pass(report, report_path, stage, inventory=None):
  try:
    atomic_json(report_path, report)
  except OSError as error:
    raise ProvisionError(f"cannot write {stage} report: {error}") from error
  if report.get("status") != "pass":
    notify_result(inventory, quick=report if stage == "quick validation" else None, stress=report if stage == "sustained stress" else None, failed_stage=stage, failure_report=report)
    raise ProvisionError(f"{stage} failed; see {report_path}")

def notify_completion(inventory=None, quick_report=None, stress_report=None):
  return notify_result(inventory, quick_report, stress_report)

def _run_provision(
  inventory_path=DEFAULT_INVENTORY,
  credentials_path=DEFAULT_CREDENTIALS,
  user_id=2,
  fstab_path="/etc/fstab",
  mountpoint_path="/raid",
  state_path=COMPLETION_MARKER,
  runner=subprocess.run,
  bmc_runner=subprocess.run,
  notify=notify_completion,
  quick_report_path=DEFAULT_QUICK_REPORT,
  stress_report_path=DEFAULT_STRESS_REPORT,
  quick_validation=None,
  sustained_validation=None,
  stress_duration=DEFAULT_DURATION,
  stress_interval=DEFAULT_INTERVAL,
  validation_progress=provisioning_progress,
  host_keys=ensure_ssh_host_keys,
  raid_only=False,
  force=False,
):
  state_path = Path(state_path)
  if state_path.exists() and not force:
    return {"status": "already complete", "completion_displayed": False}

  inventory = load_json(inventory_path, "hardware inventory")
  if inventory.get("status", {}).get("platform") != "known":
    return unsupported(inventory)
  # Firmware updates are disabled for now.
  host_key_result = None if raid_only else host_keys()
  raid_plan = inspect_raid(inventory, runner, force=force)
  raid_result = execute_raid(raid_plan, inventory, runner, fstab_path, mountpoint_path)
  if raid_only:
    return {
      "status": "raid complete",
      "completion_displayed": False,
      "operations": {"raid": {"profile": raid_plan.profile, "result": raid_result}},
    }

  quick_validation = quick_validation or run_quick_validation
  sustained_validation = sustained_validation or run_sustained_validation
  quick_report = quick_validation(inventory, None, progress=validation_progress)
  require_validation_pass(quick_report, quick_report_path, "quick validation", inventory)
  stress_report = sustained_validation(inventory, duration=stress_duration, interval=stress_interval, progress=validation_progress)
  require_validation_pass(stress_report, stress_report_path, "sustained stress", inventory)

  password, created = ensure_credentials(credentials_path, inventory=inventory)
  emit(validation_progress, "bmc-start", stage="provisioning")

  try:
    bmc_result = apply_credentials(password, user_id, bmc_runner)
  except ProvisionError:
    if created:
      try:
        Path(credentials_path).unlink()
      except FileNotFoundError:
        pass
    raise
  if not provisioning_complete(inventory, runner, credentials_path, fstab_path, mountpoint_path):
    raise ProvisionError("provisioning did not reach a complete state")

  atomic_text(state_path, "")
  completion_displayed = notify(inventory, quick_report, stress_report)
  emit(validation_progress, "end", stage="provisioning", status="complete")

  return {
    "status": "complete",
    "completion_displayed": completion_displayed,
    "operations": {
      "ssh-host-keys": {"result": host_key_result},
      "bmc-credentials": {"credentials": "created" if created else "reused", "result": bmc_result},
      "raid": {"profile": raid_plan.profile, "result": raid_result},
      "quick-validation": {"report": str(quick_report_path), "status": quick_report["status"]},
      "sustained-stress": {"report": str(stress_report_path), "status": stress_report["status"]},
    },
  }

def run_provision(*args, lock_path=DEFAULT_LOCK, **kwargs):
  lock_path = Path(lock_path)
  try:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = lock_path.open("a+")
  except OSError as error:
    raise ProvisionError(f"cannot open provisioning lock: {error}") from error
  with lock:
    try:
      fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
      return {"status": "already running", "completion_displayed": False}
    except OSError as error:
      raise ProvisionError(f"cannot acquire provisioning lock: {error}") from error
    state_path = Path(kwargs.get("state_path", COMPLETION_MARKER))
    should_upload = not kwargs.get("raid_only", False) and (kwargs.get("force", False) or not state_path.exists())
    try:
      return _run_provision(*args, **kwargs)
    finally:
      if should_upload:
        upload_provisioning_logs()
