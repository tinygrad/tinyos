import argparse
import io
import json
import os
import platform
import re
import shlex
import socket
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from tinybox_provision.bmc import credential_inputs, password_from_credential_input
from tinybox_provision.errors import ProvisionError

DEFAULT_INVENTORY = Path("/run/tinybox/hardware.json")
DEFAULT_LOG_URL = "http://192.168.52.11:8877/upload"
DEFAULT_CONFIG = Path("/etc/tinybox/logserver")
MAX_FILE_BYTES = 16 * 1024 * 1024
REPORT_PATHS = (
  "/var/lib/tinybox/quick-validation.json",
  "/var/lib/tinybox/sustained-stress.json",
  "/var/lib/tinybox/validation.json",
)

class LogError(ProvisionError):
  pass

def timestamp():
  return datetime.now(timezone.utc).isoformat()

def serial_name(value):
  value = re.sub(r"[^A-Za-z0-9_-]", "_", value or "")
  return value or f"unknown-{int(datetime.now(timezone.utc).timestamp())}"

def add_bytes(archive, name, data, mode=0o644):
  info = tarfile.TarInfo(name)
  info.size = len(data)
  info.mode = mode
  info.mtime = int(datetime.now(timezone.utc).timestamp())
  archive.addfile(info, io.BytesIO(data))

def add_json(archive, name, value):
  add_bytes(archive, name, (json.dumps(value, indent=2, sort_keys=True) + "\n").encode())

def add_file(archive, path, name, truncated):
  path = Path(path)
  if not path.is_file() or path.is_symlink():
    return
  try:
    with path.open("rb") as stream:
      data = stream.read(MAX_FILE_BYTES + 1)
  except OSError:
    return
  if len(data) > MAX_FILE_BYTES:
    data = data[:MAX_FILE_BYTES]
    truncated.append(name)
  add_bytes(archive, name, data)

def add_command(archive, name, argv, runner, truncated):
  try:
    result = runner(argv, capture_output=True, text=False, check=False, timeout=60)
  except (OSError, subprocess.TimeoutExpired) as error:
    add_bytes(archive, name + ".error", str(error).encode())
    return
  output = result.stdout or b""
  if result.returncode != 0:
    add_bytes(archive, name + ".error", output[:MAX_FILE_BYTES])
    return
  if len(output) > MAX_FILE_BYTES:
    output = output[:MAX_FILE_BYTES]
    truncated.append(name)
  add_bytes(archive, name, output)

def build_bundle(inventory_path=DEFAULT_INVENTORY, runner=subprocess.run, dmi_root="/sys/class/dmi/id"):
  inventory_path = Path(inventory_path)
  try:
    inventory = json.loads(inventory_path.read_text())
  except (OSError, ValueError):
    inventory = {}
  descriptor, filename = tempfile.mkstemp(prefix="tinybox-logs-", suffix=".tar.gz")
  os.close(descriptor)
  archive_path = Path(filename)
  truncated = []
  try:
    inputs = credential_inputs(inventory, runner, dmi_root)
  except Exception as error:
    inputs = None
    credential_error = str(error)
  serial = serial_name(inputs.get("baseboard_serial") if inputs else None)
  manifest = {
    "schema_version": 1,
    "created_at": timestamp(),
    "serial": serial,
    "hostname": socket.gethostname(),
    "kernel": platform.release(),
    "platform": inventory.get("platform"),
    "packages": inventory.get("packages", {}),
    "truncated_files": truncated,
  }
  with tarfile.open(archive_path, "w:gz") as archive:
    if inputs is not None:
      add_json(archive, "credential-input.json", inputs)
    else:
      add_bytes(archive, "credential-input-error.txt", (credential_error + "\n").encode())
    add_file(archive, inventory_path, "hardware.json", truncated)
    add_file(archive, Path(dmi_root) / "board_serial", "dmi/board_serial", truncated)
    for path in REPORT_PATHS:
      add_file(archive, path, "reports/" + Path(path).name, truncated)
    add_file(archive, "/proc/cmdline", "cmdline.txt", truncated)
    add_file(archive, "/etc/tinybox-release", "tinybox-release", truncated)
    add_command(archive, "journal-provision.log", ["journalctl", "-u", "tinybox-provision.service", "-b", "--no-pager"], runner, truncated)
    add_command(archive, "kernel.log", ["journalctl", "-k", "-b", "--no-pager"], runner, truncated)
    add_command(archive, "lshw.json", ["lshw", "-json"], runner, truncated)
    add_command(archive, "lspci.log", ["lspci", "-D", "-nnk"], runner, truncated)
    add_command(archive, "lsblk.json", ["lsblk", "-J", "-b", "-o", "NAME,PKNAME,SIZE,TYPE,SERIAL,MOUNTPOINT"], runner, truncated)
    add_command(archive, "bmc-info.log", ["ipmitool", "bmc", "info"], runner, truncated)
    add_command(archive, "dmidecode.log", ["dmidecode"], runner, truncated)
    add_json(archive, "manifest.json", manifest)
  return archive_path, serial

