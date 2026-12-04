import sys
import types
import unittest
from unittest import mock

from tinybox_validation.errors import ValidationError
from tinybox_validation.gpu import _tinygrad_validation, validate_gpus


class FakeTensor:
  n = 4
  copies = []
  full_values = []
  subtract_adjust = 0
  copy_delta = 0

  def __init__(self, value, device=None):
    self.value = value
    self.device = device

  @classmethod
  def ones(cls, *shape, dtype=None):
    cls.n = shape[1]
    return cls(1.0)

  @classmethod
  def full(cls, shape, value, dtype=None, device=None):
    cls.full_values.append((device, value))
    return cls(value, device)

  def __truediv__(self, divisor):
    return FakeTensor(self.value / divisor, self.device)

  def shard(self, devices, axis):
    self.devices = devices
    return self

  def contiguous(self):
    return self

  def __matmul__(self, other):
    return FakeTensor(self.value * other.value * self.n)

  def realize(self):
    return self

  def to(self, destination):
    self.copies.append((self.device, destination))
    return FakeTensor(self.value + self.copy_delta, destination)

  def __sub__(self, other):
    return FakeTensor(self.value - other + self.subtract_adjust, self.device)

  def abs(self):
    return FakeTensor(abs(self.value), self.device)

  def max(self):
    return self

  def item(self):
    return self.value


class FakeDevice:
  def __init__(self, count):
    self.count_value = count
    self.synchronized = []

  def __getitem__(self, device):
    if device == "AMD":
      return types.SimpleNamespace(count=lambda: self.count_value)
    return types.SimpleNamespace(synchronize=lambda: self.synchronized.append(device))


def fake_tinygrad(device):
  module = types.ModuleType("tinygrad")
  module.Device = device
  module.Tensor = FakeTensor
  module.TinyJit = lambda function: function
  module.dtypes = types.SimpleNamespace(half="half", float32="float32")
  return module


def gpu_inventory(status="known"):
  if status == "none":
    return {"gpus": {"status": "none", "count": 0}, "policy": {"gpu_stack": "none"}}
  count = 4 if status == "known" else None
  return {
    "gpus": {"status": status, "count": count, "devices": [{} for _ in range(count or 0)]},
    "policy": {"gpu_stack": "rocm" if status == "known" else status},
  }


class GpuTests(unittest.TestCase):
  def setUp(self):
    FakeTensor.copies = []
    FakeTensor.full_values = []
    FakeTensor.subtract_adjust = 0
    FakeTensor.copy_delta = 0

  def test_burn_and_ordered_all_pairs_copies_are_checked(self):
    device = FakeDevice(4)
    with mock.patch.dict(sys.modules, {"tinygrad": fake_tinygrad(device)}):
      result = _tinygrad_validation("AMD", 4, matrix_size=4, burn_rounds=1, copy_bytes=4096)
    self.assertEqual(result["runtime_count"], 4)
    self.assertEqual(result["burn_rounds"], 1)
    self.assertEqual(result["copy_pairs"], 12)
    self.assertEqual(len(FakeTensor.copies), 12)
    self.assertEqual(len(device.synchronized), 12)
    self.assertIn(("AMD:0", "AMD:1"), FakeTensor.copies)
    self.assertIn(("AMD:3", "AMD:0"), FakeTensor.copies)
    self.assertEqual(FakeTensor.full_values, [("AMD:0", 1.0), ("AMD:1", 2.0), ("AMD:2", 3.0), ("AMD:3", 4.0)])

  def test_copy_checksum_failure_is_fatal(self):
    FakeTensor.copy_delta = 1
    with mock.patch.dict(sys.modules, {"tinygrad": fake_tinygrad(FakeDevice(4))}):
      with self.assertRaisesRegex(ValidationError, "Tensor.to copy check failed"):
        _tinygrad_validation("AMD", 4, matrix_size=4, burn_rounds=1, copy_bytes=4096)
    self.assertEqual(len(FakeTensor.copies), 1)

  def test_real_tinygrad_cpu_burn_smoke(self):
    result = _tinygrad_validation("CPU", 1, matrix_size=8, burn_rounds=1, copy_bytes=4096)
    self.assertEqual(result["runtime_count"], 1)
    self.assertEqual(result["copy_pairs"], 0)
  def test_runtime_gpu_count_must_match_inventory(self):
    with mock.patch.dict(sys.modules, {"tinygrad": fake_tinygrad(FakeDevice(3))}):
      with self.assertRaisesRegex(ValidationError, "sees 3.*requires 4"):
        _tinygrad_validation("AMD", 4, matrix_size=4, burn_rounds=1, copy_bytes=4096)

  def test_burn_checksum_failure_is_fatal(self):
    FakeTensor.subtract_adjust = 1
    with mock.patch.dict(sys.modules, {"tinygrad": fake_tinygrad(FakeDevice(4))}):
      with self.assertRaisesRegex(ValidationError, "gpuburn result check failed"):
        _tinygrad_validation("AMD", 4, matrix_size=4, burn_rounds=1, copy_bytes=4096)
    self.assertEqual(FakeTensor.copies, [])

  def test_gpu_less_system_skips_only_gpu_component(self):
    implementation = mock.Mock()
    result = validate_gpus(gpu_inventory("none"), implementation=implementation)
    self.assertEqual(result["status"], "not-applicable")
    implementation.assert_not_called()

  def test_unknown_gpu_inventory_fails_closed(self):
    with self.assertRaisesRegex(ValidationError, "incomplete or unsupported"):
      validate_gpus(gpu_inventory("unknown"), implementation=mock.Mock())

  def test_selected_backend_and_bounded_parameters_reach_tinygrad(self):
    implementation = mock.Mock(return_value={"runtime_count": 4, "copy_pairs": 12})
    result = validate_gpus(gpu_inventory(), implementation=implementation, matrix_size=128, burn_rounds=1, copy_bytes=4096)
    self.assertEqual(result["status"], "pass")
    implementation.assert_called_once_with("AMD", 4, 128, 1, 4096)


if __name__ == "__main__":
  unittest.main()
