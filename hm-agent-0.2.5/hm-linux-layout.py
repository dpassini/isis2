#!/usr/bin/env python3
"""Detect Linux-on-disk layout for hm-agent upload (UEFI + BIOS).

Outputs a JSON manifest on stdout. Exits non-zero if nothing worth imaging was found.
Designed so partition selection logic is testable without real block devices.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from typing import Any

MANIFEST_FORMAT = 2
MBR512 = 512
HEAD_2MIB = 2 * 1024 * 1024
EFI_PARTTYPE = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
BIOS_GRUB_FLAG = "bios_grub"

PARTCLONE_MAP = {
    "ext2": "extfs",
    "ext3": "extfs",
    "ext4": "extfs",
    "xfs": "xfs",
    "btrfs": "btrfs",
    "vfat": "vfat",
    "fat": "vfat",
    "fat32": "vfat",
    "ntfs": "ntfs",
    "f2fs": "f2fs",
}

SKIP_FSTYPES = frozenset({"swap", "linuxswap", "crypto_luks", "LVM2_member", ""})

DISK_RE = re.compile(r"^/dev/[A-Za-z0-9][A-Za-z0-9._/-]{0,39}$")


def run(cmd: list[str]) -> str:
    return subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL)


def lsblk_json(disk: str) -> dict:
    out = run(
        [
            "lsblk",
            "-J",
            "-b",
            "-o",
            "NAME,PATH,SIZE,TYPE,FSTYPE,UUID,PARTLABEL,PARTTYPE,PARTFLAGS,PKNAME,START,PTTYPE",
            disk,
        ]
    )
    return json.loads(out)


def sfdisk_dump(disk: str) -> str:
    return run(["sfdisk", "-d", disk])


def disk_pttype(lsblk_root: dict) -> str:
    devs = lsblk_root.get("blockdevices") or []
    if not devs:
        return "unknown"
    pt = (devs[0].get("pttype") or "").lower()
    if pt == "gpt":
        return "gpt"
    if pt in ("dos", "mbr"):
        return "msdos"
    for ch in devs[0].get("children") or []:
        if ch.get("parttype"):
            return "gpt"
    return pt or "unknown"


def _flags(part: dict) -> set[str]:
    raw = part.get("partflags") or ""
    return {f.strip().lower() for f in str(raw).split(",") if f.strip()}


def _parttype_uuid(part: dict) -> str:
    return str(part.get("parttype") or "").lower()


def roles_for_partition(part: dict, fstype: str) -> list[str]:
    roles: list[str] = []
    if _parttype_uuid(part) == EFI_PARTTYPE or (
        fstype in ("vfat", "fat", "fat32") and _parttype_uuid(part) in ("", EFI_PARTTYPE)
    ):
        roles.append("esp")
    if BIOS_GRUB_FLAG in _flags(part):
        roles.append("bios_grub")
    label = (part.get("partlabel") or "").lower()
    if label in ("boot", "bootefi"):
        if "boot" not in roles:
            roles.append("boot")
    if fstype in ("ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs"):
        if "esp" not in roles and "bios_grub" not in roles:
            roles.append("linux_fs")
    return roles


def artifact_name(name: str, fstype: str) -> str:
    fs = fstype.lower().replace("fat32", "vfat")
    return f"{name}.{fs}.partclone.zst"


def raw_artifact_name(name: str) -> str:
    return f"{name}.raw.zst"


def boot_artifacts_for_disk(disk: str, root: dict) -> list[dict]:
    """Disk regions needed for BIOS/UEFI boot restore (not filesystems)."""
    arts: list[dict] = []
    pttype = disk_pttype({"blockdevices": [root]})

    if pttype == "gpt":
        # Includes protective MBR, primary GPT, and typical BIOS grub embed below ~2 MiB.
        arts.append(
            {
                "id": "head_2mib",
                "kind": "raw",
                "device": disk,
                "offset_bytes": 0,
                "size_bytes": HEAD_2MIB,
                "roles": ["gpt", "grub_embed", "bios", "uefi"],
                "apply": "instead_of_partition_table",
                "artifact": raw_artifact_name("disk.head_2mib"),
            }
        )
    else:
        # MBR + post-MBR grub embed (apply after sfdisk replays the DOS partition table).
        arts.append(
            {
                "id": "head_2mib",
                "kind": "raw",
                "device": disk,
                "offset_bytes": 0,
                "size_bytes": HEAD_2MIB,
                "roles": ["mbr", "grub_embed", "bios"],
                "apply": "after_partition_table",
                "artifact": raw_artifact_name("disk.head_2mib"),
            }
        )

    for part in root.get("children") or []:
        if part.get("type") != "part":
            continue
        if BIOS_GRUB_FLAG not in _flags(part):
            continue
        name = part.get("name") or ""
        path = part.get("path") or f"/dev/{name}"
        arts.append(
            {
                "id": f"{name}_bios_grub",
                "kind": "raw_partition",
                "device": path,
                "offset_bytes": 0,
                "size_bytes": int(part.get("size") or 0),
                "roles": ["bios_grub"],
                "apply": "after_partition_table",
                "artifact": raw_artifact_name(f"{name}.bios_grub"),
            }
        )
    return arts


def boot_firmware(volumes: list[dict]) -> str:
    has_esp = any("esp" in v.get("roles", []) for v in volumes)
    has_bios_grub = any("bios_grub" in v.get("roles", []) for v in volumes)
    if has_esp:
        return "uefi"
    if has_bios_grub:
        return "bios"
    # MBR Linux often boots from a ext4 /boot partition without ESP
    linux_parts = [v for v in volumes if v.get("partclone")]
    if linux_parts and not has_esp:
        return "bios"
    return "unknown"


def lvm_volumes_from_pvs(pv_paths: list[str]) -> list[dict]:
    """Activate VGs on these PVs and return logical volumes worth imaging."""
    out: list[dict] = []
    if not pv_paths:
        return out
    vgs: set[str] = set()
    for pv in pv_paths:
        try:
            line = subprocess.check_output(
                ["pvs", "-o", "vg_name", "--noheadings", pv],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        except (subprocess.CalledProcessError, FileNotFoundError):
            continue
        if line:
            vgs.add(line)

    if not vgs:
        return out

    subprocess.run(["vgchange", "-ay"], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for vg in sorted(vgs):
        try:
            lvs = subprocess.check_output(
                [
                    "lvs",
                    "-o",
                    "lv_path,lv_name,lv_size",
                    "--noheadings",
                    "--units",
                    "b",
                    "--nosuffix",
                    "--separator",
                    "|",
                    vg,
                ],
                text=True,
                stderr=subprocess.DEVNULL,
            )
        except subprocess.CalledProcessError:
            continue
        for line in lvs.splitlines():
            line = line.strip()
            if "|" not in line:
                continue
            path, lv, size_b = [x.strip() for x in line.split("|", 2)]
            try:
                blk = subprocess.check_output(["blkid", "-o", "export", path], text=True, stderr=subprocess.DEVNULL)
            except subprocess.CalledProcessError:
                continue
            fstype = ""
            uuid = ""
            for bl in blk.splitlines():
                if bl.startswith("TYPE="):
                    fstype = bl.split("=", 1)[1].strip().lower()
                if bl.startswith("UUID="):
                    uuid = bl.split("=", 1)[1].strip()
            if fstype in SKIP_FSTYPES or fstype not in PARTCLONE_MAP:
                continue
            vol_id = f"{vg}-{lv}"
            roles = ["linux_fs", "lvm"]
            if lv in ("root", "lv_root") or "root" in lv.lower():
                roles.append("root")
            out.append(
                {
                    "id": vol_id,
                    "device": path,
                    "name": path.rsplit("/", 1)[-1],
                    "kind": "lvm",
                    "vg": vg,
                    "lv": lv,
                    "size_bytes": int(size_b or 0),
                    "fstype": fstype,
                    "uuid": uuid,
                    "roles": roles,
                    "partclone": PARTCLONE_MAP[fstype],
                    "artifact": artifact_name(vol_id.replace("/", "-"), fstype),
                }
            )
    return out


def analyze_lsblk(disk: str, lsblk_root: dict, table_dump: str = "") -> dict:
    devs = lsblk_root.get("blockdevices") or []
    if not devs:
        raise ValueError("no block device")
    root = devs[0]
    if root.get("type") != "disk":
        raise ValueError("not a disk")
    disk_size = int(root.get("size") or 0)

    volumes: list[dict] = []
    skipped: list[dict] = []
    lvm_pvs: list[str] = []

    for part in root.get("children") or []:
        if part.get("type") != "part":
            continue
        fstype = (part.get("fstype") or "").lower()
        if fstype == "lvm2_member":
            path = part.get("path") or f"/dev/{part.get('name')}"
            lvm_pvs.append(path)
            continue
        name = part.get("name") or ""
        path = part.get("path") or f"/dev/{name}"
        if fstype in SKIP_FSTYPES or fstype == "crypto_luks":
            skipped.append({"device": path, "reason": fstype or "no filesystem"})
            continue
        pcl = PARTCLONE_MAP.get(fstype)
        if not pcl:
            skipped.append({"device": path, "reason": f"unsupported fstype {fstype}"})
            continue
        roles = roles_for_partition(part, fstype)
        volumes.append(
            {
                "id": name,
                "device": path,
                "name": name,
                "kind": "partition",
                "partnum": _part_number(name),
                "size_bytes": int(part.get("size") or 0),
                "start_bytes": int(part.get("start") or 0),
                "fstype": fstype,
                "uuid": part.get("uuid") or "",
                "parttype": _parttype_uuid(part),
                "roles": roles,
                "partclone": pcl,
                "artifact": artifact_name(name, fstype),
            }
        )

    volumes.extend(lvm_volumes_from_pvs(lvm_pvs))

    # Mark likely root among linux_fs volumes
    _assign_root_role(volumes)

    fw = boot_firmware(volumes)
    if not any(v.get("partclone") for v in volumes):
        raise ValueError("no supported filesystems found to upload")

    boot_artifacts = boot_artifacts_for_disk(disk, root)

    manifest: dict[str, Any] = {
        "format": MANIFEST_FORMAT,
        "kind": "linux-disk",
        "source_os": "linux",
        "source_disk": disk,
        "disk_size_bytes": disk_size,
        "partition_table": disk_pttype(lsblk_root),
        "boot_firmware": fw,
        "partition_table_dump": table_dump,
        "boot_artifacts": boot_artifacts,
        "volumes": volumes,
        "skipped": skipped,
    }
    return manifest


def _part_number(name: str) -> int | None:
    m = re.search(r"(\d+)$", name)
    return int(m.group(1)) if m else None


def _assign_root_role(volumes: list[dict]) -> None:
    candidates = [
        v
        for v in volumes
        if v.get("partclone") and "linux_fs" in v.get("roles", []) and "esp" not in v.get("roles", [])
    ]
    if not candidates:
        return
    # Prefer LV or partition labeled root, else largest filesystem
    for v in candidates:
        if "root" in (v.get("lv") or "").lower() or "root" in v.get("roles", []):
            if "root" not in v["roles"]:
                v["roles"].append("root")
            return
    candidates.sort(key=lambda v: v.get("size_bytes", 0), reverse=True)
    if "root" not in candidates[0]["roles"]:
        candidates[0]["roles"].append("root")


def analyze_disk(disk: str) -> dict:
    if not DISK_RE.match(disk):
        raise ValueError("bad disk path")
    data = lsblk_json(disk)
    try:
        dump = sfdisk_dump(disk)
    except (subprocess.CalledProcessError, FileNotFoundError):
        dump = ""
    return analyze_lsblk(disk, data, dump)


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 1:
        print("usage: hm-linux-layout /dev/sdX", file=sys.stderr)
        return 2
    try:
        manifest = analyze_disk(args[0])
    except (ValueError, subprocess.CalledProcessError, json.JSONDecodeError) as e:
        print(f"hm-linux-layout: {e}", file=sys.stderr)
        return 1
    json.dump(manifest, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())