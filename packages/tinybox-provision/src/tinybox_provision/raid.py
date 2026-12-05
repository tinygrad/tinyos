import json
import os
import subprocess
import time
import tempfile
from dataclasses import dataclass
from pathlib import Path

from tinybox_provision.errors import ProvisionError

PROFILES = {
  "4x1": (4, 1000),
  "4x4": (4, 4000),
  "16x1": (16, 1000),
}
RAW_PROFILES = {"16x1"}
LSBLK_ARGUMENTS = [
  "lsblk", "-J", "-b", "-o",
  "NAME,PATH,PKNAME,TYPE,SIZE,FSTYPE,UUID,MOUNTPOINTS,MODEL,SERIAL",
]

@dataclass
class RaidPlan:
  action: str
  profile: str
  devices: list[str]
  array_path: str | None = None
  uuid: str | None = None
  mountpoints: list[str] | None = None

def command(runner, argv, timeout=60):
  try:
    result = runner(argv, capture_output=True, text=True, check=False, timeout=timeout)
  except (OSError, subprocess.TimeoutExpired) as error:
    raise ProvisionError(f"{argv[0]} failed: {error}") from error
  output = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part and part.strip())
  if result.returncode != 0:
    raise ProvisionError(f"{argv[0]} failed: {output or f'exit {result.returncode}'}")
  return result.stdout

def read_lsblk(runner):
  try:
    return json.loads(command(runner, LSBLK_ARGUMENTS, timeout=15))["blockdevices"]
  except (ValueError, KeyError, TypeError) as error:
    raise ProvisionError(f"invalid lsblk output: {error}") from error

def flatten(entries):
  for entry in entries:
    yield entry
    yield from flatten(entry.get("children") or [])

def mountpoints(entry):
  return [point for point in (entry.get("mountpoints") or []) if point]

def expected_storage(inventory):
  storage = inventory.get("storage", {})
  profile = inventory.get("policy", {}).get("raid_profile")
  factory_profile = inventory.get("factory_storage_sku")
  if profile == "none":
    if factory_profile:
      raise ProvisionError(f"factory storage {factory_profile} disagrees with observed profile none")
    if storage.get("data_drive_count") not in (0, None):
      raise ProvisionError("RAID profile is none despite data disks")
    return None, []
  if profile not in PROFILES:
    raise ProvisionError(f"RAID profile is not provisionable: {profile}")
  if storage.get("status") != "known" or storage.get("configuration_status") != "known":
    raise ProvisionError("storage inventory is incomplete or unsupported")
  if factory_profile and factory_profile != profile:
    raise ProvisionError(f"factory storage {factory_profile} disagrees with observed profile {profile}")
  count, capacity = PROFILES[profile]
  devices = [device for device in storage.get("devices", []) if device.get("role") == "data"]
  if storage.get("data_drive_count") != count or len(devices) != count:
    raise ProvisionError(f"expected exactly {count} data disks for {profile}")
  if storage.get("data_drive_capacity_gb") != capacity:
    raise ProvisionError(f"expected {capacity} GB data disks for {profile}")
  if any(device.get("capacity_gb") != capacity for device in devices):
    raise ProvisionError("data disk capacities do not match the RAID profile")
  return profile, sorted(devices, key=lambda device: device["name"])

def validate_disk_identities(storage, devices, entries):
  by_name = {}
  for entry in entries:
    if entry.get("type") != "disk":
      continue
    if entry.get("name") in by_name:
      if by_name[entry["name"]] != entry:
        raise ProvisionError(f"conflicting duplicate block device name: {entry.get('name')}")
      continue
    by_name[entry.get("name")] = entry
  result = {}
  for device in devices:
    name = device["name"]
    if name == storage.get("boot_device"):
      raise ProvisionError(f"refusing boot disk: {name}")
    entry = by_name.get(name)
    if not entry or entry.get("type") != "disk":
      raise ProvisionError(f"expected data disk is missing: {name}")
    try:
      actual_size = int(entry["size"])
    except (KeyError, TypeError, ValueError) as error:
      raise ProvisionError(f"unknown size for data disk: {name}") from error
    if actual_size != device.get("size_bytes"):
      raise ProvisionError(f"data disk size changed: {name}")
    expected_serial, actual_serial = device.get("serial"), entry.get("serial")
    if expected_serial and expected_serial != actual_serial:
      raise ProvisionError(f"data disk identity changed: {name}")
    if any(point == "/" for item in flatten([entry]) for point in mountpoints(item)):
      raise ProvisionError(f"refusing disk containing the root mount: {name}")
    result[name] = entry
  return result

