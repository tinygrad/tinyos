import json
import shlex
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from tinybox_hardware import hardware

DATABASE = json.loads((PROJECT / "src/tinybox_hardware/hardware-db.json").read_text())


class Fixture:
  def __init__(self, board="GENOAD24QM32-2L2T/BCM"):
    self.temporary = tempfile.TemporaryDirectory()
    self.root = Path(self.temporary.name)
    self.factory = self.root / "factory.json"
    self.lshw = {"id": "core", "product": None, "children": [{"id": "memory", "children": []}]}
    self.dmidecode_memory = None
    self.board = board
    if board is not None:
      self.lshw["children"].insert(0, {"id": "motherboard", "product": board})
    self.lspci = []
    self.usb = self.root / "usb"
    self.usb.mkdir()
    self.blockdevices = []
    self.root_partition = {
      "name": "vda2", "pkname": "vda", "size": 32_000_000_000,
      "type": "part", "model": None, "serial": None, "mountpoint": "/",
    }
    self.add_block("vda", 32)
    self.blockdevices[0]["children"] = [self.root_partition]

  def close(self):
    self.temporary.cleanup()

  def set_display(self, vendor="1d6b", product="0106", serial=None):
    device = self.usb / "1-1"
    device.mkdir()
    (device / "idVendor").write_text(vendor + "\n")
    (device / "idProduct").write_text(product + "\n")
    if serial is not None:
      (device / "serial").write_text(serial + "\n")

  def add_gpu(self, index, device="0x7551", vendor="0x1002"):
    self.lspci.append(f"0000:{index:02x}:00.0 VGA compatible controller [0300]: Test GPU [{vendor.removeprefix('0x')}:{device.removeprefix('0x')}]")

  def add_display(self, vendor="0x1a03", device="0x2000"):
    self.lspci.append(f"0000:f0:00.0 VGA compatible controller [0300]: Test display [{vendor.removeprefix('0x')}:{device.removeprefix('0x')}]")

  def add_block(self, name, capacity_gb):
    self.blockdevices.append({
      "name": name, "pkname": None, "size": capacity_gb * 1_000_000_000,
      "type": "disk", "model": "Test NVMe", "serial": f"SERIAL-{name}", "mountpoint": None,
    })

  def set_memory(self, modules):
    children = []
    for index, (capacity, kind) in enumerate(modules, 1):
      children.append({
        "id": f"bank{index}", "size": capacity * 1024**3,
        "type": kind, "product": "TEST-DIMM", "vendor": "Test",
      })
    self.lshw["children"] = [child for child in self.lshw["children"] if child["id"] != "memory"]
    self.lshw["children"].append({"id": "memory", "children": children})

  def set_factory(self, value):
    self.factory.write_text(json.dumps(value))

  def command(self, argv, timeout=10):
    if argv == ["dmidecode", "-t", "memory"]:
      return self.dmidecode_memory
    if argv == ["dmidecode", "-s", "baseboard-product-name"]:
      return self.board + "\n" if self.board is not None else None
    if argv == ["lshw", "-json"]:
      return json.dumps(self.lshw)
    if argv == ["lspci", "-D", "-nn"]:
      return "\n".join(self.lspci) + ("\n" if self.lspci else "")
    if argv[0] == "lsblk":
      return json.dumps({"blockdevices": self.blockdevices})
    return None

  def detect(self):
    return hardware.detect(self.factory, DATABASE, self.command, board_file=self.root / "missing-board", usb_path=self.usb)


