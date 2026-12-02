import argparse
import json
import os
import re
import shutil
import shlex
import subprocess
import sys
import tempfile
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

SCHEMA_VERSION = 1
GPU_VENDORS = {"0x1002": "amd", "0x10de": "nvidia"}
BMC_DISPLAY_VENDORS = {"0x1a03"}
DMI_PLACEHOLDERS = {"", "unknown", "default string", "not specified", "to be filled by o.e.m."}

def read_text(path):
  try:
    return path.read_text(encoding="utf-8", errors="replace").strip()
  except OSError:
    return None

def command_output(argv, timeout=10):
  try:
    result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
  except (OSError, subprocess.TimeoutExpired):
    return None
  return result.stdout if result.returncode == 0 else None

def useful(value):
  return value if value is not None and value.strip().lower() not in DMI_PLACEHOLDERS else None

def normalize_number(value):
  return int(value) if float(value).is_integer() else round(value, 3)

def walk(value):
  if isinstance(value, list):
    for child in value:
      yield from walk(child)
  if isinstance(value, dict):
    yield value
    for child in value.get("children", []):
      yield from walk(child)

def lshw_nodes(command):
  output = command(["lshw", "-json"])
  if not output:
    return {}
  try:
    data = json.loads(output)
  except ValueError:
    return {}
  return {node["id"]: node for node in walk(data) if "id" in node}

def collect_memory(nodes, procfs):
  modules = []
  incomplete = False
  for index, module in enumerate(nodes.get("memory", {}).get("children", []), 1):
    size = module.get("size")
    if not isinstance(size, (int, float)):
      incomplete = True
      continue
    memory_type = module.get("type")
    if not memory_type:
      match = re.search(r"DDR[345]", module.get("description", ""), re.IGNORECASE)
      memory_type = match.group(0).upper() if match else None
    modules.append({
      "locator": module.get("id", f"bank{index}"),
      "capacity_gb": normalize_number(size / 1024**3),
      "type": memory_type,
      "manufacturer": useful(module.get("vendor")),
      "part_number": useful(module.get("product")),
    })
  types = sorted({module["type"] for module in modules if module["type"]})
  complete = bool(modules) and not incomplete
  total_size = nodes.get("memory", {}).get("size")
  capacity = normalize_number(sum(module["capacity_gb"] for module in modules)) if complete else (normalize_number(total_size / 1024**3) if isinstance(total_size, (int, float)) else None)
  meminfo = read_text(procfs / "meminfo") or ""
  match = re.search(r"^MemTotal:\s+(\d+)\s+kB", meminfo, re.MULTILINE)
  return {
    "status": "known" if complete or isinstance(total_size, (int, float)) else "unknown",
    "capacity_gb": capacity,
    "type": types[0] if len(types) == 1 else ("mixed" if types else None),
    "dimm_count": len(modules) if complete else None,
    "usable_kib": int(match.group(1)) if match else None,
    "modules": modules,
  }

