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

  def test_console_shows_cpu_and_per_chip_max_temperatures(self):
    temperatures = {
      "bnxt_en:temp1": 48,
      "bnxt_en:temp1:2": 57,
      "nvme:Composite": 18.85,
      "nvme:Sensor 1": 47.85,
      "k10temp:Tccd1": 46.125,
      "k10temp:Tccd2": 47.625,
      "k10temp:Tctl": 46.875,
    }
    stream = io.StringIO()
    with redirect_stderr(stream):
      human_progress("sample", {
        "stage": "stress", "elapsed_seconds": 120, "requested_seconds": 7200,
        "temperatures_c": temperatures, "fans_rpm": {},
      })
    output = stream.getvalue()
    self.assertIn("temperatures cpu(Tctl)=46.875C", output)
    self.assertIn("bnxt_en max=57C", output)
    self.assertIn("nvme max=47.85C", output)

  def test_serial_progress_includes_live_gpu_and_disk_rates(self):
    workloads = {
      "gpus": {"rounds": 87, "last": {"details": {
        "tflops_per_gpu": 95.123,
        "bandwidth_gb_s": {"AMD:0->AMD:1": 33.53, "AMD:1->AMD:0": 54.47},
        "performance_warnings": ["below isolated floor"],
      }}},
      "disks": {"rounds": 386, "last": {"details": {"reads": {
        "/dev/nvme1n1": {"sequential_read_mb_s": 1000},
        "/dev/nvme2n1": {"sequential_read_mb_s": 3000},
      }}}},
      "raid": {"rounds": 640, "last": {"details": {"reads": {
        "/dev/md127": {"sequential_read_mb_s": 12000},
      }}}},
    }
    stream = io.StringIO()
    with redirect_stderr(stream):
      human_progress("sample", {
        "stage": "stress", "elapsed_seconds": 120, "requested_seconds": 7200,
        "temperatures_c": {}, "fans_rpm": {}, "workloads": workloads,
      })
    output = stream.getvalue()
    self.assertIn("gpu r87: 95.123 TFLOPS/s/GPU, copy min/avg 33.53/44 GB/s, below isolated floor", output)
    self.assertIn("disk r386 read min/avg 1000/2000 MB/s", output)
    self.assertIn("RAID r640 read 12000 MB/s", output)

  @mock.patch("tinybox_display.client.send", side_effect=OSError("no display"))
  def test_missing_display_is_nonfatal(self, send):
    display_progress("start", {"stage": "stress", "duration": 60})


if __name__ == "__main__":
  unittest.main()
