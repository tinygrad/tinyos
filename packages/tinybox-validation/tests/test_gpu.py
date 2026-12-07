import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from tinybox_validation.errors import ValidationError
from tinybox_validation.gpu import _tinygrad_validation, configure_amd_addressing, raw_pci_path, validate_gpus, validate_gpus_isolated


class FakeTensor:
  n = 4
  copies = []
  copy_values = []
  operation_log = []
  matmul_calls = 0
  full_values = []
  subtract_adjust = 0
  copy_delta = 0
  skip_matmul = False
  stale_copy = False

  def __init__(self, value, device=None, diagonal=False):
    self.value = value
    self.device = device
    self.diagonal = diagonal

  @classmethod
  def ones(cls, *shape, dtype=None):
    cls.n = shape[1]
    return cls(1.0)

  @classmethod
  def full(cls, shape, value, dtype=None, device=None):
    cls.full_values.append((device, value))
    return cls(value, device)

  @classmethod
  def eye(cls, size, dtype=None):
    return cls(1.0, diagonal=True)

  @classmethod
  def arange(cls, stop, dtype=None, device=None):
    cls.full_values.append((device, stop))
    return cls(16.0, device)

  def __truediv__(self, divisor):
    return FakeTensor(self.value / divisor, self.device, self.diagonal)

  def __mul__(self, multiplier):
    return FakeTensor(self.value * multiplier, self.device, self.diagonal)

  def shard(self, devices, axis):
    self.operation_log.append(("shard", self.value))
    self.devices = devices
    return self

  def reshape(self, *shape):
    return self

  def expand(self, *shape):
    return self

  def repeat(self, repeats):
    return self

  def clone(self):
    self.operation_log.append(("clone", self.value))
    return self

  def contiguous(self):
    return self

  def __matmul__(self, other):
    type(self).matmul_calls += 1
    if self.skip_matmul:
      return FakeTensor(self.value, self.device)
    if other.diagonal:
      return FakeTensor(self.value * other.value, self.device)
    return FakeTensor(self.value * other.value * self.n, self.device)

  def realize(self):
    return self

  def to(self, destination):
    self.copies.append((self.device, destination))
    self.copy_values.append((self.device, destination, self.value))
    value = -self.value if self.stale_copy else self.value + self.copy_delta
    return FakeTensor(value, destination)

  def __add__(self, other):
    return FakeTensor(self.value + other, self.device)

  def __sub__(self, other):
    other_value = other.value if isinstance(other, FakeTensor) else other
    return FakeTensor(self.value - other_value + self.subtract_adjust, self.device)

  def abs(self):
    return FakeTensor(abs(self.value), self.device)

  def max(self):
    return self

  def item(self):
    self.operation_log.append("item")
    return self.value


class FakeGlobalCounters:
  next_time_sum_s = 0.001
  time_sum_s = 0.0

  @classmethod
  def reset(cls):
    cls.time_sum_s = cls.next_time_sum_s
    FakeTensor.operation_log.append("reset")


class FakeContext:
  def __init__(self, **kwargs):
    pass

  def __enter__(self):
    return self

  def __exit__(self, *args):
    return False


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
  module.GlobalCounters = FakeGlobalCounters
  module.Context = FakeContext
  return module


def gpu_inventory(status="known"):
  if status == "none":
    return {"gpus": {"status": "none", "count": 0}, "policy": {"gpu_stack": "none"}}
  count = 4 if status == "known" else None
  return {
    "platform": "g5",
    "status": {"platform": "known"},
    "gpus": {"status": status, "model": "r9700" if status == "known" else None, "count": count, "devices": [{"address": f"0000:{index:02x}:00.0"} for index in range(count or 0)]},
    "policy": {"gpu_stack": "rocm" if status == "known" else status},
  }


