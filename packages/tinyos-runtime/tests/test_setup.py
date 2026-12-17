import json
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from tinyos_runtime import setup


class SetupTest(unittest.TestCase):
  def setUp(self):
    self.temporary = tempfile.TemporaryDirectory()
    self.addCleanup(self.temporary.cleanup)
    self.base = Path(self.temporary.name)
    self.root = self.base / "root"
    self.integration = self.base / "integration"
    self.metadata = self.base / "integration.json"
    self.calls = []
    self.metadata.write_text(json.dumps({"schema_version": 1, "packages": [], "units": ["tinybox-hardware.service"]}))

  def write_integration(self, relative, content):
    path = self.integration / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path

  def systemctl(self, arguments):
    self.calls.append(arguments)

  def install(self, online=False):
    return setup.install(
      self.root,
      "/root/.local/share/uv/tools/tinyos-runtime/bin",
      systemctl=self.systemctl,
      online=online,
      integration=self.integration,
      metadata_path=self.metadata,
    )

  def test_setup_is_idempotent(self):
    self.write_integration("usr/lib/systemd/system/tinybox-hardware.service", "ExecStart=@RUNTIME_BIN@/tinybox-hardware\n")
    first = self.install()
    self.assertEqual(first["changed"], ["usr/lib/systemd/system/tinybox-hardware.service"])
    self.assertEqual(first["restarted"], [])
    self.assertEqual(self.calls, [["enable", "tinybox-hardware.service"]])
    self.calls.clear()
    second = self.install()
    self.assertEqual(second["changed"], [])
    self.assertEqual(second["restarted"], [])
    self.assertEqual(self.calls, [["enable", "tinybox-hardware.service"]])

  def test_booted_system_restarts_services(self):
    self.write_integration("usr/lib/systemd/system/tinybox-hardware.service", "ExecStart=@RUNTIME_BIN@/tinybox-hardware\n")
    summary = self.install(online=True)
    self.assertEqual(summary["restarted"], ["tinybox-hardware.service"])
    self.assertEqual(self.calls, [
      ["enable", "tinybox-hardware.service"],
      ["daemon-reload"],
      ["restart", "tinybox-hardware.service"],
    ])
    self.calls.clear()
    second = self.install(online=True)
    self.assertEqual(second["restarted"], [])
    self.assertEqual(self.calls, [["enable", "tinybox-hardware.service"]])

  def test_package_version_change_restarts(self):
    self.metadata.write_text(json.dumps({"schema_version": 1, "packages": ["tinyos-runtime"], "units": ["tinybox-hardware.service"]}))
    self.write_integration("usr/lib/systemd/system/tinybox-hardware.service", "ExecStart=@RUNTIME_BIN@/tinybox-hardware\n")
    with mock.patch.object(setup, "package_versions", side_effect=[{"tinyos-runtime": "0.1.0"}, {"tinyos-runtime": "0.1.1"}, {"tinyos-runtime": "0.1.1"}]):
      first = self.install(online=True)
      second = self.install(online=True)
      third = self.install(online=True)
    self.assertEqual(first["restarted"], ["tinybox-hardware.service"])
    self.assertEqual(second["restarted"], ["tinybox-hardware.service"])
    self.assertEqual(third["restarted"], [])
  def test_restart_units_exclude_shutdown_hooks(self):
    self.metadata.write_text(json.dumps({
      "schema_version": 1, "packages": [],
      "units": ["tinybox-display.service", "tinybox-poweroff.service"],
      "restart_units": ["tinybox-display.service"],
    }))
    self.write_integration("usr/lib/systemd/system/tinybox-display.service", "ExecStart=@RUNTIME_BIN@/tinybox-display serve\n")
    self.write_integration("usr/lib/systemd/system/tinybox-poweroff.service", "ExecStart=@RUNTIME_BIN@/tinybox-display text\n")
    summary = self.install(online=True)
    self.assertEqual(summary["restarted"], ["tinybox-display.service"])
    self.assertEqual(self.calls, [
      ["enable", "tinybox-display.service"],
      ["enable", "tinybox-poweroff.service"],
      ["daemon-reload"],
      ["restart", "tinybox-display.service"],
    ])


  def test_changed_integration_is_replaced(self):
    source = self.write_integration("usr/share/tinyos/changed.txt", "old\n")
    self.install()
    source.write_text("new\n")
    summary = self.install()
    self.assertEqual(summary["changed"], ["usr/share/tinyos/changed.txt"])
    self.assertEqual((self.root / "usr/share/tinyos/changed.txt").read_text(), "new\n")

  def test_atomic_write_reconciles_modes_and_symlinks(self):
    managed = self.base / "managed"
    payload = b"payload"
    setup.atomic_write(managed, payload, 0o600)
    self.assertTrue(setup.atomic_write(managed, payload, 0o644))
    self.assertEqual(managed.stat().st_mode & 0o777, 0o644)
    self.assertFalse(setup.atomic_write(managed, payload, 0o644))
    outside = self.base / "outside"
    outside.write_bytes(payload)
    managed.unlink()
    managed.symlink_to(outside)
    self.assertTrue(setup.atomic_write(managed, payload))
    self.assertFalse(managed.is_symlink())
    self.assertEqual(outside.read_bytes(), payload)

  def test_packaged_integration_uses_runtime_environment(self):
    self.calls.clear()
    setup.install(self.root, "/root/.local/share/uv/tools/tinyos-runtime/bin", systemctl=self.systemctl)
    unit_dir = self.root / "usr/lib/systemd/system"
    hardware_unit = (unit_dir / "tinybox-hardware.service").read_text()
    self.assertIn("ExecStart=/root/.local/share/uv/tools/tinyos-runtime/bin/tinybox-hardware\n", hardware_unit)
    self.assertNotIn("@RUNTIME_BIN@", hardware_unit)
    self.assertIn("tinybox-display serve\n", (unit_dir / "tinybox-display.service").read_text())
    self.assertIn("tinybox-button\n", (unit_dir / "tinybox-button.service").read_text())
    host_key_unit = (unit_dir / "tinybox-provision-host-keys.service").read_text()
    self.assertIn("Before=ssh.service tinybox-provision.service\n", host_key_unit)
    self.assertIn("RequiredBy=ssh.service tinybox-provision.service\n", host_key_unit)
    self.assertIn("ConditionPathExists=!/var/lib/tinybox/ssh-host-keys-generated\n", host_key_unit)
    self.assertIn("ExecStart=/root/.local/share/uv/tools/tinyos-runtime/bin/tinybox-provision-host-keys\n", host_key_unit)
    provision_unit = (unit_dir / "tinybox-provision.service").read_text()
    self.assertNotIn("ConditionPathExists=/etc/tinybox/provision-requested", provision_unit)
    self.assertIn("Before=multi-user.target\n", provision_unit)
    self.assertIn("After=tinybox-hardware.service tinybox-display.service\n", provision_unit)
    self.assertIn("ExecStart=/root/.local/share/uv/tools/tinyos-runtime/bin/tinybox-provision\n", provision_unit)
    self.assertEqual(self.calls, [
      ["enable", "tinybox-hardware.service"],
      ["enable", "tinybox-display.service"],
      ["enable", "tinybox-button.service"],
      ["enable", "tinybox-provision-host-keys.service"],
      ["enable", "tinybox-provision.service"],
      ["enable", "tinybox-poweroff.service"],
      ["enable", "tinybox-reboot.service"],
    ])


if __name__ == "__main__":
  unittest.main()
