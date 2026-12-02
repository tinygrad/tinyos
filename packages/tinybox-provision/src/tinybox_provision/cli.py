import argparse
import json

from tinybox_provision.errors import ProvisionError
from tinybox_provision.runner import run_provision

def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.parse_args(argv)
  try:
    print(json.dumps(run_provision(), sort_keys=True))
  except ProvisionError as error:
    parser.error(str(error))
  return 0

if __name__ == "__main__":
  raise SystemExit(main())
