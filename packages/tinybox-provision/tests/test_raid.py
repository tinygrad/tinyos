import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from tinybox_provision.errors import ProvisionError
from tinybox_provision.raid import RaidPlan, execute_raid, plan_raid

CAPACITIES = {"4x1": 1000, "4x4": 4000, "16x1": 1000}


def inventory(profile="4x4"):
  count = int(profile.split("x")[0]) if profile != "none" else 0
  capacity = CAPACITIES.get(profile, 4000)
  devices = [{
    "name": f"nvme{i}n1", "role": "data", "size_bytes": capacity * 1_000_000_000,
    "capacity_gb": capacity, "serial": f"SERIAL-{i}", "model": "Test NVMe",
  } for i in range(count)]
  return {
    "status": {"platform": "known"},
    "factory_storage_sku": profile if profile != "none" else None,
    "storage": {
      "status": "known" if count else "none", "configuration_status": "known" if count else "none",
      "boot_device": "vda", "data_drive_count": count,
      "data_drive_capacity_gb": capacity if count else None, "devices": devices,
    },
    "policy": {"raid_profile": profile},
  }


def blank_entries(value):
  entries = [{"name": "vda", "path": "/dev/vda", "type": "disk", "size": 32_000_000_000, "mountpoints": [None], "children": [
    {"name": "vda2", "path": "/dev/vda2", "type": "part", "size": 32_000_000_000, "mountpoints": ["/"]},
  ]}]
  for device in value["storage"]["devices"]:
    entries.append({
      "name": device["name"], "path": f"/dev/{device['name']}", "type": "disk",
      "size": device["size_bytes"], "serial": device["serial"], "mountpoints": [None], "children": [],
    })
  return entries


def array_entries(value, mountpoints=None):
  entries = blank_entries(value)
  members = []
  for entry in entries[1:]:
    entry["fstype"] = "linux_raid_member"
    members.append(entry)
  array = {
    "name": "md0", "path": "/dev/md0", "type": "raid0", "fstype": "ext4", "uuid": "RAID-UUID",
    "mountpoints": mountpoints or [], "children": members,
  }
  return [entries[0], array]


class FakeRunner:
  def __init__(self, entries=None):
    self.entries = entries or []
    self.calls = []

  def __call__(self, argv, **kwargs):
    self.calls.append(argv)
    output = json.dumps({"blockdevices": self.entries}) if argv[0] == "lsblk" else ""
    return subprocess.CompletedProcess(argv, 0, output, "")


