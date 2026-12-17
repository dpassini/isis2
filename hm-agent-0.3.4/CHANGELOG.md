# Changelog

## 0.3.13
- **`after=reboot`**: sync + kernel reboot mode **`c`** (cold-ish) before reboot — helps some
  hypervisors; VirtualBox labs should still prefer **`after=poweroff`**.

## 0.3.12
- Multicast partclone rounds: **`udp-sender`/`udp-receiver --no-progress`** and log-only
  stderr so udpcast `bytes=` lines do not paint over the ncurses TUI on tty1.

## 0.3.11
- Partclone restore: **`-N`** ncurses TUI on **`/dev/tty1`** during piped download/multicast
  (set **`HM_PARTCLONE_TUI=0`** to keep CLI-only progress).

## 0.3.10
- Multicast OpenSSL: use **`enc -aes-256-cbc`** on **sender and receiver** (not **`-cipher`**).
- Sender: fail the round if udpcast logs **Pipe process died**.

## 0.3.9
- Multicast: udpcast **`--pipe` runs `execvp` (no shell)** — wrap `curl|tee|openssl` and
  `openssl|zstd|dd` in **`/bin/bash` scripts** (fixes `curl: Could not resolve host: tee` and
  `openssl enc: Extra (unknown) options`).
- OpenSSL **`enc -aes-256-cbc`** (see 0.3.10: `-cipher` is invalid for `enc`).

## 0.3.8
- **DHCP**: `ClientIdentifier=mac` in `systemd-networkd` (PXE VMs shared one DUID from the
  squashfs and all got the same lease). Loopback-only `/etc/network/interfaces`.
- **`hm-agent`**: warn at boot if another host answers ARP for our IPv4.

## 0.3.7
- Lab / VirtualBox internal network: with **`HM_MCAST_BROADCAST`**, receivers also get
  **`--ttl 1`** (broadcast rendezvous) plus sender **`--broadcast`**.
- **`udp-sender`** stderr tee’d to the console/journal while running.

## 0.3.6
- Multicast receiver: **`timeout`** around **`udp-receiver`** (~max-wait + 3 min) so hosts fail
  instead of waiting forever when the sender never casts.
- Per-round **`hm-linux-restore`** log lines (portbase, wait/timeout).
- **`hm.sender_delay`** / **`hm.mcast_broadcast`** from deploy (webapp 0.2.2+).

## 0.3.5
- Multicast sender: **`--min-receivers 0`** and drop **`--autostart 1`** so udpcast waits
  **`min-wait`/`max-wait`** instead of exiting in ~2s with “No participants”.
- Fail restore when **`udp-sender`** logs “No participants” (no false **`done`**).
- Optional **`HM_MCAST_BROADCAST=1`** adds sender **`--broadcast`** (some VM/hypervisor labs).

## 0.3.4
- Multicast sender: drop **`--fec`** (breaks rendezvous with Debian `udp-receiver`); use
  **`udp-sender --pipe`** so `curl` starts only after receivers connect; **`--autostart 1`**.

## 0.3.3
- **udp-receiver**: drop `--fec` and `--min-wait`/`--max-wait` (sender-only in Debian udpcast).

## 0.3.2
- Fix `--multicast` CLI parsing (`ValueError: too many values to unpack`).

## 0.3.1
- Fix multicast PXE boot: stop clearing `MCAST_ROLE` / `MCAST_PASS` after reading them from
  `hm.role` / `hm.mcast_pass` on the kernel command line.

## 0.3.0
- **`multicast_download`**: sender `curl | tee>(local restore) | openssl | udp-sender` per artifact;
  receivers `udp-receiver --pipe decrypt|zstd|dd/partclone`. Manifest over HTTP; 2 MiB head zero;
  OpenSSL `-pass env:HM_MCAST_PASS` (udpcast has no built-in passphrase). Image ships **udpcast**.

## 0.2.10
- **wipe**: treat dd **"No space left on device"** as success (full-disk zero completes with exit 1).

## 0.2.9
- **`wipe`**: `dd if=/dev/zero` over **every** unmounted whole-disk block device (loops/optical
  and zram excluded). Deactivates LVM/swap first; reports progress per disk.

## 0.2.8
- Remove mistaken **`-b`** on partclone restore (`-b` is dev-to-dev mode, not used on upload).
- Restore uses `-r -s - -o DEV -F -C -I`; log tail from `/var/log/partclone.log` on failure.

## 0.2.7
- Fix partclone **restore**: use `-r` (was missing; caused `clone: open - error` and curl 23).
- `partprobe` / `blockdev --rereadpt` after rewriting the partition table / disk head.

## 0.2.6
- **download** streams each artifact (`curl | zstd | dd/partclone`) instead of filling
  `/var/tmp` (fixes curl exit 23 / OOM on live images). Fix spurious `store: unbound variable`.

## 0.2.5
- Linux upload manifest v2: **boot artifacts** (`disk.head_2mib.raw.zst`, `*.bios_grub.raw.zst`, …).
- **download** action: fetch manifest + artifacts, `hm-linux-restore` replays layout, boot bits, partclone.

## 0.2.4
- Partclone uploads use **PUT + `curl -T -`** so curl does not buffer the whole image in
  RAM (fixes OOM kills). Manifest stays POST. Default `zstd -T1 -3` (`HM_ZSTD_THREADS`).

## 0.2.3
- Clearer upload failure logging (HTTP status + body); hints when hm-webapp lacks upload API.

## 0.2.2
- Fix image upload curl URL (`-G` was putting the request body into the query string).

## 0.2.1
- Linux disk **upload**: `hm-linux-layout` builds a restore-oriented manifest (GPT/MBR,
  UEFI vs BIOS, partitions and LVM volumes); `hm-agent` streams `partclone | zstd` to
  hm-webapp. Skips swap, LUKS, and unsupported filesystems (Windows/BitLocker later).

## 0.2.0
- Check-in with hardware inventory, wait mode (polls the web app for work), per-action status reports.
- systemd unit is now Type=simple (the agent runs until told otherwise).
- Version is read from /etc/hm-version, stamped at build time.
