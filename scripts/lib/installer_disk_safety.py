#!/usr/bin/env python3
"""Read-only, fail-closed storage discovery for make-installer-usb.sh.

Print the target's kernel device identity only when it is a whole disk and
none of the running system's protected filesystems depend on that disk.
Unsupported or incomplete storage topologies are deliberately rejected.
"""
import json
from pathlib import Path
import re
import subprocess
import sys
import uuid


class UnsafeTarget(Exception):
    """A destructive write cannot be proved safe."""


def command_json(arguments):
    result = subprocess.run(arguments, check=True, capture_output=True,
                            text=True, timeout=15)
    return json.loads(result.stdout)


def identity(node):
    value = node.get("maj:min", "")
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]*:[0-9]+", value):
        raise UnsafeTarget("missing or invalid block-device identity")
    return value


def btrfs_devices(filesystem):
    # A mount's SOURCE names only one member, even for multi-device Btrfs.
    # Enumerate the kernel's live membership instead of assuming that is all.
    fsid = str(uuid.UUID(filesystem.get("uuid", "")))
    base = Path("/sys/fs/btrfs") / fsid
    members = list((base / "devices").iterdir())
    information = list((base / "devinfo").iterdir())
    if not members or len(members) != len(information):
        raise UnsafeTarget("incomplete Btrfs device membership")
    for member in information:
        if (member / "missing").read_text().strip() != "0":
            raise UnsafeTarget("Btrfs has a missing device")
    devices = []
    for member in members:
        device_id = (member / "dev").read_text().strip()
        identity({"maj:min": device_id})
        devices.append(f"/dev/block/{device_id}")
    return devices


def topology(device):
    nodes = command_json(["lsblk", "--json", "--inverse", "--paths",
                          "--output", "NAME,TYPE,MAJ:MIN", "--", device])["blockdevices"]
    if not isinstance(nodes, list) or not nodes:
        raise UnsafeTarget(f"no block-device topology for {device}")
    return nodes


def backing_disks(node):
    device_id = identity(node)
    parents = node.get("children", [])
    if not isinstance(parents, list):
        raise UnsafeTarget("invalid block-device ancestry")
    if node.get("type") == "disk" and not parents:
        return {device_id}
    # Never accept a partial graph just because another branch reaches a disk.
    if not parents:
        raise UnsafeTarget(f"unresolved backing device: {node.get('name', '?')}")
    result = set()
    for parent in parents:
        result.update(backing_disks(parent))
    return result


def check_target(device):
    try:
        return _check_target(device)
    except UnsafeTarget:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError,
            RecursionError, subprocess.SubprocessError) as error:
        raise UnsafeTarget(f"storage discovery failed ({type(error).__name__})") from error


def _check_target(device):
    target_nodes = topology(device)
    if (len(target_nodes) != 1 or target_nodes[0].get("type") != "disk"
            or target_nodes[0].get("children")):
        raise UnsafeTarget("target must be a whole disk, not a partition or mapped device")
    target_id = identity(target_nodes[0])
    filesystems = command_json(["findmnt", "--json", "--list", "--output",
                               "TARGET,SOURCE,FSTYPE,UUID"])["filesystems"]
    protected_paths = {"/", "/sysroot", "/usr", "/var", "/boot", "/boot/efi"}
    mounts = {}
    for filesystem in filesystems:
        path = filesystem["target"]
        if path in protected_paths:
            if path in mounts:
                raise UnsafeTarget(f"ambiguous mounts at {path}")
            mounts[path] = filesystem
    root = mounts.get("/")
    if root is None:
        raise UnsafeTarget("cannot identify the running root filesystem")
    if root["fstype"] == "overlay":
        # Only recognize bootc's known composefs layout. A generic overlay may
        # have lower/upper directories on completely different backing disks.
        if root["source"] != "composefs" or "/sysroot" not in mounts:
            raise UnsafeTarget("overlay root has no recognized composefs backing mount")
        del mounts["/"]

    protected_disks = set()
    for path, filesystem in mounts.items():
        kind = filesystem["fstype"]
        if kind == "btrfs":
            devices = btrfs_devices(filesystem)
            if not devices:
                raise UnsafeTarget(f"cannot enumerate Btrfs members at {path}")
        elif kind in {"ext2", "ext3", "ext4", "xfs", "vfat"}:
            # findmnt appends [/subvolume] for filesystem-internal roots.
            source = filesystem["source"].split("[", 1)[0]
            if not source.startswith("/dev/"):
                raise UnsafeTarget(f"no block source for {path}")
            devices = [source]
        else:
            raise UnsafeTarget(f"unsupported filesystem at {path}: {kind}")
        for source in devices:
            for node in topology(source):
                protected_disks.update(backing_disks(node))
    if not protected_disks:
        raise UnsafeTarget("no running-system backing disks were discovered")
    if target_id in protected_disks:
        raise UnsafeTarget(f"{device} backs a running-system filesystem")
    return target_id


def main():
    if len(sys.argv) != 2:
        print("usage: installer_disk_safety.py DEVICE", file=sys.stderr)
        return 2
    try:
        print(check_target(sys.argv[1]))
    except UnsafeTarget as error:
        print(f"error: refusing disk write: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
