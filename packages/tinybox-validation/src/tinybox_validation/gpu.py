import contextlib
import errno
import io
import math
import multiprocessing
import os
import queue
import signal
import subprocess
import threading
import time

from tinybox_validation.errors import ValidationError
from tinybox_validation.system import _derived_pcie_expectations, not_applicable, passed

BACKENDS = {"rocm": "AMD", "cuda": "NV"}
MAX_MATRIX_SIZE = 6144
MAX_COPY_BYTES = 256 * 1024 * 1024
DEFAULT_COPY_BYTES = MAX_COPY_BYTES
PERFORMANCE_LIMITS = {
  "9070xt": {"minimum_tflops": 50.0},
  "r9700": {"minimum_tflops": 50.0},
}
PCIE_PER_LANE_GB_S = {2.5: 0.25, 5.0: 0.5, 8.0: 1.0, 16.0: 2.0, 32.0: 4.0, 64.0: 8.0}
LINK_BANDWIDTH_FRACTION = 0.625

def _validate_limit(value, name):
  if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
    raise ValidationError(f"{name} must be a finite nonnegative number")

def _elapsed_seconds(clock, started):
  elapsed = clock() - started
  if not math.isfinite(elapsed) or elapsed <= 0:
    raise ValidationError("invalid GPU timing measurement")
  return elapsed

def _pattern(Tensor, elements, dtype, device, value):
  return Tensor.full((elements,), value, dtype=dtype, device=device).contiguous().realize()

def _link_bandwidth_floor(inventory):
  requirements = _derived_pcie_expectations(inventory)
  policies = {(item["width"], item["speed_gt_s"]) for item in requirements.values()}
  if len(policies) != 1:
    raise ValidationError("mixed PCIe link configurations are not supported for bandwidth validation")
  width, speed = policies.pop()
  if speed not in PCIE_PER_LANE_GB_S:
    raise ValidationError(f"unsupported PCIe link speed for bandwidth validation: {speed} GT/s")
  return width * PCIE_PER_LANE_GB_S[speed] * LINK_BANDWIDTH_FRACTION

def _tinygrad_validation(
  backend, expected_count, matrix_size, burn_rounds, copy_bytes,
  minimum_tflops=0.0, minimum_bandwidth_gb_s=0.0, clock=None,
):
  _validate_limit(minimum_tflops, "minimum_tflops")
  _validate_limit(minimum_bandwidth_gb_s, "minimum_bandwidth_gb_s")
  if expected_count < 2 and minimum_bandwidth_gb_s > 0:
    raise ValidationError("GPU bandwidth validation requires at least two GPUs")
  try:
    from tinygrad import Context, Device, GlobalCounters, Tensor, TinyJit, dtypes
  except ImportError as error:
    raise ValidationError(f"the preinstalled tinygrad validation dependency is unavailable: {error}") from error
  clock = clock or time.perf_counter
  devices = tuple(f"{backend}:{index}" for index in range(expected_count))
  runtime_count = Device[backend].count()
  if runtime_count != expected_count:
    raise ValidationError(f"tinygrad sees {runtime_count} {backend} GPUs, inventory requires {expected_count}")
  first = Tensor.ones(expected_count, matrix_size, matrix_size, dtype=dtypes.half).shard(devices=devices, axis=0).contiguous()
  second = (
    Tensor.eye(matrix_size, dtype=dtypes.half).reshape(1, matrix_size, matrix_size)
    .expand(expected_count, matrix_size, matrix_size) * 2
  ).clone().shard(devices=devices, axis=0).contiguous()

  @TinyJit
  def burn(left, right):
    output = left
    for _ in range(8):
      output = output @ right
    return output

  # Cover initialization, capture, and the first replay/link before timing.
  for _ in range(3):
    output = burn(first, second).realize()
    for device in devices:
      Device[device].synchronize()
    del output

  burn_seconds = 0.0
  for _ in range(burn_rounds):
    started = clock()
    output = burn(first, second).realize()
    for device in devices:
      Device[device].synchronize()
    burn_seconds += _elapsed_seconds(clock, started)
    # CapturedJit reuses its return buffer, so verify this round before the
    # next invocation can overwrite it. Eight scale-by-two matmuls give 256.
    error = float((output - 256).abs().max().item())
    if not math.isfinite(error) or error > 0.02:
      raise ValidationError(f"gpuburn result check failed: maximum error {error}")
    del output
  flops = 8 * burn_rounds * 2 * matrix_size**3
  tflops = flops / burn_seconds / 1e12
  if tflops < minimum_tflops:
    raise ValidationError(f"GPU compute rate {tflops:.2f} TFLOPS/s per GPU is below the required {minimum_tflops:.2f} TFLOPS/s")
  del first, second

  elements = copy_bytes // 4
  copies = 0
  bandwidth = {}
  for source_index, device in enumerate(devices):
    tag = float((source_index + 1) * 1000)
    tagged_source = _pattern(Tensor, elements, dtypes.float32, device, tag)
    for destination_index, destination in enumerate(devices):
      if destination_index == source_index:
        continue
      expected = _pattern(Tensor, elements, dtypes.float32, destination, tag)
      # Match bandwidth_test.py's directly allocated contiguous buffers,
      # using a different negative payload to prime the copy path.
      copied = (tagged_source * -1).to(destination).realize()
      Device[destination].synchronize()
      copied.abs().max().item()
      del copied
      GlobalCounters.reset()
      with Context(DEBUG=2), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        copied = tagged_source.to(destination).realize()
        Device[destination].synchronize()
      elapsed = GlobalCounters.time_sum_s
      if not math.isfinite(elapsed) or elapsed <= 0:
        raise ValidationError("invalid GPU copy timing")
      rate = copy_bytes / elapsed / 1e9
      bandwidth[f"{devices[source_index]}->{destination}"] = round(rate, 3)
      error = float((copied - expected).abs().max().item())
      if not math.isfinite(error) or error != 0:
        raise ValidationError(f"Tensor.to copy check failed from {devices[source_index]} to {destination}: {error}")
      if rate < minimum_bandwidth_gb_s:
        raise ValidationError(
          f"GPU bandwidth {rate:.2f} GB/s from {devices[source_index]} to {destination} "
          f"is below the required {minimum_bandwidth_gb_s:.2f} GB/s"
        )
      copies += 1
      del copied
  return {
    "runtime_count": runtime_count,
    "burn_rounds": burn_rounds,
    "matrix_size": matrix_size,
    "burn_flops_per_gpu": flops,
    "burn_seconds": round(burn_seconds, 6),
    "tflops_per_gpu": round(tflops, 3),
    "aggregate_tflops": round(tflops * expected_count, 3),
    "minimum_tflops": minimum_tflops,
    "copy_pairs": copies,
    "copy_bytes": copy_bytes,
    "bandwidth_gb_s": bandwidth,
    "minimum_bandwidth_gb_s": minimum_bandwidth_gb_s,
  }

