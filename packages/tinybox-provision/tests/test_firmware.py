import contextlib
import io
import os
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tinybox_provision import cli
from tinybox_provision.errors import ProvisionError
from tinybox_provision.firmware import SUPPORTED_BOARD, update_firmware


def result(code, stdout=""):
  return subprocess.CompletedProcess([], code, stdout, "")


def firmware_images(directory):
  directory = Path(directory)
  images = [directory / "GENOAD24QM32-2L2T-BCM_10.11.01.ima", directory / "GENOAD24QM32-2L2T_BCM_10.08.TY01.ROM"]
  for image in images:
    image.write_bytes(b"test firmware")
  return images


class FirmwareTests(unittest.TestCase):
  def setUp(self):
    self.inventory = {"platform": "g5", "motherboard": SUPPORTED_BOARD}

  def test_current_firmware_skips_restart_and_removes_images(self):
    runner = mock.Mock(side_effect=[result(0, "bmc already up to date"), result(0, "bios already up to date")])
    with tempfile.TemporaryDirectory() as directory:
      images = firmware_images(directory)
      summary = update_firmware(self.inventory, runner, firmware_dir=directory)
      self.assertEqual(summary, {"status": "complete", "firmware": {"bmc": "current", "bios": "current"}})
      self.assertEqual(runner.call_count, 2)
      self.assertTrue(all(not image.exists() for image in images))

  def test_default_firmware_cleanup_also_removes_manifest_only(self):
    runner = mock.Mock(side_effect=[result(0, "bmc already up to date"), result(0, "bios already up to date")])
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      images = firmware_images(root)
      (root / "manifest.json").write_text("{}")
      (root / "unrelated").write_text("keep")
      with mock.patch("tinybox_provision.firmware.DEFAULT_FIRMWARE_DIR", root):
        update_firmware(self.inventory, runner, firmware_dir=root)
      self.assertTrue(all(not image.exists() for image in images))
      self.assertFalse((root / "manifest.json").exists())
      self.assertEqual((root / "unrelated").read_text(), "keep")

  def test_staged_bios_returns_restart_required_and_keeps_images(self):
    runner = mock.Mock(side_effect=[result(0, "bmc updated to 10.11.01"), result(75, "bios update staged")])
    with tempfile.TemporaryDirectory() as directory:
      images = firmware_images(directory)
      summary = update_firmware(self.inventory, runner, firmware_dir=directory)
      self.assertEqual(summary["status"], "restart required")
      self.assertEqual(summary["firmware"], {"bmc": "updated", "bios": "staged"})
      self.assertEqual(runner.call_count, 2)
      self.assertTrue(all(image.exists() for image in images))

  def test_bios_failure_does_not_restart_or_remove_images(self):
    runner = mock.Mock(side_effect=[result(0, "bmc updated"), result(2, "flash did not apply")])
    with tempfile.TemporaryDirectory() as directory:
      images = firmware_images(directory)
      with self.assertRaisesRegex(ProvisionError, "flash did not apply"):
        update_firmware(self.inventory, runner, firmware_dir=directory)
      self.assertEqual(runner.call_count, 2)
      self.assertTrue(all(image.exists() for image in images))


  def test_unsupported_board_fails_closed(self):
    runner = mock.Mock()
    self.inventory["motherboard"] = "OTHER"
    with self.assertRaisesRegex(ProvisionError, "no firmware policy"):
      update_firmware(self.inventory, runner)
    runner.assert_not_called()


  def test_firmware_directory_environment_is_respected(self):
    runner = mock.Mock(side_effect=[result(0, "bmc already up to date"), result(0, "bios already up to date")])
    with tempfile.TemporaryDirectory() as directory:
      with mock.patch.dict(os.environ, {"TINYBOX_FIRMWARE_DIR": directory}):
        update_firmware(self.inventory, runner)
      for call in runner.call_args_list:
        self.assertEqual(call.kwargs["env"]["TINYBOX_FIRMWARE_DIR"], directory)

  def test_streaming_forwards_script_output(self):
    with tempfile.TemporaryDirectory() as directory:
      scripts = Path(directory)
      (scripts / "update-bmc.sh").write_text("echo 'checking bmc'\necho 'bmc already up to date'\n")
      (scripts / "update-bios.sh").write_text("echo 'checking bios'\necho 'bios already up to date'\n")
      output = io.StringIO()
      with mock.patch("tinybox_provision.firmware.SCRIPTS", scripts):
        with contextlib.redirect_stderr(output):
          summary = update_firmware(self.inventory, firmware_dir=scripts, stream=True)
      self.assertEqual(summary["firmware"], {"bmc": "current", "bios": "current"})
      self.assertIn("checking bmc", output.getvalue())
      self.assertIn("checking bios", output.getvalue())

  def test_firmware_flow_uses_external_credentials(self):
    root = Path(__file__).resolve().parents[1] / "src/tinybox_provision/firmware"
    for name in ("update-bmc.sh", "update-bios.sh"):
      content = (root / name).read_text()
      self.assertIn('${TINYBOX_BMC_PASSWORD:-nimda}', content)
      self.assertNotIn("/root/.bmc_password", content)
      self.assertIn('candidates=("$temporary_password")', content)
    bmc = (root / "update-bmc.sh").read_text()
    bios = (root / "update-bios.sh").read_text()
    self.assertIn("applying external bmc credentials before bmc update", bmc)
    self.assertIn("'{\"action\":3}'", bios)
    self.assertNotIn("'{\"action\":1}'", bios)
    self.assertNotIn("power_on_after_flash", bios)
    self.assertLess(bmc.index("applying external bmc credentials before bmc update"), bmc.index("redfish/v1/UpdateService"))
    self.assertIn("FirmwareInventory/BMC", bmc)
    self.assertIn("'{\"action\":4}'", bios)
    self.assertNotIn("'{\"action\":2}'", bios)
    self.assertIn('ipmitool user set password 2 "$temporary_password"', bios)



  def test_scripts_use_verified_local_images(self):
    root = Path(__file__).resolve().parents[1] / "src/tinybox_provision/firmware"
    for name in ("update-bmc.sh", "update-bios.sh"):
      content = (root / name).read_text()
      self.assertNotIn("download.asrock.com", content)
      self.assertIn("/usr/share/tinybox/firmware", content)
      self.assertIn("TINYBOX_FIRMWARE_DIR", content)
      self.assertIn("sha256sum --check --status", content)

  def test_policy_pins_only_custom_images(self):
    root = Path(__file__).resolve().parents[1] / "src/tinybox_provision/firmware"
    policy = json.loads((root / "policy.json").read_text())
    self.assertEqual(policy["bmc"]["version"], "10.11.01")
    self.assertEqual(policy["bios"]["version"], "10.08.TY01")
    for name in ("bmc", "bios"):
      component = policy[name]
      self.assertNotIn("url", component)
      self.assertNotIn("archive", component)
      self.assertIn(component["image"], (root / f"update-{name}.sh").read_text())
      self.assertIn(component["sha256"], (root / f"update-{name}.sh").read_text())

  def test_bios_version_gate_distinguishes_stock_and_custom_suffixes(self):
    script = Path(__file__).resolve().parents[1] / "src/tinybox_provision/firmware/update-bios.sh"
    cases = (
      ("10.08", 2, "did not apply"),
      ("L10.08", 2, "did not apply"),
      ("10.08.TY01", 0, "already up to date"),
      ("10.08.TY02", 0, "already up to date"),
      ("10.09", 0, "already up to date"),
      ("Unknown", 1, "unrecognized current bios version"),
      ("NotSpecified", 1, "unrecognized current bios version"),
    )
    for current, expected_code, expected_output in cases:
      with self.subTest(current=current), tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        binaries = root / "bin"
        binaries.mkdir()
        (binaries / "dmidecode").write_text(
          "#!/bin/sh\n"
          "if [ \"$2\" = baseboard-product-name ]; then\n"
          f"  echo '{SUPPORTED_BOARD}'\n"
          "else\n"
          f"  echo '{current}'\n"
          "fi\n"
        )
        (binaries / "sha256sum").write_text("#!/bin/sh\nexit 0\n")
        for name in ("dmidecode", "sha256sum"):
          (binaries / name).chmod(0o755)
        firmware = root / "firmware"
        firmware.mkdir()
        (firmware / "GENOAD24QM32-2L2T_BCM_10.08.TY01.ROM").write_bytes(b"test image")
        state = root / "state"
        state.mkdir()
        (state / "bios-flash-pending").touch()
        environment = {
          **os.environ,
          "PATH": f"{binaries}:{os.environ['PATH']}",
          "TINYBOX_FIRMWARE_DIR": str(firmware),
          "TINYBOX_STATE_DIR": str(state),
        }
        completed = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=environment, timeout=10)
        self.assertEqual(completed.returncode, expected_code, completed.stdout + completed.stderr)
        self.assertIn(expected_output, completed.stdout)
        if expected_code == 1:
          self.assertTrue((state / "bios-flash-pending").exists())

  def test_bmc_noop_or_ambiguous_version_never_resets_credentials(self):
    script = Path(__file__).resolve().parents[1] / "src/tinybox_provision/firmware/update-bmc.sh"
    cases = (
      ("10.11.01", "200", 0, "already up to date"),
      ("10.11.00", "401", 1, "refusing to change credentials"),
    )
    for version, auth_code, expected_code, expected_output in cases:
      with self.subTest(version=version, auth_code=auth_code), tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        binaries = root / "bin"
        binaries.mkdir()
        commands = {
          "dmidecode": f"#!/bin/sh\necho '{SUPPORTED_BOARD}'\n",
          "sha256sum": "#!/bin/sh\nexit 0\n",
          "ethtool": "#!/bin/sh\nexit 1\n",
          "ipmitool": (
            "#!/bin/sh\n"
            "if [ \"$1\" = bmc ]; then\n"
            "  echo 'Firmware Revision         : 10.11'\n"
            "elif [ \"$1\" = lan ]; then\n"
            "  echo 'IP Address               : 192.0.2.1'\n"
            "elif [ \"$1\" = user ]; then\n"
            "  echo changed >> \"$FAKE_IPMI_LOG\"\n"
            "fi\n"
          ),
          "curl": (
            "#!/bin/sh\n"
            "for argument in \"$@\"; do url=\"$argument\"; done\n"
            "case \"$url\" in\n"
            "  */redfish/v1) exit 0 ;;\n"
            f"  */Managers) printf '%s' '{auth_code}' ;;\n"
            f"  */FirmwareInventory/BMC) printf '{{\"Version\":\"{version}\"}}' ;;\n"
            "  *) echo \"unexpected curl: $url\" >&2; exit 1 ;;\n"
            "esac\n"
          ),
        }
        for name, content in commands.items():
          (binaries / name).write_text(content)
          (binaries / name).chmod(0o755)
        firmware = root / "firmware"
        firmware.mkdir()
        (firmware / "GENOAD24QM32-2L2T-BCM_10.11.01.ima").write_bytes(b"test image")
        environment = {
          **os.environ,
          "PATH": f"{binaries}:{os.environ['PATH']}",
          "TINYBOX_FIRMWARE_DIR": str(firmware),
          "FAKE_IPMI_LOG": str(root / "credential-change"),
        }
        completed = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=environment, timeout=10)
        self.assertEqual(completed.returncode, expected_code, completed.stdout + completed.stderr)
        self.assertIn(expected_output, completed.stdout)
        self.assertFalse((root / "credential-change").exists())


