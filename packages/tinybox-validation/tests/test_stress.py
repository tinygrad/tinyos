import json
import multiprocessing
import os
import signal
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tinybox_validation.cli import main
from tinybox_validation.errors import ValidationError
from tinybox_validation.stress import COMPONENTS, SustainedMemoryCheck, observe_system, run_sustained_validation
from tinybox_validation.system import not_applicable, passed


def observation(throttle=0):
  return {
    "temperatures_c": {"cpu": 65},
    "fans_rpm": {"rear": 1200},
    "fan_pwm": {"rear": 128},
    "throttling": {"cpu0/package": throttle},
  }


class Check:
  def __init__(self, name, result=None, error=None, delay=0.002):
    self.name = name
    self.result = result
    self.error = error
    self.delay = delay

  def __call__(self):
    time.sleep(self.delay)
    if self.error is not None:
      raise self.error
    return self.result if self.result is not None else passed(component=self.name)


class UnexpectedExit:
  def __init__(self):
    self.calls = 0

  def __call__(self):
    self.calls += 1
    if self.calls > 1:
      os._exit(17)
    return passed()

class DeadlineExit:
  def __init__(self, duration):
    self.deadline = time.monotonic() + duration
    self.calls = 0

  def __call__(self):
    self.calls += 1
    if self.calls > 1:
      time.sleep(max(0, self.deadline - time.monotonic() - 0.1))
      os._exit(17)
    return passed()


class SignalParent:
  def __call__(self):
    os.kill(os.getppid(), signal.SIGTERM)
    return observation()

class Monitor:
  def __init__(self, *steps):
    self.steps = steps
    self.index = multiprocessing.get_context("spawn").Value("i", 0)

  def __call__(self):
    with self.index.get_lock():
      index = self.index.value
      self.index.value += 1
    delay, value = self.steps[min(index, len(self.steps) - 1)]
    time.sleep(delay)
    if isinstance(value, BaseException):
      raise value
    return value() if callable(value) else value


