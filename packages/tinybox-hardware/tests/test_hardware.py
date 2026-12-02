import json
import shlex
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from tinybox_hardware import hardware

DATABASE = json.loads((PROJECT / "src/tinybox_hardware/hardware-db.json").read_text())


def memory_module(capacity, memory_type, index):
  return f"""Handle 0x{index:04X}, DMI type 17, 40 bytes
Memory Device
  Size: {capacity} GB
  Locator: DIMM{index}
  Type: {memory_type}
  Manufacturer: Test
  Part Number: TEST-DIMM

"""


class Fixture:
  def __init__(self, board="GENOAD24QM32-2L2T/BCM"):
    self.temporary = tempfile.TemporaryDirectory()
    self.root = Path(self.temporary.name)
    self.procfs = self.root / "proc"
    self.factory = self.root / "factory.json"
    self.procfs.mkdir(parents=True)
    (self.procfs / "meminfo").write_text("MemTotal:        32768000 kB\n")
    self.lshw = {"id": "core", "product": None, "children": [{"id": "memory", "children": []}]}
    self.board = board
    if board is not None:
      self.lshw["children"].insert(0, {"id": "motherboard", "product": board})
    self.lspci = []
    self.lsusb_output = ""
    self.blockdevices = []
    self.root_partition = {
      "name": "vda2", "pkname": "vda", "size": 32_000_000_000,
      "type": "part", "model": None, "serial": None, "mountpoint": "/",
    }
    self.boot_source = "vda"
    self.add_block("vda", 32)

  def close(self):
    self.temporary.cleanup()

  def add_gpu(self, index, device="0x7551", vendor="0x1002"):
    self.lspci.append(f"0000:{index:02x}:00.0 VGA compatible controller [0300]: Test GPU [{vendor.removeprefix('0x')}:{device.removeprefix('0x')}]")

  def add_display(self, vendor="0x1a03", device="0x2000"):
    self.lspci.append(f"0000:f0:00.0 VGA compatible controller [0300]: Test display [{vendor.removeprefix('0x')}:{device.removeprefix('0x')}]")

  def add_block(self, name, capacity_gb):
    self.blockdevices.append({
      "name": name, "pkname": None, "size": capacity_gb * 1_000_000_000,
      "type": "disk", "model": "Test NVMe", "serial": f"SERIAL-{name}", "mountpoint": None,
    })

  def add_network(self, name="eth0", vendor=None, device=None):
    self.lspci.append(f"0000:e0:00.0 Ethernet controller [0200]: Test NIC [{vendor.removeprefix('0x')}:{device.removeprefix('0x')}]" if vendor and device else "0000:e0:00.0 Ethernet controller [0200]: Test NIC")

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
    if argv == ["lsusb", "-v", "-d", "1d6b:0106"]:
      return self.lsusb_output
    if argv == ["dmidecode", "-s", "baseboard-product-name"]:
      return self.board
    if argv == ["lshw", "-json"]:
      return json.dumps(self.lshw)
    if argv == ["lspci", "-D", "-nn"]:
      return "\n".join(self.lspci) + ("\n" if self.lspci else "")
    if argv[0] == "lsblk":
      return json.dumps({"blockdevices": self.blockdevices + [self.root_partition]})
    return None

  def detect(self):
    return hardware.detect(self.procfs, self.factory, DATABASE, self.command, board_file=self.root / "missing-board")


  def test_turing_display_detected(self):
    self.fixture.lsusb_output = "idVendor 1d6b\nidProduct 0106\niSerial 20080411\n"
    inventory = self.fixture.detect()
    self.assertEqual(inventory["status"]["display"], "known")
    self.assertTrue(inventory["policy"]["has_display"])
    self.assertIn("TINYBOX_HAS_DISPLAY=1\n", hardware.render_env(inventory))

  def test_turing_display_accepts_non_legacy_serial(self):
    self.fixture.lsusb_output = "idVendor 1d6b\nidProduct 0106\niSerial OTHER\n"
    inventory = self.fixture.detect()
    self.assertEqual(inventory["status"]["display"], "known")
    self.assertTrue(inventory["policy"]["has_display"])
    self.assertIn("TINYBOX_HAS_DISPLAY=1\n", hardware.render_env(inventory))

  def test_no_turing_display_is_absent(self):
    inventory = self.fixture.detect()
    self.assertEqual(inventory["status"]["display"], "none")
    self.assertFalse(inventory["policy"]["has_display"])
    self.assertIn("TINYBOX_HAS_DISPLAY=0\n", hardware.render_env(inventory))

  def test_lsusb_failure_is_unknown(self):
    with mock.patch.object(hardware.shutil, "which", return_value=None):
      inventory = self.fixture.detect()
    self.assertEqual(inventory["status"]["display"], "unknown")
    self.assertIn("TINYBOX_HAS_DISPLAY=unknown\n", hardware.render_env(inventory))

