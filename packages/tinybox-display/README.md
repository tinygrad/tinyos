# tinybox-display

Maintained Turing display service and control client for tinybox. The service renders startup, text, status, and sleep screens and listens on `/run/tinybox-screen.sock`. GPU count and model come from `/run/tinybox/hardware.json`; GPU telemetry is reported as unavailable while the supported userspace driver has no maintained telemetry interface.

The sleep screen displays BMC credentials supplied by `tinybox-provision`, along with BMC and host IP addresses. The retired first-login/welcome flow, display-side BMC password mutation, tinygrad source imports, and vendor-color detection are intentionally absent.

## Development

```sh
uv sync --locked --no-editable
uv run --no-sync python -m unittest discover -s tests -v
uv build
```

## Commands

```sh
tinybox-display serve
tinybox-display text "line one" "line two"
tinybox-display atext "working." "working.."
tinybox-display status
tinybox-display sleep
```

`serve` exits successfully when the hardware inventory does not select a display. Use `--ignore-inventory` for standalone hardware development. Control commands connect to the local Unix socket and return nonzero if it is unavailable.
