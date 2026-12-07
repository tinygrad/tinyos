import multiprocessing
import os
import queue
import signal
import subprocess
import threading
import time
from functools import partial
from pathlib import Path

from tinybox_validation.errors import ValidationError
from tinybox_validation.gpu import validate_gpus
from tinybox_validation.monitor import observe_hwmon, observe_ipmi_fans
from tinybox_validation.quick import timestamp
from tinybox_validation.system import MEMORY_PATTERN_NAMES, _aer_counters, _check_kernel_errors, validate_cpu, validate_disks, validate_raid, validate_memory
from tinybox_validation.progress import emit

DEFAULT_DURATION = 2 * 60 * 60
DEFAULT_INTERVAL = 15
STRESS_READ_BYTES = 256 * 1024 * 1024
MAX_DURATION = 7 * 24 * 60 * 60
ROUND_TIMEOUT = 300
MONITOR_TIMEOUT = 30
SUPERVISOR_TICK = 0.05
MAX_SAMPLES = 1024
COMPONENTS = ("cpu", "memory", "disks", "raid", "gpus")

class StressInterrupted(RuntimeError):
  pass

class SustainedMemoryCheck:
  def __init__(self):
    self.round = 0

  def __call__(self):
    pattern_index = self.round % len(MEMORY_PATTERN_NAMES)
    self.round += 1
    return validate_memory(pattern_index=pattern_index)

def observe_system():
  observation = observe_hwmon()
  try:
    observation["fans_rpm"].update(observe_ipmi_fans())
  except ValidationError as error:
    observation["fan_error"] = str(error)
  _check_kernel_errors(subprocess.run)
  return observation

def new_stress_report():
  return {
    "schema_version": 1,
    "stage": "sustained-stress",
    "status": "pass",
    "started_at": timestamp(),
    "components": {},
    "monitoring": {"samples": [], "observation_count": 0, "samples_truncated": False},
  }

def _duration(value, name, maximum):
  if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 < value <= maximum:
    raise ValidationError(f"{name} must be between 0 and {maximum} seconds")
  return value

def _watch_parent(parent_pid):
  while os.getppid() == parent_pid:
    time.sleep(0.1)
  try:
    os.killpg(os.getpid(), signal.SIGKILL)
  except ProcessLookupError:
    pass

def _start_child(parent_pid):
  os.setsid()
  threading.Thread(target=_watch_parent, args=(parent_pid,), daemon=True).start()

def _component_process(name, check, stop, state, results, parent_pid):
  _start_child(parent_pid)
  rounds = 0
  last = None
  try:
    while not stop.is_set():
      with state["lock"]:
        state["started"].value = time.monotonic()
      last = check()
      if not isinstance(last, dict):
        raise ValidationError(f"{name} returned an invalid result")
      if last.get("status") == "not-applicable":
        with state["lock"]:
          state["started"].value = 0
        results.put(("result", name, {"status": "not-applicable", "rounds": 0, "reason": last.get("reason", "not applicable")}))
        return
      if last.get("status") != "pass":
        raise ValidationError(last.get("reason") or f"{name} did not pass")
      rounds += 1
      with state["lock"]:
        state["rounds"].value = rounds
        state["started"].value = 0
      results.put(("round", name, {"rounds": rounds, "last": last}))
  except Exception as error:
    with state["lock"]:
      state["started"].value = 0
    result = {"status": "fail", "rounds": rounds, "reason": str(error) or type(error).__name__}
    if last is not None:
      result["last"] = last
    results.put(("result", name, result))
    stop.set()
    return
  result = {"status": "pass" if rounds else "not-run", "rounds": rounds}
  if not rounds:
    result["reason"] = "component did not complete a checked round"
  if last is not None:
    result["last"] = last
  results.put(("result", name, result))

def _monitor_process(monitor, aer, parent_pid, channel):
  _start_child(parent_pid)
  try:
    observation = monitor()
    counters = aer()
    if not isinstance(observation, dict) or not isinstance(counters, dict):
      raise ValidationError("hardware monitoring returned an invalid result")
    channel.put((True, (observation, counters)))
  except BaseException as error:
    channel.put((False, error))

def _signal_group(process, sig):
  if process.pid is None:
    return
  try:
    os.killpg(process.pid, sig)
  except ProcessLookupError:
    pass

def _kill_group(process):
  _signal_group(process, signal.SIGTERM)
  process.join(0.1)
  _signal_group(process, signal.SIGKILL)
  process.join(5)