class HardwareTest(unittest.TestCase):
  def setUp(self):
    self.fixture = Fixture()
    self.addCleanup(lambda: self.fixture.close())

  def test_turing_display_detected(self):
    self.fixture.set_display(serial="20080411")
    inventory = self.fixture.detect()
    self.assertEqual(inventory["status"]["display"], "known")
    self.assertTrue(inventory["policy"]["has_display"])
    self.assertIn("TINYBOX_HAS_DISPLAY=1\n", hardware.render_env(inventory))

  def test_turing_display_accepts_non_legacy_serial(self):
    self.fixture.set_display(serial="OTHER")
    inventory = self.fixture.detect()
    self.assertEqual(inventory["status"]["display"], "known")
    self.assertTrue(inventory["policy"]["has_display"])
    self.assertIn("TINYBOX_HAS_DISPLAY=1\n", hardware.render_env(inventory))

  def test_no_turing_display_is_absent(self):
    self.fixture.set_display(product="0002")
    inventory = self.fixture.detect()
    self.assertEqual(inventory["status"]["display"], "none")
    self.assertFalse(inventory["policy"]["has_display"])
    self.assertIn("TINYBOX_HAS_DISPLAY=0\n", hardware.render_env(inventory))

  def test_display_sysfs_failure_is_unknown(self):
    self.fixture.usb = self.fixture.root / "unavailable-usb"
    inventory = self.fixture.detect()
    self.assertEqual(inventory["status"]["display"], "unknown")
    self.assertIn("TINYBOX_HAS_DISPLAY=unknown\n", hardware.render_env(inventory))
    self.assertIsNone(inventory["policy"]["has_display"])

  def test_g5_r9700_and_16x1_storage(self):
    for index in range(4):
      self.fixture.add_gpu(index + 1)
    self.fixture.add_display()
    for index in range(16):
      self.fixture.add_block(f"nvme{index}n1", 1000)
    self.fixture.set_memory([(32, "DDR5")] * 6)
    self.fixture.set_factory({"storage_sku": "16x1"})
    inventory = self.fixture.detect()
    self.assertEqual(inventory["platform"], "g5")
    self.assertEqual(inventory["sources"]["platform"], "observed")
    self.assertEqual(inventory["memory"]["capacity_gb"], 192)
    self.assertEqual(inventory["memory"]["dimm_count"], 6)
    self.assertEqual(inventory["memory"]["type"], "DDR5")
    self.assertEqual(inventory["gpus"]["model"], "r9700")
    self.assertEqual(inventory["gpus"]["count"], 4)
    self.assertEqual(inventory["storage"]["boot_device"], "vda")
    self.assertEqual(inventory["storage"]["data_drive_count"], 16)
    self.assertEqual(inventory["policy"]["raid_profile"], "16x1")
    self.assertEqual(inventory["policy"]["gpu_stack"], "rocm")
    self.assertEqual(inventory["detection_status"], "known")

  def test_g4_motherboard_is_recognized(self):
    self.fixture.close()
    self.fixture = Fixture("ROMED16QM3")
    inventory = self.fixture.detect()
    self.assertEqual(inventory["platform"], "g4")
    self.assertEqual(inventory["motherboard"], "ROMED16QM3")
    self.assertEqual(inventory["sources"]["platform"], "observed")

  def test_factory_declared_g4_9070xt_and_4x4_storage(self):
    self.fixture.close()
    self.fixture = Fixture("UNMAPPED-G4-BOARD")
    for index in range(4):
      self.fixture.add_gpu(index + 1, device="0x7550")
    for index in range(4):
      self.fixture.add_block(f"nvme{index}n1", 4000)
    self.fixture.set_memory([(64, "DDR4")] * 2)
    self.fixture.set_factory({"platform": "g4"})
    inventory = self.fixture.detect()
    self.assertEqual(inventory["platform"], "g4")
    self.assertEqual(inventory["sources"]["platform"], "factory-declared")
    self.assertEqual(inventory["gpus"]["model"], "9070xt")
    self.assertEqual(inventory["memory"]["type"], "DDR4")
    self.assertEqual(inventory["policy"]["raid_profile"], "4x4")

  def test_gpu_less_configuration(self):
    self.fixture.set_memory([(16, "DDR5")] * 2)
    inventory = self.fixture.detect()
    self.assertEqual(inventory["gpus"]["status"], "none")
    self.assertEqual(inventory["gpus"]["count"], 0)
    self.assertEqual(inventory["policy"]["gpu_stack"], "none")
    self.assertEqual(inventory["policy"]["raid_profile"], "none")
    environment = hardware.render_env(inventory)
    self.assertIn("TINYBOX_GPU_MODEL=none\n", environment)
    self.assertIn("TINYBOX_GPU_COUNT=0\n", environment)
    self.assertIn("TINYBOX_GPU_STACK=none\n", environment)

  def test_unsupported_gpu_preserves_raw_id_and_fails_closed(self):
    self.fixture.add_gpu(1, device="0x744c")
    self.fixture.set_memory([(32, "DDR5")])
    inventory = self.fixture.detect()
    self.assertEqual(inventory["gpus"]["status"], "unsupported")
    self.assertIsNone(inventory["gpus"]["model"])
    self.assertEqual(inventory["gpus"]["devices"][0]["pci_id"], "1002:744c")
    self.assertEqual(inventory["policy"]["gpu_stack"], "unsupported")
    self.assertIn("gpus", inventory["unsupported_fields"])

  def test_unknown_dmi_is_not_guessed(self):
    self.fixture.close()
    self.fixture = Fixture(None)
    self.fixture.set_memory([(32, "DDR5")])
    inventory = self.fixture.detect()
    self.assertIsNone(inventory["platform"])
    self.assertEqual(inventory["status"]["platform"], "unknown")
    self.assertIn("platform", inventory["unknown_fields"])

  def test_unmapped_dmi_is_unsupported(self):
    self.fixture.close()
    self.fixture = Fixture("QEMU-TEST-BOARD")
    self.fixture.set_memory([(32, "DDR5")])
    inventory = self.fixture.detect()
    self.assertEqual(inventory["status"]["platform"], "unsupported")
    self.assertIn("TINYBOX_PLATFORM=unsupported\n", hardware.render_env(inventory))

  def test_malformed_factory_data_does_not_invent_values(self):
    self.fixture.factory.write_text("{not json")
    self.fixture.set_memory([(32, "DDR5")])
    inventory = self.fixture.detect()
    self.assertEqual(inventory["unknown_fields"], [])
    self.assertTrue(inventory["warnings"])

  def test_unknown_boot_device_disables_raid_policy(self):
    self.fixture.root_partition["pkname"] = "missing"
    self.fixture.add_block("nvme0n1", 1000)
    self.fixture.set_memory([(32, "DDR5")])
    inventory = self.fixture.detect()
    self.assertEqual(inventory["storage"]["status"], "unknown")
    self.assertIsNone(inventory["storage"]["data_drive_count"])
    self.assertEqual(inventory["policy"]["raid_profile"], "unknown")

  def test_inventory_is_limited_to_runtime_and_validation_fields(self):
    self.fixture.set_memory([(32, "DDR5")])
    inventory = self.fixture.detect()
    self.assertEqual(inventory["unknown_fields"], [])
    self.assertEqual(set(inventory), {
      "schema_version", "policy_database_version", "package_version", "detection_status",
      "platform", "motherboard", "memory", "gpus", "storage", "factory_storage_sku",
      "status", "sources", "policy", "unknown_fields", "unsupported_fields", "warnings",
    })
    self.assertEqual(set(inventory["status"]), {"platform", "memory", "gpus", "storage", "display"})
    environment = hardware.render_env(inventory)
    self.assertEqual({line.split("=", 1)[0] for line in environment.splitlines()}, {
      "TINYBOX_PLATFORM", "TINYBOX_GPU_VENDOR", "TINYBOX_GPU_MODEL", "TINYBOX_GPU_COUNT",
      "TINYBOX_GPU_STACK", "TINYBOX_HAS_DISPLAY", "TINYBOX_RAID_PROFILE",
      "TINYBOX_FACTORY_STORAGE_SKU", "TINYBOX_DETECTION_STATUS",
    })

  def test_unreadable_block_size_keeps_count_unknown(self):
    self.fixture.add_block("nvme0n1", 1000)
    self.fixture.blockdevices[0]["size"] = "unreadable"
    self.fixture.set_memory([(32, "DDR5")])
    inventory = self.fixture.detect()
    self.assertEqual(inventory["storage"]["status"], "unknown")
    self.assertIsNone(inventory["storage"]["data_drive_count"])
    self.assertEqual(inventory["policy"]["raid_profile"], "unknown")

  def test_nested_root_partition_excludes_boot_disk(self):
    self.fixture.add_block("nvme0n1", 1000)
    self.fixture.set_memory([(32, "DDR5")])
    inventory = self.fixture.detect()
    self.assertEqual(inventory["storage"]["boot_device"], "vda")
    self.assertEqual(inventory["storage"]["data_drive_count"], 1)
    self.assertEqual([device["role"] for device in inventory["storage"]["devices"]], ["boot", "data"])

  def test_outputs_are_shell_safe_and_atomically_replaced(self):
    self.fixture.set_memory([(32, "DDR5")])
    inventory = self.fixture.detect()
    output = self.fixture.root / "output"
    output.mkdir()
    (output / "hardware.json").write_text("stale")
    (output / "machine.env").write_text("stale")
    hardware.write_outputs(output, inventory)
    self.assertEqual(json.loads((output / "hardware.json").read_text())["schema_version"], 2)
    for line in (output / "machine.env").read_text().splitlines():
      key, value = line.split("=", 1)
      self.assertTrue(key.startswith("TINYBOX_"))
      self.assertEqual(len(shlex.split(value)), 1)
    self.assertEqual([path.name for path in output.iterdir()], ["hardware.json", "machine.env"])


  def test_dmidecode_memory_type_fallback(self):
    self.fixture.set_memory([(32, "DIMM"), (32, "DIMM")])
    self.fixture.dmidecode_memory = "Memory Device\nType: DDR5\n"
    inventory = self.fixture.detect()
    self.assertEqual(inventory["memory"]["type"], "DDR5")
    self.assertEqual(inventory["memory"]["capacity_gb"], 64)
    self.assertEqual(inventory["memory"]["dimm_count"], 2)

  def test_non_string_memory_metadata_uses_dmidecode_fallback(self):
    self.fixture.set_memory([(32, 5), (32, "DIMM")])
    self.fixture.lshw["children"][-1]["children"][0]["description"] = {"invalid": "DDR4"}
    self.fixture.dmidecode_memory = "Memory Device\nType: DDR5\n"
    inventory = self.fixture.detect()
    self.assertEqual(inventory["memory"]["type"], "DDR5")
    self.assertEqual([module["type"] for module in inventory["memory"]["modules"]], ["DDR5", "DDR5"])

if __name__ == "__main__":
  unittest.main()
