import math
import subprocess
from pathlib import Path

from tinybox_validation.errors import ValidationError

def _text(path):
  try:
    return path.read_text(encoding="utf-8").strip()
  except OSError:
    return None

def _number(path, description, scale=1, required=False):
  try:
    text = path.read_text(encoding="utf-8").strip()
  except FileNotFoundError as error:
    if required:
      raise ValidationError(f"cannot read {description} from {path}: {error}") from error
    return None
  except OSError as error:
    raise ValidationError(f"cannot read {description} from {path}: {error}") from error
  try:
    value = float(text)
  except ValueError as error:
    raise ValidationError(f"invalid {description} in {path}: {text}") from error
  if value != value or value in (float("inf"), float("-inf")):
    raise ValidationError(f"invalid {description} in {path}: {text}")
  return value / scale

def _integer(path, description, required=False):
  value = _number(path, description, required=required)
  if value is None:
    return None
  if not value.is_integer():
    raise ValidationError(f"invalid {description} in {path}")
  return int(value)

def _key(chip, label, existing):
  key = f"{chip}:{label}"
  if key in existing:
    suffix = 2
    while f"{key}:{suffix}" in existing:
      suffix += 1
    key = f"{key}:{suffix}"
  return key

def _check_fault(path, description):
  value = _integer(path, description)
  if value:
    raise ValidationError(f"hardware fault reported by {path}")

def _parse_ipmi_fans(output):
  fans = {}
  for line in output.splitlines():
    fields = [field.strip() for field in line.split("|")]
    if len(fields) < 3 or fields[2].lower() != "rpm":
      continue
    name = fields[0]
    if fields[1].lower() in {"na", "n/a", "not readable", "disabled"}:
      continue
    try:
      speed = float(fields[1])
    except ValueError as error:
      raise ValidationError(f"invalid IPMI fan speed for {name or 'unnamed sensor'}: {fields[1]}") from error
    if not name or not math.isfinite(speed) or speed < 0:
      raise ValidationError(f"invalid IPMI fan speed for {name or 'unnamed sensor'}: {fields[1]}")
    fans[_key("ipmi", name, fans)] = speed
  return fans

def observe_ipmi_fans(runner=subprocess.run):
  try:
    result = runner(["ipmitool", "sensor"], capture_output=True, text=True, check=False, timeout=10)
  except (OSError, subprocess.TimeoutExpired) as error:
    raise ValidationError(f"cannot read IPMI fan sensors: {error}") from error
  if result.returncode != 0:
    output = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part and part.strip())
    raise ValidationError(f"cannot read IPMI fan sensors: {output or f'ipmitool exited {result.returncode}'}")
  return _parse_ipmi_fans(result.stdout)

def observe_hwmon(root="/sys/class/hwmon", cpu_root="/sys/devices/system/cpu"):
  root = Path(root)
  observation = {"temperatures_c": {}, "fans_rpm": {}, "fan_pwm": {}, "throttling": {}}
  try:
    chips = sorted(Path(root).iterdir())
  except OSError as error:
    raise ValidationError(f"cannot scan hardware monitoring sensors: {error}") from error

  for hwmon in chips:
    if not hwmon.is_dir():
      continue
    chip = _text(hwmon / "name") or hwmon.name
    for sensor in sorted(hwmon.glob("temp*_input")):
      prefix = sensor.name.removesuffix("_input")
      label = _text(hwmon / f"{prefix}_label") or prefix
      key = _key(chip, label, observation["temperatures_c"])
      temperature = _number(sensor, "temperature", 1000, required=True)
      if temperature is None:
        continue
      observation["temperatures_c"][key] = temperature
      for limit_name in ("max", "crit", "emergency"):
        limit = _number(hwmon / f"{prefix}_{limit_name}", "thermal limit", 1000)
        if limit and temperature >= limit:
          raise ValidationError(f"thermal limit exceeded on {key}: {temperature:g} C exceeds {limit:g} C ({limit_name})")
      _check_fault(hwmon / f"{prefix}_alarm", "temperature alarm")
      _check_fault(hwmon / f"{prefix}_fault", "temperature fault")

    for sensor in sorted(hwmon.glob("fan*_input")):
      prefix = sensor.name.removesuffix("_input")
      label = _text(hwmon / f"{prefix}_label") or prefix
      key = _key(chip, label, observation["fans_rpm"])
      speed = _number(sensor, "fan speed", required=True)
      if speed is not None:
        observation["fans_rpm"][key] = speed
      pwm = _integer(hwmon / f"pwm{prefix.removeprefix('fan')}", "fan PWM")
      if pwm is not None:
        observation["fan_pwm"][key] = pwm
      _check_fault(hwmon / f"{prefix}_fault", "fan fault")

  for counter in Path(cpu_root).glob("cpu[0-9]*/thermal_throttle/*"):
    if not counter.is_file():
      continue
    value = _integer(counter, "thermal throttling counter", required=True)
    if value is not None:
      observation["throttling"][f"{counter.parent.parent.name}/{counter.name}"] = value

  if not observation["temperatures_c"]:
    raise ValidationError("no temperature sensors are available")
  return observation