def _call_monitor(context, monitor, aer, parent_pid, timeout):
  channel = context.Queue()
  process = context.Process(target=_monitor_process, args=(monitor, aer, parent_pid, channel))
  process.start()
  try:
    process.join(timeout)
    if process.is_alive():
      raise ValidationError(f"hardware monitoring exceeded {timeout} seconds")
    try:
      success, value = channel.get(timeout=0.1)
    except queue.Empty as error:
      raise ValidationError(f"hardware monitoring exited unexpectedly with status {process.exitcode}") from error
    if not success:
      raise value
    return value
  finally:
    _kill_group(process)
    channel.close()

def _collect_results(channel, results, latest):
  while True:
    try:
      kind, name, value = channel.get_nowait()
    except queue.Empty:
      return
    if kind == "round":
      latest[name] = value
    else:
      results[name] = value

def _throttling_issue(baseline, current):
  if not isinstance(current, dict):
    return "counter data unavailable"
  for key in baseline:
    if key not in current:
      return f"counter disappeared: {key}"
  for key, value in current.items():
    if isinstance(value, (int, float)) and value > baseline.get(key, 0):
      return f"counter increased: {key}"
  return None

def _signal_handlers():
  previous = {}
  def interrupt(signum, frame):
    raise StressInterrupted(f"received {signal.Signals(signum).name}")
  try:
    for signum in (signal.SIGTERM, signal.SIGHUP):
      previous[signum] = signal.getsignal(signum)
      signal.signal(signum, interrupt)
  except ValueError:
    for signum, handler in previous.items():
      signal.signal(signum, handler)
    return {}
  return previous

