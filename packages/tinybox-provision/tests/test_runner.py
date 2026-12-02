import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tinybox_provision.errors import ProvisionError
from tinybox_provision.runner import run_provision
from tinybox_provision.cli import main

from test_raid import FakeRunner, blank_entries, inventory


class RunnerTests(unittest.TestCase):
  def setUp(self):
    self.temporary = tempfile.TemporaryDirectory()
    self.addCleanup(self.temporary.cleanup)
    self.root = Path(self.temporary.name)
    self.inventory = self.root / "hardware.json"
    self.credentials = self.root / "bmc_password"
    self.state = self.root / "provision-complete"
    self.fstab = self.root / "fstab"
    self.mountpoint = self.root / "raid"

  def write_inventory(self, value):
    self.inventory.write_text(json.dumps(value))

  def test_full_run_is_idempotent_and_skips_when_complete(self):
    self.write_inventory(inventory("none"))
    runner = FakeRunner()
    bmc_runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "success", ""))
    notify = mock.Mock(return_value=True)
    arguments = dict(
      inventory_path=self.inventory, credentials_path=self.credentials,
      fstab_path=self.fstab, mountpoint_path=self.mountpoint,
      runner=runner, bmc_runner=bmc_runner, notify=notify, state_path=self.state,
    )
    first = run_provision(**arguments)
    self.assertEqual(first["status"], "complete")
    self.assertTrue(first["completion_displayed"])
    notify.assert_called_once_with()
    self.assertEqual(first["operations"]["raid"]["result"], "not required")
    first_password = self.credentials.read_text()
    self.assertTrue(self.state.exists())
    second = run_provision(**arguments)
    self.assertEqual(second, {"status": "already complete", "completion_displayed": False})
    self.assertEqual(self.credentials.read_text(), first_password)
    self.assertEqual(bmc_runner.call_count, 1)

  def test_unknown_platform_skips_without_mutation(self):
    value = inventory("none")
    value["status"]["platform"] = "unknown"
    self.write_inventory(value)
    runner = FakeRunner()
    with mock.patch("tinybox_provision.runner.ensure_credentials") as credentials:
      summary = run_provision(self.inventory, self.credentials, runner=runner)
    self.assertEqual(summary, {"status": "unsupported", "platform": "unknown"})
    credentials.assert_not_called()
    self.assertEqual(runner.calls, [])
    self.assertFalse(self.credentials.exists())

  def test_missing_inventory_fails_before_mutation(self):
    with self.assertRaisesRegex(ProvisionError, "hardware inventory"):
      run_provision(self.inventory, self.credentials)
    self.assertFalse(self.credentials.exists())

  def test_raid_validation_failure_happens_before_bmc_mutation(self):
    value = inventory("4x4")
    value["storage"]["devices"][0]["serial"] = "EXPECTED"
    self.write_inventory(value)
    runner = FakeRunner(blank_entries(value))
    runner.entries[1]["serial"] = "ACTUAL"
    with mock.patch("tinybox_provision.runner.ensure_credentials") as credentials:
      with self.assertRaisesRegex(ProvisionError, "identity changed"):
        run_provision(self.inventory, self.credentials, runner=runner, bmc_runner=mock.Mock())
    credentials.assert_not_called()



  def test_new_credentials_are_removed_when_ipmi_apply_fails(self):
    self.write_inventory(inventory("none"))
    runner = FakeRunner()
    bmc_runner = mock.Mock(return_value=subprocess.CompletedProcess([], 1, "", "access denied"))
    with self.assertRaises(ProvisionError):
      run_provision(self.inventory, self.credentials, runner=runner, bmc_runner=bmc_runner)
    self.assertFalse(self.credentials.exists())

  def test_completion_marker_skips_without_reading_inventory(self):
    self.state.write_text("")
    summary = run_provision(self.inventory, self.credentials, state_path=self.state)
    self.assertEqual(summary, {"status": "already complete", "completion_displayed": False})
    self.assertFalse(self.credentials.exists())

  def test_bare_cli_runs_provisioning(self):
    with mock.patch("tinybox_provision.cli.run_provision", return_value={"status": "complete"}) as run, mock.patch("builtins.print"):
      self.assertEqual(main([]), 0)
    run.assert_called_once_with()

if __name__ == "__main__":
  unittest.main()
