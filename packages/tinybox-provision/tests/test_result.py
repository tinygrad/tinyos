import unittest
from unittest import mock

from tinybox_provision.result import max_temperature, notify_result, result_lines


def inventory():
  return {
    "platform": "g5",
    "gpus": {"status": "known", "model": "r9700", "count": 4},
    "memory": {"capacity_gb": 192, "type": "DDR5"},
  }


def stress():
  return {
    "status": "pass",
    "elapsed_seconds": 7200,
    "monitoring": {"samples": [
      {"temperatures_c": {"cpu": 60, "gpu": 65}},
      {"temperatures_c": {"cpu": 62, "gpu": 64}},
    ]},
  }


class ResultTests(unittest.TestCase):
  def test_success_layout(self):
    self.assertEqual(result_lines(inventory(), {"status": "pass"}, stress()), [
      "g5", "4x r9700", "192GB DDR5", "",
      "Quick: pass", "Stress: pass 2h", "Max temp: 65C",
    ])

  def test_failure_layout_uses_component_reason_and_max_temperature(self):
    report = stress()
    report["status"] = "fail"
    report["components"] = {"gpus": {"status": "fail", "reason": "GPU copy checksum mismatch"}}
    self.assertEqual(result_lines(inventory(), failure_report=report, failed_stage="sustained stress", stress=report), [
      "g5", "4x r9700", "192GB DDR5", "",
      "sustained stress: FAIL", "GPU copy checksum mismatch", "Max temp: 65C",
    ])

  def test_missing_temperature_is_not_fabricated(self):
    self.assertEqual(max_temperature({}), "N/A")

  @mock.patch("tinybox_display.client.send")
  def test_result_is_sent_as_display_text(self, send):
    self.assertTrue(notify_result(inventory(), {"status": "pass"}, stress()))
    send.assert_called_once_with("text", "g5", "4x r9700", "192GB DDR5", "", "Quick: pass", "Stress: pass 2h", "Max temp: 65C")


if __name__ == "__main__":
  unittest.main()
