import subprocess
import os
import unittest
from unittest import mock

from tinyos_runtime.update import UpdateError, resolve_commit, update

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
    self.assertEqual(update("repo", "v2", COMMIT, runner, "setup"), COMMIT)
    self.assertEqual(runner.call_args_list, [
      mock.call(["uv", "tool", "install", "--reinstall", f"git+repo@{COMMIT}#subdirectory=packages/tinyos-runtime"], check=True, timeout=600),
      mock.call(["setup"], check=True, timeout=60),
    ])
  def test_update_uses_shared_paths(self):
    with mock.patch.dict(os.environ, {}, clear=True):
      update("repo", "v2", COMMIT, mock.Mock(), "setup")
      self.assertEqual(os.environ["UV_TOOL_DIR"], "/usr/local/share/uv/tools")
      self.assertEqual(os.environ["UV_TOOL_BIN_DIR"], "/usr/local/bin")
      self.assertEqual(os.environ["UV_PYTHON_INSTALL_DIR"], "/usr/local/share/uv/python")

  def test_empty_remote_response_does_not_run_uv(self):
    result = subprocess.CompletedProcess([], 0, "", "")
    with self.assertRaisesRegex(UpdateError, "no commit found"):
      resolve_commit("repo", "v2", mock.Mock(return_value=result))

  def test_invalid_commit_is_rejected(self):
    with self.assertRaisesRegex(UpdateError, "invalid commit"):
      update(commit="not-a-commit")


if __name__ == "__main__":
  unittest.main()