class GpuTests(unittest.TestCase):
  def setUp(self):
    FakeTensor.copies = []
    FakeTensor.full_values = []
    FakeTensor.subtract_adjust = 0
    FakeTensor.copy_delta = 0
    FakeTensor.operation_log = []
    FakeGlobalCounters.next_time_sum_s = 0.001
    FakeTensor.copy_values = []
    FakeTensor.matmul_calls = 0
    FakeTensor.skip_matmul = False
    FakeTensor.stale_copy = False
  def test_burn_and_ordered_all_pairs_copies_are_checked(self):
    device = FakeDevice(4)
    clock = mock.Mock(side_effect=[0.0, 0.000001] + [0.0, 0.001] * 12)
    with mock.patch.dict(sys.modules, {"tinygrad": fake_tinygrad(device)}):
      result = _tinygrad_validation("AMD", 4, matrix_size=4, burn_rounds=1, copy_bytes=4096, clock=clock)
    self.assertEqual(result["runtime_count"], 4)
    self.assertEqual(result["burn_rounds"], 1)
    self.assertEqual(result["copy_pairs"], 12)
    self.assertEqual(len(FakeTensor.copies), 24)
    self.assertEqual(len(device.synchronized), 40)
    self.assertEqual(FakeTensor.matmul_calls, 32)

    self.assertLess(FakeTensor.operation_log.index(("clone", 2)), FakeTensor.operation_log.index(("shard", 2)))
    self.assertEqual(FakeTensor.copy_values[:2], [("AMD:0", "AMD:1", -1000.0), ("AMD:0", "AMD:1", 1000.0)])
    self.assertIn(("AMD:1", "AMD:0", 2000.0), FakeTensor.copy_values)
    self.assertEqual(len(result["bandwidth_gb_s"]), 12)
    self.assertEqual(result["burn_flops_per_gpu"], 1024)
    self.assertEqual(result["tflops_per_gpu"], 0.001)
    self.assertEqual(result["aggregate_tflops"], 0.004)
    self.assertEqual(result["bandwidth_gb_s"]["AMD:0->AMD:1"], 0.004)
    self.assertIn(("AMD:0", "AMD:1"), FakeTensor.copies)
    self.assertIn(("AMD:3", "AMD:0"), FakeTensor.copies)
    self.assertIn(("AMD:0", 1000.0), FakeTensor.full_values)
    self.assertIn(("AMD:3", 4000.0), FakeTensor.full_values)


  def test_bandwidth_uses_global_counters(self):
    device = FakeDevice(2)
    with mock.patch.dict(sys.modules, {"tinygrad": fake_tinygrad(device)}):
      result = _tinygrad_validation("AMD", 2, matrix_size=4, burn_rounds=1, copy_bytes=4096)
    self.assertEqual(result["bandwidth_gb_s"]["AMD:0->AMD:1"], 0.004)
    self.assertIn("reset", FakeTensor.operation_log)

  def test_zero_counter_is_rejected(self):
    device = FakeDevice(2)
    FakeGlobalCounters.next_time_sum_s = 0.0
    with mock.patch.dict(sys.modules, {"tinygrad": fake_tinygrad(device)}):
      with self.assertRaisesRegex(ValidationError, "invalid GPU copy timing"):
        _tinygrad_validation("AMD", 2, matrix_size=4, burn_rounds=1, copy_bytes=4096)

  def test_multiple_burn_rounds_use_replay_and_are_checked_separately(self):
    device = FakeDevice(1)
    clock = mock.Mock(side_effect=[0.0, 0.000001, 0.000001, 0.000002])
    with mock.patch.dict(sys.modules, {"tinygrad": fake_tinygrad(device)}):
      result = _tinygrad_validation("AMD", 1, matrix_size=4, burn_rounds=2, copy_bytes=4096, clock=clock)
    self.assertEqual(FakeTensor.matmul_calls, 40)
    self.assertEqual(result["burn_flops_per_gpu"], 2048)
    self.assertEqual(result["burn_seconds"], 0.000002)
    self.assertEqual(result["tflops_per_gpu"], 0.001)
    self.assertEqual(len(device.synchronized), 5)

  def test_copy_checksum_failure_is_fatal(self):
    FakeTensor.copy_delta = 1
    with mock.patch.dict(sys.modules, {"tinygrad": fake_tinygrad(FakeDevice(4))}):
      with self.assertRaisesRegex(ValidationError, "Tensor.to copy check failed"):
        _tinygrad_validation("AMD", 4, matrix_size=4, burn_rounds=1, copy_bytes=4096)
    self.assertEqual(len(FakeTensor.copies), 2)

  def test_skipped_burn_matmul_fails_checksum(self):
    FakeTensor.skip_matmul = True
    with mock.patch.dict(sys.modules, {"tinygrad": fake_tinygrad(FakeDevice(4))}):
      with self.assertRaisesRegex(ValidationError, "gpuburn result check failed"):
        _tinygrad_validation("AMD", 4, matrix_size=4, burn_rounds=1, copy_bytes=4096)

  def test_stale_warmup_copy_cannot_mask_timed_copy_failure(self):
    FakeTensor.stale_copy = True
    with mock.patch.dict(sys.modules, {"tinygrad": fake_tinygrad(FakeDevice(4))}):
      with self.assertRaisesRegex(ValidationError, "Tensor.to copy check failed"):
        _tinygrad_validation("AMD", 4, matrix_size=4, burn_rounds=1, copy_bytes=4096)

  def test_one_gpu_bandwidth_policy_is_not_vacuous(self):
    with self.assertRaisesRegex(ValidationError, "requires at least two GPUs"):
      _tinygrad_validation("CPU", 1, matrix_size=8, burn_rounds=1, copy_bytes=4096, minimum_bandwidth_gb_s=20.0)

  def test_invalid_performance_limit_is_rejected(self):
    with self.assertRaisesRegex(ValidationError, "finite nonnegative"):
      _tinygrad_validation("CPU", 1, matrix_size=8, burn_rounds=1, copy_bytes=4096, minimum_tflops=float("nan"))

  def test_zero_elapsed_time_is_rejected(self):
    clock = mock.Mock(side_effect=[0.0, 0.0])
    with mock.patch.dict(sys.modules, {"tinygrad": fake_tinygrad(FakeDevice(1))}):
      with self.assertRaisesRegex(ValidationError, "invalid GPU timing"):
        _tinygrad_validation("AMD", 1, matrix_size=8, burn_rounds=1, copy_bytes=4096, clock=clock)

  def test_flops_floor_failure_is_fatal(self):
    clock = mock.Mock(side_effect=[0.0, 1.0])
    with mock.patch.dict(sys.modules, {"tinygrad": fake_tinygrad(FakeDevice(4))}):
      with self.assertRaisesRegex(ValidationError, "below the required 10.00 TFLOPS"):
        _tinygrad_validation("AMD", 4, matrix_size=4, burn_rounds=1, copy_bytes=4096, minimum_tflops=10.0, clock=clock)

  def test_bandwidth_floor_failure_is_fatal(self):
    clock = mock.Mock(side_effect=[0.0, 0.000001, 0.0, 0.001, 0.0, 1.0])
    FakeGlobalCounters.next_time_sum_s = 1.0
    with mock.patch.dict(sys.modules, {"tinygrad": fake_tinygrad(FakeDevice(4))}):
      with self.assertRaisesRegex(ValidationError, "below the required 20.00 GB/s"):
        _tinygrad_validation("AMD", 4, matrix_size=4, burn_rounds=1, copy_bytes=4096, minimum_bandwidth_gb_s=20.0, clock=clock)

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

  def test_unknown_gpu_model_has_no_performance_policy(self):
    value = gpu_inventory()
    value["gpus"]["model"] = "unknown-model"
    with self.assertRaisesRegex(ValidationError, "no GPU performance policy"):
      validate_gpus(value, implementation=mock.Mock())

  def test_selected_backend_and_bounded_parameters_reach_tinygrad(self):
    implementation = mock.Mock(return_value={"runtime_count": 4, "copy_pairs": 12})
    result = validate_gpus(gpu_inventory(), implementation=implementation, matrix_size=128, burn_rounds=1, copy_bytes=4096)
    self.assertEqual(result["status"], "pass")
    implementation.assert_called_once_with("AMD", 4, 128, 1, 4096, minimum_tflops=50.0, minimum_bandwidth_gb_s=40.0)

  def test_sustained_mode_warns_without_enforcing_isolated_floors(self):
    implementation = mock.Mock(return_value={
      "runtime_count": 4,
      "copy_pairs": 12,
      "tflops_per_gpu": 45.0,
      "bandwidth_gb_s": {"AMD:0->AMD:1": 33.5, "AMD:1->AMD:0": 54.0},
    })
    result = validate_gpus(gpu_inventory(), implementation=implementation, enforce_performance=False)
    implementation.assert_called_once_with("AMD", 4, 6144, 2, 256 * 1024 * 1024, minimum_tflops=0.0, minimum_bandwidth_gb_s=0.0)
    self.assertEqual(result["status"], "pass")
    details = result["details"]
    self.assertEqual(details["minimum_tflops"], 50.0)
    self.assertEqual(details["minimum_bandwidth_gb_s"], 40.0)
    self.assertFalse(details["performance_enforced"])
    self.assertEqual(len(details["performance_warnings"]), 2)
    self.assertIn("45.00 TFLOPS", details["performance_warnings"][0])
    self.assertIn("33.50 GB/s", details["performance_warnings"][1])

  def test_g5_x8_link_floor_is_20_gb_s(self):
    value = gpu_inventory()
    value["gpus"]["count"] = 14
    value["gpus"]["devices"] = [{"address": f"0000:{index:02x}:00.0"} for index in range(14)]
    implementation = mock.Mock(return_value={"runtime_count": 14, "copy_pairs": 182})
    result = validate_gpus(value, implementation=implementation)
    self.assertEqual(result["status"], "pass")
    implementation.assert_called_once_with("AMD", 14, 6144, 2, 256 * 1024 * 1024, minimum_tflops=50.0, minimum_bandwidth_gb_s=20.0)

  def test_gen4_link_floor_is_20_gb_s(self):
    value = gpu_inventory()
    value["platform"] = "g4"
    value["gpus"]["model"] = "9070xt"
    implementation = mock.Mock(return_value={"runtime_count": 4, "copy_pairs": 12})
    result = validate_gpus(value, implementation=implementation)
    self.assertEqual(result["status"], "pass")
    implementation.assert_called_once_with("AMD", 4, 6144, 2, 256 * 1024 * 1024, minimum_tflops=50.0, minimum_bandwidth_gb_s=20.0)

  def test_quick_gpu_validation_runs_in_a_one_shot_process(self):
    result = validate_gpus_isolated(gpu_inventory("none"))
    self.assertEqual(result["status"], "not-applicable")

  def test_quick_gpu_validation_propagates_worker_errors(self):
    with self.assertRaisesRegex(ValidationError, "incomplete or unsupported"):
      validate_gpus_isolated(gpu_inventory("unknown"))

  def test_raw_pci_path_detection_requires_no_iommu_groups(self):
    value = gpu_inventory()
    with tempfile.TemporaryDirectory() as temporary:
      root = Path(temporary)
      for device in value["gpus"]["devices"]:
        (root / device["address"]).mkdir()
      self.assertTrue(raw_pci_path(value, root))
      (root / value["gpus"]["devices"][0]["address"] / "iommu_group").mkdir()
      self.assertFalse(raw_pci_path(value, root))

  def test_high_bar_patch_applies_only_to_raw_path_and_gfx12(self):
    from tinygrad.runtime.autogen.am import am
    class FakeGMC:
      def __init__(self, adev):
        self.adev = adev
      def init_sw(self):
        self.address_space_mask = (1 << 44) - 1
    value = gpu_inventory()
    with tempfile.TemporaryDirectory() as temporary:
      root = Path(temporary)
      for device in value["gpus"]["devices"]:
        (root / device["address"]).mkdir()
      with mock.patch("tinygrad.runtime.support.am.ip.AM_GMC", FakeGMC):
        self.assertTrue(configure_amd_addressing(value, root))
        self.assertTrue(configure_amd_addressing(value, root))
        instance = FakeGMC(types.SimpleNamespace(ip_ver={am.GC_HWIP: (12, 0, 1)}))
        instance.init_sw()
        self.assertEqual(instance.address_space_mask, (1 << 48) - 1)
      (root / value["gpus"]["devices"][0]["address"] / "iommu_group").mkdir()
      self.assertFalse(configure_amd_addressing(value, root))
    class FakeGMC11:
      def __init__(self, adev):
        self.adev = adev
      def init_sw(self):
        self.address_space_mask = (1 << 44) - 1
    with tempfile.TemporaryDirectory() as temporary:
      root = Path(temporary)
      for device in value["gpus"]["devices"]:
        (root / device["address"]).mkdir()
      with mock.patch("tinygrad.runtime.support.am.ip.AM_GMC", FakeGMC11):
        self.assertTrue(configure_amd_addressing(value, root))
        instance = FakeGMC11(types.SimpleNamespace(ip_ver={am.GC_HWIP: (11, 0, 0)}))
        instance.init_sw()
        self.assertEqual(instance.address_space_mask, (1 << 44) - 1)

  def test_missing_gpu_address_fails_before_performance_work(self):
    value = gpu_inventory()
    value["gpus"]["devices"][0]["address"] = ""
    implementation = mock.Mock()
    with self.assertRaisesRegex(ValidationError, "addresses are incomplete"):
      validate_gpus(value, implementation=implementation)
    implementation.assert_not_called()


if __name__ == "__main__":
  unittest.main()