def recover_password(bundle):
  with tarfile.open(bundle, "r:gz") as archive:
    try:
      member = archive.getmember("credential-input.json")
    except KeyError as error:
      raise LogError("bundle does not contain credential-input.json") from error
    stream = archive.extractfile(member)
    if stream is None:
      raise LogError("cannot read credential-input.json")
    value = json.loads(stream.read())
  return password_from_credential_input(value)

def upload_bundle(bundle, serial, url, timeout=30):
  bundle = Path(bundle)
  with bundle.open("rb") as stream:
    request = urllib.request.Request(
      url,
      data=stream,
      headers={
        "Content-Type": "application/gzip",
        "Content-Length": str(bundle.stat().st_size),
        "X-Serial": serial,
      },
      method="POST",
    )
    try:
      with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read(65536)
    except urllib.error.HTTPError as error:
      detail = error.read(4096).decode(errors="replace")
      raise LogError(f"log upload failed with HTTP {error.code}: {detail}") from error
    except (urllib.error.URLError, OSError) as error:
      raise LogError(f"log upload failed: {error}") from error
  try:
    result = json.loads(body)
  except ValueError:
    result = {"result": body.decode(errors="replace")}
  result["serial"] = serial
  return result


def load_config(path=DEFAULT_CONFIG):
  result = {
    "url": os.environ.get("TINYBOX_LOG_URL", DEFAULT_LOG_URL),
  }
  path = Path(path)
  if not path.is_file() or path.is_symlink():
    return result
  try:
    lines = path.read_text().splitlines()
  except OSError:
    return result
  for line in lines:
    fields = shlex.split(line, comments=True, posix=True)
    if not fields:
      continue
    if len(fields) != 1 or "=" not in fields[0]:
      raise LogError(f"invalid logserver config line: {line}")
    key, value = fields[0].split("=", 1)
    if key == "URL":
      result["url"] = value
    else:
      raise LogError(f"unknown logserver config key: {key}")
  return result

def upload_provisioning_logs(config_path=DEFAULT_CONFIG):
  try:
    config = load_config(config_path)
    if not config["url"] or config["url"].lower() in {"off", "disabled", "none"}:
      return {"status": "disabled"}
    bundle, serial = build_bundle()
    try:
      result = upload_bundle(bundle, serial, config["url"])
    finally:
      bundle.unlink(missing_ok=True)
    result["status"] = "uploaded"
    return result
  except Exception as error:
    print(f"tinybox-logs: upload failed: {error}", file=sys.stderr)
    return {"status": "failed", "reason": str(error)}

def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("command", choices=("upload", "recover-password"))
  parser.add_argument("bundle", nargs="?", type=Path)
  parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
  parser.add_argument("--url")
  args = parser.parse_args(argv)
  if args.command == "recover-password":
    if args.bundle is None:
      parser.error("recover-password requires a bundle")
    print(recover_password(args.bundle))
    return 0
  config = load_config(args.config)
  url = args.url or config["url"]
  if not url or url.lower() in {"off", "disabled", "none"}:
    parser.error("log upload is disabled")
  bundle, serial = build_bundle()
  try:
    result = upload_bundle(bundle, serial, url)
  finally:
    bundle.unlink(missing_ok=True)
  print(json.dumps(result, sort_keys=True))
  return 0

if __name__ == "__main__":
  raise SystemExit(main())