def collect_pci(database, command):
  devices = []
  gpus = {"status": "unknown", "vendor": None, "model": None, "count": None, "devices": []}
  display_controllers = []
  incomplete = False
  output = command(["lspci", "-D", "-nn"])
  if output is None:
    return {"status": "unknown", "gpus": gpus, "display_controllers": display_controllers, "network": {"status": "unknown", "interfaces": [], "observed_ocp_nic_present": None}}
  for line in output.splitlines():
    class_match = re.search(r"\[([0-9a-fA-F]{4})\]", line)
    id_match = re.findall(r"\[([0-9a-fA-F]{4}):([0-9a-fA-F]{4})\]", line)
    if not class_match or not id_match:
      incomplete = True
      continue
    vendor, device = id_match[-1]
    vendor_key = f"0x{vendor.lower()}"
    class_id = class_match.group(1).lower()
    item = {
      "address": line.split(maxsplit=1)[0], "pci_id": f"{vendor.lower()}:{device.lower()}",
      "class": f"0x{class_id}", "subsystem_vendor": None, "subsystem_device": None,
    }
    if class_id.startswith("03"):
      if vendor_key in BMC_DISPLAY_VENDORS:
        item["role"] = "bmc-display"
        display_controllers.append(item)
        continue
      if vendor_key not in GPU_VENDORS:
        item["role"] = "other-display"
        display_controllers.append(item)
        continue
      info = database.get("gpus", {}).get(item["pci_id"])
      item.update({
        "vendor": GPU_VENDORS[vendor_key], "model": info["model"] if info else None,
        "supported": info is not None,
      })
      gpus["devices"].append(item)
    elif class_id.startswith("02"):
      devices.append(item)
  gpus_list = gpus["devices"]
  vendors = sorted({device["vendor"] for device in gpus_list})
  models = sorted({device["model"] for device in gpus_list if device["model"]})
  gpus["vendor"] = vendors[0] if len(vendors) == 1 else None
  gpus["model"] = models[0] if len(models) == 1 and gpus_list and all(device["supported"] for device in gpus_list) else None
  if incomplete:
    pass
  elif not gpus_list:
    gpus.update(status="none", count=0)
  elif any(not device["supported"] for device in gpus_list) or len(vendors) > 1 or len(models) != 1:
    gpus.update(status="unsupported", count=len(gpus_list))
  else:
    gpus.update(status="known", count=len(gpus_list))

  ocp = [device for device in devices if device["pci_id"] in database.get("ocp_nics", {})]
  for device in ocp:
    device["ocp_model"] = database["ocp_nics"][device["pci_id"]]["model"]
  network = {
    "status": "unknown" if incomplete else "known",
    "interfaces": devices,
    "observed_ocp_nic_present": True if ocp else (None if incomplete else (False if not devices else None)),
  }
  return {"status": "unknown" if incomplete else "known", "gpus": gpus, "display_controllers": display_controllers, "network": network}

def collect_storage(command):
  result = {
    "status": "unknown", "configuration_status": "unknown", "boot_device": None,
    "data_drive_count": None, "data_drive_capacity_gb": None, "devices": [],
  }
  output = command(["lsblk", "-J", "-b", "-o", "NAME,PKNAME,SIZE,TYPE,MODEL,SERIAL,MOUNTPOINT"])
  if output is None:
    return result
  try:
    entries = json.loads(output)["blockdevices"]
  except (ValueError, KeyError, TypeError):
    return result
  root = next((entry for entry in entries if entry.get("mountpoint") == "/"), None)
  boot = (root.get("pkname") or root.get("name")) if root else None
  result["boot_device"] = boot
  incomplete = boot is None
  for entry in entries:
    if entry.get("type") != "disk":
      continue
    try:
      size_bytes = int(entry["size"])
    except (KeyError, TypeError, ValueError):
      incomplete = True
      continue
    result["devices"].append({
      "name": entry["name"], "role": "unknown" if boot is None else ("boot" if entry["name"] == boot else "data"),
      "size_bytes": size_bytes, "capacity_gb": int(round(size_bytes / 1_000_000_000)),
      "model": entry.get("model"), "serial": entry.get("serial"), "wwid": None,
    })
  if boot is not None and not any(device["role"] == "boot" for device in result["devices"]):
    result["data_drive_count"] = None
    return result
  if incomplete:
    return result
  data = [device for device in result["devices"] if device["role"] == "data"]
  capacities = sorted({device["capacity_gb"] for device in data})
  result["data_drive_count"] = len(data)
  result["data_drive_capacity_gb"] = capacities[0] if len(capacities) == 1 else None
  result["status"] = "known" if data else "none"
  result["configuration_status"] = "none" if not data else ("known" if len(capacities) == 1 else "unsupported")
  return result

def load_factory(path):
  if not path.exists():
    return {}, []
  try:
    values = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(values, dict):
      raise ValueError("factory data must be a JSON object")
  except (OSError, ValueError, json.JSONDecodeError) as error:
    return {}, [f"ignoring malformed factory data: {error}"]
  result = {}
  for key, item in values.items():
    if key not in {"platform", "psu_watts", "case", "ocp_nic_present", "has_display", "storage_sku"}:
      continue
    valid = (
      (key in {"platform", "case", "storage_sku"} and isinstance(item, str) and bool(item.strip())) or
      (key == "psu_watts" and isinstance(item, int) and not isinstance(item, bool) and item > 0) or
      (key in {"ocp_nic_present", "has_display"} and isinstance(item, bool))
    )
    if valid:
      result[key] = item.strip().lower() if isinstance(item, str) else item
  return result, []