def _performance_warnings(details, minimum_tflops, minimum_bandwidth):
  warnings = []
  tflops = details.get("tflops_per_gpu")
  if isinstance(tflops, (int, float)) and not isinstance(tflops, bool) and tflops < minimum_tflops:
    warnings.append(f"GPU compute rate {tflops:.2f} TFLOPS/s per GPU is below the isolated {minimum_tflops:.2f} TFLOPS/s floor")
  for pair, rate in details.get("bandwidth_gb_s", {}).items():
    if isinstance(rate, (int, float)) and not isinstance(rate, bool) and rate < minimum_bandwidth:
      warnings.append(f"GPU bandwidth {rate:.2f} GB/s for {pair} is below the isolated {minimum_bandwidth:.2f} GB/s floor")
  return warnings

def configure_amd_kfd(inventory):
  """Use KFD on 9070XT instead of the raw high-BAR/P2P path."""
  if inventory.get("gpus", {}).get("model") != "9070xt":
    return False
  from tinygrad.runtime.autogen import kfd
  if getattr(kfd, "_tinybox_kfd_debug_timeout_patch", False):
    return True
  try:
    result = subprocess.run(["modprobe", "amdgpu", "runpm=0"], capture_output=True, text=True, check=False, timeout=60)
  except (OSError, subprocess.TimeoutExpired) as error:
    raise ValidationError(f"cannot load amdgpu for KFD: {error}") from error
  if result.returncode != 0:
    output = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part and part.strip())
    raise ValidationError(f"cannot load amdgpu with runtime PM disabled: {output or f'modprobe exited {result.returncode}'}")
  original_runtime_enable = kfd.AMDKFD_IOC_RUNTIME_ENABLE
  def runtime_enable(*args, **kwargs):
    try:
      return original_runtime_enable(*args, **kwargs)
    except OSError as error:
      if error.errno == errno.ETIMEDOUT:
        return None
      raise
  kfd.AMDKFD_IOC_RUNTIME_ENABLE = runtime_enable
  kfd._tinybox_kfd_debug_timeout_patch = True
  from tinygrad.helpers import DEV
  DEV.value = "KFD+AMD"
  return True

