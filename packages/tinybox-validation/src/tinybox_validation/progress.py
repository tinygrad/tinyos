import sys

def emit(progress, event, **details):
  if progress is not None:
    progress(event, details)

def _summarize(values, unit):
  return ", ".join(f"{key}={value:g}{unit}" for key, value in list(values.items())[:4]) or "unavailable"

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
    temperatures = _summarize(details.get("temperatures_c", {}), "C")
    fans = _summarize(details.get("fans_rpm", {}), "rpm")
    print(
      f"stress: {details['elapsed_seconds']:g}/{details['requested_seconds']:g}s; "
      f"temperatures {temperatures}; fans {fans}",
      file=sys.stderr, flush=True,
    )
  elif event == "bmc-start":
    print("provisioning: applying BMC credentials", file=sys.stderr, flush=True)
  elif event == "end":
    suffix = f": {details['error']}" if details.get("error") else ""
    print(f"{stage}: {details['status']}{suffix}", file=sys.stderr, flush=True)