def resolve_field(observed, observed_status, factory, key):
  if key in factory and observed_status in {"unknown", "unsupported"}:
    return factory[key], "known", "factory-declared"
  if observed is None and observed_status != "unsupported":
    observed_status, source = "unknown", "unavailable"
  else:
    source = "observed"
  return observed, observed_status, source

def detect_display(command):
  if shutil.which("lsusb") is None:
    return "unknown", None, "unavailable"
  output = command(["lsusb", "-v", "-d", "1d6b:0106"])
  if not output:
    return "none", False, "observed"
  if re.search(r"iSerial\s+20080411\b", output):
    return "known", True, "observed"
  return "unsupported", None, "observed"

def detect(procfs, factory_path, database, command=command_output, board_file=None):
  factory, warnings = load_factory(factory_path)
  nodes = lshw_nodes(command)
  core = nodes.get("core", {})
  board_node = nodes.get("motherboard", {})
  memory = collect_memory(nodes, procfs)
  pci = collect_pci(database, command)
  storage = collect_storage(command)
  network = pci["network"]

  board_name = useful(command(["dmidecode", "-s", "baseboard-product-name"]))
  if board_name is None:
    board_name = useful(read_text(board_file or Path("/sys/class/dmi/id/board_name")))
  motherboard = board_name or useful(board_node.get("product")) or useful(core.get("product"))
  board = database.get("motherboards", {}).get(board_name) or database.get("products", {}).get(core.get("product"))
  observed_platform = board.get("platform") if board else None
  platform_status = "known" if board else ("unsupported" if motherboard else "unknown")
  platform, platform_status, platform_source = resolve_field(observed_platform, platform_status, factory, "platform")
  if platform not in database.get("platforms", {}):
    platform_status = "unsupported" if platform is not None else platform_status
  if board and "platform" in factory and factory["platform"] != observed_platform:
    warnings.append(f"factory platform {factory['platform']} disagrees with observed {observed_platform}; observed value retained")

  psu, psu_status, psu_source = resolve_field(None, "unknown", factory, "psu_watts")
  case, case_status, case_source = resolve_field(None, "unknown", factory, "case")
  observed_ocp = network["observed_ocp_nic_present"]
  ocp_status = "known" if observed_ocp is True else ("none" if observed_ocp is False else "unknown")
  ocp, ocp_status, ocp_source = resolve_field(observed_ocp, ocp_status, factory, "ocp_nic_present")
  storage_sku = factory.get("storage_sku")
  gpus = pci["gpus"]
  gpu_stack = database["gpus"][gpus["devices"][0]["pci_id"]]["stack"] if gpus["status"] == "known" else gpus["status"]

  if storage["status"] not in {"known", "none"} or (platform_status != "known" and storage["data_drive_count"] != 0):
    raid_profile = "unknown" if storage["status"] not in {"known", "none"} else platform_status
  elif not storage["data_drive_count"]:
    raid_profile = "none"
  elif storage["configuration_status"] != "known":
    raid_profile = storage["configuration_status"]
  else:
    profiles = {(4, 1000): "4x1", (4, 4000): "4x4"}
    if platform == "g5":
      profiles[(16, 1000)] = "16x1"
    raid_profile = profiles.get((storage["data_drive_count"], storage["data_drive_capacity_gb"]), "unsupported")
  display_status, has_display, display_source = detect_display(command)
  if display_status == "unknown" and "has_display" in factory:
    has_display = factory["has_display"]
    display_status = "known" if has_display else "none"
    display_source = "factory-declared"

  status = {
    "platform": platform_status, "memory": memory["status"], "gpus": gpus["status"],
    "storage": storage["status"], "network": network["status"], "ocp_nic_present": ocp_status,
    "psu_watts": psu_status, "case": case_status, "display": display_status,
  }
  try:
    package_version = version("tinybox-hardware")
  except PackageNotFoundError:
    package_version = "unknown"
  return {
    "schema_version": SCHEMA_VERSION, "policy_database_version": database["version"], "package_version": package_version,
    "detection_status": "degraded" if any(value in {"unknown", "unsupported"} for value in status.values()) else "known",
    "platform": platform, "motherboard": motherboard, "dmi": {"core": core, "motherboard": board_node},
    "memory": memory, "gpus": gpus, "display_controllers": pci["display_controllers"], "storage": storage,
    "network": network, "ocp_nic_present": ocp, "psu_watts": psu, "case": case,
    "factory_storage_sku": storage_sku,
    "status": status,
    "sources": {
      "platform": platform_source, "motherboard": "observed" if motherboard else "unavailable",
      "memory": "observed", "gpus": "observed", "storage": "observed", "network": "observed",
      "ocp_nic_present": ocp_source, "psu_watts": psu_source, "case": case_source,
      "display": display_source,
      "factory_storage_sku": "factory-declared" if storage_sku else "unavailable",
    },
    "policy": {"gpu_stack": gpu_stack, "has_display": has_display, "raid_profile": raid_profile},
    "unknown_fields": sorted(key for key, value in status.items() if value == "unknown"),
    "unsupported_fields": sorted(key for key, value in status.items() if value == "unsupported"),
    "warnings": warnings,
  }

