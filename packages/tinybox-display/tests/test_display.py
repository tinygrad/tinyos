import json
import subprocess
import tempfile
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock

from tinybox_display.client import encode_command
from tinybox_display.bmc import bmc_ip, read_bmc_password
from tinybox_display.service import PagedText, SleepScreen, StatusScreen, WelcomeScreen, display_enabled, downsample, parse_command, wrap_display_lines
from tinybox_display.stats import InventoryGPUStats, Stats


class ClientTests(unittest.TestCase):
  def test_command_encoding_and_parsing(self):
    self.assertEqual(encode_command("text", "one", "two"), b"text,one,two\n")
    self.assertEqual(parse_command(b"text,one,two\n"), ("text", ["one", "two"]))
    self.assertEqual(parse_command(b"status\n"), ("status", []))

  def test_invalid_commands_are_rejected(self):
    with self.assertRaises(ValueError): encode_command("menu", "legacy")
    with self.assertRaises(ValueError): parse_command(b"text\n")
    with self.assertRaises(ValueError): parse_command(b"status,extra\n")


class StatsTests(unittest.TestCase):
  def setUp(self):
    self.temporary = tempfile.TemporaryDirectory()
    self.addCleanup(self.temporary.cleanup)
    self.root = Path(self.temporary.name)
    self.inventory = self.root / "hardware.json"

  def write_inventory(self, gpus):
    self.inventory.write_text(json.dumps({"gpus": gpus, "policy": {"has_display": True}}))

  def test_inventory_gpu_count_without_fake_zero_telemetry(self):
    self.write_inventory({"count": 4, "model": "r9700", "status": "known"})
    stats = InventoryGPUStats(self.inventory)
    self.assertEqual(stats.get_gpu_count(), 4)
    self.assertEqual(stats.get_gpu_utilizations(), [None] * 4)
    self.assertIn("4x r9700", stats.label())
    self.assertIn("unavailable", stats.label())

  def test_bad_inventory_is_unknown(self):
    self.inventory.write_text("not json")
    stats = InventoryGPUStats(self.inventory)
    self.assertEqual(stats.get_gpu_count(), 0)
    self.assertEqual(stats.status, "unknown")
    self.assertFalse(display_enabled(self.inventory))

  def test_display_policy_requires_true(self):
    self.write_inventory({"count": 0, "status": "none"})
    self.assertTrue(display_enabled(self.inventory))
    self.inventory.write_text(json.dumps({"policy": {"has_display": "unknown"}}))
    self.assertFalse(display_enabled(self.inventory))

  def test_cpu_energy_counter_rollover_is_not_power(self):
    energy = self.root / "energy_uj"
    energy.write_text("1000000\n")
    counters = namedtuple("Counters", "read_bytes write_bytes")(0, 0)
    with mock.patch("tinybox_display.stats.psutil.disk_io_counters", return_value=counters):
      stats = Stats(self.inventory, energy)
    energy.write_text("10\n")
    with mock.patch("tinybox_display.stats.time.monotonic", return_value=stats.last_energy_time + 1):
      self.assertIsNone(stats.get_cpu_power_draw())

  def test_disk_rates_use_system_counters(self):
    counters = namedtuple("Counters", "read_bytes write_bytes")
    energy = self.root / "missing-energy"
    with mock.patch("tinybox_display.stats.psutil.disk_io_counters", side_effect=[counters(0, 0), counters(2_000_000, 4_000_000)]):
      stats = Stats(self.inventory, energy)
      with mock.patch("tinybox_display.stats.time.monotonic", return_value=stats.last_disk_time + 2):
        self.assertEqual(stats.get_disk_io_per_second(), (1, 2))


class BMCTests(unittest.TestCase):
  def test_display_reads_provisioned_credentials(self):
    with tempfile.TemporaryDirectory() as directory:
      path = Path(directory) / "bmc_password"
      path.write_text("BMC_PASSWORD='generated-secret'\n")
      self.assertEqual(read_bmc_password(path), "generated-secret")
      with mock.patch("tinybox_display.service.bmc_ip", return_value="192.0.2.10"), mock.patch("tinybox_display.service.local_ip", return_value="192.0.2.20"):
        screen = SleepScreen(path)
      self.assertEqual(screen.bmc_password.text, "BMC PW: generated-secret")
      self.assertEqual(screen.bmc_ip.text, "BMC: 192.0.2.10")
      self.assertEqual(screen.ip.text, "IP: 192.0.2.20")
  def test_welcome_screen_shows_docs_and_provisioned_bmc_credentials(self):
    with tempfile.TemporaryDirectory() as directory:
      path = Path(directory) / "bmc_password"
      path.write_text("BMC_PASSWORD='generated-secret'\n")
      with mock.patch("tinybox_display.service.bmc_ip", return_value="192.0.2.10"):
        screen = WelcomeScreen(path)
    self.assertEqual(screen.bmc_password.text, "generated-secret")
    self.assertEqual(screen.bmc_ip.text, "192.0.2.10")
    self.assertEqual(screen.desc2.text, "BMC IP & Passwd")

  def test_display_ignores_missing_or_malformed_credentials(self):
    with tempfile.TemporaryDirectory() as directory:
      path = Path(directory) / "bmc_password"
      self.assertIsNone(read_bmc_password(path))
      path.write_text("not credentials\n")
      self.assertIsNone(read_bmc_password(path))

  def test_bmc_ip_is_read_only(self):
    result = subprocess.CompletedProcess([], 0, "IP Address              : 192.0.2.10\n", "")
    runner = mock.Mock(return_value=result)
    self.assertEqual(bmc_ip(runner), "192.0.2.10")
    runner.assert_called_once_with(["ipmitool", "lan", "print"], capture_output=True, text=True, check=False, timeout=3)


class LayoutTests(unittest.TestCase):
  def test_text_wraps_within_display_columns(self):
    wrapped = wrap_display_lines(["x" * 50, "short", ""])
    self.assertEqual(wrapped, ["x" * 24, "x" * 24, "x" * 2, "short", ""])
    self.assertTrue(all(len(line) <= 24 for line in wrapped))

  def test_long_text_rotates_through_complete_pages(self):
    clock = mock.Mock(return_value=100.0)
    with mock.patch("tinybox_display.service.Text", side_effect=lambda text, *args, **kwargs: mock.Mock(text=text)):
      screen = PagedText(["x" * 170], clock=clock)
      self.assertEqual(len(screen.pages), 2)
      screen.blit(mock.Mock())
      self.assertEqual(screen.screen.text, "\n".join(["x" * 24] * 7))
      clock.return_value = 103.1
      screen.blit(mock.Mock())
      self.assertEqual(screen.screen.text, "x" * 2)

  def test_downsample_averages_cpu_buckets(self):
    self.assertEqual(downsample([0, 100, 50, 50], 2), [50, 50])
    self.assertEqual(downsample([], 2), [0, 0])
  def test_unavailable_power_does_not_draw_empty_graph(self):
    screen = StatusScreen(1, 4)
    components = [
      *screen.gpu_bars, *screen.gpu_mem_bar_backgrounds, *screen.gpu_mem_bars,
      screen.vertical_separator, screen.horizontal_separator, *screen.cpu_bars,
      screen.power_draw_text, screen.disk_io_text,
    ]
    for component in components: component.blit = mock.Mock()
    screen.update([None], [None], [25], [None], None, (0, 0))
    with mock.patch.object(screen.line_graph, "blit") as graph:
      screen.blit(mock.Mock())
    graph.assert_not_called()
    self.assertEqual(screen.power_draw_text.text, "GPU N/A")


if __name__ == "__main__":
  unittest.main()
