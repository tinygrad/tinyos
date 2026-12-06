import sys

def emit(progress, event, **details):
  if progress is not None:
    progress(event, details)

def _summarize(values, unit):
  return ", ".join(f"{key}={value:g}{unit}" for key, value in list(values.items())[:4]) or "unavailable"

def _numbers(values):
  return [value for value in values if isinstance(value, (int, float)) and not isinstance(value, bool)]

def _temperature_summary(values):
  groups = {}
  for key, value in values.items():
    groups.setdefault(key.split(":", 1)[0], []).append((key, value))
  ordered = [chip for chip in ("k10temp", "coretemp", "amdgpu", "nvidia") if chip in groups]
  ordered.extend(chip for chip in groups if chip not in ordered)
  parts = []
  for chip in ordered:
    readings = groups[chip]
    if chip == "k10temp":
      tctl = [value for key, value in readings if key.split(":")[1] == "Tctl"]
      parts.append(f"cpu(Tctl)={tctl[0]:g}C" if tctl else f"cpu(k10temp max)={max(value for _, value in readings):g}C")
    elif chip == "coretemp":
      parts.append(f"cpu(coretemp max)={max(value for _, value in readings):g}C")
    else:
      parts.append(f"{chip} max={max(value for _, value in readings):g}C")
  return ", ".join(parts) or "unavailable"

def _rate_summary(values, unit):
  values = _numbers(values)
  if not values:
    return None
  if len(values) == 1:
    return f"{values[0]:g}{unit}"
  return f"min/avg {min(values):g}/{sum(values) / len(values):g}{unit}"

def _workload_details(workload):
  return workload.get("last", {}).get("details", {})

def _read_rates(workload):
  reads = _workload_details(workload).get("reads", {})
  return _numbers(read.get("sequential_read_mb_s") for read in reads.values())

def _workload_summary(workloads):
  parts = []
  gpu = workloads.get("gpus")
  if gpu:
    details = _workload_details(gpu)
    metrics = []
    tflops = _numbers([details.get("tflops_per_gpu")])
    if tflops:
      metrics.append(f"{tflops[0]:g} TFLOPS/s/GPU")
    bandwidth = _rate_summary(details.get("bandwidth_gb_s", {}).values(), " GB/s")
    if bandwidth:
      metrics.append(f"copy {bandwidth}")
    if details.get("performance_warnings"):
      metrics.append("below isolated floor")
    if metrics:
      parts.append(f"gpu r{gpu.get('rounds', '?')}: {', '.join(metrics)}")
  for name, label in (("disks", "disk"), ("raid", "RAID")):
    workload = workloads.get(name)
    if workload:
      rates = _rate_summary(_read_rates(workload), " MB/s")
      if rates:
        parts.append(f"{label} r{workload.get('rounds', '?')} read {rates}")
  return "; ".join(parts)

def human_progress(event, details):
  stage = details.get("stage", "validation")
  if event == "start":
    suffix = f" for {details['duration']:g}s" if details.get("duration") is not None else ""
    print(f"{stage}: starting{suffix}", file=sys.stderr, flush=True)
  elif event == "component-start":
    print(f"{stage}: running {details['component']}", file=sys.stderr, flush=True)
  elif event == "component-end":
    suffix = f", {details['rounds']} rounds" if details.get("rounds") is not None else ""
    reason = f" ({details['reason']})" if details.get("reason") else ""
    print(f"{stage}: {details['component']} {details['status']}{suffix}{reason}", file=sys.stderr, flush=True)
  elif event == "sample":
    temperatures = _temperature_summary(details.get("temperatures_c", {}))
    fans = _summarize(details.get("fans_rpm", {}), "rpm")
    fan_error = f"; fan monitoring: {details['fan_error']}" if details.get("fan_error") else ""
    workloads = _workload_summary(details.get("workloads", {}))
    workload_suffix = f"; {workloads}" if workloads else ""
    print(
      f"stress: {details['elapsed_seconds']:g}/{details['requested_seconds']:g}s; "
      f"remaining {max(0, details['requested_seconds'] - details['elapsed_seconds']):g}s; "
      f"temperatures {temperatures}; fans {fans}{fan_error}{workload_suffix}",
      file=sys.stderr, flush=True,
    )

  elif event == "bmc-start":
    print("provisioning: applying BMC credentials", file=sys.stderr, flush=True)
  elif event == "end":
    suffix = f": {details['error']}" if details.get("error") else ""
    print(f"{stage}: {details['status']}{suffix}", file=sys.stderr, flush=True)

def provisioning_progress(event, details):
  human_progress(event, details)
  display_progress(event, details)
def format_duration(seconds):
  seconds = max(0, int(round(seconds)))
  hours, remainder = divmod(seconds, 3600)
  minutes, seconds = divmod(remainder, 60)
  if hours:
    return f"{hours}h{minutes:02d}m" if minutes else f"{hours}h"
  if minutes:
    return f"{minutes}m{seconds:02d}s" if seconds else f"{minutes}m"
  return f"{seconds}s"


def display_progress(event, details):
  try:
    from tinybox_display.client import send
  except ImportError:
    return
  stage = details.get("stage", "validation")
  try:
    if event == "start" and stage == "stress":
      send("text", "Stress 0s", f"remaining {format_duration(details['duration'])}")
    elif event == "sample":
      remaining = max(0, details["requested_seconds"] - details["elapsed_seconds"])
      send("text", f"Stress {format_duration(details['elapsed_seconds'])}/{format_duration(details['requested_seconds'])}", f"remaining {format_duration(remaining)}")
    elif event == "component-start" and stage in {"quick", "stress"}:
      send("text", f"{stage}: {details['component']}")
    elif event == "bmc-start":
      send("text", "BMC credentials")
    elif event == "end":
      send("text", f"{stage}: {details['status']}")
  except OSError:
    pass