class StressTests(unittest.TestCase):
  def setUp(self):
    self.inventory = {"status": {"platform": "known"}}
    self.checks = {name: Check(name) for name in COMPONENTS}

  def run_stress(self, **kwargs):
    arguments = dict(
      duration=0.75, interval=0.1, checks=self.checks,
      monitor=Monitor((0, observation())), aer=Monitor((0, {})),
    )
    arguments.update(kwargs)
    return run_sustained_validation(self.inventory, **arguments)

  def test_memory_patterns_rotate_between_sustained_rounds(self):
    with mock.patch("tinybox_validation.stress.validate_memory", side_effect=lambda pattern_index: passed(pattern_index=pattern_index)) as validate:
      check = SustainedMemoryCheck()
      for _ in range(5):
        self.assertEqual(check()["status"], "pass")
    self.assertEqual([call.kwargs["pattern_index"] for call in validate.call_args_list], [0, 1, 2, 3, 0])

  def test_components_repeat_and_monitoring_is_reported(self):
    report = self.run_stress()
    self.assertEqual(report["status"], "pass")
    self.assertEqual(tuple(report["components"]), COMPONENTS)
    for name in COMPONENTS:
      self.assertEqual(report["components"][name]["status"], "pass")
      self.assertGreaterEqual(report["components"][name]["rounds"], 1)
    self.assertGreaterEqual(report["monitoring"]["sample_count"], 2)
    self.assertEqual(report["monitoring"]["samples"][0]["temperatures_c"], {"cpu": 65})
    self.assertIn("ended_at", report)
    workloads = report["monitoring"]["samples"][-1]["workloads"]
    self.assertEqual(set(workloads), set(COMPONENTS))
    self.assertEqual(workloads["gpus"]["last"]["details"]["component"], "gpus")
    self.assertGreaterEqual(workloads["gpus"]["rounds"], 1)

  def test_bmc_fan_fallback_is_merged_into_system_observation(self):
    base = observation()
    base["fans_rpm"] = {}
    with (
      mock.patch("tinybox_validation.stress.observe_hwmon", return_value=base),
      mock.patch("tinybox_validation.stress.observe_ipmi_fans", return_value={"ipmi:FAN1": 4200}),
      mock.patch("tinybox_validation.stress._check_kernel_errors") as kernel,
    ):
      result = observe_system()
    self.assertEqual(result["fans_rpm"], {"ipmi:FAN1": 4200})
    kernel.assert_called_once()

  def test_not_applicable_components_do_not_spin(self):
    for name in ("disks", "raid", "gpus"):
      self.checks[name] = Check(name, result=not_applicable("not installed"), delay=0)
    report = self.run_stress()
    self.assertEqual(report["status"], "pass")
    for name in ("disks", "raid", "gpus"):
      self.assertEqual(report["components"][name]["status"], "not-applicable")
      self.assertEqual(report["components"][name]["rounds"], 0)

  def test_component_failure_aborts_early(self):
    self.checks["cpu"] = Check("cpu", error=ValidationError("CPU checksum failed"))
    report = self.run_stress(duration=5)
    self.assertEqual(report["status"], "fail")
    self.assertEqual(report["components"]["cpu"]["reason"], "CPU checksum failed")
    self.assertLess(report["elapsed_seconds"], 2)

  def test_peer_workers_stopped_by_another_failure_are_not_failures(self):
    for name in COMPONENTS:
      self.checks[name] = Check(name, delay=10)
    self.checks["gpus"] = Check("gpus", error=ValidationError("GPU root cause"))
    report = self.run_stress(duration=5)
    self.assertEqual(report["status"], "fail")
    self.assertEqual(report["components"]["gpus"]["reason"], "GPU root cause")
    for name in ("cpu", "memory", "disks", "raid"):
      self.assertEqual(report["components"][name]["status"], "stopped")
      self.assertNotIn("status -15", report["components"][name].get("reason", ""))
    self.assertLess(report["elapsed_seconds"], 2)

  def test_deadline_crash_is_not_expected_stop(self):
    self.checks["cpu"] = DeadlineExit(2.0)
    report = self.run_stress(duration=2.0)
    self.assertEqual(report["status"], "fail")
    self.assertIn("status 17", report["components"]["cpu"]["reason"])

  def test_unexpected_worker_exit_is_failure(self):
    self.checks["cpu"] = UnexpectedExit()
    report = self.run_stress(duration=5)
    self.assertEqual(report["status"], "fail")
    self.assertIn("status 17", report["components"]["cpu"]["reason"])
    self.assertLess(report["elapsed_seconds"], 2)

  def test_hung_round_is_killed_at_the_deadline(self):
    self.checks["memory"] = Check("memory", delay=10)
    report = self.run_stress(duration=0.1)
    self.assertEqual(report["status"], "fail")
    self.assertIn("did not complete", report["components"]["memory"]["reason"])
    self.assertLess(report["elapsed_seconds"], 2)

  def test_round_timeout_kills_hung_workload(self):
    self.checks["memory"] = Check("memory", delay=10)
    report = self.run_stress(duration=5, round_timeout=0.05)
    self.assertEqual(report["status"], "fail")
    self.assertIn("round exceeded", report["components"]["memory"]["reason"])
    self.assertLess(report["elapsed_seconds"], 2)

  def test_monitor_timeout_kills_workers(self):
    monitor = Monitor((0, observation()), (10, observation()))
    report = self.run_stress(duration=5, monitor=monitor, monitor_timeout=0.05)
    self.assertEqual(report["status"], "fail")
    self.assertIn("monitoring exceeded", report["monitoring"]["error"])
    self.assertLess(report["elapsed_seconds"], 2)

  def test_keyboard_interrupt_kills_workers_and_returns_failure(self):
    for name in COMPONENTS:
      self.checks[name] = Check(name, delay=10)
    monitor = Monitor((0, observation()), (0, KeyboardInterrupt()))
    report = self.run_stress(duration=5, monitor=monitor)
    self.assertEqual(report["status"], "fail")
    self.assertEqual(report["monitoring"]["error"], "interrupted")
    self.assertLess(report["elapsed_seconds"], 2)

  def test_sigterm_kills_workers_and_returns_failure(self):
    for name in COMPONENTS:
      self.checks[name] = Check(name, delay=10)
    monitor = Monitor((0, observation()), (0, SignalParent()))
    report = self.run_stress(duration=5, monitor=monitor)
    self.assertEqual(report["status"], "fail")
    self.assertIn("SIGTERM", report["monitoring"]["error"])
    self.assertLess(report["elapsed_seconds"], 2)

  def test_initial_monitor_failure_prevents_workloads(self):
    report = self.run_stress(monitor=Monitor((0, ValidationError("sensors unavailable"))))
    self.assertEqual(report["status"], "fail")
    self.assertIn("sensors unavailable", report["monitoring"]["error"])
    self.assertEqual(report["components"], {})
    self.assertEqual(report["monitoring"]["sample_count"], 0)
    self.assertIn("elapsed_seconds", report)

  def test_new_throttling_aborts_early(self):
    monitor = Monitor((0, observation(0)), (0, observation(1)))
    report = self.run_stress(duration=5, monitor=monitor)
    self.assertEqual(report["status"], "fail")
    self.assertIn("throttling counter increased", report["monitoring"]["error"])
    self.assertLess(report["elapsed_seconds"], 2)

  def test_new_or_disappearing_throttle_counters_fail_closed(self):
    additional = observation(0)
    additional["throttling"]["cpu1/package"] = 2
    monitor = Monitor((0, observation(0)), (0, additional))
    report = self.run_stress(duration=5, monitor=monitor)
    self.assertEqual(report["status"], "fail")
    self.assertIn("counter increased: cpu1", report["monitoring"]["error"])
    missing = observation(0)
    missing["throttling"] = {}
    monitor = Monitor((0, observation(0)), (0, missing))
    report = self.run_stress(duration=5, monitor=monitor)
    self.assertEqual(report["status"], "fail")
    self.assertIn("counter disappeared", report["monitoring"]["error"])

  def test_monitoring_samples_are_bounded(self):
    def immediate_monitor(context, monitor, aer, parent_pid, timeout):
      return monitor(), aer()
    with (
      mock.patch("tinybox_validation.stress.MAX_SAMPLES", 2),
      mock.patch("tinybox_validation.stress._call_monitor", side_effect=immediate_monitor),
    ):
      report = self.run_stress(duration=1.0, interval=0.03, monitor=lambda: observation(), aer=lambda: {})
    self.assertEqual(report["status"], "pass")
    self.assertGreater(report["monitoring"]["sample_count"], 2)
    self.assertEqual(len(report["monitoring"]["samples"]), 2)
    self.assertTrue(report["monitoring"]["samples_truncated"])

  def test_unknown_platform_prevents_workloads(self):
    self.inventory["status"]["platform"] = "unsupported"
    report = self.run_stress()
    self.assertEqual(report["status"], "fail")
    self.assertEqual(tuple(report["components"]), ("inventory",))
    self.assertIn("elapsed_seconds", report)
    self.assertEqual(report["monitoring"]["sample_count"], 0)

  def test_duration_and_interval_are_bounded(self):
    with self.assertRaisesRegex(ValidationError, "stress duration"):
      self.run_stress(duration=0)
    with self.assertRaisesRegex(ValidationError, "monitoring interval"):
      self.run_stress(interval=0)

  def test_cli_runs_short_stress_and_writes_report(self):
    with tempfile.TemporaryDirectory() as temporary:
      root = Path(temporary)
      inventory = root / "hardware.json"
      report_path = root / "stress.json"
      inventory.write_text(json.dumps(self.inventory))
      result = mock.Mock(return_value={"status": "pass", "components": {}})
      with mock.patch("tinybox_validation.cli.run_sustained_validation", result) as run, mock.patch("builtins.print"):
        status = main(["stress", "--inventory", str(inventory), "--duration", "0.1", "--interval", "0.01", "--report", str(report_path)])
      self.assertEqual(status, 0)
      self.assertTrue(report_path.exists())
    self.assertEqual(run.call_args.kwargs["duration"], 0.1)
    self.assertEqual(run.call_args.kwargs["interval"], 0.01)


if __name__ == "__main__":
  unittest.main()
