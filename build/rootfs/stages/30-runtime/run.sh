#!/usr/bin/env bash
set -euxo pipefail

export UV_TOOL_BIN_DIR=/usr/local/bin
export UV_TOOL_DIR=/usr/local/share/uv/tools
export UV_PYTHON_INSTALL_DIR=/usr/local/share/uv/python
export UV_PYTHON="$TINYOS_PYTHON_VERSION"

case "$TINYOS_RUNTIME_SOURCE" in
  local)
    runtime_source=/opt/tinyos-local/packages/tinyos-runtime
    ;;
  git)
    if [[ -z "$TINYOS_GIT_COMMIT" || "$TINYOS_GIT_COMMIT" == "unknown" ]]; then
      echo "TINYOS_GIT_COMMIT must be an exact commit for Git-source builds" >&2
      exit 2
    fi
    runtime_source="git+${TINYOS_GIT_REPOSITORY}@${TINYOS_GIT_COMMIT}#subdirectory=packages/tinyos-runtime"
    ;;
  *)
    echo "TINYOS_RUNTIME_SOURCE must be local or git" >&2
    exit 2
    ;;
esac

uv python install "$TINYOS_PYTHON_VERSION"
uv tool install --reinstall "$runtime_source"
tinybox-hardware --help > /dev/null
tinybox-display --help > /dev/null
tinybox-button --help > /dev/null
tinybox-provision --help > /dev/null
tinybox-validate --help > /dev/null
tinyos-runtime-update --help > /dev/null
tinybox-firstsetup --help > /dev/null
tinybox-firstsetup-revert --help > /dev/null
SYSTEMD_OFFLINE=1 tinyos-runtime-setup
