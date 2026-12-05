import hashlib
import json
import os
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from tinybox_provision.errors import ProvisionError

POLICY_PATH = Path(__file__).with_name("firmware") / "policy.json"
DOWNLOAD_DIR = Path("/var/lib/tinybox/firmware")

def _matches(path, expected):
  if not path.is_file():
    return False
  digest = hashlib.sha256()
  with path.open("rb") as source:
    while chunk := source.read(1024 * 1024):
      digest.update(chunk)
  return digest.hexdigest() == expected

def _copy_verified(source, destination, expected):
  destination.parent.mkdir(parents=True, exist_ok=True)
  temporary = None
  digest = hashlib.sha256()
  try:
    with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=f".{destination.name}.", delete=False) as output:
      temporary = Path(output.name)
      while chunk := source.read(1024 * 1024):
        digest.update(chunk)
        output.write(chunk)
    if digest.hexdigest() != expected:
      raise ProvisionError(f"sha256 mismatch for {destination.name}")
    os.replace(temporary, destination)
  finally:
    if temporary is not None:
      temporary.unlink(missing_ok=True)

def _write_manifest(destination, policy):
  temporary = None
  try:
    with tempfile.NamedTemporaryFile(dir=destination, prefix=".manifest.", mode="w", encoding="utf-8", delete=False) as output:
      temporary = Path(output.name)
      json.dump(policy, output, indent=2, sort_keys=True)
      output.write("\n")
    os.replace(temporary, destination / "manifest.json")
  finally:
    if temporary is not None:
      temporary.unlink(missing_ok=True)

def download_firmware(destination=DOWNLOAD_DIR, policy=None, opener=None, progress=None):
  destination = Path(destination)
  policy = policy if policy is not None else json.loads(POLICY_PATH.read_text(encoding="utf-8"))
  opener = opener or urllib.request.urlopen
  try:
    destination.mkdir(parents=True, exist_ok=True)
    for name in ("bmc", "bios"):
      component = policy[name]
      image = destination / component["image"]
      if _matches(image, component["sha256"]):
        if progress:
          progress(f"using verified {image.name}")
        continue
      archive = destination / "archives" / component["archive"]
      if not _matches(archive, component["archive_sha256"]):
        if progress:
          progress(f"downloading {component['url']}")
        with opener(component["url"], timeout=60) as response:
          _copy_verified(response, archive, component["archive_sha256"])
      with zipfile.ZipFile(archive) as bundle:
        with bundle.open(component["image"]) as source:
          _copy_verified(source, image, component["sha256"])
      if progress:
        progress(f"verified {image.name}")
    _write_manifest(destination, policy)
    return destination
  except ProvisionError:
    raise
  except (OSError, KeyError, urllib.error.URLError, zipfile.BadZipFile) as error:
    raise ProvisionError(f"firmware download failed: {error}") from error
