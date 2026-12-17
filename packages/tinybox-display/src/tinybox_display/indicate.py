import argparse
import sys
from pathlib import Path

from tinybox_display.client import DEFAULT_SOCKET, send

DEFAULT_BOARD_SERIAL = Path("/sys/class/dmi/id/board_serial")

class IndicateError(RuntimeError):
  pass

def identification_label(path=DEFAULT_BOARD_SERIAL):
  try:
    label = Path(path).read_text(encoding="utf-8").strip()
  except OSError as error:
    raise IndicateError(f"cannot read baseboard serial from {path}: {error}") from error
  if not label:
    raise IndicateError(f"baseboard serial in {path} is empty")
  return label

def main(argv=None):
  parser = argparse.ArgumentParser(
    description=__doc__,
    epilog="Restore the normal screen with 'tinybox-display sleep'.",
  )
  parser.add_argument("label", nargs="?", help="text to display instead of the baseboard serial")
  parser.add_argument("--socket", type=Path, default=DEFAULT_SOCKET)
  args = parser.parse_args(argv)
  try:
    label = args.label or identification_label()
    send("text", "*** THIS BOX ***", label, socket_path=args.socket)
  except (IndicateError, OSError, ValueError) as error:
    print(f"tinybox-indicate: {error}", file=sys.stderr)
    return 1
  return 0

if __name__ == "__main__":
  raise SystemExit(main())
