import os
import secrets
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

def ensure_credentials(path=DEFAULT_CREDENTIALS):
  path = Path(path)
  if path.exists() or path.is_symlink():
    return read_credentials(path), False
  password = secrets.token_urlsafe(12)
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
