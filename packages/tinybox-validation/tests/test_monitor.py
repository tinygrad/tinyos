import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tinybox_validation.errors import ValidationError
from tinybox_validation.monitor import observe_hwmon, observe_ipmi_fans


class MonitorTests(unittest.TestCase):
  def setUp(self):
    self.temporary = tempfile.TemporaryDirectory()
    self.addCleanup(self.temporary.cleanup)
    self.root = Path(self.temporary.name)
    self.hwmon = self.root / "hwmon" / "hwmon0"
    self.throttle = self.root / "cpu" / "cpu0" / "thermal_throttle"
    self.hwmon.mkdir(parents=True)
    self.throttle.mkdir(parents=True)

  def sensor(self, name, value):
    (self.hwmon / name).write_text(f"{value}\n")

  def test_temperatures_fans_pwm_and_throttling_are_recorded(self):
    self.sensor("name", "k10temp")
    self.sensor("temp1_label", "Tctl")
    self.sensor("temp1_input", 65000)
    self.sensor("temp1_crit", 90000)
    self.sensor("fan1_label", "rear")
    self.sensor("fan1_input", 1200)
    self.sensor("pwm1", 128)
    (self.throttle / "package_throttle_count").write_text("2\n")
    result = observe_hwmon(self.root / "hwmon", self.root / "cpu")
    self.assertEqual(result["temperatures_c"], {"k10temp:Tctl": 65})
    self.assertEqual(result["fans_rpm"], {"k10temp:rear": 1200})
    self.assertEqual(result["fan_pwm"], {"k10temp:rear": 128})
    self.assertEqual(result["throttling"], {"cpu0/package_throttle_count": 2})

  def test_firmware_thermal_limit_is_enforced(self):
    self.sensor("temp1_input", 90000)
    self.sensor("temp1_crit", 90000)
    with self.assertRaisesRegex(ValidationError, "thermal limit exceeded"):
      observe_hwmon(self.root / "hwmon", self.root / "cpu")

  def test_sensor_alarm_is_fatal(self):
    self.sensor("temp1_input", 50000)
    self.sensor("temp1_alarm", 1)
    with self.assertRaisesRegex(ValidationError, "hardware fault"):
      observe_hwmon(self.root / "hwmon", self.root / "cpu")

  def test_missing_temperature_sensors_fail_closed(self):
    with self.assertRaisesRegex(ValidationError, "no temperature sensors"):
      observe_hwmon(self.root / "hwmon", self.root / "cpu")

  def test_discovered_sensor_read_failure_is_fatal(self):
    self.sensor("temp1_input", 50000)
    self.sensor("temp2_input", 60000)
    original = Path.read_text
    def fail_temp2(path, *args, **kwargs):
      if path.name == "temp2_input":
        raise OSError("read failed")
      return original(path, *args, **kwargs)
    with mock.patch.object(Path, "read_text", fail_temp2):
      with self.assertRaisesRegex(ValidationError, "cannot read temperature"):
        observe_hwmon(self.root / "hwmon", self.root / "cpu")

  def test_discovered_sensor_disappearing_is_fatal(self):
    self.sensor("temp1_input", 50000)
    self.sensor("temp2_input", 60000)
    original = Path.read_text
    def fail_temp2(path, *args, **kwargs):
      if path.name == "temp2_input":
        raise FileNotFoundError("disappeared")
      return original(path, *args, **kwargs)
    with mock.patch.object(Path, "read_text", fail_temp2):
      with self.assertRaisesRegex(ValidationError, "cannot read temperature"):
        observe_hwmon(self.root / "hwmon", self.root / "cpu")

  def test_malformed_sensor_value_is_fatal(self):
    self.sensor("temp1_input", "not-a-number")
    with self.assertRaisesRegex(ValidationError, "invalid temperature"):
      observe_hwmon(self.root / "hwmon", self.root / "cpu")


  def test_ipmi_rpm_sensors_are_case_fan_fallback(self):
    output = """FAN1             | 4200.000   | RPM        | ok    | 600.000 | 600.000 | 600.000
FAN2             | 4350.000   | RPM        | ok    | 600.000 | 600.000 | 600.000
CPU Temp         | 35.000     | degrees C  | ok    | 0.000 | 0.000 | 0.000
"""
    runner = mock.Mock(return_value=subprocess.CompletedProcess(["ipmitool"], 0, output, ""))
    result = observe_ipmi_fans(runner)
    self.assertEqual(result, {"ipmi:FAN1": 4200, "ipmi:FAN2": 4350})
    runner.assert_called_once_with(["ipmitool", "sensor"], capture_output=True, text=True, check=False, timeout=10)

  def test_ipmi_sensor_failure_is_explicit(self):
    runner = mock.Mock(return_value=subprocess.CompletedProcess(["ipmitool"], 1, "", "BMC unavailable"))
    with self.assertRaisesRegex(ValidationError, "BMC unavailable"):
      observe_ipmi_fans(runner)

  def test_unavailable_ipmi_fan_readings_do_not_hide_valid_fans(self):
    output = "FAN1_1 | 4200.000 | RPM | ok\nFAN1_2 | na | RPM | ns\nFAN2_2 | N/A | RPM | ns\n"
    runner = mock.Mock(return_value=subprocess.CompletedProcess(["ipmitool"], 0, output, ""))
    self.assertEqual(observe_ipmi_fans(runner), {"ipmi:FAN1_1": 4200})

  def test_malformed_ipmi_fan_reading_is_rejected(self):
    runner = mock.Mock(return_value=subprocess.CompletedProcess(["ipmitool"], 0, "FAN1 | bogus | RPM | ns\n", ""))
    with self.assertRaisesRegex(ValidationError, "invalid IPMI fan speed"):
      observe_ipmi_fans(runner)


if __name__ == "__main__":
  unittest.main()