class RaidTests(unittest.TestCase):
  def setUp(self):
    self.temporary = tempfile.TemporaryDirectory()
    self.addCleanup(self.temporary.cleanup)
    self.root = Path(self.temporary.name)
    self.fstab = self.root / "fstab"
    self.mountpoint = self.root / "raid"

  def test_blank_matching_disks_are_eligible_for_creation(self):
    value = inventory()
    plan = plan_raid(value, blank_entries(value))
    self.assertEqual(plan.action, "create")
    self.assertEqual(len(plan.devices), 4)

  def test_existing_matching_array_is_configure_not_create(self):
    value = inventory()
    plan = plan_raid(value, array_entries(value, ["/raid"]))
    self.assertEqual(plan.action, "configure")
    self.assertEqual(plan.uuid, "RAID-UUID")

  def test_changed_serial_fails_closed(self):
    value = inventory()
    entries = blank_entries(value)
    entries[1]["serial"] = "DIFFERENT"
    with self.assertRaisesRegex(ProvisionError, "identity changed"):
      plan_raid(value, entries)

  def test_nonblank_disk_fails_closed(self):
    value = inventory()
    entries = blank_entries(value)
    entries[1]["fstype"] = "ext4"
    with self.assertRaisesRegex(ProvisionError, "not blank"):
      plan_raid(value, entries)

  def test_unexpected_array_fails_closed(self):
    value = inventory()
    entries = blank_entries(value)
    entries.append({"name": "md0", "path": "/dev/md0", "type": "raid0", "fstype": "ext4", "uuid": "OTHER", "mountpoints": [], "children": [{"name": "otherdisk"}]})
    with self.assertRaisesRegex(ProvisionError, "use --force to recreate"):
      plan_raid(value, entries)

  def test_factory_observed_mismatch_fails_closed(self):
    value = inventory()
    value["factory_storage_sku"] = "4x1"
    with self.assertRaisesRegex(ProvisionError, "disagrees"):
      plan_raid(value, blank_entries(value))

  def test_16x1_uses_raw_disks_without_mdadm_or_mount(self):
    value = inventory("16x1")
    plan = plan_raid(value, blank_entries(value))
    self.assertEqual(plan.action, "raw")
    runner = FakeRunner()
    self.assertEqual(execute_raid(plan, value, runner, self.fstab, self.mountpoint), "raw disks")
    self.assertEqual(runner.calls, [])
    self.assertFalse(self.fstab.exists())
    self.assertFalse(self.mountpoint.exists())

  def test_16x1_rejects_existing_array(self):
    value = inventory("16x1")
    with self.assertRaisesRegex(ProvisionError, "must not contain RAID arrays"):
      plan_raid(value, array_entries(value))

  def test_duplicate_lsblk_array_rows_do_not_block_recreate(self):
    value = inventory()
    entries = array_entries(value, ["/raid"])
    entries.append(entries[-1])
    plan = plan_raid(value, entries, force=True)
    self.assertEqual(plan.action, "recreate")
    self.assertEqual(plan.array_path, "/dev/md0")

  def test_force_allows_unrelated_md127(self):
    value = inventory()
    entries = array_entries(value, ["/raid"])
    entries.append({"name": "md127", "path": "/dev/md127", "type": "raid0", "children": [{"name": "sda"}]})
    self.assertEqual(plan_raid(value, entries, force=True).array_path, "/dev/md0")

  def test_force_allows_degraded_matching_array(self):
    value = inventory()
    entries = array_entries(value, ["/raid"])
    entries.append(entries[-1]["children"].pop())
    self.assertEqual(plan_raid(value, entries, force=True).array_path, "/dev/md0")

  def test_force_rejects_md0_with_extra_member(self):
    value = inventory()
    entries = array_entries(value, ["/raid"])
    entries[-1]["children"].append({"name": "sda"})
    with self.assertRaisesRegex(ProvisionError, "unexpected or ambiguous RAID state"):
      plan_raid(value, entries, force=True)

  def test_conflicting_duplicate_disk_rows_fail(self):
    value = inventory()
    entries = array_entries(value, ["/raid"])
    entries.append(entries[-1])
    entries[-1] = dict(entries[-1])
    entries[-1]["children"] = [dict(child) for child in entries[-1]["children"]]
    entries[-1]["children"][0]["serial"] = "CONFLICT"
    with self.assertRaisesRegex(ProvisionError, "conflicting duplicate block device"):
      plan_raid(value, entries, force=True)

  def test_force_allows_empty_stopped_md0(self):
    value = inventory()
    entries = array_entries(value, ["/raid"])
    array = entries[-1]
    entries.extend(array["children"])
    array["children"] = []
    self.assertEqual(plan_raid(value, entries, force=True).array_path, "/dev/md0")

  def test_empty_stopped_md0_is_treated_as_absent(self):
    value = inventory()
    entries = array_entries(value)
    array = entries[-1]
    for entry in array["children"]:
      entry["fstype"] = None
      entry["uuid"] = None
    entries.extend(array["children"])
    array["children"] = []
    self.assertEqual(plan_raid(value, entries).action, "create")

  def test_degraded_normal_layout_suggests_force(self):
    value = inventory()
    entries = array_entries(value, ["/raid"])
    array = entries[-1]
    removed = array["children"].pop()
    entries.append(removed)
    with self.assertRaisesRegex(ProvisionError, "use --force to recreate"):
      plan_raid(value, entries)

  def test_force_allows_nonblank_data_disks(self):
    value = inventory()
    entries = blank_entries(value)
    entries[1]["fstype"] = "linux_raid_member"
    plan = plan_raid(value, entries, force=True)
    self.assertEqual(plan.action, "recreate")
    runner = FakeRunner(array_entries(value))
    self.assertEqual(execute_raid(plan, value, runner, self.fstab, self.mountpoint), "recreated")
    self.assertTrue(any(call[0] == "wipefs" for call in runner.calls))

  def test_force_recreates_matching_array_and_replaces_fstab_uuid(self):
    value = inventory()
    plan = plan_raid(value, array_entries(value, ["/raid"]), force=True)
    self.assertEqual(plan.action, "recreate")
    self.fstab.write_text(f"UUID=OLD-UUID {self.mountpoint} ext4 defaults,nofail 0 0\n")
    self.mountpoint.mkdir()
    runner = FakeRunner(array_entries(value))
    self.assertEqual(execute_raid(plan, value, runner, self.fstab, self.mountpoint), "recreated")
    commands = [call[0] for call in runner.calls]
    self.assertEqual(commands, ["umount", "mdadm", "wipefs", "mdadm", "mdadm", "mkfs.ext4", "udevadm", "lsblk", "mount", "chown"])
    self.assertIn(["mdadm", "--stop", "/dev/md0"], runner.calls)
    self.assertIn(["mdadm", "--zero-superblock", "/dev/nvme0n1", "/dev/nvme1n1", "/dev/nvme2n1", "/dev/nvme3n1"], runner.calls)
    content = self.fstab.read_text()
    self.assertIn("UUID=RAID-UUID", content)
    self.assertNotIn("OLD-UUID", content)

  def test_force_does_not_wipe_raw_16x1(self):
    value = inventory("16x1")
    plan = plan_raid(value, blank_entries(value), force=True)
    self.assertEqual(plan.action, "raw")
    runner = FakeRunner()
    self.assertEqual(execute_raid(plan, value, runner, self.fstab, self.mountpoint), "raw disks")
    self.assertEqual(runner.calls, [])

  def test_no_raid_configuration_is_a_noop(self):
    value = inventory("none")
    self.assertEqual(plan_raid(value, []).action, "none")
  def test_factory_storage_cannot_be_ignored_when_observation_has_no_raid(self):
    value = inventory("none")
    value["factory_storage_sku"] = "4x4"
    with self.assertRaisesRegex(ProvisionError, "disagrees"):
      plan_raid(value, [])

  def test_lsblk_parent_disk_children_provide_raid_members(self):
    value = inventory()
    entries = blank_entries(value)
    array = {"name": "md0", "path": "/dev/md0", "type": "raid0", "fstype": "ext4", "uuid": "RAID-UUID", "mountpoints": [], "children": []}
    for entry in entries[1:]:
      entry["children"] = [array]
    plan = plan_raid(value, entries)
    self.assertEqual(plan.action, "configure")
    self.assertEqual(len(plan.devices), 4)

  def test_post_create_waits_for_array_registration(self):
    value = inventory()
    plan = plan_raid(value, blank_entries(value))
    first = {"value": True}
    class SettlingRunner(FakeRunner):
      def __call__(self, argv, **kwargs):
        if argv[0] == "lsblk" and first["value"]:
          first["value"] = False
          self.calls.append(argv)
          return subprocess.CompletedProcess(argv, 0, json.dumps({"blockdevices": blank_entries(value)}), "")
        return super().__call__(argv, **kwargs)
    runner = SettlingRunner(array_entries(value))
    self.assertEqual(execute_raid(plan, value, runner, self.fstab, self.mountpoint), "created")
    self.assertGreaterEqual(len([call for call in runner.calls if call[0] == "lsblk"]), 2)

  def test_creation_sequences_commands_and_reconciles_mount(self):
    value = inventory()
    plan = plan_raid(value, blank_entries(value))
    runner = FakeRunner(array_entries(value))
    result = execute_raid(plan, value, runner, self.fstab, self.mountpoint)
    self.assertEqual(result, "created")
    commands = [call[0] for call in runner.calls]
    self.assertEqual(commands, ["wipefs", "mdadm", "mkfs.ext4", "udevadm", "lsblk", "mount", "chown"])
    self.assertIn("UUID=RAID-UUID", self.fstab.read_text())
    self.assertIn(str(self.mountpoint), self.fstab.read_text())

  def test_existing_mount_reconcile_is_idempotent(self):
    value = inventory()
    plan = plan_raid(value, array_entries(value))
    plan.mountpoints = [str(self.mountpoint)]
    self.fstab.write_text(f"UUID=RAID-UUID {self.mountpoint} ext4 defaults,nofail 0 0\n")
    self.mountpoint.mkdir()
    runner = FakeRunner()
    first = self.fstab.read_bytes()
    self.assertEqual(execute_raid(plan, value, runner, self.fstab, self.mountpoint), "configured")
    self.assertEqual(self.fstab.read_bytes(), first)
    self.assertEqual(runner.calls, [["chown", "tiny:tiny", str(self.mountpoint)]])

  def test_conflicting_fstab_is_not_replaced(self):
    value = inventory()
    plan = plan_raid(value, array_entries(value))
    self.fstab.write_text(f"UUID=OTHER {self.mountpoint} ext4 defaults 0 0\n")
    runner = FakeRunner()
    with self.assertRaisesRegex(ProvisionError, "conflicting"):
      execute_raid(plan, value, runner, self.fstab, self.mountpoint)
    self.assertIn("OTHER", self.fstab.read_text())
    self.assertEqual(runner.calls, [])


if __name__ == "__main__":
  unittest.main()
