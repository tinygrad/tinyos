# tinybox-hardware

Maintained tinybox hardware inventory and runtime-policy package. The wheel contains both the detector and `hardware-db.json`, so code and hardware mappings update as one versioned artifact.

## Development

```sh
uv sync --locked --no-editable
uv run --no-sync python -m unittest discover -s tests -v
uv build
```

The package has no runtime Python dependencies outside the standard library. Discovery uses `lshw`, `lspci` (from `pciutils`), `lsblk`, and `lsusb`; `dmidecode` remains available for diagnostics. The Turing display is matched by USB ID `1d6b:0106` and `iSerial 20080411`, not inferred from the platform.

## Production updates

Production installs are owned by the unified `tinyos-runtime` tool environment. On a Git-source image, update the runtime and hardware database with:

```sh
sudo uv tool upgrade tinyos-runtime
sudo tinyos-runtime-setup
```

uv fetches the current `v2` source directly. On a booted system, setup restarts hardware detection only when integration or package versions change; offline builds only install and enable it. Normal boot never runs uv or setup. Updating is an explicit connected maintenance operation and may download build backends or other locked artifacts. The production runtime uses uv-managed CPython 3.14.9 with system site-packages excluded. A database change must bump the package version so the running version is observable in hardware.json and the journal.

The oneshot service writes `/run/tinybox/hardware.json` and `/run/tinybox/machine.env`. See the repository README for the runtime schema and optional factory data.
