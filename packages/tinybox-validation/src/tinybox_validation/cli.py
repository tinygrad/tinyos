import argparse
import json
import sys
from pathlib import Path

from tinybox_validation.quick import COMPONENTS, atomic_json, load_json, new_report, run_quick_validation, timestamp

DEFAULT_INVENTORY = Path("/run/tinybox/hardware.json")
DEFAULT_EXPECTATIONS = Path("/etc/tinybox/pcie-expectations.json")
DEFAULT_REPORT = Path("/var/lib/tinybox/quick-validation.json")

def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("component", nargs="?", default="quick", choices=("quick", *COMPONENTS))
  parser.add_argument("--inventory", type=Path, default=DEFAULT_INVENTORY)
  parser.add_argument("--pcie-expectations", type=Path, default=DEFAULT_EXPECTATIONS)
  parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
  args = parser.parse_args(argv)
  try:
    selected = COMPONENTS if args.component == "quick" else (args.component,)
    inventory = load_json(args.inventory, "hardware inventory") if args.component in {"quick", "drives", "gpus", "pcie"} else None
    expectations = load_json(args.pcie_expectations, "PCIe expectations") if args.component in {"quick", "pcie"} else None
    report = run_quick_validation(inventory, expectations, selected=selected, require_platform=args.component == "quick")
  except Exception as error:
    report = new_report()
    report["status"] = "fail"
    report["components"]["input"] = {"status": "fail", "reason": str(error) or type(error).__name__}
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
