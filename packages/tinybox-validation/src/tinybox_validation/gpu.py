import math

from tinybox_validation.errors import ValidationError
from tinybox_validation.system import not_applicable, passed

BACKENDS = {"rocm": "AMD", "cuda": "NV"}
MAX_MATRIX_SIZE = 6144
MAX_COPY_BYTES = 16 * 1024 * 1024

def _tinygrad_validation(backend, expected_count, matrix_size, burn_rounds, copy_bytes):
  try:
    from tinygrad import Device, Tensor, TinyJit, dtypes
  except ImportError as error:
    raise ValidationError(f"the preinstalled tinygrad validation dependency is unavailable: {error}") from error
  devices = tuple(f"{backend}:{index}" for index in range(expected_count))
  runtime_count = Device[backend].count()
  if runtime_count != expected_count:
    raise ValidationError(f"tinygrad sees {runtime_count} {backend} GPUs, inventory requires {expected_count}")
  first = Tensor.ones(expected_count, matrix_size, matrix_size, dtype=dtypes.half).shard(devices=devices, axis=0).contiguous()
  second = (Tensor.ones(expected_count, matrix_size, matrix_size, dtype=dtypes.half) / matrix_size).shard(devices=devices, axis=0).contiguous()

  @TinyJit
  def burn(left, right):
    output = left
    for _ in range(8):
      output = output @ right
    return output

  for _ in range(burn_rounds):
    output = burn(first, second)
    error = float((output - 1).abs().max().item())
    if not math.isfinite(error) or error > 0.02:
      raise ValidationError(f"gpuburn result check failed: maximum error {error}")
  del first, second, output

  elements = copy_bytes // 4
  sources = [
    Tensor.full((elements,), float(index + 1), dtype=dtypes.float32, device=device).realize()
    for index, device in enumerate(devices)
  ]
  copies = 0
  for source_index, source in enumerate(sources):
    for destination in devices:
      if destination == devices[source_index]:
        continue
      copied = source.to(destination).realize()
      Device[destination].synchronize()
      error = float((copied - (source_index + 1)).abs().max().item())
      if not math.isfinite(error) or error != 0:
        raise ValidationError(f"Tensor.to copy check failed from {devices[source_index]} to {destination}: {error}")
      copies += 1
      del copied
  return {"runtime_count": runtime_count, "burn_rounds": burn_rounds, "matrix_size": matrix_size, "copy_pairs": copies, "copy_bytes": copy_bytes}

def validate_gpus(inventory, implementation=None, matrix_size=MAX_MATRIX_SIZE, burn_rounds=2, copy_bytes=MAX_COPY_BYTES):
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
  backend = BACKENDS.get(inventory.get("policy", {}).get("gpu_stack"))
  if backend is None:
    raise ValidationError("no tinygrad backend is defined for the inventoried GPU stack")
  if not isinstance(matrix_size, int) or isinstance(matrix_size, bool) or not 1 <= matrix_size <= MAX_MATRIX_SIZE:
    raise ValidationError(f"gpuburn matrix size must be between 1 and {MAX_MATRIX_SIZE}")
  if not isinstance(burn_rounds, int) or isinstance(burn_rounds, bool) or not 1 <= burn_rounds <= 16:
    raise ValidationError("gpuburn rounds must be between 1 and 16")
  if not isinstance(copy_bytes, int) or isinstance(copy_bytes, bool) or not 4096 <= copy_bytes <= MAX_COPY_BYTES or copy_bytes % 4096:
    raise ValidationError(f"GPU copy buffers must be aligned and between 4096 and {MAX_COPY_BYTES} bytes")
  implementation = implementation or _tinygrad_validation
  try:
    details = implementation(backend, count, matrix_size, burn_rounds, copy_bytes)
  except ValidationError:
    raise
  except Exception as error:
    raise ValidationError(f"GPU validation failed: {type(error).__name__}: {error}") from error
  return passed(backend=backend, **details)