def is_array(entry):
  return entry.get("name", "").startswith("md") and entry.get("type", "").startswith("raid")

def ambiguous_raid_state(arrays, names):
  layout = "; ".join(
    f"{array.get('path') or f'/dev/{array['name']}'}[{','.join(child.get('name') for child in array.get('children') or []) or 'no members'}]"
    for array in arrays
  ) or "no arrays"
  return ProvisionError(f"unexpected or ambiguous RAID state: expected {','.join(names)}; found {layout}")

def plan_raid(inventory, blockdevices, force=False):
  profile, devices = expected_storage(inventory)
  if profile is None:
    return RaidPlan("none", "none", [])
  entries = list(flatten(blockdevices))
  disks = validate_disk_identities(inventory["storage"], devices, entries)
  names = [device["name"] for device in devices]
  arrays_by_path = {}
  for entry in entries:
    if is_array(entry):
      arrays_by_path[entry.get("path") or f"/dev/{entry['name']}"] = entry
  arrays = list(arrays_by_path.values())
  for parent in blockdevices:
    if parent.get("type") != "disk":
      continue
    for child in parent.get("children") or []:
      if is_array(child):
        path = child.get("path") or f"/dev/{child['name']}"
        if not arrays_by_path[path].get("children"):
          arrays_by_path[path]["children"] = []
        arrays_by_path[path]["children"].append(parent)
  if profile in RAW_PROFILES:
    if arrays:
      raise ProvisionError("raw disk configuration must not contain RAID arrays")
    return RaidPlan("raw", profile, names)
  if force:
    expected = set(names)
    targets = [array for array in arrays if {child.get("name") for child in array.get("children") or []} <= expected]
    if len(targets) > 1:
      raise ambiguous_raid_state(targets, names)
    if targets:
      array = targets[0]
      path = array.get("path") or f"/dev/{array['name']}"
      members = {child.get("name") for child in array.get("children") or []}
      if not members <= expected or array.get("type") != "raid0":
        raise ambiguous_raid_state([array], names)
      if path != "/dev/md0" and any((candidate.get("path") or f"/dev/{candidate['name']}") == "/dev/md0" for candidate in arrays):
        raise ambiguous_raid_state(arrays, names)
      points = mountpoints(array)
      if any(point != "/raid" for point in points):
        raise ProvisionError("matching RAID array has an unexpected mountpoint")
      return RaidPlan("recreate", profile, names, path, array.get("uuid"), points)
    if any((array.get("path") or f"/dev/{array['name']}") == "/dev/md0" for array in arrays):
      raise ambiguous_raid_state(arrays, names)
  if arrays and all(not (array.get("children") or []) for array in arrays):
    arrays = []
  if arrays:
    matches = [entry for entry in arrays if {child.get("name") for child in entry.get("children") or []} == set(names)]
    if len(arrays) != 1 or len(matches) != 1:
      raise ProvisionError(f"existing RAID layout does not match expected data disks; use --force to recreate: {arrays}")
    array = matches[0]
    if array.get("type") != "raid0" or array.get("fstype") != "ext4" or not array.get("uuid"):
      raise ProvisionError("matching RAID array is partial or has an unexpected filesystem")
    points = mountpoints(array)
    if any(point != "/raid" for point in points):
      raise ProvisionError("matching RAID array has an unexpected mountpoint")
    return RaidPlan("configure", profile, names, array.get("path") or f"/dev/{array['name']}", array["uuid"], points)
  for name, entry in disks.items():
    if not force and (entry.get("children") or entry.get("fstype") or entry.get("uuid") or mountpoints(entry)):
      raise ProvisionError(f"data disk is not blank: {name}")
  return RaidPlan("recreate" if force else "create", profile, names)

def inspect_raid(inventory, runner, force=False):
  return plan_raid(inventory, read_lsblk(runner), force=force)