def env_value(value, unknown="unknown"):
  return unknown if value is None else str(value)

def render_env(inventory):
  gpus = inventory["gpus"]
  policy = inventory["policy"]
  model = gpus["model"] if gpus["status"] not in {"none", "unknown", "unsupported"} else gpus["status"]
  values = {
    "TINYBOX_PLATFORM": inventory["platform"] if inventory["status"]["platform"] == "known" else inventory["status"]["platform"],
    "TINYBOX_GPU_VENDOR": env_value(gpus["vendor"], gpus["status"] if gpus["status"] != "known" else "unknown"),
    "TINYBOX_GPU_MODEL": model,
    "TINYBOX_GPU_COUNT": env_value(gpus["count"]),
    "TINYBOX_GPU_STACK": policy["gpu_stack"],
    "TINYBOX_HAS_DISPLAY": str(int(policy["has_display"])) if isinstance(policy["has_display"], bool) else inventory["status"]["display"],
    "TINYBOX_RAID_PROFILE": policy["raid_profile"],
    "TINYBOX_OCP_NIC_PRESENT": "unknown" if inventory["ocp_nic_present"] is None else str(int(inventory["ocp_nic_present"])),
    "TINYBOX_PSU_WATTS": env_value(inventory["psu_watts"]),
    "TINYBOX_CASE": env_value(inventory["case"]),
    "TINYBOX_FACTORY_STORAGE_SKU": env_value(inventory["factory_storage_sku"]),
    "TINYBOX_DETECTION_STATUS": inventory["detection_status"],
  }
  return "".join(f"{key}={shlex.quote(str(value))}\n" for key, value in values.items())

def atomic_write(path, content):
  descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
  try:
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
      stream.write(content)
      stream.flush()
      os.fsync(stream.fileno())
      os.fchmod(stream.fileno(), 0o644)
    os.replace(temporary, path)
  finally:
    if os.path.exists(temporary):
      os.unlink(temporary)

def write_outputs(output, inventory):
  output.mkdir(parents=True, exist_ok=True)
  atomic_write(output / "hardware.json", json.dumps(inventory, indent=2, sort_keys=True) + "\n")
  atomic_write(output / "machine.env", render_env(inventory))

def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--procfs", type=Path, default=Path("/proc"))
  parser.add_argument("--factory", type=Path, default=Path("/etc/tinybox/factory.json"))
  parser.add_argument("--database", type=Path, default=Path(__file__).with_name("hardware-db.json"))
  parser.add_argument("--output", type=Path, default=Path("/run/tinybox"))
  parser.add_argument("--board-file", type=Path, default=Path("/sys/class/dmi/id/board_name"))
  args = parser.parse_args()
  try:
    database = json.loads(args.database.read_text(encoding="utf-8"))
    inventory = detect(args.procfs, args.factory, database, board_file=args.board_file)
    write_outputs(args.output, inventory)
  except (OSError, ValueError, KeyError, json.JSONDecodeError) as error:
    print(f"tinybox-hardware: fatal: {error}", file=sys.stderr)
    return 1
  summary = {
    "platform": inventory["platform"], "gpu_model": inventory["gpus"]["model"],
    "gpu_count": inventory["gpus"]["count"], "policy": inventory["policy"],
    "policy_database_version": inventory["policy_database_version"], "package_version": inventory["package_version"],
    "unknown_fields": inventory["unknown_fields"], "unsupported_fields": inventory["unsupported_fields"],
    "warnings": inventory["warnings"],
  }
  print("tinybox-hardware: " + json.dumps(summary, sort_keys=True), file=sys.stderr)
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
