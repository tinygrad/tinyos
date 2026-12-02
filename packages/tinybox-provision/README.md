# tinybox-provision

Maintained, stateless provisioning for tinybox hardware. The package owns BMC credential provisioning and RAID-0 storage setup. It has no stress tests, tinygrad dependency, request marker, or provisioning checkpoint file.

## Every-boot runner

`tinybox-provision.service` runs after hardware inventory on every boot, including the first. Runtime setup never restarts it after package updates. The same operations are available manually:

```sh
sudo tinybox-provision
```

Unknown or unsupported platforms return `unsupported` without mutating anything. On known platforms, all storage preconditions are checked before BMC or RAID changes. Failures remain visible to systemd and are retried by the next boot or manual run.

The bare command prints a JSON result summary. No state file is consulted or written. Actual BMC, array, filesystem, and mount state determines every operation.

## BMC credentials


Provisioning ensures `/root/.bmc_password` exists and applies the stored password to local BMC user 2. Credentials are generated randomly only when absent, written atomically with mode `0600`, and reused subsequently. Malformed files and symlinks are rejected rather than overwritten. Passwords are not printed to command output, logs, or errors.

The `BMC_PASSWORD=...` format remains readable by legacy tools and `tinybox-display`. Display code only reads the file and never changes credentials. The legacy `0x19` response is treated as an idempotent already-set result; other IPMI failures are fatal.

## RAID

The runner supports the hardware policy's `4x1`, `4x4`, and `16x1` profiles as RAID-0 with ext4 mounted at `/raid`. A `none` profile skips storage provisioning. Creation is restricted to inventoried non-boot disks with matching capacity and serial identity, a matching factory declaration when present, and no partitions, filesystem signatures, mounts, or unexpected arrays. Factory/observed mismatches and partial or conflicting layouts fail without being wiped.

Creation uses `wipefs`, `mdadm`, and `mkfs.ext4` only after those checks. On subsequent runs, the matching array is detected and creation is skipped. Existing arrays receive idempotent fstab and mount reconciliation using `UUID=<filesystem-uuid> /raid ext4 defaults,nofail 0 0`. Conflicting fstab entries are preserved and rejected. The mounted directory is owned by `tiny:tiny`.

Physical IPMI and RAID validation remains required before production use.

## Development

```sh
uv sync --locked --no-editable
uv run --no-sync python -m unittest discover -s tests -v
uv build
```
