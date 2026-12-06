import hashlib
import json
import os
import shlex
import subprocess
import tempfile
from pathlib import Path
from tinybox_provision.errors import ProvisionError

DEFAULT_CREDENTIALS = Path("/root/.bmc_password")

class CredentialError(ProvisionError):
  pass

def parse_credentials(content):
  try:
    fields = shlex.split(content, comments=True, posix=True)
  except ValueError as error:
    raise CredentialError(f"malformed BMC credential file: {error}") from error
  if len(fields) != 1 or not fields[0].startswith("BMC_PASSWORD="):
    raise CredentialError("BMC credential file must contain only BMC_PASSWORD=...")
  password = fields[0].removeprefix("BMC_PASSWORD=")
  if not password or len(password) > 64 or "\x00" in password:
    raise CredentialError("invalid BMC password")
  return password

def read_credentials(path=DEFAULT_CREDENTIALS):
  path = Path(path)
  if path.is_symlink():
    raise CredentialError(f"refusing symlink BMC credential file: {path}")
  try:
    content = path.read_text(encoding="utf-8")
  except OSError as error:
    raise CredentialError(f"cannot read BMC credentials: {error}") from error
  password = parse_credentials(content)
  try:
    path.chmod(0o600)
  except OSError as error:
    raise CredentialError(f"cannot secure BMC credentials: {error}") from error
  return password

def atomic_credentials(path, password):
  path = Path(path)
  path.parent.mkdir(parents=True, exist_ok=True)
  descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
  try:
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
      stream.write(f"BMC_PASSWORD={shlex.quote(password)}\n")
      stream.flush()
      os.fsync(stream.fileno())
      os.fchmod(stream.fileno(), 0o600)
    os.replace(temporary, path)
  finally:
    if os.path.exists(temporary):
      os.unlink(temporary)

def _walk_nodes(value):
  if isinstance(value, list):
    for child in value:
      yield from _walk_nodes(child)
  if isinstance(value, dict):
    yield value
    for child in value.get("children", []):
      yield from _walk_nodes(child)

def _serial(value):
  if not isinstance(value, str):
    return None
  value = value.strip()
  placeholders = {"", "unknown", "default string", "not specified", "to be filled by o.e.m.", "none", "null"}
  return value if value.lower() not in placeholders else None

def _lshw_memory_serials(runner):
  try:
    result = runner(["lshw", "-json"], capture_output=True, text=True, check=False, timeout=30)
  except (OSError, subprocess.TimeoutExpired) as error:
    raise CredentialError(f"cannot read DIMM serial numbers: {error}") from error
  if result.returncode != 0:
    output = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part and part.strip())
    raise CredentialError(f"cannot read DIMM serial numbers: {output or f'lshw exited {result.returncode}'}")
  try:
    hardware = json.loads(result.stdout)
  except (TypeError, ValueError) as error:
    raise CredentialError(f"invalid lshw JSON for DIMM serial numbers: {error}") from error
  serials = set()
  for node in _walk_nodes(hardware):
    if node.get("id") != "memory":
      continue
    for module in node.get("children", []):
      if serial := _serial(module.get("serial")):
        serials.add(serial)
  return sorted(serials)

def credential_inputs(inventory, runner=subprocess.run, dmi_root="/sys/class/dmi/id"):
  try:
    baseboard = _serial((Path(dmi_root) / "board_serial").read_text(encoding="utf-8"))
  except OSError:
    baseboard = None
  boot_devices = [device for device in inventory.get("storage", {}).get("devices", []) if device.get("role") == "boot"]
  boot_serial = _serial(boot_devices[0].get("serial")) if len(boot_devices) == 1 else None
  return {
    "schema_version": 1,
    "baseboard_serial": baseboard,
    "dimm_serials": _lshw_memory_serials(runner),
    "boot_nvme_serial": boot_serial,
  }

def password_from_credential_input(value):
  if not isinstance(value, dict):
    raise CredentialError("credential input must be a JSON object")
  baseboard = _serial(value.get("baseboard_serial"))
  raw_dimms = value.get("dimm_serials")
  if not isinstance(raw_dimms, list):
    raise CredentialError("credential input DIMM serials must be a list")
  dimms = sorted({serial for item in raw_dimms if (serial := _serial(item)) is not None})
  boot_serial = _serial(value.get("boot_nvme_serial"))
  if boot_serial is None:
    raise CredentialError("cannot derive BMC password without exactly one serialized boot NVMe")
  if baseboard is None and not dimms:
    raise CredentialError("cannot derive BMC password without a baseboard or DIMM serial number")
  identifiers = [f"baseboard={baseboard}"] if baseboard else []
  identifiers.extend(f"dimm={serial}" for serial in dimms)
  identifiers.append(f"boot-nvme={boot_serial}")
  return hashlib.sha256(("\n".join(identifiers) + "\n").encode()).hexdigest()[:12]

def derive_password(inventory, runner=subprocess.run, dmi_root="/sys/class/dmi/id"):
  return password_from_credential_input(credential_inputs(inventory, runner, dmi_root))

def ensure_credentials(path=DEFAULT_CREDENTIALS, inventory=None, runner=subprocess.run, dmi_root="/sys/class/dmi/id"):
  path = Path(path)
  if path.exists() or path.is_symlink():
    return read_credentials(path), False
  if inventory is None:
    raise CredentialError("hardware inventory is required to derive BMC credentials")
  password = derive_password(inventory, runner, dmi_root)
  atomic_credentials(path, password)
  return password, True

def apply_credentials(password, user_id=2, runner=subprocess.run):
  try:
    result = runner(
      ["ipmitool", "user", "set", "password", str(user_id), password],
      capture_output=True, text=True, check=False, timeout=15,
    )
  except (OSError, subprocess.TimeoutExpired) as error:
    raise CredentialError(f"failed to apply BMC credentials: {error}") from error
  output = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part and part.strip())
  if result.returncode == 0:
    return "updated"
  if "0x19" in output:
    return "already set"
  safe_output = output.replace(password, "[credential]")
  raise CredentialError(f"failed to apply BMC credentials: {safe_output or f'ipmitool exited {result.returncode}'}")
