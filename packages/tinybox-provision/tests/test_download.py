import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from tinybox_provision.download import download_firmware
from tinybox_provision.errors import ProvisionError


def sha256(content):
  return hashlib.sha256(content).hexdigest()


def component(name, content):
  image = f"{name}.img"
  archive = f"{name}.zip"
  buffer = io.BytesIO()
  with zipfile.ZipFile(buffer, "w") as bundle:
    bundle.writestr(image, content)
  archive_content = buffer.getvalue()
  return {
    "image": image,
    "sha256": sha256(content),
    "archive": archive,
    "archive_sha256": sha256(archive_content),
    "url": f"https://example.test/{archive}",
  }, archive_content


class DownloadTests(unittest.TestCase):
  def setUp(self):
    self.bmc, bmc_archive = component("bmc", b"bmc firmware")
    self.bios, bios_archive = component("bios", b"bios firmware")
    self.archives = {self.bmc["url"]: bmc_archive, self.bios["url"]: bios_archive}
    self.policy = {"board": "TEST", "bmc": self.bmc, "bios": self.bios}

  def opener(self, url, timeout):
    self.assertEqual(timeout, 60)
    return io.BytesIO(self.archives[url])

  def test_download_verifies_and_reuses_cached_images(self):
    with tempfile.TemporaryDirectory() as directory:
      destination = Path(directory) / "firmware"
      messages = []
      self.assertEqual(download_firmware(destination, self.policy, self.opener, progress=messages.append), destination)
      self.assertEqual(sum(message.startswith("downloading ") for message in messages), 2)
      self.assertEqual((destination / "bmc.img").read_bytes(), b"bmc firmware")
      self.assertEqual((destination / "bios.img").read_bytes(), b"bios firmware")
      self.assertEqual(json.loads((destination / "manifest.json").read_text())["board"], "TEST")

      (destination / "bmc.img").write_bytes(b"corrupt")
      def unexpected_download(*args, **kwargs):
        self.fail("verified archives should not be downloaded again")
      download_firmware(destination, self.policy, unexpected_download)
      self.assertEqual((destination / "bmc.img").read_bytes(), b"bmc firmware")

  def test_archive_checksum_failure_does_not_install_image(self):
    self.bmc["archive_sha256"] = "0" * 64
    with tempfile.TemporaryDirectory() as directory:
      with self.assertRaisesRegex(ProvisionError, "sha256 mismatch"):
        download_firmware(Path(directory), self.policy, self.opener)
      self.assertFalse((Path(directory) / "bmc.img").exists())

  def test_image_checksum_failure_is_fatal(self):
    self.bmc["sha256"] = "0" * 64
    with tempfile.TemporaryDirectory() as directory:
      with self.assertRaisesRegex(ProvisionError, "sha256 mismatch"):
        download_firmware(Path(directory), self.policy, self.opener)

  def test_invalid_archive_is_fatal(self):
    self.archives[self.bmc["url"]] = b"not a zip"
    self.bmc["archive_sha256"] = sha256(b"not a zip")
    with tempfile.TemporaryDirectory() as directory:
      with self.assertRaisesRegex(ProvisionError, "firmware download failed"):
        download_firmware(Path(directory), self.policy, self.opener)


if __name__ == "__main__":
  unittest.main()
