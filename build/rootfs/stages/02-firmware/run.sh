#!/usr/bin/env bash
set -euo pipefail

install_dir=/usr/share/tinybox/firmware
mkdir -p "$install_dir"

bmc_image=/tmp/tinyos/firmware/bmc.ima
bios_image=/tmp/tinyos/firmware/bios.rom

echo '7c196f6cc57d558acf5d60148bf1abc447b3982779728e0399ec07222383880c  '"$bmc_image" | sha256sum --check
echo '9a1d8f63264cec74348cbc59783aef976abda458d029eb4bccb48ffa49bd0487  '"$bios_image" | sha256sum --check

install -m 0644 "$bmc_image" "$install_dir/GENOAD24QM32-2L2T-BCM_10.11.01.ima"
install -m 0644 "$bios_image" "$install_dir/GENOAD24QM32-2L2T_BCM_10.08.TY01.ROM"
cat > "$install_dir/manifest.json" <<'JSON'
{
  "schema_version": 1,
  "board": "GENOAD24QM32-2L2T/BCM",
  "bmc": {
    "version": "10.11.01",
    "image": "GENOAD24QM32-2L2T-BCM_10.11.01.ima",
    "sha256": "7c196f6cc57d558acf5d60148bf1abc447b3982779728e0399ec07222383880c"
  },
  "bios": {
    "version": "10.08.TY01",
    "image": "GENOAD24QM32-2L2T_BCM_10.08.TY01.ROM",
    "sha256": "9a1d8f63264cec74348cbc59783aef976abda458d029eb4bccb48ffa49bd0487",
    "minimum_bmc": "10.11.00"
  }
}
JSON
rm -rf /tmp/tinyos/firmware
