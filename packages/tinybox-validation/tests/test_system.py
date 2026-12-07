import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tinybox_validation.errors import ValidationError
from tinybox_validation.system import (
  MEMORY_PATTERN_NAMES, _apply_memory_pattern, _pattern_digest, check_cpu_batch, validate_cpu, validate_drives, validate_disks, validate_raid,
  validate_memory, validate_pcie, _derived_pcie_expectations,
)


def drive_inventory():
  return {
    "storage": {
      "status": "known", "configuration_status": "known", "data_drive_count": 4,
      "devices": [{"name": f"nvme{i}n1", "role": "data"} for i in range(4)],
    },
    "policy": {"raid_profile": "4x4"},
  }


class FakeRunner:
  def __init__(self):
    self.calls = []
    self.warning = 0
    self.journal = ""
    self.state = "clean"
    self.active = 4
    self.array_path = "/dev/md0"

  def __call__(self, argv, **kwargs):
    self.calls.append(argv)
    output = ""
    if argv[0] == "findmnt":
      output = self.array_path
    elif argv[0] == "mdadm":
      output = f"""State : {self.state}
Active Devices : {self.active}
Working Devices : 4
Failed Devices : 0
""" + "\n".join(f"{i} 8 {i} 0 active sync /dev/nvme{i}n1" for i in range(4))
    elif argv[0] == "nvme":
      output = json.dumps({"critical_warning": self.warning})
    elif argv[0] == "journalctl":
      output = self.journal
    elif argv[0] == "blockdev":
      output = str(64 * 4096)
    return subprocess.CompletedProcess(argv, 0, output, "")


class CpuMemoryTests(unittest.TestCase):
  def test_checked_cpu_batches_and_worker_coverage(self):
    check_cpu_batch(3, size=16)
    result = validate_cpu(seconds=0.02, workers=2)
    self.assertEqual(result["status"], "pass")
    self.assertEqual(result["details"]["workers"], 2)
    self.assertEqual(len(result["details"]["checked_rounds"]), 2)

  def test_integer_checksum_failure_is_fatal(self):
    with mock.patch("builtins.sum", return_value=0):
      with self.assertRaisesRegex(ValidationError, "integer computation"):
        check_cpu_batch(1, size=4)

  def test_float_checksum_failure_is_fatal(self):
    with mock.patch("tinybox_validation.system.math.fsum", return_value=0):
      with self.assertRaisesRegex(ValidationError, "floating-point computation"):
        check_cpu_batch(1, size=4)

  def test_memory_uses_55_percent_and_four_patterns(self):
    with tempfile.TemporaryDirectory() as temporary:
      meminfo = Path(temporary) / "meminfo"
      meminfo.write_text("MemTotal: 2048 kB\nMemAvailable: 1024 kB\n")
      result = validate_memory(meminfo)
    self.assertEqual(result["details"]["bytes"], 573440)
    self.assertEqual(result["details"]["fraction"], 0.55)
    self.assertEqual(len(result["details"]["patterns"]), 4)

  def test_memory_chunking_covers_full_range(self):
    with tempfile.TemporaryDirectory() as temporary:
      meminfo = Path(temporary) / "meminfo"
      meminfo.write_text("MemTotal: 2048 kB\nMemAvailable: 1024 kB\n")
      with mock.patch("tinybox_validation.system.MEMORY_CHUNK_SIZE", 4096):
        result = validate_memory(meminfo)
    self.assertEqual(result["details"]["bytes"], 573440)
    self.assertEqual(result["details"]["chunk_size"], 4096)
    self.assertEqual(result["details"]["chunks"], 140)

  def test_memory_chunk_digests_are_reused(self):
    with tempfile.TemporaryDirectory() as temporary:
      meminfo = Path(temporary) / "meminfo"
      meminfo.write_text("MemTotal: 16384 kB\nMemAvailable: 8192 kB\n")
      with mock.patch("tinybox_validation.system.MEMORY_CHUNK_SIZE", 1024 * 1024):
        with mock.patch("tinybox_validation.system.MEMORY_WORKERS", 1):
          with mock.patch("tinybox_validation.system._pattern_digest", wraps=_pattern_digest) as pattern_digest:
            result = validate_memory(meminfo)
    self.assertEqual(result["details"]["chunks"], 5)
    self.assertEqual(pattern_digest.call_count, 8)

  def test_memory_can_validate_one_pattern_per_round(self):
    with tempfile.TemporaryDirectory() as temporary:
      meminfo = Path(temporary) / "meminfo"
      meminfo.write_text("MemTotal: 2048 kB\nMemAvailable: 1024 kB\n")
      for index, name in enumerate(MEMORY_PATTERN_NAMES):
        with self.subTest(pattern=name):
          result = validate_memory(meminfo, pattern_index=index)
          self.assertEqual(result["details"]["patterns"], [name])

  def test_memory_checksum_mismatch_is_fatal(self):
    with mock.patch("tinybox_validation.system._pattern_digest", return_value=b"incorrect"):
      with self.assertRaisesRegex(ValidationError, "memory checksum mismatch"):
        _apply_memory_pattern(bytearray(4096), b"\xff" * 512, "ones")

  def test_memory_allocation_cannot_exceed_sixty_percent(self):
    with self.assertRaisesRegex(ValidationError, "50-60%"):
      validate_memory(fraction=0.61)


