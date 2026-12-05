import argparse
import json
import sys

from tinybox_provision.errors import ProvisionError
from tinybox_provision.firmware import update_firmware
from tinybox_provision.runner import DEFAULT_INVENTORY, load_json, run_provision

def main(argv=None):
  parser = argparse.ArgumentParser(
    description=__doc__,
    epilog="firmware uses TINYBOX_BMC_PASSWORD (default: nimda) until final provisioning applies /root/.bmc_password",
  )
  parser.add_argument("command", nargs="?", choices=("raid", "firmware"))
  parser.add_argument("--force", action="store_true", help="wipe and recreate mdadm RAID")
  parser.add_argument("--download", action="store_true", help="download verified firmware images before updating")
  args = parser.parse_args(argv)
  if args.force and args.command != "raid":
    parser.error("--force requires the raid command")
  if args.download and args.command != "firmware":
    parser.error("--download requires the firmware command")
  try:
    if args.command == "raid":
      arguments = {"raid_only": True}
      if args.force:
        arguments["force"] = True
      result = run_provision(**arguments)
    elif args.command == "firmware":
      inventory = load_json(DEFAULT_INVENTORY, "hardware inventory")
      result = update_firmware(inventory, download=args.download, stream=True)
    else:
      result = run_provision()
    print(json.dumps(result, sort_keys=True))
  except ProvisionError as error:
    print(f"{parser.prog}: error: {error}", file=sys.stderr)
    return 1
  return 0

if __name__ == "__main__":
  raise SystemExit(main())
