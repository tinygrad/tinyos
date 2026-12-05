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
      f"remaining {max(0, details['requested_seconds'] - details['elapsed_seconds']):g}s; "
      f"temperatures {temperatures}; fans {fans}",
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