class DriveTests(unittest.TestCase):
  def test_no_raid_is_not_applicable_without_commands(self):
    runner = mock.Mock()
    result = validate_drives({"policy": {"raid_profile": "none"}}, runner=runner)
    self.assertEqual(result["status"], "not-applicable")
    runner.assert_not_called()
  def test_raw_16x1_disks_are_checked_without_mdadm(self):
    value = {
      "storage": {
        "status": "known", "configuration_status": "known", "data_drive_count": 16,
        "devices": [{"name": f"nvme{i}n1", "role": "data"} for i in range(16)],
      },
      "policy": {"raid_profile": "16x1"},
    }
    runner = FakeRunner()
    result = validate_disks(value, runner=runner, read_bytes=4 * 4096, block_size=4096, random_reads=2)
    self.assertEqual(result["status"], "pass")
    self.assertEqual(len(result["details"]["reads"]), 16)
    self.assertFalse(any(call[0] == "mdadm" for call in runner.calls))
    self.assertEqual(len([call for call in runner.calls if call[0] == "nvme"]), 16)
    self.assertEqual(len([call for call in runner.calls if call[0] == "dd"]), 48)

  def test_raid_component_checks_array_and_reads_only_md0(self):
    runner = FakeRunner()
    result = validate_raid(drive_inventory(), runner=runner, read_bytes=4 * 4096, block_size=4096, random_reads=2)
    self.assertEqual(result["status"], "pass")
    self.assertEqual(list(result["details"]["reads"]), ["/dev/md0"])
    self.assertEqual(len([call for call in runner.calls if call[0] == "dd"]), 3)

  def test_sequential_read_rate_is_measured_without_a_performance_floor(self):
    runner = FakeRunner()
    clock = mock.Mock(side_effect=[100.0, 100.5])
    result = validate_raid(drive_inventory(), runner=runner, read_bytes=4 * 4096, block_size=4096, random_reads=2, clock=clock)
    read = result["details"]["reads"]["/dev/md0"]
    self.assertEqual(read["sequential_seconds"], 0.5)
    self.assertEqual(read["sequential_read_mb_s"], 0.033)

  def test_invalid_sequential_read_timing_is_rejected(self):
    runner = FakeRunner()
    clock = mock.Mock(side_effect=[100.0, 100.0])
    with self.assertRaisesRegex(ValidationError, "invalid sequential read timing"):
      validate_raid(drive_inventory(), runner=runner, read_bytes=4 * 4096, block_size=4096, random_reads=2, clock=clock)

  def test_kernel_assigned_md127_is_used_for_array_checks(self):
    for validator in (validate_raid, validate_drives):
      with self.subTest(validator=validator.__name__):
        runner = FakeRunner()
        runner.array_path = "/dev/md127"
        result = validator(drive_inventory(), runner=runner, read_bytes=4 * 4096, block_size=4096, random_reads=2)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["details"]["array"], "/dev/md127")
        self.assertIn("/dev/md127", result["details"]["reads"])
        self.assertIn(["mdadm", "--detail", "/dev/md127"], runner.calls)
        self.assertNotIn(["mdadm", "--detail", "/dev/md0"], runner.calls)

  def test_16x1_raid_component_is_not_applicable_without_commands(self):
    value = {"policy": {"raid_profile": "16x1"}, "storage": {"status": "known", "configuration_status": "known", "data_drive_count": 16, "devices": [{"name": f"nvme{i}n1", "role": "data"} for i in range(16)]}}
    runner = FakeRunner()
    result = validate_raid(value, runner=runner)
    self.assertEqual(result["status"], "not-applicable")
    self.assertEqual(runner.calls, [])


  def test_array_and_every_member_get_direct_sequential_and_random_reads(self):
    runner = FakeRunner()
    result = validate_drives(drive_inventory(), runner=runner, read_bytes=4 * 4096, block_size=4096, random_reads=2)
    self.assertEqual(result["status"], "pass")
    self.assertEqual(len(result["details"]["reads"]), 5)
    self.assertEqual(result["details"]["reads"]["/dev/md0"]["sequential_bytes"], 4 * 4096)
    reads = [call for call in runner.calls if call[0] == "dd"]
    self.assertEqual(len(reads), 15)
    for call in reads:
      self.assertIn("of=/dev/null", call)
      self.assertIn("iflag=direct,fullblock", call)
      self.assertFalse(any(item.startswith("of=/dev/nvme") or item == "of=/dev/md0" for item in call))

  def test_degraded_array_fails_before_reads(self):
    runner = FakeRunner()
    runner.state = "clean, degraded"
    with self.assertRaisesRegex(ValidationError, "unhealthy"):
      validate_drives(drive_inventory(), runner=runner)
    self.assertFalse(any(call[0] == "dd" for call in runner.calls))

  def test_nvme_critical_warning_fails_before_reads(self):
    runner = FakeRunner()
    runner.warning = 1
    with self.assertRaisesRegex(ValidationError, "critical warning"):
      validate_drives(drive_inventory(), runner=runner)
    self.assertFalse(any(call[0] == "dd" for call in runner.calls))

  def test_kernel_io_errors_fail_before_reads(self):
    runner = FakeRunner()
    runner.journal = "nvme nvme0: I/O error on namespace 1"
    with self.assertRaisesRegex(ValidationError, "kernel I/O errors"):
      validate_drives(drive_inventory(), runner=runner)
    self.assertFalse(any(call[0] == "dd" for call in runner.calls))


