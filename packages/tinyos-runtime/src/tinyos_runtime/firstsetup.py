import argparse
import base64
import os
import subprocess
import tempfile
import urllib.request
from pathlib import Path

MARKER_NAME = ".before_firstsetup"
PROFILE_LINE = 'if [ -f "$HOME/.before_firstsetup" ]; then tinybox-firstsetup; fi'
PROVISIONING_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEB5RBscYBLH/gjZI2ZvNHARc3me+AEX3MSnlEvbQy9y tiny@tinybox"
DEFAULT_HOME = Path("/home/tiny")

class FirstSetupError(RuntimeError):
  pass

def atomic_text(path, content, mode):
  path = Path(path)
  path.parent.mkdir(parents=True, exist_ok=True)
  descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
  try:
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
      stream.write(content)
      stream.flush()
      os.fsync(stream.fileno())
      os.fchmod(stream.fileno(), mode)
    os.replace(temporary, path)
  finally:
    if os.path.exists(temporary):
      os.unlink(temporary)

def set_profile(home, enabled):
  home = Path(home)
  profile = home / ".profile"
  content = profile.read_text(encoding="utf-8") if profile.exists() else ""
  lines = [line for line in content.splitlines() if line.strip() not in {PROFILE_LINE, "tinybox-firstsetup"}]
  if enabled:
    lines.append(PROFILE_LINE)
  atomic_text(profile, "\n".join(lines) + "\n", 0o644)
  marker = home / MARKER_NAME
  if enabled:
    marker.touch()
  else:
    marker.unlink(missing_ok=True)

def valid_keys(content):
  key_types = {
    "ssh-ed25519", "ssh-rsa", "ssh-dss",
    "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521",
    "sk-ssh-ed25519@openssh.com", "sk-ecdsa-sha2-nistp256@openssh.com",
  }
  keys = [line.strip() for line in content.splitlines() if line.strip() and not line.lstrip().startswith("#")]
  for key in keys:
    fields = key.split()
    if len(fields) < 2 or fields[0] not in key_types:
      return False
    try:
      if not base64.b64decode(fields[1], validate=True):
        return False
    except (ValueError, TypeError):
      return False
  return bool(keys)

def install_keys(home, content):
  authorized_keys = Path(home) / ".ssh" / "authorized_keys"
  if not content.strip():
    authorized_keys.unlink(missing_ok=True)
    return 0
  if not valid_keys(content):
    raise FirstSetupError("invalid SSH public key")
  keys = [line.strip() for line in content.splitlines() if line.strip()]
  atomic_text(authorized_keys, "\n".join(keys) + "\n", 0o600)
  return len(keys)

def remove_provisioning_key(home):
  authorized_keys = Path(home) / ".ssh" / "authorized_keys"
  try:
    content = authorized_keys.read_text(encoding="utf-8")
  except FileNotFoundError:
    return
  lines = content.splitlines()
  remaining = [line for line in lines if line.strip() != PROVISIONING_KEY]
  if len(remaining) == len(lines):
    return
  if remaining:
    atomic_text(authorized_keys, "\n".join(remaining) + "\n", 0o600)
  else:
    authorized_keys.unlink(missing_ok=True)

def fetch_keys(source, username):
  url = f"https://{source}.com/{username}.keys"
  with urllib.request.urlopen(url, timeout=10) as response:
    return response.read().decode()

def configure_keys(home):
  while True:
    source = input("SSH key source [github/gitlab/manual/none] (none): ").strip().lower() or "none"
    try:
      if source == "none":
        install_keys(home, "")
        return
      if source in {"github", "gitlab"}:
        username = input(f"{source} username: ").strip()
        if not username:
          print("A username is required.")
          continue
        content = fetch_keys(source, username)
      elif source == "manual":
        print("Paste SSH public keys, one per line; finish with an empty line:")
        lines = []
        while line := input():
          lines.append(line)
        content = "\n".join(lines)
      else:
        print("Choose github, gitlab, manual, or none.")
        continue
      count = install_keys(home, content)
      print(f"Installed {count} SSH public key(s).")
      return
    except (OSError, ValueError, FirstSetupError) as error:
      print(f"Could not install SSH keys: {error}")

def configure_timezone():
  current = subprocess.run(
    ["timedatectl", "show", "--property=Timezone", "--value"],
    check=True, capture_output=True, text=True,
  ).stdout.strip()
  answer = input(f"Current timezone is {current}. Change? [y/N]: ").strip().lower()
  if answer not in {"y", "yes"}: return
  available = subprocess.run(
    ["timedatectl", "list-timezones"], check=True, capture_output=True, text=True,
  ).stdout.splitlines()
  timezone = input("Timezone: ").strip()
  if timezone not in available:
    raise FirstSetupError(f"unknown timezone: {timezone}")
  subprocess.run(["sudo", "timedatectl", "set-timezone", timezone], check=True)

def maybe_upgrade():
  answer = input("Update packages now? [y/N]: ").strip().lower()
  if answer in {"y", "yes"}:
    subprocess.run(["sudo", "apt-get", "update"], check=True)
    subprocess.run(["sudo", "apt-get", "full-upgrade", "-y"], check=True)

def maybe_reboot():
  if not Path("/var/run/reboot-required").exists(): return
  answer = input("Reboot now? [y/N]: ").strip().lower()
  if answer in {"y", "yes"}:
    subprocess.run(["sudo", "systemctl", "reboot"], check=True)

def complete(home):
  set_profile(home, False)

def firstsetup():
  home = Path.home()
  if not (home / MARKER_NAME).exists(): return 0
  try:
    remove_provisioning_key(home)
    configure_timezone()
    configure_keys(home)
    maybe_upgrade()
    complete(home)
    maybe_reboot()
  except (OSError, subprocess.CalledProcessError, EOFError, KeyboardInterrupt, FirstSetupError) as error:
    print(f"First setup did not complete: {error}")
    return 1
  print("First setup complete.")
  return 0

def revert(home=DEFAULT_HOME):
  home = Path(home)
  authorized_keys = home / ".ssh" / "authorized_keys"
  set_profile(home, True)
  atomic_text(authorized_keys, PROVISIONING_KEY + "\n", 0o600)
  (home / ".bash_history").unlink(missing_ok=True)
  subprocess.run(["chown", "-R", "tiny:tiny", str(home)], check=True)
  subprocess.run(["systemctl", "restart", "tinybox-display"], check=False)
  print("First-login setup state restored. Log in again to run first setup.")
  return 0

def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.parse_args(argv)
  return firstsetup()

def revert_main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.parse_args(argv)
  if os.geteuid() != 0:
    parser.error("tinybox-firstsetup-revert must be run as root")
  return revert()

if __name__ == "__main__":
  raise SystemExit(main())
