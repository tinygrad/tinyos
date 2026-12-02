# tinyos-runtime

The single maintained tinyos application runtime. Its uv tool environment contains `tinybox-hardware`, `tinybox-display`, `tinybox-button`, `tinybox-provision`, and the transitive `tinyturing` library. Ubuntu and vendor userspace remain underneath. Provisioning covers BMC credentials and guarded RAID setup, not stress tests.

## Development

```sh
uv sync --locked --no-editable
uv run --no-sync python -m unittest discover -s tests -v
uv build
```

Dependencies use sibling paths inside the monorepo. No per-application production projects are needed.

## Source modes

The image builder supports two modes through `TINYOS_RUNTIME_SOURCE`:

- `local` (default): `uv tool install` from the current checkout.
- `git`: `uv tool install` from `tinygrad/tinyos` branch `v2`.

Git mode resolves the branch to an exact commit for BuildKit caching. Set `TINYOS_GIT_COMMIT=<commit>` to pin a build rather than resolve the current branch head.

## Interpreter

The image pins `UV_PYTHON=3.14.9` and uses `python-preference = "only-managed"`. uv supplies the interpreter and creates the isolated tool environment with system site-packages excluded. Ubuntu Python updates do not affect the runtime.

## Build and updates

During image construction, uv installs the runtime and all application entry points, then runs:

```sh
SYSTEMD_OFFLINE=1 tinyos-runtime-setup
```

Application executables are registered in this project's `[project.scripts]` table, so uv exposes them directly without per-package `--with-executables-from` options.

Setup installs package-owned integration, renders the active tool environment path into systemd units, and enables units. It keeps only a small version stamp for restart decisions and never deletes stale files. A repeated setup restarts hardware/display/button services only when integration content or package versions change; offline builds never restart them. Provisioning and shutdown/reboot hooks are enabled but are never restarted by setup. The stateless provisioning oneshot runs after hardware inventory on every boot, including the first.

For an explicit update on a Git-source image:

```sh
sudo uv tool upgrade tinyos-runtime
sudo tinyos-runtime-setup
```

uv fetches the current `v2` source directly; no manual Git checkout or fetch is needed. Normal boot never runs uv or setup.
