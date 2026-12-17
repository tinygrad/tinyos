import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tinybox_provision.errors import ProvisionError
from tinybox_provision.hostkeys import HOST_KEY_TYPES, ensure_ssh_host_keys, main


class HostKeyTests(unittest.TestCase):
  def setUp(self):
    self.temporary = tempfile.TemporaryDirectory()
    self.addCleanup(self.temporary.cleanup)
    self.root = Path(self.temporary.name)
    self.ssh = self.root / "ssh"
    self.ssh.mkdir()
    self.marker = self.root / "generated"
    self.runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))

  def test_generates_once(self):
    for key_type in HOST_KEY_TYPES:
      (self.ssh / f"ssh_host_{key_type}_key").write_text("image private key")
      (self.ssh / f"ssh_host_{key_type}_key.pub").write_text("image public key")
    self.assertEqual(ensure_ssh_host_keys(self.ssh, self.marker, self.runner), "generated")
    self.assertEqual([call.args[0][:4] for call in self.runner.call_args_list[:3]], [
      ["ssh-keygen", "-q", "-t", key_type] for key_type in HOST_KEY_TYPES
    ])
    self.assertTrue(self.marker.is_file())

    self.assertEqual(ensure_ssh_host_keys(self.ssh, self.marker, self.runner), "present")
    self.assertEqual(self.runner.call_count, 3)

  def test_existing_marker_preserves_keys(self):
    key = self.ssh / "ssh_host_ed25519_key"
    key.write_text("machine key")
    self.marker.write_text("")
    self.assertEqual(ensure_ssh_host_keys(self.ssh, self.marker, self.runner), "present")
    self.assertEqual(key.read_text(), "machine key")
    self.runner.assert_not_called()

  def test_keygen_failure_does_not_write_marker(self):
    self.runner.return_value = subprocess.CompletedProcess([], 1, "", "keygen failed")
    with self.assertRaisesRegex(ProvisionError, "keygen failed"):
      ensure_ssh_host_keys(self.ssh, self.marker, self.runner)
    self.assertFalse(self.marker.exists())
    self.runner.assert_called_once()

  def test_command_line_entrypoint(self):
    with mock.patch("tinybox_provision.hostkeys.ensure_ssh_host_keys", return_value="generated") as ensure:
      with mock.patch("builtins.print") as output:
        self.assertEqual(main([]), 0)
    ensure.assert_called_once_with()
    output.assert_called_once_with('{"status": "generated"}')


if __name__ == "__main__":
  unittest.main()
