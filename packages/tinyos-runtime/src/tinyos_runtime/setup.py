import argparse
import json
import os
import subprocess
import sys
import tempfile
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

RUNTIME_BIN_PLACEHOLDER = b"@RUNTIME_BIN@"
VERSION_FILE = Path("var/lib/tinyos/runtime-versions.json")

def atomic_write(path, data, mode=0o644):
  try:
    if not path.is_symlink() and path.read_bytes() == data:
      if path.stat().st_mode & 0o777 == mode:
        return False
      path.chmod(mode)
      return True
  except OSError:
    pass
  path.parent.mkdir(parents=True, exist_ok=True)
  descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
  try:
    with os.fdopen(descriptor, "wb") as stream:
      stream.write(data)
      stream.flush()
      os.fsync(stream.fileno())
      os.fchmod(stream.fileno(), mode)
    os.replace(temporary, path)
  finally:
    if os.path.exists(temporary):
      os.unlink(temporary)
  return True

def package_versions(names):
  result = {}
  for name in names:
    try:
      result[name] = version(name)
    except PackageNotFoundError:
      result[name] = "unknown"
  return result

def previous_versions(root):
  path = root / VERSION_FILE
  if not path.exists():
    return {}
  value = json.loads(path.read_text(encoding="utf-8"))
  if not isinstance(value, dict):
    raise TypeError(f"invalid runtime version stamp: {path}")
  return value

def install(root, bin_dir, systemctl=None, online=False, integration=None, metadata_path=None):
  root = Path(root)
  integration = Path(integration) if integration else Path(__file__).with_name("integration")
  metadata_path = Path(metadata_path) if metadata_path else Path(__file__).with_name("integration.json")
  metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
  units = metadata["units"]
  restart_units = metadata.get("restart_units", units)
  previous = previous_versions(root)
  current = package_versions(metadata["packages"])

  changed = []
  for source in sorted(integration.rglob("*")):
    if not source.is_file():
      continue
    relative = source.relative_to(integration).as_posix()
    data = source.read_bytes().replace(RUNTIME_BIN_PLACEHOLDER, str(bin_dir).encode())
    mode = source.stat().st_mode & 0o777
    if atomic_write(root / relative, data, mode):
      changed.append(relative)

  for unit in units:
    if systemctl:
      systemctl(["enable", unit])

  restarted = []
  if systemctl and online and (changed or previous != current):
    systemctl(["daemon-reload"])
    for unit in restart_units:
      systemctl(["restart", unit])
      restarted.append(unit)

  stamp = (json.dumps(current, indent=2, sort_keys=True) + "\n").encode()
  atomic_write(root / VERSION_FILE, stamp)
  return {"changed": changed, "restarted": restarted}

def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--root", type=Path, default=Path("/"))
  parser.add_argument("--bin-dir", type=Path, default=Path(sys.executable).parent)
  args = parser.parse_args()
  online = args.root == Path("/") and Path("/run/systemd/system").is_dir()
  def systemctl(arguments):
    subprocess.run(["systemctl", *arguments], check=True)
  summary = install(args.root, args.bin_dir, systemctl=systemctl, online=online)
  print("tinyos-runtime-setup: " + json.dumps(summary, sort_keys=True))
  return 0

if __name__ == "__main__":
  raise SystemExit(main())