class PcieTests(unittest.TestCase):
  def setUp(self):
    self.temporary = tempfile.TemporaryDirectory()
    self.addCleanup(self.temporary.cleanup)
    self.root = Path(self.temporary.name)
    self.address = "0000:01:00.0"
    self.device = self.root / self.address
    self.device.mkdir()
    (self.device / "current_link_width").write_text("16\n")
    (self.device / "current_link_speed").write_text("32.0 GT/s PCIe\n")
    (self.device / "aer_dev_correctable").write_text("RxErr 0\nBadTLP 0\n")
    self.inventory = {"gpus": {"status": "known", "count": 1, "devices": [{"address": self.address}]}}
    self.expectations = {"devices": {self.address: {"width": 16, "speed_gt_s": 32}}}

  def test_g5_four_gpu_policy_is_x16_pcie5(self):
    value = {
      "status": {"platform": "known"}, "platform": "g5",
      "gpus": {"status": "known", "model": "r9700", "count": 4, "devices": [{"address": f"0000:{i:02x}:00.0"} for i in range(1, 5)]},
    }
    expected = _derived_pcie_expectations(value)
    self.assertEqual(len(expected), 4)
    self.assertTrue(all(item == {"width": 16, "speed_gt_s": 32} for item in expected.values()))

  def test_g4_six_gpu_and_g5_fourteen_gpu_policies(self):
    def inventory(platform, model, count):
      return {
        "status": {"platform": "known"}, "platform": platform,
        "gpus": {"status": "known", "model": model, "count": count, "devices": [{"address": f"0000:{i:02x}:00.0"} for i in range(1, count + 1)]},
      }
    g4 = _derived_pcie_expectations(inventory("g4", "9070xt", 6))
    self.assertTrue(all(item == {"width": 16, "speed_gt_s": 16} for item in g4.values()))
    g5 = _derived_pcie_expectations(inventory("g5", "r9700", 14))
    self.assertTrue(all(item == {"width": 8, "speed_gt_s": 32} for item in g5.values()))

  def test_gpu_less_policy_checks_aer_without_link_expectations(self):
    value = {"status": {"platform": "known"}, "platform": "g5", "gpus": {"status": "none", "count": 0}}
    result = validate_pcie(value, sysfs=self.root)
    self.assertEqual(result["status"], "pass")
    self.assertEqual(result["details"]["links"], {})
    self.assertEqual(result["details"]["expectation_source"], "platform-policy")

  def test_derived_policy_rejects_unknown_platform_and_configuration(self):
    with self.assertRaisesRegex(ValidationError, "known platform"):
      _derived_pcie_expectations({"status": {"platform": "unknown"}})
    value = {
      "status": {"platform": "known"}, "platform": "g4",
      "gpus": {"status": "known", "model": "r9700", "count": 14, "devices": []},
    }
    with self.assertRaisesRegex(ValidationError, "only supported on G5"):
      _derived_pcie_expectations(value)

  def test_matching_link_and_zero_aer_counters_pass(self):
    result = validate_pcie(self.inventory, self.expectations, self.root)
    self.assertEqual(result["status"], "pass")
    self.assertEqual(result["details"]["links"][self.address]["width"], 16)
    self.assertEqual(result["details"]["aer_counters"][self.address]["aer_dev_correctable"], 0)

  def test_gpu_internal_link_does_not_hide_slower_host_uplink(self):
    address = "0000:03:00.0"
    upstream = self.root / "pci0000:00/0000:00:01.1/0000:01:00.0"
    device = upstream / "0000:02:00.0" / address
    device.mkdir(parents=True)
    (upstream / "current_link_width").write_text("16\n")
    (upstream / "current_link_speed").write_text("16.0 GT/s PCIe\n")
    (device / "current_link_width").write_text("16\n")
    (device / "current_link_speed").write_text("32.0 GT/s PCIe\n")
    (device / "aer_dev_correctable").write_text("RxErr 0\nBadTLP 0\n")
    (self.root / address).symlink_to(device, target_is_directory=True)
    inventory = {"gpus": {"status": "known", "count": 1, "devices": [{"address": address}]}}
    expectations = {"devices": {address: {"width": 16, "speed_gt_s": 16}}}
    result = validate_pcie(inventory, expectations, self.root)
    self.assertEqual(result["details"]["links"][address]["speed_gt_s"], 16)
    self.assertEqual(result["details"]["links"][address]["host_address"], "0000:01:00.0")

  def test_link_mismatch_is_fatal(self):
    (self.device / "current_link_width").write_text("8\n")
    with self.assertRaisesRegex(ValidationError, "link mismatch"):
      validate_pcie(self.inventory, self.expectations, self.root)

  def test_preexisting_aer_error_is_fatal(self):
    (self.device / "aer_dev_correctable").write_text("RxErr 1\nBadTLP 0\n")
    with self.assertRaisesRegex(ValidationError, "nonzero PCIe AER"):
      validate_pcie(self.inventory, self.expectations, self.root)

  def test_missing_aer_counters_are_not_a_pass(self):
    (self.device / "aer_dev_correctable").unlink()
    with self.assertRaisesRegex(ValidationError, "unavailable"):
      validate_pcie(self.inventory, self.expectations, self.root)

  def test_every_gpu_requires_an_explicit_expectation(self):
    with self.assertRaisesRegex(ValidationError, "missing expected PCIe"):
      validate_pcie(self.inventory, {"devices": {"0000:02:00.0": {"width": 16, "speed_gt_s": 32}}}, self.root)


if __name__ == "__main__":
  unittest.main()
