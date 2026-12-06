import hashlib
import io
import json
import subprocess
import tarfile
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest import mock

from tinybox_provision.logs import build_bundle, load_config, recover_password, upload_bundle


class LogTests(unittest.TestCase):
  def setUp(self):
    self.temporary = tempfile.TemporaryDirectory()
    self.root = Path(self.temporary.name)
    self.inventory = self.root / "hardware.json"
    self.inventory.write_text(json.dumps({"storage": {"devices": [{"role": "boot", "serial": "BOOT-NVME-SERIAL"}]}}))
    self.dmi = self.root / "dmi"
    self.dmi.mkdir()
    (self.dmi / "board_serial").write_text("BASEBOARD-SERIAL\n")
    self.hardware = {"id": "core", "children": [{"id": "memory", "children": [{"serial": "DIMM-2"}, {"serial": "DIMM-1"}, {"serial": "DIMM-1"}]}]}
    self.runner = mock.Mock()
    self.runner.side_effect = self.run_command

  def run_command(self, argv, **kwargs):
    output = json.dumps(self.hardware).encode() if argv[0] == "lshw" else (argv[0] + " output\n").encode()
    return subprocess.CompletedProcess(argv, 0, output, b"")

  def test_bundle_contains_logs_and_recovers_password(self):
    quick = self.root / "quick.json"
    quick.write_text('{"status":"pass"}\n')
    with mock.patch("tinybox_provision.logs.REPORT_PATHS", (str(quick),)):
      bundle, serial = build_bundle(self.inventory, self.runner, self.dmi)
    self.assertEqual(serial, "BASEBOARD-SERIAL")
    with tarfile.open(bundle, "r:gz") as archive:
      names = set(archive.getnames())
      self.assertIn("credential-input.json", names)
      self.assertIn("journal-provision.log", names)
      self.assertIn("kernel.log", names)
      self.assertIn("reports/quick.json", names)
      inputs = json.load(archive.extractfile("credential-input.json"))
    self.assertEqual(inputs, {
      "schema_version": 1,
      "baseboard_serial": "BASEBOARD-SERIAL",
      "dimm_serials": ["DIMM-1", "DIMM-2"],
      "boot_nvme_serial": "BOOT-NVME-SERIAL",
    })
    expected = "baseboard=BASEBOARD-SERIAL\ndimm=DIMM-1\ndimm=DIMM-2\nboot-nvme=BOOT-NVME-SERIAL\n"
    self.assertEqual(recover_password(bundle), hashlib.sha256(expected.encode()).hexdigest()[:12])
    bundle.unlink()

  def test_upload_has_no_authentication_and_streams_file(self):
    bundle = self.root / "bundle.tar.gz"
    bundle.write_bytes(b"logs")
    seen = {}
    def respond(request, timeout):
      seen["request"] = request
      seen["body"] = request.data.read()
      seen["timeout"] = timeout
      return nullcontext(io.BytesIO(b'{"name":"archive.tar.gz"}\n'))
    with mock.patch("tinybox_provision.logs.urllib.request.urlopen", side_effect=respond):
      result = upload_bundle(bundle, "box_A-1", "http://logserver/upload", timeout=7)
    request = seen["request"]
    headers = {key.lower(): value for key, value in request.header_items()}
    self.assertNotIn("authorization", headers)
    self.assertEqual(headers["x-serial"], "box_A-1")
    self.assertEqual(headers["content-length"], "4")
    self.assertEqual(seen["body"], b"logs")
    self.assertEqual(seen["timeout"], 7)
    self.assertEqual(result["serial"], "box_A-1")

  def test_default_url_is_baked_in_and_can_be_disabled(self):
    with mock.patch.dict("os.environ", {}, clear=True):
      self.assertEqual(load_config(self.root / "missing")["url"], "http://192.168.52.11:8877/upload")
    with mock.patch.dict("os.environ", {"TINYBOX_LOG_URL": "off"}):
      self.assertEqual(load_config(self.root / "missing")["url"], "off")

  def test_config_accepts_only_url(self):
    with mock.patch.dict("os.environ", {}, clear=True):
      config = self.root / "logserver"
      config.write_text("URL=http://logserver/upload\n")
      self.assertEqual(load_config(config), {"url": "http://logserver/upload"})
      config.write_text("TOKEN=not-allowed\n")
      with self.assertRaisesRegex(Exception, "unknown logserver config key"):
        load_config(config)


if __name__ == "__main__":
  unittest.main()
