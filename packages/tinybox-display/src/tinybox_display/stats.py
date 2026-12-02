import json
import time
from pathlib import Path

import psutil

DEFAULT_INVENTORY = Path("/run/tinybox/hardware.json")
DEFAULT_ENERGY = Path("/sys/class/powercap/intel-rapl/intel-rapl:0/energy_uj")

class InventoryGPUStats:
  def __init__(self, inventory_path=DEFAULT_INVENTORY, refresh_interval=10):
    self.inventory_path = Path(inventory_path)
    self.refresh_interval = refresh_interval
    self.last_refresh = None
    self.count = 0
    self.model = None
    self.status = "unknown"
    self._refresh()

  def _refresh(self):
    now = time.monotonic()
    if self.last_refresh is not None and now - self.last_refresh < self.refresh_interval:
      return
    self.last_refresh = now
    try:
      inventory = json.loads(self.inventory_path.read_text(encoding="utf-8"))
      gpus = inventory["gpus"]
      count = gpus.get("count")
      self.count = count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else 0
      self.model = gpus.get("model") if isinstance(gpus.get("model"), str) else None
      self.status = gpus.get("status") if isinstance(gpus.get("status"), str) else "unknown"
    except (OSError, ValueError, KeyError, TypeError):
      self.count, self.model, self.status = 0, None, "unknown"

  def get_gpu_count(self):
    self._refresh()
    return self.count

  def get_gpu_utilizations(self):
    self._refresh()
    return [None] * self.count

  def get_gpu_memory_utilizations(self):
    self._refresh()
    return [None] * self.count

  def get_gpu_power_draw(self):
    self._refresh()
    return [None] * self.count

  def label(self):
    self._refresh()
    if self.status == "none": return "no GPUs"
    if not self.count: return f"GPUs {self.status}"
    return f"{self.count}x {self.model or self.status}; telemetry unavailable"

class Stats:
  def __init__(self, inventory_path=DEFAULT_INVENTORY, energy_path=DEFAULT_ENERGY):
    self.gpu = InventoryGPUStats(inventory_path)
    self.energy_path = Path(energy_path)
    self.last_energy = self._read_energy()
    self.last_energy_time = time.monotonic()
    self.last_disk = psutil.disk_io_counters()
    self.last_disk_time = time.monotonic()

  def _read_energy(self):
    try:
      return int(self.energy_path.read_text().strip())
    except (OSError, ValueError):
      return None

  def get_cpu_utilizations(self):
    return psutil.cpu_percent(percpu=True)

  def get_cpu_power_draw(self):
    current_energy = self._read_energy()
    current_time = time.monotonic()
    elapsed = current_time - self.last_energy_time
    if current_energy is None or self.last_energy is None or elapsed <= 0:
      self.last_energy, self.last_energy_time = current_energy, current_time
      return None
    energy_delta = current_energy - self.last_energy
    self.last_energy, self.last_energy_time = current_energy, current_time
    if energy_delta < 0:
      return None
    return energy_delta / elapsed / 1e6

  def get_disk_io_per_second(self):
    current_disk = psutil.disk_io_counters()
    current_time = time.monotonic()
    elapsed = current_time - self.last_disk_time
    previous_disk, self.last_disk, self.last_disk_time = self.last_disk, current_disk, current_time
    if current_disk is None or previous_disk is None or elapsed <= 0:
      return 0, 0
    read_rate = max(0, current_disk.read_bytes - previous_disk.read_bytes) / elapsed / 1e6
    write_rate = max(0, current_disk.write_bytes - previous_disk.write_bytes) / elapsed / 1e6
    return read_rate, write_rate
