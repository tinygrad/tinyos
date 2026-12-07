import subprocess
from pathlib import Path

from tinybox_provision.errors import ProvisionError
from tinybox_provision.raid import atomic_text, command

HOST_KEY_TYPES = ("rsa", "ecdsa", "ed25519")
HOST_KEY_MARKER = Path("/var/lib/tinybox/ssh-host-keys-generated")

def ensure_ssh_host_keys(ssh_dir="/etc/ssh", marker=HOST_KEY_MARKER, runner=subprocess.run):
  ssh_dir = Path(ssh_dir)
  marker = Path(marker)
  if marker.is_file() and not marker.is_symlink():
    return "present"
  try:
    for pattern in ("ssh_host_*_key", "ssh_host_*_key.pub"):
      for path in ssh_dir.glob(pattern):
        path.unlink()
  except OSError as error:
    raise ProvisionError(f"cannot remove image SSH host keys: {error}") from error
  for key_type in HOST_KEY_TYPES:
    command(runner, ["ssh-keygen", "-q", "-t", key_type, "-f", str(ssh_dir / f"ssh_host_{key_type}_key"), "-N", ""])
  command(runner, ["systemctl", "restart", "ssh.service"])
  try:
    atomic_text(marker, "")
  except OSError as error:
    raise ProvisionError(f"cannot record SSH host key generation: {error}") from error
  return "generated"
