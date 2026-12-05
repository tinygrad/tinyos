from tinybox_validation.progress import format_duration

def configuration_lines(inventory):
  inventory = inventory or {}
  platform = inventory.get("platform") or inventory.get("status", {}).get("platform", "unknown")
  gpus = inventory.get("gpus", {})
  if gpus.get("status") == "none":
    gpu_line = "no GPUs"
  elif gpus.get("status") == "known":
    gpu_line = f"{gpus.get('count')}x {gpus.get('model') or 'unknown GPU'}"
  else:
    gpu_line = f"GPUs {gpus.get('status', 'unknown')}"
  memory = inventory.get("memory", {})
  capacity = memory.get("capacity_gb")
  memory_line = f"{capacity}GB {memory.get('type') or 'RAM'}" if capacity is not None else "RAM unknown"
  return [str(platform), gpu_line, memory_line]

def max_temperature(report):
  samples = (report or {}).get("monitoring", {}).get("samples", [])
  values = [
    value for sample in samples for value in sample.get("temperatures_c", {}).values()
    if isinstance(value, (int, float)) and not isinstance(value, bool)
  ]
  return f"{max(values):g}C" if values else "N/A"

def failure_details(report, stage):
  for name, component in (report or {}).get("components", {}).items():
    if component.get("status") == "fail":
      reason = component.get("reason") or name
      return name, reason
  return stage, stage

def short_reason(reason):
  reason = str(reason).splitlines()[0].strip()
  return reason if len(reason) <= 48 else reason[:47].rstrip() + "…"

def result_lines(inventory, quick=None, stress=None, failed_stage=None, failure_report=None):
  lines = configuration_lines(inventory)
  if failed_stage is not None:
    component, reason = failure_details(failure_report, failed_stage)
    lines.extend(["", f"{failed_stage}: FAIL", short_reason(reason or component), f"Max temp: {max_temperature(stress)}"])
  else:
    stress_status = stress.get("status", "unknown") if stress else "not run"
    if stress and stress.get("elapsed_seconds") is not None:
      stress_status += f" {format_duration(stress['elapsed_seconds'])}"
    lines.extend([
      "",
      f"Quick: {(quick or {}).get('status', 'unknown')}",
      f"Stress: {stress_status}",
      f"Max temp: {max_temperature(stress)}",
    ])
  return lines

def notify_result(inventory, quick=None, stress=None, failed_stage=None, failure_report=None):
  try:
    from tinybox_display.client import send
    send("text", *result_lines(inventory, quick, stress, failed_stage, failure_report))
    return True
  except (ImportError, OSError):
    return False
