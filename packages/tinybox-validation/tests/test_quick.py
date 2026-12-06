import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tinybox_validation.cli import main
from tinybox_validation.errors import ValidationError
from tinybox_validation.quick import COMPONENTS, atomic_json, run_quick_validation
from tinybox_validation.system import not_applicable, passed


class QuickTests(unittest.TestCase):
  def setUp(self):
    self.inventory = {"status": {"platform": "known"}}
    self.checks = {name: mock.Mock(return_value=passed(component=name)) for name in COMPONENTS}

  def test_all_components_run_in_order(self):
    self.checks["disks"].return_value = not_applicable("no data disks")
    self.checks["raid"].return_value = not_applicable("no RAID")
    self.checks["gpus"].return_value = not_applicable("no GPUs")
    report = run_quick_validation(self.inventory, {}, checks=self.checks)
    self.assertEqual(report["status"], "pass")
    self.assertEqual(tuple(report["components"]), COMPONENTS)
    self.assertIn("ended_at", report)
    for check in self.checks.values():
      check.assert_called_once_with()

  def test_first_failure_stops_later_checks(self):
    self.checks["memory"].side_effect = ValidationError("checksum mismatch")
    report = run_quick_validation(self.inventory, {}, checks=self.checks)
    self.assertEqual(report["status"], "fail")
    self.assertEqual(tuple(report["components"]), ("cpu", "memory"))
    self.assertEqual(report["components"]["memory"]["reason"], "checksum mismatch")
    for name in ("disks", "raid", "gpus", "pcie"):
      self.checks[name].assert_not_called()

  def test_unknown_platform_fails_before_workloads(self):
    self.inventory["status"]["platform"] = "unknown"
    report = run_quick_validation(self.inventory, {}, checks=self.checks)
    self.assertEqual(report["status"], "fail")
    self.assertEqual(tuple(report["components"]), ("inventory",))
    for check in self.checks.values():
      check.assert_not_called()

  def test_independent_component_does_not_require_platform(self):
    report = run_quick_validation(None, None, checks=self.checks, selected=("cpu",), require_platform=False)
    self.assertEqual(report["status"], "pass")
    self.assertEqual(tuple(report["components"]), ("cpu",))

  def test_atomic_report_is_valid_json(self):
    with tempfile.TemporaryDirectory() as temporary:
      path = Path(temporary) / "reports" / "quick.json"
      atomic_json(path, {"status": "pass"})
      self.assertEqual(json.loads(path.read_text()), {"status": "pass"})

  def test_cli_returns_nonzero_and_writes_input_failure(self):
    with tempfile.TemporaryDirectory() as temporary:
      root = Path(temporary)
      with mock.patch("builtins.print"):
        result = main(["disks", "--inventory", str(root / "missing"), "--report", str(root / "report.json")])
      report = json.loads((root / "report.json").read_text())
    self.assertEqual(result, 1)
    self.assertEqual(report["status"], "fail")
    self.assertEqual(report["components"]["input"]["status"], "fail")

  def test_quick_cli_uses_platform_policy_without_expectations_file(self):
    report = {"status": "pass", "components": {}}
    with tempfile.TemporaryDirectory() as temporary:
      root = Path(temporary)
      inventory = root / "hardware.json"
      inventory.write_text(json.dumps({"status": {"platform": "known"}}))
      with mock.patch("tinybox_validation.cli.run_quick_validation", return_value=report) as run, mock.patch("builtins.print"):
        self.assertEqual(main(["quick", "--inventory", str(inventory), "--report", str(root / "report.json")]), 0)
    self.assertEqual(run.call_args.args[0], {"status": {"platform": "known"}})
    self.assertNotIn("expectations", run.call_args.kwargs)

  def test_default_cli_runs_quick_then_stress(self):
    quick = {"status": "pass", "started_at": "start", "ended_at": "quick-end", "components": {}}
    stress = {"status": "pass", "started_at": "quick-end", "ended_at": "stress-end", "components": {}}
    with tempfile.TemporaryDirectory() as temporary:
      root = Path(temporary)
      inventory = root / "hardware.json"
      inventory.write_text(json.dumps({"status": {"platform": "known"}}))
      arguments = ["--inventory", str(inventory), "--report", str(root / "all.json"), "--quick-report", str(root / "quick.json"), "--stress-report", str(root / "stress.json")]
      with mock.patch("tinybox_validation.cli.run_quick_validation", return_value=quick) as run_quick, mock.patch("tinybox_validation.cli.run_sustained_validation", return_value=stress) as run_stress, mock.patch("builtins.print"):
        self.assertEqual(main(arguments), 0)
      report = json.loads((root / "all.json").read_text())
      self.assertEqual(report["stage"], "validation")
      self.assertEqual(report["status"], "pass")
      self.assertEqual(report["quick"], quick)
      self.assertEqual(report["stress"], stress)
      self.assertTrue((root / "quick.json").exists())
      self.assertTrue((root / "stress.json").exists())
    run_quick.assert_called_once()
    run_stress.assert_called_once()

  def test_default_cli_stops_when_quick_fails(self):
    quick = {"status": "fail", "started_at": "start", "ended_at": "quick-end", "components": {}}
    with tempfile.TemporaryDirectory() as temporary:
      root = Path(temporary)
      inventory = root / "hardware.json"
      inventory.write_text(json.dumps({"status": {"platform": "known"}}))
      with mock.patch("tinybox_validation.cli.run_quick_validation", return_value=quick), mock.patch("tinybox_validation.cli.run_sustained_validation") as run_stress, mock.patch("builtins.print"):
        status = main(["--inventory", str(inventory), "--report", str(root / "all.json"), "--quick-report", str(root / "quick.json"), "--stress-report", str(root / "stress.json")])
      self.assertEqual(status, 1)
      run_stress.assert_not_called()
      report = json.loads((root / "all.json").read_text())
    self.assertEqual(report["status"], "fail")
    self.assertIsNone(report["stress"])

  def test_default_quick_uses_an_isolated_gpu_process(self):
    with (
      mock.patch("tinybox_validation.quick.validate_cpu", return_value=passed()),
      mock.patch("tinybox_validation.quick.validate_memory", return_value=passed()),
      mock.patch("tinybox_validation.quick.validate_disks", return_value=not_applicable("no disks")),
      mock.patch("tinybox_validation.quick.validate_raid", return_value=not_applicable("no RAID")),
      mock.patch("tinybox_validation.quick.validate_gpus_isolated", return_value=not_applicable("no GPUs")) as gpu,
      mock.patch("tinybox_validation.quick.validate_pcie", return_value=passed()),
    ):
      report = run_quick_validation(self.inventory)
    self.assertEqual(report["status"], "pass")
    gpu.assert_called_once_with(self.inventory)

  def test_cli_can_run_an_independent_component(self):
    report = {"status": "pass", "components": {"cpu": {"status": "pass"}}}
    with tempfile.TemporaryDirectory() as temporary:
      path = Path(temporary) / "report.json"
      with mock.patch("tinybox_validation.cli.run_quick_validation", return_value=report) as run, mock.patch("builtins.print"):
        self.assertEqual(main(["cpu", "--report", str(path)]), 0)
      self.assertTrue(path.exists())
    self.assertEqual(run.call_args.kwargs["selected"], ("cpu",))
    self.assertFalse(run.call_args.kwargs["require_platform"])


if __name__ == "__main__":
  unittest.main()
