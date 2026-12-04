#!/usr/bin/env bash
set -euo pipefail

install_dir=/usr/share/tinybox/firmware
mkdir -p "$install_dir" /tmp/tinyos-firmware

python3 -m zipfile -e /tmp/tinyos/firmware/bmc.zip /tmp/tinyos-firmware/bmc
python3 -m zipfile -e /tmp/tinyos/firmware/bios.zip /tmp/tinyos-firmware/bios

bmc_image=/tmp/tinyos-firmware/bmc/GENOAD24QM32-2L2T-BCM_10.11.00.ima
bios_image=/tmp/tinyos-firmware/bios/GENOAD24QM32-2L2T_BCM_10.08.ROM

echo '7d8fd12e538afd478ae6885ac01c87b34ebb1cdf55eaf76cdcb4e1745856c29f  '"$bmc_image" | sha256sum --check
echo '02b9283d83ec6dda71cfb22b4e1781d2b571c760cb131d2eea66a6ce5ad2cd13  '"$bios_image" | sha256sum --check

install -m 0644 "$bmc_image" "$install_dir/GENOAD24QM32-2L2T-BCM_10.11.00.ima"
install -m 0644 "$bios_image" "$install_dir/GENOAD24QM32-2L2T_BCM_10.08.ROM"
cat > "$install_dir/manifest.json" <<'JSON'
{
  "schema_version": 1,
  "board": "GENOAD24QM32-2L2T/BCM",
  "bmc": {
    "version": "10.11.00",
    "image": "GENOAD24QM32-2L2T-BCM_10.11.00.ima",
    "sha256": "7d8fd12e538afd478ae6885ac01c87b34ebb1cdf55eaf76cdcb4e1745856c29f"
  },
  "bios": {
    "version": "10.08",
    "image": "GENOAD24QM32-2L2T_BCM_10.08.ROM",
    "sha256": "02b9283d83ec6dda71cfb22b4e1781d2b571c760cb131d2eea66a6ce5ad2cd13",
    "minimum_bmc": "10.11.00"
  }
}
JSON
rm -rf /tmp/tinyos/firmware /tmp/tinyos-firmware