class HardwareTest(unittest.TestCase):
  def setUp(self):
    self.fixture = Fixture()
    self.addCleanup(lambda: self.fixture.close())

  def test_g5_r9700_and_16x1_storage(self):
    for index in range(4):
      self.fixture.add_gpu(index + 1)
    self.fixture.add_display()
    for index in range(16):
      self.fixture.add_block(f"nvme{index}n1", 1000)
    self.fixture.set_memory([(32, "DDR5")] * 6)
    self.fixture.add_network(vendor="0x15b3", device="0x1021")
    self.fixture.set_factory({"psu_watts": 3400, "case": "tall", "ocp_nic_present": True, "storage_sku": "16x1"})
    inventory = self.fixture.detect()
    self.assertEqual(inventory["platform"], "g5")
    self.assertEqual(inventory["sources"]["platform"], "observed")
    self.assertEqual(inventory["memory"]["capacity_gb"], 192)
    self.assertEqual(inventory["memory"]["dimm_count"], 6)
    self.assertEqual(inventory["memory"]["type"], "DDR5")
    self.assertEqual(inventory["gpus"]["model"], "r9700")
    self.assertEqual(inventory["gpus"]["count"], 4)
    self.assertEqual(len(inventory["display_controllers"]), 1)
    self.assertEqual(inventory["storage"]["data_drive_count"], 16)
    self.assertEqual(inventory["policy"]["raid_profile"], "16x1")
    self.assertEqual(inventory["policy"]["gpu_stack"], "rocm")
    self.assertTrue(inventory["ocp_nic_present"])
    self.assertEqual(inventory["sources"]["ocp_nic_present"], "factory-declared")
    self.assertEqual(inventory["psu_watts"], 3400)
    self.assertEqual(inventory["case"], "tall")
    self.assertEqual(inventory["detection_status"], "known")

  def test_factory_declared_g4_9070xt_and_4x4_storage(self):
    self.fixture.close()
    self.fixture = Fixture("UNMAPPED-G4-BOARD")
    for index in range(4):
      self.fixture.add_gpu(index + 1, device="0x7550")
    for index in range(4):
      self.fixture.add_block(f"nvme{index}n1", 4000)
    self.fixture.set_memory([(64, "DDR4")] * 2)
    self.fixture.set_factory({"platform": "g4", "psu_watts": 1700, "case": "standard"})
    inventory = self.fixture.detect()
    self.assertEqual(inventory["platform"], "g4")
    self.assertEqual(inventory["sources"]["platform"], "factory-declared")
    self.assertEqual(inventory["gpus"]["model"], "9070xt")
    self.assertEqual(inventory["memory"]["type"], "DDR4")
    self.assertEqual(inventory["policy"]["raid_profile"], "4x4")
    self.assertFalse(inventory["ocp_nic_present"])
    self.assertEqual(inventory["status"]["ocp_nic_present"], "none")

  def test_gpu_less_configuration(self):
    self.fixture.set_memory([(16, "DDR5")] * 2)
    self.fixture.set_factory({"psu_watts": 1700, "case": "standard"})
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
    self.assertIsNone(inventory["psu_watts"])
    self.assertEqual(inventory["status"]["psu_watts"], "unknown")
    self.assertTrue(inventory["warnings"])

  def test_unknown_boot_device_disables_raid_policy(self):
    self.fixture.root_partition["pkname"] = "missing"
    self.fixture.add_block("nvme0n1", 1000)
    self.fixture.set_memory([(32, "DDR5")])
    inventory = self.fixture.detect()
    self.assertEqual(inventory["storage"]["status"], "unknown")
    self.assertIsNone(inventory["storage"]["data_drive_count"])
    self.assertEqual(inventory["policy"]["raid_profile"], "unknown")

  def test_observed_ocp_absence_wins_over_factory_declaration(self):
    self.fixture.set_factory({"ocp_nic_present": True})
    self.fixture.set_memory([(32, "DDR5")])
    inventory = self.fixture.detect()
    self.assertFalse(inventory["ocp_nic_present"])
    self.assertEqual(inventory["sources"]["ocp_nic_present"], "observed")

  def test_unreadable_block_size_keeps_count_unknown(self):
    self.fixture.add_block("nvme0n1", 1000)
    self.fixture.blockdevices[0]["size"] = "unreadable"
    self.fixture.set_memory([(32, "DDR5")])
    inventory = self.fixture.detect()
    self.assertEqual(inventory["storage"]["status"], "unknown")
    self.assertIsNone(inventory["storage"]["data_drive_count"])
    self.assertEqual(inventory["policy"]["raid_profile"], "unknown")

  def test_unreadable_physical_nic_does_not_imply_ocp_absence(self):
    self.fixture.lspci.append("0000:ef:00.0 Ethernet controller [0200]: Test NIC")
    self.fixture.set_memory([(32, "DDR5")])
    inventory = self.fixture.detect()
    self.assertEqual(inventory["network"]["status"], "unknown")
    self.assertIsNone(inventory["ocp_nic_present"])
    self.assertEqual(inventory["status"]["ocp_nic_present"], "unknown")

  def test_outputs_are_shell_safe_and_atomically_replaced(self):
    self.fixture.set_memory([(32, "DDR5")])
    inventory = self.fixture.detect()
    output = self.fixture.root / "output"
    output.mkdir()
    (output / "hardware.json").write_text("stale")
    (output / "machine.env").write_text("stale")
    hardware.write_outputs(output, inventory)
    self.assertEqual(json.loads((output / "hardware.json").read_text())["schema_version"], 1)
    for line in (output / "machine.env").read_text().splitlines():
      key, value = line.split("=", 1)
      self.assertTrue(key.startswith("TINYBOX_"))
      self.assertEqual(len(shlex.split(value)), 1)
    self.assertEqual([path.name for path in output.iterdir()], ["hardware.json", "machine.env"])


if __name__ == "__main__":
  unittest.main()
