import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

DEFAULT_REPOSITORY = "https://github.com/tinygrad/tinyos.git"
DEFAULT_BRANCH = "v2"
SUBDIRECTORY = "packages/tinyos-runtime"

class UpdateError(RuntimeError):
  pass

def run(argv, runner=subprocess.run, **kwargs):
  try:
    return runner(argv, check=True, **kwargs)
  except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
    raise UpdateError(f"{argv[0]} failed: {error}") from error

def resolve_commit(repository, branch, runner=subprocess.run):
  result = run(
    ["git", "ls-remote", repository, f"refs/heads/{branch}"],
    runner, capture_output=True, text=True, timeout=30,
  )
  lines = result.stdout.splitlines()
  if not lines:
    raise UpdateError(f"no commit found for {repository} {branch}")
  commit = lines[0].split()[0]
  if not re.fullmatch(r"[0-9a-fA-F]{40}", commit):
    raise UpdateError(f"invalid commit returned by git ls-remote: {commit}")
  return commit

def ensure_tool_links(bin_dir, tool_bin_dir):
  bin_dir, tool_bin_dir = Path(bin_dir), Path(tool_bin_dir)
  scripts = [script for script in sorted(tool_bin_dir.iterdir()) if script.name.startswith("tiny") and script.is_file() and script.stat().st_mode & 0o111]
  if not scripts:
    return
  bin_dir.mkdir(parents=True, exist_ok=True)
  for script in scripts:
    destination = bin_dir / script.name
    if destination == script:
      continue
    if destination.is_symlink():
      if os.readlink(destination) == str(script):
        continue
    elif destination.exists():
      continue
    temporary = bin_dir / f".{script.name}.tmp-{os.getpid()}"
    temporary.unlink(missing_ok=True)
    os.symlink(script, temporary)
    os.replace(temporary, destination)

def update(repository=DEFAULT_REPOSITORY, branch=DEFAULT_BRANCH, commit=None, runner=subprocess.run, setup_command=None):
  commit = commit or resolve_commit(repository, branch, runner)
  if not re.fullmatch(r"[0-9a-fA-F]{40}", commit):
    raise UpdateError(f"invalid commit: {commit}")
  source = f"git+{repository}@{commit}#subdirectory={SUBDIRECTORY}"
  print(f"Updating tinyos-runtime to {commit}")
  os.environ.setdefault("UV_TOOL_DIR", "/usr/local/share/uv/tools")
  os.environ.setdefault("UV_TOOL_BIN_DIR", "/usr/local/bin")
  os.environ.setdefault("UV_PYTHON_INSTALL_DIR", "/usr/local/share/uv/python")
  run(["uv", "tool", "install", "--reinstall", source], runner, timeout=600)
  ensure_tool_links(os.environ["UV_TOOL_BIN_DIR"], Path(sys.executable).parent)
  setup_command = setup_command or str(Path(sys.executable).with_name("tinyos-runtime-setup"))
  run([setup_command], runner, timeout=60)
  return commit

def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--repository", default=os.environ.get("TINYOS_GIT_REPOSITORY", DEFAULT_REPOSITORY))
  parser.add_argument("--branch", default=os.environ.get("TINYOS_GIT_BRANCH", DEFAULT_BRANCH))
  parser.add_argument("--commit", default=os.environ.get("TINYOS_GIT_COMMIT"))
  args = parser.parse_args(argv)
  if os.geteuid() != 0:
    parser.error("tinyos-runtime-update must be run as root")
  try:
    update(args.repository, args.branch, args.commit)
  except UpdateError as error:
    parser.error(str(error))
  return 0

if __name__ == "__main__":
  raise SystemExit(main())