def run_sustained_validation(
  inventory,
  duration=DEFAULT_DURATION,
  interval=DEFAULT_INTERVAL,
  round_timeout=ROUND_TIMEOUT,
  monitor_timeout=MONITOR_TIMEOUT,
  checks=None,
  monitor=None,
  aer=None,
  require_platform=True,
  progress=None,
):
  duration = _duration(duration, "stress duration", MAX_DURATION)
  interval = _duration(interval, "monitoring interval", 3600)
  round_timeout = _duration(round_timeout, "round timeout", 3600)
  monitor_timeout = _duration(monitor_timeout, "monitoring timeout", 300)
  if interval < 0.01:
    raise ValidationError("monitoring interval must be at least 0.01 seconds")
  report = new_stress_report()
  report["requested_seconds"] = duration
  report["monitoring"]["interval_seconds"] = interval
  started = time.monotonic()
  emit(progress, "start", stage="stress", duration=duration)

  def finalize():
    report["monitoring"]["sample_count"] = report["monitoring"]["observation_count"]
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    report["ended_at"] = timestamp()
    emit(progress, "end", stage="stress", status=report["status"], error=report["monitoring"].get("error"))
    return report

  if require_platform and inventory.get("status", {}).get("platform") != "known":
    report["status"] = "fail"
    report["components"]["inventory"] = {"status": "fail", "reason": "hardware platform is unknown or unsupported"}
    return finalize()

  checks = checks or {
    "cpu": partial(validate_cpu, seconds=min(60, max(1, int(interval)))),
    "memory": SustainedMemoryCheck(),
    "disks": partial(validate_disks, inventory, read_bytes=STRESS_READ_BYTES),
    "raid": partial(validate_raid, inventory, read_bytes=STRESS_READ_BYTES),
    "gpus": partial(validate_gpus, inventory, enforce_performance=False),
  }
  if set(checks) != set(COMPONENTS):
    raise ValidationError(f"stress checks must be exactly {', '.join(COMPONENTS)}")
  monitor = monitor or observe_system
  aer = aer or partial(_aer_counters, Path("/sys/bus/pci/devices"))
  context = multiprocessing.get_context("spawn")
  stop = context.Event()
  channel = context.Queue()
  results = {}
  latest = {}
  processes = {}
  states = {}
  signaled = set()
  survivors = set()
  parent_pid = os.getpid()
  previous_handlers = _signal_handlers()
  samples = report["monitoring"]["samples"]
  deadline_complete = False

  def sample():
    observation, counters = _call_monitor(context, monitor, aer, parent_pid, monitor_timeout)
    _collect_results(channel, results, latest)
    value = dict(observation)
    value["timestamp"] = timestamp()
    value["elapsed_seconds"] = round(time.monotonic() - started, 3)
    value["aer_counters"] = counters
    value["workloads"] = {name: dict(workload) for name, workload in latest.items()}
    throttled = _throttling_issue(samples[0].get("throttling", {}), value.get("throttling", {})) if samples else None
    if throttled:
      raise ValidationError(f"thermal throttling {throttled}")
    report["monitoring"]["observation_count"] += 1
    if len(samples) < MAX_SAMPLES:
      samples.append(value)
    else:
      samples[-1] = value
      report["monitoring"]["samples_truncated"] = True
    emit(
      progress, "sample", stage="stress", requested_seconds=duration, elapsed_seconds=value["elapsed_seconds"],
      temperatures_c=value.get("temperatures_c", {}), fans_rpm=value.get("fans_rpm", {}),
      fan_error=value.get("fan_error"), workloads=value["workloads"],
    )

  def shutdown():
    stop.set()
    for process in processes.values():
      process.join(0.05)
    for name, process in processes.items():
      if process.is_alive():
        signaled.add(name)
      _signal_group(process, signal.SIGTERM)
    for process in processes.values():
      process.join(0.1)
    for process in processes.values():
      _signal_group(process, signal.SIGKILL)
    for name, process in processes.items():
      process.join(5)
      if process.is_alive():
        survivors.add(name)
    _collect_results(channel, results, latest)

  deadline = started + duration
  next_sample = started + interval
  try:
    sample()
    for name in COMPONENTS:
      states[name] = {"lock": context.Lock(), "started": context.Value("d", 0.0), "rounds": context.Value("Q", 0)}
      process = context.Process(target=_component_process, args=(name, checks[name], stop, states[name], channel, parent_pid))
      process.start()
      emit(progress, "component-start", stage="stress", component=name)
      processes[name] = process

    while not stop.is_set():
      now = time.monotonic()
      _collect_results(channel, results, latest)
      next_timeout = min(deadline, next_sample) - now
      for name, process in processes.items():
        if name in results:
          continue
        if process.exitcode is not None:
          process.join(0.01)
          _collect_results(channel, results, latest)
          if name not in results:
            results[name] = {"status": "fail", "rounds": states[name]["rounds"].value, "reason": f"worker exited unexpectedly with status {process.exitcode}"}
            stop.set()
            break
        with states[name]["lock"]:
          round_started = states[name]["started"].value
        if round_started and now - round_started >= round_timeout:
          results[name] = {"status": "fail", "rounds": states[name]["rounds"].value, "reason": f"round exceeded {round_timeout} seconds"}
          stop.set()
          break
        if round_started:
          next_timeout = min(next_timeout, round_started + round_timeout - now)
      if stop.is_set():
        break
      now = time.monotonic()
      if now >= deadline:
        deadline_complete = True
        break
      next_timeout = min(next_timeout, deadline - now, next_sample - now, SUPERVISOR_TICK)
      if next_timeout > 0 and stop.wait(next_timeout):
        break
      if time.monotonic() >= next_sample:
        sample()
        next_sample = time.monotonic() + interval
  except KeyboardInterrupt:
    report["status"] = "fail"
    report["monitoring"]["error"] = "interrupted"
  except Exception as error:
    report["status"] = "fail"
    report["monitoring"]["error"] = str(error) or type(error).__name__
  finally:
    shutdown()

  failure_recorded = report["status"] == "fail" or any(result.get("status") == "fail" for result in results.values())
  for name in COMPONENTS:
    if name in results and failure_recorded and results[name].get("status") == "not-run":
      results[name] = {"status": "stopped", "rounds": results[name].get("rounds", 0), "reason": "validation aborted elsewhere"}
    if name not in states:
      continue
    process = processes[name]
    rounds = states[name]["rounds"].value
    if name in survivors:
      results[name] = {"status": "fail", "rounds": rounds, "reason": "component could not be terminated"}
    elif name not in results:
      if deadline_complete and name in signaled and process.exitcode in (-signal.SIGTERM, -signal.SIGKILL):
        results[name] = (
          {"status": "pass", "rounds": rounds, "stopped_at_deadline": True} if rounds else
          {"status": "fail", "rounds": 0, "reason": "component did not complete a checked round"}
        )
      elif failure_recorded and name in signaled and process.exitcode in (-signal.SIGTERM, -signal.SIGKILL):
        results[name] = {"status": "stopped", "rounds": rounds, "reason": "validation aborted elsewhere"}
      elif process.exitcode is not None:
        results[name] = {"status": "fail", "rounds": rounds, "reason": f"worker exited unexpectedly with status {process.exitcode}"}
      else:
        results[name] = {"status": "fail", "rounds": rounds, "reason": "component did not return a result"}
    report["components"][name] = results[name]
    emit(progress, "component-end", stage="stress", component=name, status=results[name]["status"], rounds=results[name].get("rounds"), reason=results[name].get("reason"))
    if results[name]["status"] not in {"pass", "not-applicable", "stopped"}:
      report["status"] = "fail"

  if report["status"] == "pass":
    try:
      sample()
    except KeyboardInterrupt:
      report["status"] = "fail"
      report["monitoring"]["error"] = "interrupted"
    except Exception as error:
      report["status"] = "fail"
      report["monitoring"]["error"] = str(error) or type(error).__name__
  channel.close()
  for signum, handler in previous_handlers.items():
    signal.signal(signum, handler)

  return finalize()
