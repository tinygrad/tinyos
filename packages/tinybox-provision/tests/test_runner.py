import json
import os
import fcntl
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
    self.lock = self.root / "provision.lock"
    self.quick_report = self.root / "quick.json"
    self.stress_report = self.root / "stress.json"
    self.runner = FakeRunner()
    self.bmc_runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "success", ""))
    self.notify = mock.Mock(return_value=True)
    self.host_keys = mock.Mock(return_value="generated")
    self.quick = mock.Mock(return_value={"status": "pass"})
    self.stress = mock.Mock(return_value={"status": "pass"})
    upload_environment = mock.patch.dict(os.environ, {"TINYBOX_LOG_URL": "off"})
    upload_environment.start()
    self.addCleanup(upload_environment.stop)

  def arguments(self):
    return dict(
      inventory_path=self.inventory, credentials_path=self.credentials,
      fstab_path=self.fstab, mountpoint_path=self.mountpoint,
      runner=self.runner, bmc_runner=self.bmc_runner, notify=self.notify, state_path=self.state,
      quick_report_path=self.quick_report, stress_report_path=self.stress_report,
      quick_validation=self.quick, sustained_validation=self.stress, host_keys=self.host_keys,
      stress_duration=0.1, stress_interval=0.01, lock_path=self.lock, validation_progress=None,
    )

  def write_inventory(self, value):
    self.inventory.write_text(json.dumps(value))

  def test_full_run_orders_raid_validation_bmc_and_completion(self):
    self.write_inventory(inventory("none"))
    events = []
    self.host_keys.side_effect = lambda: events.append("ssh-host-keys") or "generated"
    self.quick.side_effect = lambda *args, **kwargs: events.append("quick") or {"status": "pass"}
    self.stress.side_effect = lambda *args, **kwargs: events.append("stress") or {"status": "pass"}
    self.bmc_runner.side_effect = lambda *args, **kwargs: events.append("bmc") or subprocess.CompletedProcess([], 0, "success", "")
    self.notify.side_effect = lambda *args: events.append("notify") or True
    with (
      mock.patch("tinybox_provision.runner.execute_raid", side_effect=lambda *args: events.append("raid") or "not required"),
      mock.patch("tinybox_provision.bmc.derive_password", return_value="test-secret"),
      mock.patch("tinybox_provision.runner.upload_provisioning_logs") as upload,
    ):
      first = run_provision(**self.arguments())
      second = run_provision(**self.arguments())
    self.assertEqual(events, ["ssh-host-keys", "raid", "quick", "stress", "bmc", "notify"])
    self.assertEqual(first["status"], "complete")
    self.assertTrue(first["completion_displayed"])
    self.assertEqual(first["operations"]["ssh-host-keys"]["result"], "generated")
    self.assertEqual(first["operations"]["quick-validation"]["status"], "pass")
    self.assertEqual(first["operations"]["sustained-stress"]["status"], "pass")
    self.assertTrue(self.quick_report.exists())
    self.assertTrue(self.stress_report.exists())
    first_password = self.credentials.read_text()
    self.assertTrue(self.state.exists())
    self.assertEqual(self.stress.call_args.kwargs["duration"], 0.1)
    self.assertIsNone(self.quick.call_args.args[1])

    self.assertEqual(second, {"status": "already complete", "completion_displayed": False})
    self.assertEqual(self.credentials.read_text(), first_password)
    self.assertEqual(self.bmc_runner.call_count, 1)
    self.assertEqual(self.quick.call_count, 1)
    self.assertEqual(self.stress.call_count, 1)
    self.host_keys.assert_called_once_with()
    upload.assert_called_once_with()

  def test_unknown_platform_skips_without_mutation(self):
    value = inventory("none")
    value["status"]["platform"] = "unknown"
    self.write_inventory(value)
    with mock.patch("tinybox_provision.runner.ensure_credentials") as credentials:
      summary = run_provision(**self.arguments())
    self.assertEqual(summary, {"status": "unsupported", "platform": "unknown"})
    credentials.assert_not_called()
    self.quick.assert_not_called()
    self.stress.assert_not_called()
    self.assertEqual(self.runner.calls, [])
    self.assertFalse(self.credentials.exists())

  def test_missing_inventory_fails_before_mutation(self):
    with self.assertRaisesRegex(ProvisionError, "hardware inventory"):
      run_provision(**self.arguments())
    self.assertFalse(self.credentials.exists())
    self.quick.assert_not_called()

  def test_raid_validation_failure_happens_before_validation_and_bmc(self):
    value = inventory("4x4")
    value["storage"]["devices"][0]["serial"] = "EXPECTED"
    self.write_inventory(value)
    self.runner = FakeRunner(blank_entries(value))
    self.runner.entries[1]["serial"] = "ACTUAL"
    with mock.patch("tinybox_provision.runner.ensure_credentials") as credentials:
      with self.assertRaisesRegex(ProvisionError, "identity changed"):
        run_provision(**self.arguments())
    credentials.assert_not_called()
    self.quick.assert_not_called()
    self.stress.assert_not_called()

  def test_quick_failure_prevents_stress_and_bmc_mutation(self):
    self.write_inventory(inventory("none"))
    self.quick.return_value = {"status": "fail", "components": {"cpu": {"status": "fail"}}}
    with mock.patch("tinybox_provision.runner.ensure_credentials") as credentials:
      with self.assertRaisesRegex(ProvisionError, "quick validation failed"):
        run_provision(**self.arguments())
    self.stress.assert_not_called()
    credentials.assert_not_called()
    self.bmc_runner.assert_not_called()
    self.assertFalse(self.state.exists())
    self.assertEqual(json.loads(self.quick_report.read_text())["status"], "fail")

  def test_stress_failure_prevents_bmc_mutation_and_completion(self):
    self.write_inventory(inventory("none"))
    self.stress.return_value = {"status": "fail", "components": {"gpus": {"status": "fail"}}}
    with mock.patch("tinybox_provision.runner.ensure_credentials") as credentials:
      with self.assertRaisesRegex(ProvisionError, "sustained stress failed"):
        run_provision(**self.arguments())
    self.quick.assert_called_once()
    credentials.assert_not_called()
    self.bmc_runner.assert_not_called()
    self.assertFalse(self.credentials.exists())
    self.assertFalse(self.state.exists())
    self.assertEqual(json.loads(self.stress_report.read_text())["status"], "fail")

  def test_new_credentials_are_removed_when_ipmi_apply_fails(self):
    self.write_inventory(inventory("none"))
    self.bmc_runner.return_value = subprocess.CompletedProcess([], 1, "", "access denied")
    with (
      mock.patch("tinybox_provision.bmc.derive_password", return_value="test-secret"),
      mock.patch("tinybox_provision.runner.upload_provisioning_logs") as upload,
    ):
      with self.assertRaises(ProvisionError):
        run_provision(**self.arguments())
    self.quick.assert_called_once()
    self.stress.assert_called_once()
    self.assertFalse(self.credentials.exists())
    self.assertFalse(self.state.exists())
    upload.assert_called_once_with()

  def test_concurrent_invocation_skips_without_mutation(self):
    with self.lock.open("a+") as lock:
      fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
      summary = run_provision(**self.arguments())
    self.assertEqual(summary, {"status": "already running", "completion_displayed": False})
    self.quick.assert_not_called()
    self.stress.assert_not_called()
    self.bmc_runner.assert_not_called()
    self.assertFalse(self.credentials.exists())

  def test_internal_io_error_is_not_misreported_as_lock_failure(self):
    with mock.patch("tinybox_provision.runner._run_provision", side_effect=OSError("disk failed")):
      with self.assertRaisesRegex(OSError, "^disk failed$"):
        run_provision(**self.arguments())

  def test_raid_only_skips_validation_bmc_and_marker(self):
    self.write_inventory(inventory("none"))
    summary = run_provision(**self.arguments(), raid_only=True)
    self.assertEqual(summary["status"], "raid complete")
    self.assertEqual(summary["operations"]["raid"]["result"], "not required")
    self.quick.assert_not_called()
    self.stress.assert_not_called()
    self.bmc_runner.assert_not_called()
    self.assertFalse(self.credentials.exists())
    self.assertFalse(self.state.exists())
    self.host_keys.assert_not_called()

  def test_forced_raid_reruns_reconciliation_past_marker(self):
    self.write_inventory(inventory("none"))
    self.state.write_text("")
    summary = run_provision(**self.arguments(), raid_only=True, force=True)
    self.assertEqual(summary["status"], "raid complete")
    self.quick.assert_not_called()
    self.stress.assert_not_called()
    self.bmc_runner.assert_not_called()
    self.assertFalse(self.credentials.exists())

  def test_completion_marker_skips_without_reading_inventory(self):
    self.state.write_text("")
    summary = run_provision(**self.arguments())
    self.assertEqual(summary, {"status": "already complete", "completion_displayed": False})
    self.assertFalse(self.credentials.exists())
    self.quick.assert_not_called()
    self.stress.assert_not_called()
    self.host_keys.assert_not_called()

  def test_bare_cli_runs_provisioning(self):
    with mock.patch("tinybox_provision.cli.run_provision", return_value={"status": "complete"}) as run, mock.patch("builtins.print"):
      self.assertEqual(main([]), 0)
    run.assert_called_once_with()

  def test_force_raid_cli_passes_force(self):
    with mock.patch("tinybox_provision.cli.run_provision", return_value={"status": "raid complete"}) as run, mock.patch("builtins.print"):
      self.assertEqual(main(["raid", "--force"]), 0)
    run.assert_called_once_with(raid_only=True, force=True)

  def test_raid_cli_runs_only_raid(self):
    with mock.patch("tinybox_provision.cli.run_provision", return_value={"status": "raid complete"}) as run, mock.patch("builtins.print"):
      self.assertEqual(main(["raid"]), 0)
    run.assert_called_once_with(raid_only=True)


if __name__ == "__main__":
  unittest.main()
