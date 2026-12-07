import zlib
import json
import math
import multiprocessing
import os
import random
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tinybox_validation.errors import ValidationError

PROFILES = {"4x1": 4, "4x4": 4, "16x1": 16}
RAW_PROFILES = {"16x1"}
KERNEL_ERROR = re.compile(r"(?:\bI/O error\b|\bbuffer I/O error\b|\bblk_update_request\b|\bnvme\b.*\b(?:error|failed|failure)\b)", re.IGNORECASE)
AER_FILES = ("aer_dev_correctable", "aer_dev_uncorrectable", "aer_dev_fatal", "aer_dev_nonfatal")

def passed(**details):
  return {"status": "pass", "details": details}

def not_applicable(reason):
  return {"status": "not-applicable", "reason": reason}

def command(runner, argv, timeout=60):
  try:
    result = runner(argv, capture_output=True, text=True, check=False, timeout=timeout)
  except (OSError, subprocess.TimeoutExpired) as error:
    raise ValidationError(f"{argv[0]} failed: {error}") from error
  output = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part and part.strip())
  if result.returncode != 0:
    raise ValidationError(f"{argv[0]} failed: {output or f'exit {result.returncode}'}")
  return result.stdout

def check_cpu_batch(base, size=256):
  integers = sum((i + base) * (i + base + 1) for i in range(1, size + 1))
  expected = (
    size * (size + 1) * (2 * size + 1) // 6
    + (2 * base + 1) * size * (size + 1) // 2
    + size * base * (base + 1)
  )
  if integers != expected:
    raise ValidationError("integer computation checksum mismatch")
  floating = math.fsum(math.sin((i + base) * 0.001) ** 2 + math.cos((i + base) * 0.001) ** 2 for i in range(1, size + 1))
  if not math.isclose(floating, size, rel_tol=0, abs_tol=1e-9):
    raise ValidationError("floating-point computation checksum mismatch")

def _cpu_worker(worker, seconds, connection):
  try:
    deadline = time.monotonic() + seconds
    rounds = 0
    while time.monotonic() < deadline:
      check_cpu_batch((worker + rounds) % 1024)
      rounds += 1
    connection.send((True, rounds))
  except Exception as error:
    connection.send((False, str(error)))
  finally:
    connection.close()

def validate_cpu(seconds=10, workers=None):
  if not 0 < seconds <= 300:
    raise ValidationError("CPU validation duration must be between 0 and 300 seconds")
  if workers is None:
    workers = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1)
  if not isinstance(workers, int) or isinstance(workers, bool) or workers < 1:
    raise ValidationError("CPU worker count must be a positive integer")
  context = multiprocessing.get_context("spawn")
  processes, parents = [], []
  deadline = time.monotonic() + seconds + 60
  try:
    for worker in range(workers):
      parent, child = context.Pipe(duplex=False)
      process = context.Process(target=_cpu_worker, args=(worker, seconds, child))
      process.start()
      child.close()
      processes.append(process)
      parents.append(parent)
    for process in processes:
      process.join(max(0, deadline - time.monotonic()))
    if any(process.is_alive() for process in processes):
      raise ValidationError("CPU validation timed out")
    results = []
    for process, parent in zip(processes, parents):
      if process.exitcode != 0 or not parent.poll():
        raise ValidationError(f"CPU worker exited without a checked result (exit {process.exitcode})")
      success, value = parent.recv()
      if not success:
        raise ValidationError(value)
      if not isinstance(value, int) or value < 1:
        raise ValidationError("CPU worker completed no checked rounds")
      results.append(value)
  except ValidationError:
    raise
  except (OSError, EOFError) as error:
    raise ValidationError(f"cannot run CPU workers: {error}") from error
  finally:
    for process in processes:
      if process.is_alive():
        process.terminate()
    for process in processes:
      process.join()
    for parent in parents:
      parent.close()
  return passed(workers=workers, checked_rounds=results)

def memory_available(path):
  try:
    content = Path(path).read_text(encoding="utf-8")
  except OSError as error:
    raise ValidationError(f"cannot read MemAvailable: {error}") from error
  match = re.search(r"^MemAvailable:\s+(\d+)\s+kB", content, re.MULTILINE)
  if not match or int(match.group(1)) <= 0:
    raise ValidationError("MemAvailable is unavailable")
  return int(match.group(1)) * 1024

def _pattern_digest(pattern, size):
  digest = 0
  for offset in range(0, size, len(pattern)):
    digest = zlib.crc32(pattern[:min(len(pattern), size - offset)], digest)
  return digest

