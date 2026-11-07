#!/usr/bin/env python3
"""Mocked disk topology checks: never inspect or write real block devices."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def disk(name="/dev/sda", identity="8:0"):
    return {"name": name, "type": "disk", "maj:min": identity}


def layer(name, kind, identity, *parents):
    return {"name": name, "type": kind, "maj:min": identity,
            "children": list(parents)}


def mount(target="/", source="/dev/sda1", fstype="ext4", uuid=None):
    return {"target": target, "source": source, "fstype": fstype, "uuid": uuid}


class DiskSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "disk_safety", ROOT / "scripts/lib/installer_disk_safety.py")
        cls.guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.guard)

    def check(self, mounts=None, root=None, target=None, extra=None,
              btrfs_devices=None):
        queries = {
            "findmnt": {"filesystems": mounts if mounts is not None else [mount()]},
            "/dev/sda1": {"blockdevices": [root if root is not None else
                layer("/dev/sda1", "part", "8:1", disk())]},
            "/dev/usb": {"blockdevices": [target if target is not None else
                disk("/dev/sdb", "8:16")]},
        }
        queries.update(extra or {})

        def query(arguments):
            key = "findmnt" if arguments[0] == "findmnt" else arguments[-1]
            value = queries[key]
            if isinstance(value, Exception):
                raise value
            return value

        with patch.object(self.guard, "command_json", side_effect=query), \
                patch.object(self.guard, "btrfs_devices",
                             return_value=btrfs_devices or []):
            return self.guard.check_target("/dev/usb")

    def test_separate_disk_allowed(self):
        self.assertEqual(self.check(), "8:16")

    def test_root_disk_rejected_even_through_device_alias(self):
        with self.assertRaises(self.guard.UnsafeTarget):
            self.check(target=disk("/dev/disk/by-id/root", "8:0"))

    def test_whole_disk_root_rejected(self):
        with self.assertRaises(self.guard.UnsafeTarget):
            self.check(mounts=[mount(source="/dev/sda")],
                       extra={"/dev/sda": {"blockdevices": [disk()]}}, target=disk())

    def test_partition_target_rejected(self):
        with self.assertRaises(self.guard.UnsafeTarget):
            self.check(target=layer("/dev/sdb1", "part", "8:17",
                                    disk("/dev/sdb", "8:16")))

    def test_lvm_and_encryption_ancestors_protected(self):
        root = layer("/dev/mapper/root", "lvm", "253:1",
                     layer("/dev/mapper/crypt", "crypt", "253:0",
                           layer("/dev/sda1", "part", "8:1", disk())))
        with self.assertRaises(self.guard.UnsafeTarget):
            self.check(root=root, target=disk())

    def test_every_raid_member_protected(self):
        root = layer("/dev/md0", "raid1", "9:0", disk(), disk("/dev/sdb", "8:16"))
        with self.assertRaises(self.guard.UnsafeTarget):
            self.check(root=root)

    def test_composefs_uses_sysroot_backing_storage(self):
        mounts = [mount(source="composefs", fstype="overlay"),
                  mount("/sysroot", "/dev/sda1")]
        self.assertEqual(self.check(mounts=mounts), "8:16")
        with self.assertRaises(self.guard.UnsafeTarget):
            self.check(mounts=mounts, target=disk())

    def test_overlay_without_sysroot_rejected(self):
        with self.assertRaises(self.guard.UnsafeTarget):
            self.check(mounts=[mount(source="overlay", fstype="overlay")])

    def test_generic_overlay_not_assumed_to_be_bootc(self):
        with self.assertRaises(self.guard.UnsafeTarget):
            self.check(mounts=[mount(source="overlay", fstype="overlay"),
                               mount("/sysroot", "/dev/sda1")])

    def test_separate_boot_disk_protected(self):
        with self.assertRaises(self.guard.UnsafeTarget):
            self.check(mounts=[mount(), mount("/boot", "/dev/sdb1")],
                       extra={"/dev/sdb1": {"blockdevices": [
                           layer("/dev/sdb1", "part", "8:17", disk("/dev/sdb", "8:16"))]}})

    def test_separate_efi_disk_protected(self):
        with self.assertRaises(self.guard.UnsafeTarget):
            self.check(mounts=[mount(), mount("/boot/efi", "/dev/sdb1", "vfat")],
                       extra={"/dev/sdb1": {"blockdevices": [
                           layer("/dev/sdb1", "part", "8:17", disk("/dev/sdb", "8:16"))]}})

    def test_btrfs_kernel_membership(self):
        fsid = "789bb701-5102-44fc-8ac6-f1407db8e35d"
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary) / fsid
            for number, device_id in enumerate(["8:1", "8:17"], start=1):
                member = base / "devices" / f"member{number}"
                member.mkdir(parents=True)
                (member / "dev").write_text(device_id)
                info = base / "devinfo" / str(number)
                info.mkdir(parents=True)
                (info / "missing").write_text("0")
            with patch.object(self.guard, "Path", return_value=Path(temporary)):
                self.assertEqual(sorted(self.guard.btrfs_devices({"uuid": fsid})),
                                 ["/dev/block/8:1", "/dev/block/8:17"])
                (base / "devinfo/2/missing").write_text("1")
                with self.assertRaises(self.guard.UnsafeTarget):
                    self.guard.btrfs_devices({"uuid": fsid})
                (base / "devinfo/2/missing").write_text("0")
                (base / "devices/member2/dev").unlink()
                (base / "devices/member2").rmdir()
                with self.assertRaises(self.guard.UnsafeTarget):
                    self.guard.btrfs_devices({"uuid": fsid})

    def test_btrfs_all_members_protected(self):
        mounts = [mount(source="/dev/sda1[/root]", fstype="btrfs", uuid="test")]
        with self.assertRaises(self.guard.UnsafeTarget):
            self.check(mounts=mounts, btrfs_devices=["/dev/sda1", "/dev/sdb"],
                       extra={"/dev/sdb": {"blockdevices": [disk("/dev/sdb", "8:16")]}})

    def test_btrfs_discovery_failure_rejected(self):
        with self.assertRaises(self.guard.UnsafeTarget):
            self.check(mounts=[mount(fstype="btrfs", uuid="test")])

    def test_unknown_backing_branch_rejected(self):
        root = layer("/dev/md0", "raid1", "9:0", disk(),
                     layer("/dev/loop0", "loop", "7:0"))
        with self.assertRaises(self.guard.UnsafeTarget):
            self.check(root=root)

    def test_missing_root_rejected(self):
        with self.assertRaises(self.guard.UnsafeTarget):
            self.check(mounts=[])

    def test_failed_topology_query_rejected(self):
        with self.assertRaises(self.guard.UnsafeTarget):
            self.check(extra={"/dev/sda1": subprocess.CalledProcessError(1, "lsblk")})

    def test_malformed_topology_rejected(self):
        with self.assertRaises(self.guard.UnsafeTarget):
            self.check(root={"name": "/dev/sda1", "type": "part"})

    def test_installer_checks_before_unmount_and_again_before_write(self):
        script = (ROOT / "scripts/make-installer-usb.sh").read_text()
        first = script.index('DEVICE_ID="$(python3 "$DISK_GUARD" "$DEVICE")"')
        final = script.index('CURRENT_DEVICE_ID="$(python3 "$DISK_GUARD" "$DEVICE")"')
        self.assertLess(first, script.index('umount "/dev/$part"'))
        self.assertLess(final, script.index('dd if="$ISO"'))
        self.assertIn('[[ "$CURRENT_DEVICE_ID" != "$DEVICE_ID" ]]', script)


if __name__ == "__main__":
    unittest.main()
