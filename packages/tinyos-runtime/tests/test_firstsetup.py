import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tinyos_runtime.firstsetup import (
  MARKER_NAME, PROFILE_LINE, PROVISIONING_KEY,
  complete, firstsetup, install_keys, revert, set_profile, valid_keys,
)


class FirstSetupTests(unittest.TestCase):
  def setUp(self):
    self.temporary = tempfile.TemporaryDirectory()
    self.addCleanup(self.temporary.cleanup)
    self.home = Path(self.temporary.name)

  def test_enable_and_complete_are_idempotent(self):
    (self.home / ".profile").write_text("export EDITOR=vim\n")
    set_profile(self.home, True)
    set_profile(self.home, True)
    self.assertTrue((self.home / MARKER_NAME).exists())
    self.assertEqual((self.home / ".profile").read_text().count(PROFILE_LINE), 1)
    complete(self.home)
    self.assertFalse((self.home / MARKER_NAME).exists())
    self.assertNotIn(PROFILE_LINE, (self.home / ".profile").read_text())
    self.assertIn("export EDITOR=vim", (self.home / ".profile").read_text())

  def test_provisioning_key_validation_and_install(self):
    self.assertTrue(valid_keys(PROVISIONING_KEY))
    self.assertFalse(valid_keys("not-a-key"))
    self.assertEqual(install_keys(self.home, PROVISIONING_KEY), 1)
    authorized_keys = self.home / ".ssh" / "authorized_keys"
    self.assertEqual(authorized_keys.read_text(), PROVISIONING_KEY + "\n")
    self.assertEqual(authorized_keys.stat().st_mode & 0o777, 0o600)
    self.assertEqual(install_keys(self.home, ""), 0)
    self.assertFalse(authorized_keys.exists())

  def test_firstsetup_removes_provisioning_key_before_interrupt(self):
    (self.home / MARKER_NAME).touch()
    authorized_keys = self.home / ".ssh" / "authorized_keys"
    authorized_keys.parent.mkdir()
    authorized_keys.write_text(PROVISIONING_KEY + "\n")
    with mock.patch("tinyos_runtime.firstsetup.Path.home", return_value=self.home):
      with mock.patch("tinyos_runtime.firstsetup.configure_timezone", side_effect=KeyboardInterrupt):
        with mock.patch("tinyos_runtime.firstsetup.configure_keys") as configure:
          self.assertEqual(firstsetup(), 1)
    self.assertFalse(authorized_keys.exists())
    configure.assert_not_called()

  def test_firstsetup_preserves_custom_keys_when_interrupted(self):
    (self.home / MARKER_NAME).touch()
    authorized_keys = self.home / ".ssh" / "authorized_keys"
    authorized_keys.parent.mkdir()
    authorized_keys.write_text("custom-one\n" + PROVISIONING_KEY + "\ncustom-two\n")
    with mock.patch("tinyos_runtime.firstsetup.Path.home", return_value=self.home):
      with mock.patch("tinyos_runtime.firstsetup.configure_timezone", side_effect=KeyboardInterrupt):
        with mock.patch("tinyos_runtime.firstsetup.configure_keys") as configure:
          self.assertEqual(firstsetup(), 1)
    self.assertEqual(authorized_keys.read_text(), "custom-one\ncustom-two\n")
    configure.assert_not_called()

  def test_revert_restores_trigger_and_provisioning_key(self):
    authorized_keys = self.home / ".ssh" / "authorized_keys"
    authorized_keys.parent.mkdir()
    authorized_keys.write_text("custom-key\n")
    with mock.patch("tinyos_runtime.firstsetup.subprocess.run") as run:
      self.assertEqual(revert(self.home), 0)
    self.assertTrue((self.home / MARKER_NAME).exists())
    self.assertEqual(authorized_keys.read_text(), PROVISIONING_KEY + "\n")
    self.assertFalse(authorized_keys.with_name("authorized_keys.previous").exists())
    self.assertIn(PROFILE_LINE, (self.home / ".profile").read_text())
    self.assertEqual(run.call_args_list, [
      mock.call(["chown", "-R", "tiny:tiny", str(self.home)], check=True),
      mock.call(["systemctl", "restart", "tinybox-display"], check=False),
    ])


if __name__ == "__main__":
  unittest.main()