def _apply_memory_pattern(buffer, pattern, description, pattern_offset=0, digest_cache=None):
  offset_in_pattern = pattern_offset % len(pattern)
  chunk_pattern = pattern[offset_in_pattern:] + pattern[:offset_in_pattern]
  for offset in range(0, len(buffer), len(pattern)):
    chunk = chunk_pattern[:min(len(pattern), len(buffer) - offset)]
    buffer[offset:offset + len(chunk)] = chunk
  actual = zlib.crc32(memoryview(buffer))
  key = (pattern, offset_in_pattern, len(buffer))
  expected = digest_cache.get(key) if digest_cache is not None else None
  if expected is None:
    expected = _pattern_digest(chunk_pattern, len(buffer))
    if digest_cache is not None:
      digest_cache[key] = expected
  if actual != expected:
    raise ValidationError(f"memory checksum mismatch for {description}")

MEMORY_CHUNK_SIZE = 1024 * 1024 * 1024
MEMORY_WORKERS = 4
MEMORY_PATTERN_NAMES = ("zeros", "ones", "alternating", "pseudorandom")

def validate_memory(meminfo="/proc/meminfo", fraction=0.55, pattern_index=None):
  if not 0.50 <= fraction <= 0.60:
    raise ValidationError("memory validation allocation must be 50-60% of MemAvailable")
  if pattern_index is not None and (not isinstance(pattern_index, int) or isinstance(pattern_index, bool) or not 0 <= pattern_index < len(MEMORY_PATTERN_NAMES)):
    raise ValidationError("memory pattern index is invalid")
  size = int(memory_available(meminfo) * fraction) // 4096 * 4096
  if size < 4096:
    raise ValidationError("insufficient MemAvailable for bounded memory validation")
  block_size = min(1024 * 1024, size)
  patterns = [
    ("zeros", bytes(block_size)),
    ("ones", b"\xff" * block_size),
    ("alternating", b"\xaa" * block_size),
    ("pseudorandom", random.Random(0).randbytes(block_size)),
  ]
  if pattern_index is not None:
    patterns = [patterns[pattern_index]]
  try:
    with ThreadPoolExecutor(max_workers=MEMORY_WORKERS) as executor:
      for description, pattern in patterns:
        expected_digests = {}
        def check_chunk(offset):
          buffer = bytearray(min(MEMORY_CHUNK_SIZE, size - offset))
          _apply_memory_pattern(buffer, pattern, description, offset, expected_digests)
        offsets = range(0, size, MEMORY_CHUNK_SIZE)
        for start in range(0, len(offsets), MEMORY_WORKERS):
          list(executor.map(check_chunk, offsets[start:start + MEMORY_WORKERS]))
  except MemoryError as error:
    raise ValidationError(f"cannot allocate bounded memory buffer of {MEMORY_CHUNK_SIZE} bytes") from error
  chunks = (size + MEMORY_CHUNK_SIZE - 1) // MEMORY_CHUNK_SIZE
  return passed(bytes=size, fraction=fraction, chunk_size=MEMORY_CHUNK_SIZE, chunks=chunks, workers=MEMORY_WORKERS, patterns=[name for name, _ in patterns])


def _detail_value(detail, name):
  match = re.search(rf"^\s*{re.escape(name)}\s*:\s*(.+?)\s*$", detail, re.MULTILINE)
  if not match:
    raise ValidationError(f"mdadm detail is missing {name}")
  return match.group(1)

def _check_kernel_errors(runner):
  output = command(runner, ["journalctl", "-k", "-b", "--no-pager", "--output=short-monotonic"], timeout=30)
  errors = [line for line in output.splitlines() if KERNEL_ERROR.search(line)]
  if errors:
    raise ValidationError("kernel I/O errors: " + " | ".join(errors[:5]))

