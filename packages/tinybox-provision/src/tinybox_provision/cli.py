import argparse
import json

from tinybox_provision.errors import ProvisionError
from tinybox_provision.runner import run_provision

def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("command", nargs="?", choices=("raid",))
  parser.add_argument("--force", action="store_true", help="wipe and recreate mdadm RAID")
  args = parser.parse_args(argv)
  if args.force and args.command != "raid":
    parser.error("--force requires the raid command")
  try:
    if args.command == "raid":
      arguments = {"raid_only": True}
      if args.force:
        arguments["force"] = True
      result = run_provision(**arguments)
    else:
      result = run_provision()
    print(json.dumps(result, sort_keys=True))
  except ProvisionError as error:
    parser.error(str(error))
  return 0

if __name__ == "__main__":
  raise SystemExit(main())
