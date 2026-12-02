import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tinybox_provision.bmc import CredentialError, apply_credentials, ensure_credentials, parse_credentials, read_credentials


class BMCCredentialTests(unittest.TestCase):
  def setUp(self):
    self.temporary = tempfile.TemporaryDirectory()
    self.addCleanup(self.temporary.cleanup)
    self.path = Path(self.temporary.name) / "bmc_password"

  def test_generated_credentials_are_root_only_and_idempotent(self):
    first, created = ensure_credentials(self.path)
    self.assertTrue(created)
    self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
    self.assertEqual(len(first), 16)
    second, created = ensure_credentials(self.path)
    self.assertFalse(created)
    self.assertEqual(second, first)

  def test_legacy_file_format_is_preserved(self):
    self.path.write_text("BMC_PASSWORD=legacy123\n")
    password, created = ensure_credentials(self.path)
    self.assertFalse(created)
    self.assertEqual(password, "legacy123")
    self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

  def test_malformed_file_is_not_overwritten(self):
    self.path.write_text("rm -rf /\n")
    with self.assertRaises(CredentialError): ensure_credentials(self.path)
    self.assertEqual(self.path.read_text(), "rm -rf /\n")

  def test_symlink_is_rejected(self):
    target = Path(self.temporary.name) / "target"
    target.write_text("BMC_PASSWORD=secret\n")
    self.path.symlink_to(target)
    with self.assertRaises(CredentialError): ensure_credentials(self.path)
    self.assertEqual(target.read_text(), "BMC_PASSWORD=secret\n")

  def test_quoted_password_is_parsed_without_shell_execution(self):
    self.assertEqual(parse_credentials("BMC_PASSWORD='a b$c'\n"), "a b$c")

  def test_apply_uses_local_ipmi_without_printing_password(self):
    result = subprocess.CompletedProcess([], 0, "success\n", "")
    runner = mock.Mock(return_value=result)
    self.assertEqual(apply_credentials("secret", runner=runner), "updated")
    runner.assert_called_once_with(
      ["ipmitool", "user", "set", "password", "2", "secret"],
      capture_output=True, text=True, check=False, timeout=15,
    )

  def test_legacy_same_password_response_is_idempotent(self):
    result = subprocess.CompletedProcess([], 1, "", "0x19\n")
    self.assertEqual(apply_credentials("secret", runner=mock.Mock(return_value=result)), "already set")

  def test_other_ipmi_failure_is_fatal(self):
    result = subprocess.CompletedProcess([], 1, "", "access denied\n")
    with self.assertRaisesRegex(CredentialError, "access denied"):
      apply_credentials("secret", runner=mock.Mock(return_value=result))

  def test_ipmi_error_cannot_echo_password(self):
    result = subprocess.CompletedProcess([], 1, "", "failed for secret\n")
    with self.assertRaises(CredentialError) as raised:
      apply_credentials("secret", runner=mock.Mock(return_value=result))
    self.assertNotIn("secret", str(raised.exception))



if __name__ == "__main__":
  unittest.main()
