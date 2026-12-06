import subprocess
import tempfile
import unittest
from pathlib import Path
import os
from unittest import mock

from tinyos_runtime.update import UpdateError, ensure_tool_links, resolve_commit, update

COMMIT = "03fdccf34b0e6cdcf08f0c5cf01cd7fa4469079e"


class UpdateTests(unittest.TestCase):
  def test_resolve_commit(self):
    result = subprocess.CompletedProcess([], 0, f"{COMMIT}\trefs/heads/v2\n", "")
    runner = mock.Mock(return_value=result)
    self.assertEqual(resolve_commit("repo", "v2", runner), COMMIT)
    runner.assert_called_once_with(
      ["git", "ls-remote", "repo", "refs/heads/v2"],
      check=True, capture_output=True, text=True, timeout=30,
    )

  def test_update_installs_exact_commit_and_runs_setup(self):
    runner = mock.Mock()
    with mock.patch("tinyos_runtime.update.ensure_tool_links"):
      self.assertEqual(update("repo", "v2", COMMIT, runner, "setup"), COMMIT)
    self.assertEqual(runner.call_args_list, [
      mock.call(["uv", "tool", "install", "--reinstall", f"git+repo@{COMMIT}#subdirectory=packages/tinyos-runtime"], check=True, timeout=600),
      mock.call(["setup"], check=True, timeout=60),
    ])
  def test_update_uses_shared_paths(self):
    with mock.patch.dict(os.environ, {}, clear=True), mock.patch("tinyos_runtime.update.ensure_tool_links"):
      update("repo", "v2", COMMIT, mock.Mock(), "setup")
      self.assertEqual(os.environ["UV_TOOL_DIR"], "/usr/local/share/uv/tools")
      self.assertEqual(os.environ["UV_TOOL_BIN_DIR"], "/usr/local/bin")
      self.assertEqual(os.environ["UV_PYTHON_INSTALL_DIR"], "/usr/local/share/uv/python")

  def test_entrypoint_links_are_created_and_stale_links_are_replaced(self):
    with tempfile.TemporaryDirectory() as temporary:
      root = Path(temporary)
      tool_bin = root / "tool-bin"
      public_bin = root / "public-bin"
      tool_bin.mkdir()
      public_bin.mkdir()
      for name in ("tinybox-logs", "tinybox-provision", "python"):
        script = tool_bin / name
        script.write_text("#!/bin/sh\n")
        script.chmod(0o755)
      (public_bin / "tinybox-logs").symlink_to("/stale/target")
      (public_bin / "tinybox-provision").write_text("user-owned\n")
      ensure_tool_links(public_bin, tool_bin)
      self.assertEqual(os.readlink(public_bin / "tinybox-logs"), str(tool_bin / "tinybox-logs"))
      self.assertFalse((public_bin / "tinybox-provision").is_symlink())
      self.assertFalse((public_bin / "python").exists())
      self.assertEqual((public_bin / "tinybox-provision").read_text(), "user-owned\n")

  def test_update_reconciles_tool_links(self):
    with tempfile.TemporaryDirectory() as temporary:
      root = Path(temporary)
      tool_bin = root / "tool-bin"
      public_bin = root / "public-bin"
      tool_bin.mkdir()
      script = tool_bin / "tinybox-logs"
      script.write_text("#!/bin/sh\n")
      script.chmod(0o755)
      with (
        mock.patch("tinyos_runtime.update.sys.executable", str(tool_bin / "python")),
        mock.patch.dict(os.environ, {"UV_TOOL_BIN_DIR": str(public_bin)}, clear=True),
      ):
        self.assertEqual(update("repo", "v2", COMMIT, mock.Mock(), "setup"), COMMIT)
      self.assertEqual(os.readlink(public_bin / "tinybox-logs"), str(script))

  def test_empty_remote_response_does_not_run_uv(self):
    result = subprocess.CompletedProcess([], 0, "", "")
    with self.assertRaisesRegex(UpdateError, "no commit found"):
      resolve_commit("repo", "v2", mock.Mock(return_value=result))

  def test_invalid_commit_is_rejected(self):
    with self.assertRaisesRegex(UpdateError, "invalid commit"):
      update(commit="not-a-commit")


if __name__ == "__main__":
  unittest.main()