def validate_gpus(inventory, implementation=None, matrix_size=MAX_MATRIX_SIZE, burn_rounds=2, copy_bytes=DEFAULT_COPY_BYTES, enforce_performance=True):
  gpus = inventory.get("gpus", {})
  if gpus.get("status") == "none":
    if gpus.get("count") != 0:
      raise ValidationError("GPU-less inventory has a nonzero or unknown GPU count")
    return not_applicable("no GPUs are present")
  if gpus.get("status") != "known":
    raise ValidationError("GPU inventory is incomplete or unsupported")
  count = gpus.get("count")
  if not isinstance(count, int) or isinstance(count, bool) or count < 1 or len(gpus.get("devices", [])) != count:
    raise ValidationError("GPU inventory count is invalid")
  if count < 2:
    raise ValidationError("GPU bandwidth validation requires at least two GPUs")
  model = gpus.get("model")
  if model not in PERFORMANCE_LIMITS:
    raise ValidationError(f"no GPU performance policy for model: {model}")
  limits = PERFORMANCE_LIMITS[model]
  backend = BACKENDS.get(inventory.get("policy", {}).get("gpu_stack"))
  if backend is None:
    raise ValidationError("no tinygrad backend is defined for the inventoried GPU stack")
  if not isinstance(matrix_size, int) or isinstance(matrix_size, bool) or not 1 <= matrix_size <= MAX_MATRIX_SIZE:
    raise ValidationError(f"gpuburn matrix size must be between 1 and {MAX_MATRIX_SIZE}")
  if not isinstance(burn_rounds, int) or isinstance(burn_rounds, bool) or not 1 <= burn_rounds <= 16:
    raise ValidationError("gpuburn rounds must be between 1 and 16")
  if not isinstance(copy_bytes, int) or isinstance(copy_bytes, bool) or not 4096 <= copy_bytes <= MAX_COPY_BYTES or copy_bytes % 4096:
    raise ValidationError(f"GPU copy buffers must be aligned and between 4096 and {MAX_COPY_BYTES} bytes")
  minimum_bandwidth = _link_bandwidth_floor(inventory)
  implementation = implementation or _tinygrad_validation
  if implementation is _tinygrad_validation:
    configure_amd_kfd(inventory)
  minimum_tflops = limits["minimum_tflops"]
  try:
    details = dict(implementation(
      backend, count, matrix_size, burn_rounds, copy_bytes,
      minimum_tflops=minimum_tflops if enforce_performance else 0.0,
      minimum_bandwidth_gb_s=minimum_bandwidth if enforce_performance else 0.0,
    ))
  except ValidationError:
    raise
  except Exception as error:
    raise ValidationError(f"GPU validation failed: {type(error).__name__}: {error}") from error
  warnings = _performance_warnings(details, minimum_tflops, minimum_bandwidth)
  if enforce_performance and warnings:
    raise ValidationError(warnings[0])
  details.update(
    minimum_tflops=minimum_tflops,
    minimum_bandwidth_gb_s=minimum_bandwidth,
    performance_enforced=enforce_performance,
    performance_warnings=warnings,
  )
  return passed(backend=backend, model=model, **details)

def _watch_isolated_parent(parent_pid):
  while os.getppid() == parent_pid:
    time.sleep(0.1)
  try:
    os.killpg(os.getpid(), signal.SIGKILL)
  except ProcessLookupError:
    pass

def _isolated_gpu_process(parent_pid, channel, inventory, matrix_size, burn_rounds, copy_bytes, enforce_performance):
  os.setsid()
  threading.Thread(target=_watch_isolated_parent, args=(parent_pid,), daemon=True).start()
  try:
    result = validate_gpus(
      inventory, matrix_size=matrix_size, burn_rounds=burn_rounds, copy_bytes=copy_bytes,
      enforce_performance=enforce_performance,
    )
  except BaseException as error:
    channel.put((False, error))
  else:
    channel.put((True, result))

def _signal_isolated_process(process, signum):
  if process.pid is None:
    return
  try:
    os.killpg(process.pid, signum)
  except ProcessLookupError:
    pass

def validate_gpus_isolated(
  inventory, matrix_size=MAX_MATRIX_SIZE, burn_rounds=2, copy_bytes=DEFAULT_COPY_BYTES,
  enforce_performance=True, timeout=300,
):
  if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 3600:
    raise ValidationError("isolated GPU validation timeout must be between 0 and 3600 seconds")
  context = multiprocessing.get_context("spawn")
  channel = context.Queue()
  process = context.Process(
    target=_isolated_gpu_process,
    args=(os.getpid(), channel, inventory, matrix_size, burn_rounds, copy_bytes, enforce_performance),
  )
  process.start()
  try:
    process.join(timeout)
    if process.is_alive():
      raise ValidationError(f"GPU validation exceeded {timeout} seconds")
    try:
      success, value = channel.get(timeout=1)
    except queue.Empty as error:
      raise ValidationError(f"GPU validation exited unexpectedly with status {process.exitcode}") from error
    if not success:
      if isinstance(value, ValidationError):
        raise value
      raise ValidationError(f"GPU validation failed: {type(value).__name__}: {value}")
    return value
  finally:
    if process.is_alive():
      _signal_isolated_process(process, signal.SIGTERM)
      process.join(0.1)
    if process.is_alive():
      _signal_isolated_process(process, signal.SIGKILL)
      process.join(5)
    process.join()
    channel.close()
