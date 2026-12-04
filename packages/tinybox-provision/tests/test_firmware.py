import subprocess
import unittest
from pathlib import Path
from unittest import mock

from tinybox_provision.errors import ProvisionError
from tinybox_provision.firmware import SUPPORTED_BOARD, update_firmware


def result(code, stdout=""):
  return subprocess.CompletedProcess([], code, stdout, "")


class FirmwareTests(unittest.TestCase):
  def setUp(self):
    self.inventory = {"platform": "g5", "motherboard": SUPPORTED_BOARD}

  def test_current_firmware_skips_restart(self):
    runner = mock.Mock(side_effect=[result(0, "bmc already up to date"), result(0, "bios already up to date")])
    summary = update_firmware(self.inventory, runner)
    self.assertEqual(summary, {"status": "complete", "firmware": {"bmc": "current", "bios": "current"}})
    self.assertEqual(runner.call_count, 2)

  def test_staged_bios_restarts_via_bmc(self):
    runner = mock.Mock(side_effect=[result(0, "bmc updated to 10.11.00"), result(75, "bios update staged"), result(0, "GracefulRestart requested")])
    summary = update_firmware(self.inventory, runner)
    self.assertEqual(summary["status"], "restart required")
    self.assertEqual(summary["firmware"], {"bmc": "updated", "bios": "staged"})
    self.assertIn("restart-via-bmc.sh", runner.call_args_list[2].args[0][1])

  def test_bios_failure_does_not_restart(self):
    runner = mock.Mock(side_effect=[result(0, "bmc updated"), result(2, "flash did not apply")])
    with self.assertRaisesRegex(ProvisionError, "flash did not apply"):
      update_firmware(self.inventory, runner)
    self.assertEqual(runner.call_count, 2)

  def test_restart_failure_is_fatal(self):
    runner = mock.Mock(side_effect=[result(0, "bmc updated"), result(75, "staged"), result(1, "reset failed")])
    with self.assertRaisesRegex(ProvisionError, "reset failed"):
      update_firmware(self.inventory, runner)

  def test_unsupported_board_fails_closed(self):
    runner = mock.Mock()
    self.inventory["motherboard"] = "OTHER"
    with self.assertRaisesRegex(ProvisionError, "no firmware policy"):
      update_firmware(self.inventory, runner)
    runner.assert_not_called()

  def test_scripts_use_only_pinned_local_images(self):
    root = Path(__file__).resolve().parents[1] / "src/tinybox_provision/firmware"
    for name in ("update-bmc.sh", "update-bios.sh"):
      content = (root / name).read_text()
      self.assertNotIn("download.asrock.com", content)
      self.assertIn("/usr/share/tinybox/firmware/", content)
      self.assertIn("no runtime download", content)


if __name__ == "__main__":
  unittest.main()
