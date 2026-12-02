import argparse
import logging
import sys
from pathlib import Path

from tinybox_display.client import DEFAULT_SOCKET, send
from tinybox_display.bmc import DEFAULT_CREDENTIALS
from tinybox_display.stats import DEFAULT_INVENTORY

def parser():
  result = argparse.ArgumentParser(description=__doc__)
  result.add_argument("--socket", type=Path, default=DEFAULT_SOCKET)
  commands = result.add_subparsers(dest="command", required=True)
  serve = commands.add_parser("serve", help="run the display service")
  serve.add_argument("--inventory", type=Path, default=DEFAULT_INVENTORY)
  serve.add_argument("--bmc-credentials", type=Path, default=DEFAULT_CREDENTIALS)
  serve.add_argument("--ignore-inventory", action="store_true")
  for name in ("text", "atext"):
    command = commands.add_parser(name, help=f"send {name} to the display")
    command.add_argument("lines", nargs="+")
  for name in ("status", "sleep"):
    commands.add_parser(name, help=f"switch the display to {name}")
  return result

def main(argv=None):
  logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
  args = parser().parse_args(argv)
  if args.command == "serve":
    from tinybox_display.service import serve
    return serve(args.socket, args.inventory, args.ignore_inventory, credentials_path=args.bmc_credentials)
  try:
    send(args.command, *getattr(args, "lines", []), socket_path=args.socket)
  except (OSError, ValueError) as error:
    print(f"tinybox-display: {error}", file=sys.stderr)
    return 1
  return 0

if __name__ == "__main__":
  raise SystemExit(main())
