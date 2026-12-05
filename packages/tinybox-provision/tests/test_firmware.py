import contextlib
import io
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


class FirmwareTests(unittest.TestCase):
  def setUp(self):
    self.inventory = {"platform": "g5", "motherboard": SUPPORTED_BOARD}

  def test_current_firmware_skips_restart(self):
    runner = mock.Mock(side_effect=[result(0, "bmc already up to date"), result(0, "bios already up to date")])
    summary = update_firmware(self.inventory, runner)
    self.assertEqual(summary, {"status": "complete", "firmware": {"bmc": "current", "bios": "current"}})
    self.assertEqual(runner.call_count, 2)

  def test_staged_bios_restarts_via_bmc(self):
    runner = mock.Mock(side_effect=[result(0, "bmc updated to 10.11.00"), result(75, "bios update staged"), result(0, "GracefulShutdown requested")])
    summary = update_firmware(self.inventory, runner)
    self.assertEqual(summary["status"], "restart required")
    self.assertEqual(summary["firmware"], {"bmc": "updated", "bios": "staged"})
    self.assertIn("restart-via-bmc.sh", runner.call_args_list[2].args[0][1])

  def test_bios_failure_does_not_restart(self):
    runner = mock.Mock(side_effect=[result(0, "bmc updated"), result(2, "flash did not apply")])
    with self.assertRaisesRegex(ProvisionError, "flash did not apply"):
      update_firmware(self.inventory, runner)
    self.assertEqual(runner.call_count, 2)

  def test_restart_failure_is_fatal(self):
    runner = mock.Mock(side_effect=[result(0, "bmc updated"), result(75, "staged"), result(1, "reset failed")])
    with self.assertRaisesRegex(ProvisionError, "reset failed"):
      update_firmware(self.inventory, runner)

  def test_unsupported_board_fails_closed(self):
    runner = mock.Mock()
    downloader = mock.Mock()
    self.inventory["motherboard"] = "OTHER"
    with self.assertRaisesRegex(ProvisionError, "no firmware policy"):
      update_firmware(self.inventory, runner, download=True, downloader=downloader)
    runner.assert_not_called()
    downloader.assert_not_called()

  def test_download_selects_verified_firmware_directory(self):
    runner = mock.Mock(side_effect=[result(0, "bmc already up to date"), result(0, "bios already up to date")])
    with tempfile.TemporaryDirectory() as directory:
      downloader = mock.Mock(return_value=Path(directory))
      update_firmware(self.inventory, runner, download=True, downloader=downloader)
      downloader.assert_called_once_with()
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
          summary = update_firmware(self.inventory, stream=True)
      self.assertEqual(summary["firmware"], {"bmc": "current", "bios": "current"})
      self.assertIn("checking bmc", output.getvalue())
      self.assertIn("checking bios", output.getvalue())

  def test_firmware_flow_uses_external_credentials(self):
    root = Path(__file__).resolve().parents[1] / "src/tinybox_provision/firmware"
    for name in ("update-bmc.sh", "update-bios.sh", "restart-via-bmc.sh"):
      content = (root / name).read_text()
      self.assertIn('${TINYBOX_BMC_PASSWORD:-nimda}', content)
      self.assertNotIn("/root/.bmc_password", content)
      self.assertIn('candidates=("$temporary_password")', content)
    bmc = (root / "update-bmc.sh").read_text()
    bios = (root / "update-bios.sh").read_text()
    self.assertIn("applying external bmc credentials before bmc update", bmc)
    restart = (root / "restart-via-bmc.sh").read_text()
    self.assertIn("wait_after_action", restart)
    self.assertNotIn("PowerState", restart)
    self.assertIn('"$rc" == "202"', restart)
    self.assertIn("request_power_action GracefulShutdown", restart)
    self.assertIn("request_power_action ForceOff", restart)
    self.assertNotIn("GracefulRestart", restart)
    self.assertIn("power_on_after_flash", bios)
    self.assertIn("maintenance/fwupdate", bios)
    self.assertLess(bmc.index("applying external bmc credentials before bmc update"), bmc.index("redfish/v1/UpdateService"))
    self.assertIn('ipmitool user set password 2 "$temporary_password"', bios)


  def test_shutdown_timeout_falls_back_and_fails_if_still_running(self):
    script = Path(__file__).resolve().parents[1] / "src/tinybox_provision/firmware/restart-via-bmc.sh"
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      actions = root / "actions"
      (root / "curl").write_text("""#!/usr/bin/env bash
url=""
data=""
code_mode=0
while [[ $# -gt 0 ]]; do
  if [[ "$1" == "-d" ]]; then data="$2"; shift 2
  elif [[ "$1" == "-w" ]]; then code_mode=1; shift 2
  elif [[ "$1" == "-o" || "$1" == "-u" || "$1" == "-H" || "$1" == "-X" || "$1" == "-skm" ]]; then shift 2
  elif [[ "$1" == -* ]]; then shift
  else url="$1"; shift; fi
done
if [[ "$url" == *"/Actions/ComputerSystem.Reset" ]]; then
  echo "$data" >> "$POWER_ACTION_LOG"
  echo 202
elif [[ "$url" == *"/redfish/v1/Systems" ]]; then
  if [[ "$code_mode" == "1" ]]; then echo 200; else echo '{"Members":[{"@odata.id":"/redfish/v1/Systems/Self"}]}'; fi
fi
""")
      (root / "ipmitool").write_text("#!/usr/bin/env bash\necho 'IP Address : 0.0.0.0'\n")
      (root / "ethtool").write_text("#!/usr/bin/env bash\nexit 1\n")
      (root / "ip").write_text("#!/usr/bin/env bash\nexit 0\n")
      (root / "sleep").write_text("#!/usr/bin/env bash\nexit 0\n")
      for name in ("curl", "ipmitool", "ethtool", "ip", "sleep"):
        (root / name).chmod(0o755)
      env = {**__import__("os").environ, "PATH": f"{root}:{__import__('os').environ['PATH']}", "POWER_ACTION_LOG": str(actions)}
      completed = subprocess.run(["bash", str(script)], capture_output=True, text=True, check=False, timeout=10, env=env)
      self.assertEqual(completed.returncode, 1, completed.stdout + completed.stderr)
      self.assertEqual(actions.read_text().splitlines(), ['{"ResetType":"GracefulShutdown"}', '{"ResetType":"ForceOff"}'])
      self.assertIn("ForceOff was accepted but the host is still running", completed.stdout)

  def test_scripts_use_verified_local_images(self):
    root = Path(__file__).resolve().parents[1] / "src/tinybox_provision/firmware"
    for name in ("update-bmc.sh", "update-bios.sh"):
      content = (root / name).read_text()
      self.assertNotIn("download.asrock.com", content)
      self.assertIn("/usr/share/tinybox/firmware", content)
      self.assertIn("TINYBOX_FIRMWARE_DIR", content)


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
    update.assert_called_once_with(self.inventory, download=False, stream=True)

  def test_firmware_command_can_download(self):
    update = self.run_command(["firmware", "--download"])
    update.assert_called_once_with(self.inventory, download=True, stream=True)

  def test_operational_failure_omits_usage(self):
    error_output = io.StringIO()
    with mock.patch("tinybox_provision.cli.load_json", return_value=self.inventory):
      with mock.patch("tinybox_provision.cli.update_firmware", side_effect=ProvisionError("flash failed")):
        with contextlib.redirect_stderr(error_output):
          self.assertEqual(cli.main(["firmware"]), 1)
    self.assertNotIn("usage:", error_output.getvalue())
    self.assertIn("error: flash failed", error_output.getvalue())

  def test_download_requires_firmware_command(self):
    with contextlib.redirect_stderr(io.StringIO()):
      with self.assertRaises(SystemExit):
        cli.main(["--download"])


if __name__ == "__main__":
  unittest.main()
