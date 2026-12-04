import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from tinybox_validation.errors import ValidationError
from tinybox_validation.gpu import validate_gpus
from tinybox_validation.system import validate_cpu, validate_drives, validate_memory, validate_pcie

COMPONENTS = ("cpu", "memory", "drives", "gpus", "pcie")

def timestamp():
  return datetime.now(timezone.utc).isoformat()

def new_report():
  return {
    "schema_version": 1,
    "stage": "quick-validation",
    "status": "pass",
    "started_at": timestamp(),
    "components": {},
  }

def load_json(path, description):
  try:
    value = Path(path).read_text(encoding="utf-8")
    result = json.loads(value)
    if not isinstance(result, dict):
      raise ValueError("expected a JSON object")
    return result
  except (OSError, ValueError) as error:
    raise ValidationError(f"cannot read {description}: {error}") from error

def run_quick_validation(inventory=None, expectations=None, checks=None, selected=COMPONENTS, require_platform=True):
  report = new_report()
  if require_platform and inventory.get("status", {}).get("platform") != "known":
    report["status"] = "fail"
    report["components"]["inventory"] = {"status": "fail", "reason": "hardware platform is unknown or unsupported"}
    report["ended_at"] = timestamp()
    return report
  checks = checks or {
    "cpu": validate_cpu,
    "memory": validate_memory,
    "drives": lambda: validate_drives(inventory),
    "gpus": lambda: validate_gpus(inventory),
    "pcie": lambda: validate_pcie(inventory, expectations),
  }
  for name in COMPONENTS:
    if name not in selected:
      continue
    try:
      report["components"][name] = checks[name]()
    except Exception as error:
      report["status"] = "fail"
      report["components"][name] = {"status": "fail", "reason": str(error) or type(error).__name__}
      break
  report["ended_at"] = timestamp()
  return report

def atomic_json(path, value):
  path = Path(path)
  path.parent.mkdir(parents=True, exist_ok=True)
  descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
  try:
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
      stream.write(json.dumps(value, indent=2, sort_keys=True) + "\n")
      stream.flush()
      os.fsync(stream.fileno())
      os.fchmod(stream.fileno(), 0o644)
    os.replace(temporary, path)
  finally:
    if os.path.exists(temporary):
      os.unlink(temporary)
