import io
import unittest
from contextlib import redirect_stderr
from unittest import mock

from tinybox_validation.progress import display_progress, format_duration, human_progress, provisioning_progress


class ProgressTests(unittest.TestCase):
  def test_duration_format(self):
    self.assertEqual(format_duration(0), "0s")
    self.assertEqual(format_duration(61), "1m01s")
    self.assertEqual(format_duration(120), "2m")
    self.assertEqual(format_duration(7190), "1h59m")
    self.assertEqual(format_duration(7200), "2h")

  @mock.patch("tinybox_display.client.send")
  def test_stress_display_shows_elapsed_and_remaining(self, send):
    provisioning_progress("start", {"stage": "stress", "duration": 7200})
    provisioning_progress("sample", {"stage": "stress", "elapsed_seconds": 120, "requested_seconds": 7200, "temperatures_c": {}, "fans_rpm": {}})
    self.assertEqual(send.call_args_list, [
      mock.call("text", "Stress 0s", "remaining 2h"),
      mock.call("text", "Stress 2m/2h", "remaining 1h58m"),
    ])

  @mock.patch("tinybox_display.client.send")
  def test_component_and_completion_messages(self, send):
    provisioning_progress("component-start", {"stage": "quick", "component": "cpu"})
    provisioning_progress("end", {"stage": "stress", "status": "pass"})
    self.assertEqual(send.call_args_list, [
      mock.call("text", "quick: cpu"),
      mock.call("text", "stress: pass"),
    ])

  def test_serial_progress_includes_remaining(self):
    stream = io.StringIO()
    with redirect_stderr(stream):
      human_progress("sample", {"stage": "stress", "elapsed_seconds": 120, "requested_seconds": 7200, "temperatures_c": {}, "fans_rpm": {}})
    self.assertIn("remaining 7080s", stream.getvalue())

  @mock.patch("tinybox_display.client.send", side_effect=OSError("no display"))
  def test_missing_display_is_nonfatal(self, send):
    display_progress("start", {"stage": "stress", "duration": 60})


if __name__ == "__main__":
  unittest.main()