def _read_only_checks(runner, path, read_bytes, block_size, random_reads, clock=None):
  clock = clock or time.perf_counter
  try:
    size = int(command(runner, ["blockdev", "--getsize64", path], timeout=15).strip())
  except ValueError as error:
    raise ValidationError(f"invalid block device size for {path}") from error
  if size < block_size or read_bytes < block_size:
    raise ValidationError(f"block device is too small for aligned reads: {path}")
  sequential = min(read_bytes // block_size, size // block_size)
  started = clock()
  command(runner, [
    "dd", f"if={path}", "of=/dev/null", "iflag=direct,fullblock",
    f"bs={block_size}", "skip=0", f"count={sequential}", "status=none",
  ], timeout=120)
  sequential_seconds = clock() - started
  if not math.isfinite(sequential_seconds) or sequential_seconds <= 0:
    raise ValidationError(f"invalid sequential read timing for {path}")
  sequential_bytes = sequential * block_size
  generator = random.Random(path)
  for _ in range(random_reads):
    skip = generator.randrange(size // block_size)
    command(runner, [
      "dd", f"if={path}", "of=/dev/null", "iflag=direct,fullblock",
      f"bs={block_size}", f"skip={skip}", "count=1", "status=none",
    ], timeout=120)
  return {
    "sequential_bytes": sequential_bytes,
    "sequential_seconds": round(sequential_seconds, 6),
    "sequential_read_mb_s": round(sequential_bytes / sequential_seconds / 1e6, 3),
    "random_reads": random_reads,
    "block_size": block_size,
  }

def _data_members(inventory):
  profile = inventory.get("policy", {}).get("raid_profile")
  if profile == "none":
    return profile, []
  if profile not in PROFILES:
    raise ValidationError(f"storage profile cannot be validated: {profile}")
  storage = inventory.get("storage", {})
  if storage.get("status") != "known" or storage.get("configuration_status") != "known":
    raise ValidationError("storage inventory is incomplete or unsupported")
  devices = sorted((device for device in storage.get("devices", []) if device.get("role") == "data"), key=lambda device: device.get("name", ""))
  if storage.get("data_drive_count") != PROFILES[profile] or len(devices) != PROFILES[profile]:
    raise ValidationError(f"expected {PROFILES[profile]} data drives for {profile}")
  if any(not device.get("name") for device in devices) or len({device["name"] for device in devices}) != len(devices):
    raise ValidationError("data drive names are missing or ambiguous")
  return profile, [f"/dev/{device['name']}" for device in devices]


def validate_disks(inventory, runner=subprocess.run, read_bytes=16 * 1024 * 1024, block_size=1024 * 1024, random_reads=4, clock=None):
  profile, members = _data_members(inventory)
  if not members:
    return not_applicable("no data disks are configured")
  for path in members:
    try:
      smart = json.loads(command(runner, ["nvme", "smart-log", "--output-format=json", path], timeout=30))
      warning = smart["critical_warning"]
      warning = int(warning, 0) if isinstance(warning, str) else int(warning)
    except (ValueError, KeyError, TypeError) as error:
      raise ValidationError(f"invalid NVMe SMART data for {path}") from error
    if warning != 0:
      raise ValidationError(f"NVMe critical warning is nonzero for {path}: {warning}")
  _check_kernel_errors(runner)
  reads = {path: _read_only_checks(runner, path, read_bytes, block_size, random_reads, clock) for path in members}
  _check_kernel_errors(runner)
  return passed(members=members, reads=reads, kernel_io_errors=0)


def _mounted_array_path(runner):
  source = command(runner, ["findmnt", "-n", "-o", "SOURCE", "/raid"], timeout=15).strip()
  if not re.fullmatch(r"/dev/md[0-9]+", source):
    raise ValidationError(f"unexpected /raid mount source: {source or 'none'}")
  return source


def validate_raid(inventory, runner=subprocess.run, read_bytes=16 * 1024 * 1024, block_size=1024 * 1024, random_reads=4, clock=None):
  profile, members = _data_members(inventory)
  if profile in RAW_PROFILES:
    return not_applicable("raw disk configuration; no mdadm array")
  if not members:
    return not_applicable("no RAID array is configured")
  array_path = _mounted_array_path(runner)
  detail = command(runner, ["mdadm", "--detail", array_path])
  state = _detail_value(detail, "State").lower()
  if "degraded" in state or not any(value in state for value in ("clean", "active")):
    raise ValidationError(f"RAID array is unhealthy: {state}")
  for name, expected in (("Active Devices", len(members)), ("Working Devices", len(members)), ("Failed Devices", 0)):
    try:
      actual = int(_detail_value(detail, name))
    except ValueError as error:
      raise ValidationError(f"invalid mdadm {name} value") from error
    if actual != expected:
      raise ValidationError(f"RAID {name.lower()} is {actual}, expected {expected}")
  detail_tokens = set(detail.split())
  missing = [path for path in members if path not in detail_tokens]
  if missing:
    raise ValidationError(f"RAID members are missing: {', '.join(missing)}")
  _check_kernel_errors(runner)
  reads = {array_path: _read_only_checks(runner, array_path, read_bytes, block_size, random_reads, clock)}
  _check_kernel_errors(runner)
  return passed(array=array_path, members=members, reads=reads, kernel_io_errors=0)

def validate_drives(inventory, runner=subprocess.run, read_bytes=16 * 1024 * 1024, block_size=1024 * 1024, random_reads=4, clock=None):
  profile = inventory.get("policy", {}).get("raid_profile")
  if profile == "none":
    return not_applicable("no RAID array is configured")
  if profile not in PROFILES:
    raise ValidationError(f"RAID profile cannot be validated: {profile}")
  storage = inventory.get("storage", {})
  if storage.get("status") != "known" or storage.get("configuration_status") != "known":
    raise ValidationError("storage inventory is incomplete or unsupported")
  devices = sorted((device for device in storage.get("devices", []) if device.get("role") == "data"), key=lambda device: device.get("name", ""))
  if storage.get("data_drive_count") != PROFILES[profile] or len(devices) != PROFILES[profile]:
    raise ValidationError(f"expected {PROFILES[profile]} RAID members for {profile}")
  if any(not device.get("name") for device in devices) or len({device["name"] for device in devices}) != len(devices):
    raise ValidationError("RAID member names are missing or ambiguous")
  members = [f"/dev/{device['name']}" for device in devices]
  if profile in RAW_PROFILES:
    return validate_disks(inventory, runner, read_bytes, block_size, random_reads, clock)
  array_path = _mounted_array_path(runner)
  detail = command(runner, ["mdadm", "--detail", array_path])
  state = _detail_value(detail, "State").lower()
  if "degraded" in state or not any(value in state for value in ("clean", "active")):
    raise ValidationError(f"RAID array is unhealthy: {state}")
  for name, expected in (("Active Devices", len(members)), ("Working Devices", len(members)), ("Failed Devices", 0)):
    try:
      actual = int(_detail_value(detail, name))
    except ValueError as error:
      raise ValidationError(f"invalid mdadm {name} value") from error
    if actual != expected:
      raise ValidationError(f"RAID {name.lower()} is {actual}, expected {expected}")
  detail_tokens = set(detail.split())
  missing = [path for path in members if path not in detail_tokens]
  if missing:
    raise ValidationError(f"RAID members are missing: {', '.join(missing)}")
  for path in members:
    try:
      smart = json.loads(command(runner, ["nvme", "smart-log", "--output-format=json", path], timeout=30))
      warning = smart["critical_warning"]
      warning = int(warning, 0) if isinstance(warning, str) else int(warning)
    except (ValueError, KeyError, TypeError) as error:
      raise ValidationError(f"invalid NVMe SMART data for {path}") from error
    if warning != 0:
      raise ValidationError(f"NVMe critical warning is nonzero for {path}: {warning}")
  _check_kernel_errors(runner)
  reads = {}
  for path in [array_path, *members]:
    reads[path] = _read_only_checks(runner, path, read_bytes, block_size, random_reads, clock)
  _check_kernel_errors(runner)
  return passed(array=array_path, members=members, reads=reads, kernel_io_errors=0)

def _derived_pcie_expectations(inventory):
  if inventory.get("status", {}).get("platform") != "known":
    raise ValidationError("PCIe policy requires a known platform")
  platform = inventory.get("platform")
  if platform not in {"g4", "g5"}:
    raise ValidationError(f"no PCIe policy for platform: {platform}")
  gpus = inventory.get("gpus", {})
  if gpus.get("status") == "none":
    if gpus.get("count") != 0:
      raise ValidationError("GPU-less inventory has a nonzero or unknown GPU count")
    return {}
  if gpus.get("status") != "known":
    raise ValidationError("GPU inventory is incomplete or unsupported")
  model, count = gpus.get("model"), gpus.get("count")
  allowed = {"9070xt": {4, 6}, "r9700": {4, 6, 14}}
  if model not in allowed or count not in allowed[model]:
    raise ValidationError(f"unsupported GPU configuration for PCIe validation: {count}x {model}")
  if count == 14 and platform != "g5":
    raise ValidationError("14x R9700 is only supported on G5")
  addresses = [device.get("address", "").lower() for device in gpus.get("devices", [])]
  if len(addresses) != count or len(set(addresses)) != len(addresses) or any(not address for address in addresses):
    raise ValidationError("GPU PCI addresses are incomplete or ambiguous")
  width = 8 if count == 14 else 16
  speed = 16 if platform == "g4" else 32
  return {address: {"width": width, "speed_gt_s": float(speed)} for address in addresses}

def _pcie_expectations(value):
  if not isinstance(value, dict) or not isinstance(value.get("devices"), dict) or not value["devices"]:
    raise ValidationError("PCIe expectations must contain at least one device")
  result = {}
  for address, expected in value["devices"].items():
    normalized = address.lower()
    if not re.fullmatch(r"(?:[0-9a-f]{4}:)?[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", normalized):
      raise ValidationError(f"invalid PCI address in expectations: {address}")
    if normalized in result or not isinstance(expected, dict):
      raise ValidationError(f"invalid or duplicate PCI expectation: {address}")
    width, speed = expected.get("width"), expected.get("speed_gt_s")
    if not isinstance(width, int) or isinstance(width, bool) or width not in {1, 2, 4, 8, 16}:
      raise ValidationError(f"invalid expected PCIe width for {address}")
    if not isinstance(speed, (int, float)) or isinstance(speed, bool) or not math.isfinite(speed) or speed <= 0:
      raise ValidationError(f"invalid expected PCIe speed for {address}")
    result[normalized] = {"width": width, "speed_gt_s": float(speed)}
  return result

def _aer_counters(sysfs):
  counters = {}
  try:
    devices = sorted(sysfs.iterdir())
  except OSError as error:
    raise ValidationError(f"cannot scan PCI devices: {error}") from error
  for device in devices:
    if not device.is_dir():
      continue
    values = {}
    for name in AER_FILES:
      path = device / name
      if not path.exists():
        continue
      try:
        lines = path.read_text(encoding="utf-8").splitlines()
      except OSError as error:
        raise ValidationError(f"cannot read PCIe AER counters: {path}") from error
      numbers = []
      for line in lines:
        match = re.search(r"(\d+)\s*$", line)
        if match:
          numbers.append(int(match.group(1)))
      if not numbers:
        raise ValidationError(f"malformed PCIe AER counters: {path}")
      values[name] = sum(numbers)
      if any(numbers):
        raise ValidationError(f"nonzero PCIe AER counter on {device.name} in {name}")
    if values:
      counters[device.name] = values
  if not counters:
    raise ValidationError("PCIe AER counters are unavailable")
  return counters

def _host_pcie_device(device):
  device = Path(device).resolve()
  chain = [device]
  for parent in device.parents:
    if not re.fullmatch(r"(?:[0-9a-f]{4}:)?[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", parent.name, re.IGNORECASE):
      break
    chain.append(parent)
  # The last PCI device is the host root port. The preceding device owns the
  # external link, which can differ from a GPU's integrated downstream link.
  return chain[-2] if len(chain) > 1 else device

def _read_pcie_link(address, sysfs):
  device = _host_pcie_device(Path(sysfs) / address)
  try:
    width = int((device / "current_link_width").read_text(encoding="utf-8").strip())
    speed_text = (device / "current_link_speed").read_text(encoding="utf-8").strip()
  except (OSError, ValueError) as error:
    raise ValidationError(f"cannot read negotiated PCIe link for {address}: {error}") from error
  match = re.search(r"(\d+(?:\.\d+)?)\s*GT/s", speed_text)
  if not match:
    raise ValidationError(f"invalid negotiated PCIe speed for {address}: {speed_text}")
  return width, float(match.group(1))


def validate_pcie(inventory, expectations=None, sysfs="/sys/bus/pci/devices"):
  expected = _pcie_expectations(expectations) if expectations is not None else _derived_pcie_expectations(inventory)
  expectation_source = "explicit" if expectations is not None else "platform-policy"
  gpus = inventory.get("gpus", {})
  if gpus.get("status") not in {"known", "none"}:
    raise ValidationError("GPU inventory is incomplete or unsupported")
  if gpus.get("status") == "known":
    addresses = [device.get("address", "").lower() for device in gpus.get("devices", [])]
    if len(addresses) != gpus.get("count") or len(set(addresses)) != len(addresses) or any(not address for address in addresses):
      raise ValidationError("GPU PCI addresses are incomplete or ambiguous")
    missing = sorted(set(addresses) - set(expected))
    if missing:
      raise ValidationError(f"missing expected PCIe configuration for GPUs: {', '.join(missing)}")
  root = Path(sysfs)
  links = {}
  for address, requirement in expected.items():
    width, speed = _read_pcie_link(address, root)
    if width != requirement["width"] or speed != requirement["speed_gt_s"]:
      raise ValidationError(
        f"PCIe link mismatch for {address}: negotiated x{width} at {speed} GT/s, "
        f"expected x{requirement['width']} at {requirement['speed_gt_s']} GT/s"
      )
    links[address] = {"width": width, "speed_gt_s": speed}
    host_device = _host_pcie_device(root / address)
    if host_device.name != address:
      links[address]["host_address"] = host_device.name
  return passed(links=links, aer_counters=_aer_counters(root), expectation_source=expectation_source)
