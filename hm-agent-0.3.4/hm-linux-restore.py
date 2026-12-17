#!/usr/bin/env python3
"""Restore a linux-disk manifest onto a target whole disk (download action)."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

APPLY_ORDER = ("instead_of_partition_table", "after_partition_table", "after_volumes")

# Match upload (`-c -s DEV -o -`). Do not pass `-b` (that is dev-to-dev mode, not batch).
# -N: ncurses TUI (stderr). Piped restores redirect partclone stderr to /dev/tty1.
PARTCLONE_RESTORE_OPTS = "-r -s - -F -C -I -N"


def _partclone_tui_enabled() -> bool:
    return os.environ.get("HM_PARTCLONE_TUI", "1").strip().lower() not in (
        "0",
        "false",
        "no",
    )


def _partclone_tty_redir() -> str:
    if not _partclone_tui_enabled():
        return ""
    return " 2>/dev/tty1"


def _apply_uses_partclone(apply_stdin: str) -> bool:
    return "partclone." in apply_stdin


def _udpcast_progress_quiet(apply_stdin: str) -> bool:
    """Keep udpcast byte counters off the console while partclone ncurses runs on tty1."""
    return _partclone_tui_enabled() and _apply_uses_partclone(apply_stdin)
HEAD_WIPE_BYTES = 2 * 1024 * 1024
OPENSSL_CIPHER = "aes-256-cbc"
_UDPCAST_PIPE_DIR = Path("/var/tmp/hm-udpcast-pipe")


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
        "-N",
    ]


def assert_block_dev(path: str) -> None:
    if not os.path.exists(path):
        raise RuntimeError(f"partition device not present: {path}")


def partclone_restore_url(url: str, pcl: str, dest: str) -> None:
    assert_block_dev(dest)
    bin_name = f"partclone.{pcl}"
    script = (
        f"curl -fsS --max-time 0 {shlex.quote(url)} | zstd -d | "
        f"{bin_name} {PARTCLONE_RESTORE_OPTS} -o {shlex.quote(dest)}{_partclone_tty_redir()}"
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
            script = (
                f"zstd -d -c {src!s} | {bin_name} {PARTCLONE_RESTORE_OPTS} -o {dest}"
                f"{_partclone_tty_redir()}"
            )
            subprocess.check_call(["bash", "-c", script])
        else:
            with open(src, "rb") as f:
                err = open("/dev/tty1", "w") if _partclone_tui_enabled() else None
                try:
                    subprocess.check_call(
                        partclone_restore_argv(pcl, dest), stdin=f, stderr=err
                    )
                finally:
                    if err is not None:
                        err.close()
    except subprocess.CalledProcessError:
        _hint_partclone_log()
        raise


def wipe_disk_head(disk: str, nbytes: int = HEAD_WIPE_BYTES) -> None:
    mib = max(1, nbytes // (1024 * 1024))
    subprocess.check_call(
        [
            "dd",
            "if=/dev/zero",
            f"of={disk}",
            "bs=1M",
            f"count={mib}",
            "conv=fsync",
            "status=none",
        ]
    )


def _openssl_decrypt_pipe() -> str:
    # enc takes the cipher as -aes-256-cbc, not "-cipher aes-256-cbc" (OpenSSL 3).
    return f"openssl enc -d -{OPENSSL_CIPHER} -pbkdf2 -pass env:HM_MCAST_PASS"


def _openssl_encrypt_filter() -> str:
    return f"openssl enc -{OPENSSL_CIPHER} -pbkdf2 -salt -pass env:HM_MCAST_PASS"


def _materialize_udpcast_pipe(pipeline: str) -> Path:
    """udpcast --pipe uses execvp(argv), not /bin/sh -c; pipelines need a script."""
    _UDPCAST_PIPE_DIR.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="hm-pipe-", suffix=".sh", dir=_UDPCAST_PIPE_DIR)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("#!/bin/bash\nset -euo pipefail\n")
        f.write(pipeline)
        if not pipeline.endswith("\n"):
            f.write("\n")
    path = Path(name)
    path.chmod(0o700)
    return path


def _udpcast_pipe_cli(script: Path) -> str:
    """Single --pipe value: executable argv for udpcast (bash + script path)."""
    return f"/bin/bash {shlex.quote(str(script))}"


def _udpcast_lab_extra(cfg: "MulticastConfig") -> str:
    """VirtualBox intnet / broken multicast: broadcast data + TTL=1 rdv on both sides."""
    if not cfg.broadcast:
        return ""
    return " --ttl 1"


def _udpcast_sender_args(cfg: "MulticastConfig", *, quiet: bool = False) -> str:
    iface = shlex.quote(cfg.interface)
    # No --fec (receiver cannot join). min-receivers 0: wait min/max-wait, then cast to
    # whoever appeared (default min-receivers=1 exits in ~2s with "No participants").
    lab = _udpcast_lab_extra(cfg)
    extra = " --broadcast" if cfg.broadcast else ""
    prog = " --no-progress" if quiet else ""
    return (
        f"--nokbd --interface {iface}{extra}{lab}{prog} --min-receivers 0 "
        f"--min-wait {cfg.min_wait} --max-wait {cfg.max_wait}"
    )


def _udpcast_receiver_args(cfg: "MulticastConfig", *, quiet: bool = False) -> str:
    iface = shlex.quote(cfg.interface)
    lab = _udpcast_lab_extra(cfg)
    prog = " --no-progress" if quiet else ""
    return f"--nokbd --interface {iface}{lab}{prog}"


class MulticastConfig:
    def __init__(
        self,
        role: str,
        passphrase: str,
        min_wait: int = 20,
        max_wait: int = 80,
        interface: str = "eth0",
        portbase: int = 9000,
        broadcast: bool = False,
    ) -> None:
        if role not in ("sender", "receiver"):
            raise ValueError("role must be sender or receiver")
        self.role = role
        self.passphrase = passphrase
        self.min_wait = min_wait
        self.max_wait = max_wait
        self.interface = interface
        self.portbase = portbase
        self.broadcast = broadcast


def _run_bash(script: str, env: dict | None = None) -> None:
    merged = {**os.environ, **(env or {})}
    subprocess.check_call(["bash", "-c", script], env=merged)


def mcast_sender_artifact(url: str, apply_stdin: str, cfg: MulticastConfig, round_idx: int) -> None:
    """One HTTP pull, tee local apply, encrypt+zstd stream, udp-sender."""
    if os.environ.get("HM_TEST"):
        _run_bash(
            f"curl -fsS --max-time 0 {shlex.quote(url)} | zstd -d | {apply_stdin}",
            {"HM_MCAST_PASS": cfg.passphrase},
        )
        return
    port = cfg.portbase + round_idx * 10
    quiet_ucast = _udpcast_progress_quiet(apply_stdin)
    ucast = _udpcast_sender_args(cfg, quiet=quiet_ucast)
    # --pipe: curl runs only after receivers rendezvous (stdin|curl|udp-sender stalls).
    pipeline = (
        f"curl -fsS --max-time 0 {shlex.quote(url)} | "
        f"tee >(zstd -d | {apply_stdin}) | "
        f"{_openssl_encrypt_filter()}"
    )
    pipe_sh = _materialize_udpcast_pipe(pipeline)
    pipe_arg = _udpcast_pipe_cli(pipe_sh)
    print(
        f"[hm-linux-restore] multicast sender round {round_idx} portbase {port} "
        f"(wait receivers {cfg.min_wait}-{cfg.max_wait}s)",
        flush=True,
    )
    rm_pipe = shlex.quote(str(pipe_sh))
    ucast_err = '2>"$log"' if quiet_ucast else '2> >(tee -a "$log" >&2)'
    script = (
        f"set -euo pipefail; "
        f"log=$(mktemp); trap 'rm -f \"$log\" {rm_pipe}' EXIT; "
        f"udp-sender {ucast} --portbase {port} --pipe {shlex.quote(pipe_arg)} "
        f"{ucast_err} "
        f"|| {{ cat \"$log\" >&2; exit 1; }}; "
        f"if grep -q 'No participants' \"$log\"; then cat \"$log\" >&2; exit 1; fi; "
        f"if grep -q 'Pipe process died' \"$log\"; then cat \"$log\" >&2; exit 1; fi"
    )
    _run_bash(script, {"HM_MCAST_PASS": cfg.passphrase})


def _receiver_wait_timeout(cfg: MulticastConfig) -> int:
    """Fail instead of blocking forever when the sender never casts this round."""
    return max(300, cfg.min_wait + cfg.max_wait + 180)


def mcast_receiver_artifact(apply_stdin: str, cfg: MulticastConfig, round_idx: int) -> None:
    if os.environ.get("HM_TEST"):
        return
    port = cfg.portbase + round_idx * 10
    quiet_ucast = _udpcast_progress_quiet(apply_stdin)
    ucast = _udpcast_receiver_args(cfg, quiet=quiet_ucast)
    pipeline = f"{_openssl_decrypt_pipe()} | zstd -d | {apply_stdin}"
    pipe_sh = _materialize_udpcast_pipe(pipeline)
    pipe_arg = _udpcast_pipe_cli(pipe_sh)
    secs = _receiver_wait_timeout(cfg)
    print(
        f"[hm-linux-restore] multicast receiver round {round_idx} portbase {port} "
        f"(timeout {secs}s waiting for sender)",
        flush=True,
    )
    rm_pipe = shlex.quote(str(pipe_sh))
    if quiet_ucast:
        prelude = "ulog=$(mktemp); "
        trap_rm = f"trap 'rm -f {rm_pipe} \"$ulog\"' EXIT; "
        ucast_err = '2>"$ulog"'
    else:
        prelude = ""
        trap_rm = f"trap 'rm -f {rm_pipe}' EXIT; "
        ucast_err = ""
    script = (
        f"set -euo pipefail; {prelude}{trap_rm}"
        f"timeout --signal=TERM --kill-after=60 {secs} "
        f"udp-receiver {ucast} --portbase {port} "
        f"--pipe {shlex.quote(pipe_arg)} {ucast_err}"
    )
    _run_bash(script, {"HM_MCAST_PASS": cfg.passphrase})


def _dd_apply_stdin(device: str, offset: int) -> str:
    return (
        f"dd of={shlex.quote(device)} bs=64K iflag=fullblock oflag=seek_bytes "
        f"seek={offset} conv=notrunc status=none"
    )


def _partclone_apply_stdin(pcl: str, dest: str) -> str:
    assert_block_dev(dest)
    bin_name = f"partclone.{pcl}"
    return (
        f"{bin_name} {PARTCLONE_RESTORE_OPTS} -o {shlex.quote(dest)}"
        f"{_partclone_tty_redir()}"
    )


def restore_disk_multicast(
    disk: str,
    manifest: dict,
    server: str,
    port: str,
    image: str,
    mac: str,
    cfg: MulticastConfig,
) -> None:
    """Multicast download: local manifest layout + encrypted udpcast per artifact."""
    groups = artifacts_by_apply(manifest)
    src = manifest.get("source_disk", "")

    wipe_disk_head(disk)
    round_idx = 0

    def _round(url: str, apply: str) -> None:
        nonlocal round_idx
        if cfg.role == "sender":
            mcast_sender_artifact(url, apply, cfg, round_idx)
        else:
            mcast_receiver_artifact(apply, cfg, round_idx)
        round_idx += 1

    for art in groups["instead_of_partition_table"]:
        url = download_url(server, port, image, art["artifact"], mac)
        _round(url, _dd_apply_stdin(disk, art["offset_bytes"]))
    if groups["instead_of_partition_table"]:
        refresh_partition_table(disk)

    if not groups["instead_of_partition_table"]:
        sfdisk_restore(disk, manifest.get("partition_table_dump") or "")
        refresh_partition_table(disk)

    for art in groups["after_partition_table"]:
        tgt = disk if art.get("kind") == "raw" else _map_part_device(src, disk, art["device"])
        url = download_url(server, port, image, art["artifact"], mac)
        _round(url, _dd_apply_stdin(tgt, art["offset_bytes"]))

    refresh_partition_table(disk)

    for vol in manifest.get("volumes") or []:
        dev = _map_part_device(src, disk, vol["device"])
        url = download_url(server, port, image, vol["artifact"], mac)
        _round(url, _partclone_apply_stdin(vol["partclone"], dev))

    for art in groups["after_volumes"]:
        tgt = _map_part_device(src, disk, art["device"])
        url = download_url(server, port, image, art["artifact"], mac)
        _round(url, _dd_apply_stdin(tgt, art["offset_bytes"]))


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
    if len(args) >= 11 and args[0] == "--multicast":
        _, role, disk, manifest_s, server, port, image, mac, mcast_pass, min_w, max_w = args[:11]
        iface = args[11] if len(args) > 11 else "eth0"
        use_bcast = os.environ.get("HM_MCAST_BROADCAST", "").strip() in (
            "1",
            "true",
            "yes",
        )
        manifest = load_manifest(manifest_s)
        cfg = MulticastConfig(
            role=role,
            passphrase=mcast_pass,
            min_wait=int(min_w),
            max_wait=int(max_w),
            interface=iface,
            broadcast=use_bcast,
        )
        if use_bcast:
            print(
                "[hm-linux-restore] udpcast lab mode: sender --broadcast, both --ttl 1 "
                "(use for VirtualBox internal network)",
                flush=True,
            )
        try:
            restore_disk_multicast(disk, manifest, server, port, image, mac, cfg)
        except (ValueError, RuntimeError, subprocess.CalledProcessError) as e:
            print(f"hm-linux-restore: {e}", file=sys.stderr)
            return 1
        return 0
    if len(args) != 3:
        print("usage: hm-linux-restore /dev/sdX artifact-dir manifest.json", file=sys.stderr)
        print("       hm-linux-restore --stream /dev/sdX manifest.json SERVER PORT IMAGE MAC", file=sys.stderr)
        print(
            "       hm-linux-restore --multicast ROLE /dev/sdX manifest.json SERVER PORT IMAGE MAC "
            "PASS MIN_WAIT MAX_WAIT [IFACE]",
            file=sys.stderr,
        )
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