class FirmwareCommandTests(unittest.TestCase):
  def setUp(self):
    self.inventory = {"platform": "g5", "motherboard": SUPPORTED_BOARD}

  def run_command(self, arguments):
    with mock.patch("tinybox_provision.cli.load_json", return_value=self.inventory) as load:
      with mock.patch("tinybox_provision.cli.update_firmware", return_value={"status": "complete"}) as update:
        with contextlib.redirect_stdout(io.StringIO()):
          cli.main(arguments)
    load.assert_called_once()
    return update

  def test_firmware_command_uses_installed_images(self):
    update = self.run_command(["firmware"])
    update.assert_called_once_with(self.inventory, stream=True)


  def test_operational_failure_omits_usage(self):
    error_output = io.StringIO()
    with mock.patch("tinybox_provision.cli.load_json", return_value=self.inventory):
      with mock.patch("tinybox_provision.cli.update_firmware", side_effect=ProvisionError("flash failed")):
        with contextlib.redirect_stderr(error_output):
          self.assertEqual(cli.main(["firmware"]), 1)
    self.assertNotIn("usage:", error_output.getvalue())
    self.assertIn("error: flash failed", error_output.getvalue())

  def test_download_option_is_removed(self):
    with contextlib.redirect_stderr(io.StringIO()):
      with self.assertRaises(SystemExit):
        cli.main(["firmware", "--download"])


if __name__ == "__main__":
  unittest.main()