def atomic_text(path, content):
  path = Path(path)
  mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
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

def ensure_mount(plan, runner, fstab_path, mountpoint_path, replace=False):
  mountpoint_path = Path(mountpoint_path)
  expected = [f"UUID={plan.uuid}", str(mountpoint_path), "ext4", "defaults,nofail", "0", "0"]
  fstab_path = Path(fstab_path)
  content = fstab_path.read_text(encoding="utf-8") if fstab_path.exists() else ""
  matches = []
  for line in content.splitlines():
    stripped = line.strip()
    if not stripped or stripped.startswith("#"): continue
    fields = stripped.split()
    if len(fields) >= 2 and fields[1] == str(mountpoint_path):
      matches.append(fields)
  if matches and any(fields != expected for fields in matches) and not replace:
    raise ProvisionError(f"conflicting {mountpoint_path} entry in {fstab_path}")
  if len(matches) > 1:
    raise ProvisionError(f"duplicate {mountpoint_path} entries in {fstab_path}")
  if replace and matches:
    content = "\n".join(
      " ".join(expected) if len(line.split()) >= 2 and line.split()[1] == str(mountpoint_path) and not line.lstrip().startswith("#") else line
      for line in content.splitlines()
    ) + "\n"
    matches = [expected]
    atomic_text(fstab_path, content)
  if not matches:
    separator = "" if not content or content.endswith("\n") else "\n"
    atomic_text(fstab_path, content + separator + " ".join(expected) + "\n")
  if mountpoint_path.is_symlink() or (mountpoint_path.exists() and not mountpoint_path.is_dir()):
    raise ProvisionError(f"invalid mountpoint: {mountpoint_path}")
  mountpoint_path.mkdir(parents=True, exist_ok=True)
  if str(mountpoint_path) not in (plan.mountpoints or []):
    command(runner, ["mount", str(mountpoint_path)])
  command(runner, ["chown", "tiny:tiny", str(mountpoint_path)])

def mount_is_configured(plan, fstab_path, mountpoint_path):
  if plan.action in {"none", "raw"}: return True
  if plan.action != "configure" or str(mountpoint_path) not in (plan.mountpoints or []):
    return False
  expected = [f"UUID={plan.uuid}", str(mountpoint_path), "ext4", "defaults,nofail", "0", "0"]
  try:
    content = Path(fstab_path).read_text(encoding="utf-8")
  except OSError:
    return False
  matches = []
  for line in content.splitlines():
    stripped = line.strip()
    if not stripped or stripped.startswith("#"): continue
    fields = stripped.split()
    if len(fields) >= 2 and fields[1] == str(mountpoint_path):
      matches.append(fields)
  return matches == [expected]

def execute_raid(plan, inventory, runner, fstab_path="/etc/fstab", mountpoint_path="/raid"):
  if plan.action == "none": return "not required"
  if plan.action == "raw": return "raw disks"
  recreate = plan.action == "recreate"
  if recreate and plan.array_path:
    for point in plan.mountpoints or []:
      command(runner, ["umount", point])
    command(runner, ["mdadm", "--stop", plan.array_path])
  created = plan.action in {"create", "recreate"}
  if created:
    paths = [f"/dev/{name}" for name in plan.devices]
    command(runner, ["wipefs", "-a", *paths])
    if recreate:
      command(runner, ["mdadm", "--zero-superblock", *paths])
    command(runner, [
      "mdadm", "--create", "/dev/md0", "--level=0", "--raid-devices", str(len(paths)),
      "--force", "--run", *paths,
    ], timeout=120)
    command(runner, ["mkfs.ext4", "-F", "/dev/md0"], timeout=300)
    command(runner, ["udevadm", "settle"], timeout=120)
    deadline = time.monotonic() + 120
    last_error = None
    while True:
      try:
        plan = inspect_raid(inventory, runner)
        if plan.action == "configure":
          break
        last_error = ProvisionError("RAID creation did not produce the expected ext4 array")
      except ProvisionError as error:
        last_error = error
      if time.monotonic() >= deadline:
        raise last_error
      time.sleep(1)
  ensure_mount(plan, runner, fstab_path, mountpoint_path, replace=recreate)
  return "recreated" if recreate else ("created" if created else "configured")
