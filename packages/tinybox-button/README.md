# tinybox-button

Maintained power-button service for tinybox. A single press powers off the machine and a double press shows the display status screen. Other press counts are ignored.

The legacy menu is intentionally absent. Its update action belonged to the retired Git auto-updater, and setup, force-setup, stress, and skip-provisioning actions belong to the separate factory-provisioning design.

## Development

```sh
uv sync --locked --no-editable
uv run --no-sync python -m unittest discover -s tests -v
uv build
```

Run `tinybox-button` as root so it can grab the power-button input device and invoke `systemctl poweroff`.
