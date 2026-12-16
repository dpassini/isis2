#!/usr/bin/env python3
"""Restore a linux-disk manifest onto a target whole disk (download action)."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

APPLY_ORDER = ("instead_of_partition_table", "after_partition_table", "after_volumes")

# Match upload (`-c -s DEV -o -`). Do not pass `-b` (that is dev-to-dev mode, not batch).
PARTCLONE_RESTORE_OPTS = "-r -s - -F -C -I"


def load_manifest(path: str) -> dict:
    data = json.loads(Path(path).read_text())
    if data.get("kind") != "linux-disk":
        raise ValueError("not a linux-disk manifest")
    return data


def artifacts_by_apply(manifest: dict) -> dict[str, list[dict]]:
    groups = {k: [] for k in APPLY_ORDER}
    for art in manifest.get("boot_artifacts") or []:
        phase = art.get("apply") or "after_partition_table"
        if phase not in groups:
            raise ValueError(f"unknown boot artifact apply={phase!r}")
        groups[phase].append(art)
    return groups


def restore_plan(manifest: dict) -> list[str]:
    """Human-readable restore steps (for logging)."""
    steps: list[str] = []
    groups = artifacts_by_apply(manifest)
    if groups["instead_of_partition_table"]:
        steps.append(f"dd {len(groups['instead_of_partition_table'])} disk-head image(s) (includes partition table)")
    else:
        steps.append("replay partition table (sfdisk)")
    for art in groups["after_partition_table"]:
        steps.append(f"raw restore {art['artifact']}")
    steps.append(f"partclone restore {len(manifest.get('volumes') or [])} volume(s)")
    for art in groups["after_volumes"]:
        steps.append(f"raw restore {art['artifact']}")
    return steps


def sfdisk_restore(disk: str, dump: str) -> None:
    if not dump.strip():
        raise ValueError("manifest has no partition_table_dump")
    proc = subprocess.run(
        ["sfdisk", "--force", "--no-reread", disk],
        input=dump,
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "sfdisk failed")


def download_url(server: str, port: str, image: str, artifact: str, mac: str) -> str:
    q = urlencode({"mac": mac})
    return f"http://{server}:{port}/api/agent/download/{quote(image)}/{quote(artifact)}?{q}"


def dd_restore_url(url: str, device: str, offset: int) -> None:
    script = (
        f"curl -fsS --max-time 0 {shlex.quote(url)} | zstd -d | "
        f"dd of={shlex.quote(device)} bs=64K iflag=fullblock oflag=seek_bytes "
        f"seek={offset} conv=notrunc status=none"
    )
    subprocess.check_call(["bash", "-c", script])


def partclone_restore_argv(pcl: str, dest: str) -> list[str]:
    return [
        f"partclone.{pcl}",
        "-r",
        "-s",
        "-",
        "-o",
        dest,
        "-F",
        "-C",
        "-I",
    ]


def assert_block_dev(path: str) -> None:
    if not os.path.exists(path):
        raise RuntimeError(f"partition device not present: {path}")


def partclone_restore_url(url: str, pcl: str, dest: str) -> None:
    assert_block_dev(dest)
    bin_name = f"partclone.{pcl}"
    script = (
        f"curl -fsS --max-time 0 {shlex.quote(url)} | zstd -d | "
        f"{bin_name} {PARTCLONE_RESTORE_OPTS} -o {shlex.quote(dest)}"
    )
    try:
        subprocess.check_call(["bash", "-c", script])
    except subprocess.CalledProcessError:
        _hint_partclone_log()
        raise


def dd_restore(src: Path, device: str, offset: int, size: int, zstd: bool = True) -> None:
    """Write src (optionally zstd compressed) to device at offset."""
    cmd: list[str]
    if zstd:
        cmd = ["bash", "-c",
               f"zstd -d -c {src!s} | dd of={device} bs=64K iflag=fullblock "
               f"oflag=seek_bytes seek={offset} conv=notrunc status=none"]
    else:
        cmd = [
            "dd", f"if={src}", f"of={device}", "bs=64K", "iflag=fullblock",
            f"oflag=seek_bytes", f"seek={offset}", "conv=notrunc", "status=none",
        ]
    subprocess.check_call(cmd)


def _hint_partclone_log() -> None:
    log = Path("/var/log/partclone.log")
    if log.is_file():
        tail = log.read_text(errors="replace").splitlines()[-8:]
        if tail:
            print("hm-linux-restore: partclone.log (last lines):", file=sys.stderr)
            for line in tail:
                print(f"  {line}", file=sys.stderr)


def partclone_restore(pcl: str, src: Path, dest: str, zstd: bool = True) -> None:
    assert_block_dev(dest)
    bin_name = f"partclone.{pcl}"
    try:
        if zstd:
            script = f"zstd -d -c {src!s} | {bin_name} {PARTCLONE_RESTORE_OPTS} -o {dest}"
            subprocess.check_call(["bash", "-c", script])
        else:
            with open(src, "rb") as f:
                subprocess.check_call(partclone_restore_argv(pcl, dest), stdin=f)
    except subprocess.CalledProcessError:
        _hint_partclone_log()
        raise


def refresh_partition_table(disk: str) -> None:
    subprocess.run(["partprobe", disk], check=False, stderr=subprocess.DEVNULL)
    subprocess.run(["blockdev", "--rereadpt", disk], check=False, stderr=subprocess.DEVNULL)
    time.sleep(1)


def restore_disk(disk: str, manifest: dict, store: Path) -> None:
    """Apply manifest using artifact files in store/ (basename = artifact name)."""
    groups = artifacts_by_apply(manifest)

    for art in groups["instead_of_partition_table"]:
        dd_restore(store / art["artifact"], disk, art["offset_bytes"], art["size_bytes"])
    if groups["instead_of_partition_table"]:
        refresh_partition_table(disk)

    if not groups["instead_of_partition_table"]:
        sfdisk_restore(disk, manifest.get("partition_table_dump") or "")
        refresh_partition_table(disk)

    for art in groups["after_partition_table"]:
        if art.get("kind") == "raw":
            tgt = disk
        else:
            tgt = _map_part_device(manifest.get("source_disk", ""), disk, art["device"])
        dd_restore(store / art["artifact"], tgt, art["offset_bytes"], art["size_bytes"])

    refresh_partition_table(disk)

    for vol in manifest.get("volumes") or []:
        dev = _map_part_device(manifest.get("source_disk", ""), disk, vol["device"])
        partclone_restore(vol["partclone"], store / vol["artifact"], dev)

    for art in groups["after_volumes"]:
        tgt = _map_part_device(manifest.get("source_disk", ""), disk, art["device"])
        dd_restore(store / art["artifact"], tgt, art["offset_bytes"], art["size_bytes"])


def _map_part_device(source_disk: str, target_disk: str, path: str) -> str:
    if path.startswith(source_disk):
        return target_disk + path[len(source_disk):]
    return path


def restore_disk_streaming(
    disk: str, manifest: dict, server: str, port: str, image: str, mac: str
) -> None:
    """Pull artifacts over HTTP and write straight to disk (no local image copy)."""
    groups = artifacts_by_apply(manifest)
    src = manifest.get("source_disk", "")

    for art in groups["instead_of_partition_table"]:
        url = download_url(server, port, image, art["artifact"], mac)
        dd_restore_url(url, disk, art["offset_bytes"])
    if groups["instead_of_partition_table"]:
        refresh_partition_table(disk)

    if not groups["instead_of_partition_table"]:
        sfdisk_restore(disk, manifest.get("partition_table_dump") or "")
        refresh_partition_table(disk)

    for art in groups["after_partition_table"]:
        tgt = disk if art.get("kind") == "raw" else _map_part_device(src, disk, art["device"])
        url = download_url(server, port, image, art["artifact"], mac)
        dd_restore_url(url, tgt, art["offset_bytes"])

    refresh_partition_table(disk)

    for vol in manifest.get("volumes") or []:
        dev = _map_part_device(src, disk, vol["device"])
        url = download_url(server, port, image, vol["artifact"], mac)
        partclone_restore_url(url, vol["partclone"], dev)

    for art in groups["after_volumes"]:
        tgt = _map_part_device(src, disk, art["device"])
        url = download_url(server, port, image, art["artifact"], mac)
        dd_restore_url(url, tgt, art["offset_bytes"])


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) >= 2 and args[0] == "--plan":
        manifest = load_manifest(args[1])
        for line in restore_plan(manifest):
            print(line)
        return 0
    if len(args) >= 7 and args[0] == "--stream":
        _, disk, manifest_s, server, port, image, mac = args[:7]
        manifest = load_manifest(manifest_s)
        try:
            restore_disk_streaming(disk, manifest, server, port, image, mac)
        except (ValueError, RuntimeError, subprocess.CalledProcessError) as e:
            print(f"hm-linux-restore: {e}", file=sys.stderr)
            return 1
        return 0
    if len(args) != 3:
        print("usage: hm-linux-restore /dev/sdX artifact-dir manifest.json", file=sys.stderr)
        print("       hm-linux-restore --stream /dev/sdX manifest.json SERVER PORT IMAGE MAC", file=sys.stderr)
        print("       hm-linux-restore --plan manifest.json", file=sys.stderr)
        return 2
    disk, store_s, manifest_s = args
    manifest = load_manifest(manifest_s)
    store = Path(store_s)
    try:
        restore_disk(disk, manifest, store)
    except (ValueError, RuntimeError, subprocess.CalledProcessError) as e:
        print(f"hm-linux-restore: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())