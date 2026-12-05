import argparse
import json
import sys
from pathlib import Path

from tinybox_validation.progress import provisioning_progress
from tinybox_validation.quick import COMPONENTS, atomic_json, load_json, new_report, run_quick_validation, timestamp
from tinybox_validation.stress import DEFAULT_DURATION, DEFAULT_INTERVAL, new_stress_report, run_sustained_validation

DEFAULT_INVENTORY = Path("/run/tinybox/hardware.json")
DEFAULT_REPORT = Path("/var/lib/tinybox/validation.json")
DEFAULT_QUICK_REPORT = Path("/var/lib/tinybox/quick-validation.json")
DEFAULT_STRESS_REPORT = Path("/var/lib/tinybox/sustained-stress.json")


def combined_report(quick, stress=None):
  return {
    "schema_version": 1,
    "stage": "validation",
    "status": "pass" if quick["status"] == "pass" and stress and stress["status"] == "pass" else "fail",
    "started_at": quick["started_at"],
    "ended_at": stress["ended_at"] if stress else quick["ended_at"],
    "quick": quick,
    "stress": stress,
  }


def input_error(stage, error):
  return {
    "schema_version": 1,
    "stage": stage,
    "status": "fail",
    "started_at": timestamp(),
    "components": {"input": {"status": "fail", "reason": str(error) or type(error).__name__}},
  }


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("component", nargs="?", default="all", choices=("all", "quick", "stress", *COMPONENTS))
  parser.add_argument("--inventory", type=Path, default=DEFAULT_INVENTORY)
  parser.add_argument("--report", type=Path, help="combined or standalone report path")
  parser.add_argument("--quick-report", type=Path, default=DEFAULT_QUICK_REPORT)
  parser.add_argument("--stress-report", type=Path, default=DEFAULT_STRESS_REPORT)
  parser.add_argument("--duration", type=float, default=DEFAULT_DURATION, help="sustained stress duration in seconds")
  parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL, help="monitoring interval in seconds")
  args = parser.parse_args(argv)
  args.report = args.report or {
    "all": DEFAULT_REPORT,
    "quick": args.quick_report,
    "stress": args.stress_report,
  }.get(args.component, args.quick_report)

  try:
    if args.component == "all":
      inventory = load_json(args.inventory, "hardware inventory")
      quick = run_quick_validation(inventory, progress=provisioning_progress)
      atomic_json(args.quick_report, quick)
      if quick["status"] == "pass":
        stress = run_sustained_validation(inventory, duration=args.duration, interval=args.interval, progress=provisioning_progress)
        atomic_json(args.stress_report, stress)
        report = combined_report(quick, stress)
      else:
        report = combined_report(quick)
    elif args.component == "stress":
      inventory = load_json(args.inventory, "hardware inventory")
      report = run_sustained_validation(inventory, duration=args.duration, interval=args.interval, progress=provisioning_progress)
    else:
      selected = COMPONENTS if args.component == "quick" else (args.component,)
      inventory = load_json(args.inventory, "hardware inventory") if args.component in {"quick", "disks", "raid", "gpus", "pcie"} else None
      report = run_quick_validation(inventory, selected=selected, require_platform=args.component == "quick", progress=provisioning_progress)
  except Exception as error:
    stage = "validation" if args.component == "all" else ("sustained-stress" if args.component == "stress" else "quick-validation")
    report = input_error(stage, error)

  report["ended_at"] = timestamp()
  try:
    atomic_json(args.report, report)
  except OSError as error:
    print(f"tinybox-validate: cannot write report: {error}", file=sys.stderr)
    return 1
  print(json.dumps(report, sort_keys=True))
  return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
  raise SystemExit(main())
