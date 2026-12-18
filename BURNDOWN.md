# Host manager — platform burn-down

Track progress by checking boxes (`[x]`). **Start here:** UEFI Debian golden image (you’re building it now), then unicast restore, then multicast, then gaps below.

**Current baselines:** hm-webapp **0.2.4** · hm-agent **0.3.13**

---

## Phase A — UEFI Debian (active)

Goal: one **Debian 13 UEFI** reference disk that **uploads**, **unicast-restores**, and **multicast-restores**, then **boots from local disk** after deploy.

### A1 Golden source VM

- [ ] GPT disk, **EFI System Partition** (FAT), `/boot/efi` mounted, root ext4 (or btrfs if you want that path later)
- [ ] `systemd-boot` or **GRUB** on ESP — note which (affects what “bootable” means after restore)
- [ ] **Secure Boot** state documented (on/off; we don’t handle SB keys yet)
- [ ] Host registers in UI, inventory shows disks/NICs, **unique DHCP** per VM (agent 0.3.8+ `ClientIdentifier=mac`)

### A2 Upload (Linux)

- [ ] Queue **upload** with image name (e.g. `debian-uefi.img`)
- [ ] Manifest on server: `boot_firmware=uefi`, GPT dump, `disk.head_2mib`, ESP **vfat** + root **partclone** artifacts
- [ ] Re-upload after a small change (idempotency / overwrite behavior OK)

### A3 Unicast download

- [ ] Wipe or blank target disk (`wipe` group action or single host)
- [ ] Queue **download** to same disk layout (`/dev/sda`)
- [ ] **Partclone progress** acceptable (optional: same **tty1 ncurses** as multicast — today multicast-only)
- [ ] VM **poweroff → power on** boots installed OS (avoid warm **reboot** into broken iPXE on VirtualBox, or use **poweroff** after action)

### A4 Multicast deploy (group)

- [ ] Deploy group: receivers + sender, **lab/broadcast** if internal VBox net
- [ ] **Sender delay** ~120s; receivers at `udp-receiver` before sender casts
- [ ] Session completes **done**; **missed** / **failed** semantics understood
- [ ] Restored receivers boot from disk; hosts flip **default boot → local** when session **done** (webapp 0.2.3+)

### A5 UEFI-specific gaps to verify (file bugs as you hit them)

- [ ] ESP size / alignment edge cases (small ESP, multiple ESPs)
- [ ] **NVRAM** boot entries not cloned (expected) — firmware still boots fallback path after restore
- [ ] **Btrfs** root subvolume `@` (if used): upload/restore not fully validated in tests
- [ ] **LVM** root: layout may skip or partial — document “not supported yet” if broken
- [ ] **LUKS**: skipped in layout (`crypto_luks`) — **not in scope for Phase A**

---

## Phase B — Linux hardening (after UEFI Debian is green)

### B1 Imaging / restore

- [ ] **BIOS/GPT** reference image (second golden disk) — parity with UEFI matrix
- [ ] **LVM** volume groups: detect, upload, restore (today: often skipped)
- [ ] **LUKS**: open on upload, decrypt stream or dd+partclone strategy, restore workflow
- [ ] **Swap**: intentional skip vs raw capture policy
- [ ] **XFS / btrfs** beyond ext4 regression tests
- [ ] Unicast **partclone TUI on tty1** (parity with multicast 0.3.11+)
- [ ] **hm-linux-restore** progress → web UI **action detail** (download/multicast per-artifact)

### B2 Agent / image

- [ ] **Secure Boot** lab notes or shim support (research)
- [ ] **rescue** action: optional auto-mount ESP + root, `chroot` hints
- [ ] **shell** action: document vs tty1 autologin (or drop from queue list)
- [ ] Multicast: optional **FEC** if stock receiver ever supports it
- [ ] Cancel / supersede **running** actions from UI

### B3 Webapp / ops

- [ ] **Image library** UI (list, delete, size, manifest peek)
- [ ] **Multicast session** page (members, per-host action status, timestamps)
- [ ] **Group actions** history / bulk status panel
- [ ] **Per-host agent token** (replace MAC-only trust on PXE LAN)
- [ ] **IPMI / Wake-on-LAN** queue action or group “power on + PXE”
- [ ] Multi-user UI accounts
- [ ] Update README “Not built yet” to match this file

---

## Phase C — Windows (not started)

### C1 Discovery & constraints

- [ ] Target scenarios: **bare metal**, **VBox/VMware**, **BitLocker** on/off
- [ ] New action(s) vs extend **upload**/**download** with `windows-disk` manifest kind
- [ ] WinPE or in-agent tools vs **wimlib** / **ntfsclone** / **partclone.ntfs** research

### C2 Capture (upload)

- [ ] Partition table (GPT + MSR + ESP + data)
- [ ] **EFI System Partition** (FAT) + Microsoft reserved
- [ ] **NTFS** volumes (partclone.ntfs or raw sector strategy)
- [ ] **BitLocker**: blocked vs decrypt-on-upload vs “recovery key required” UX
- [ ] Registry/hardware profile (sysprep / generalized image policy)
- [ ] Manifest v2 analogue for Windows

### C3 Restore (download / multicast)

- [ ] Streaming restore to blank disk
- [ ] **Bootable after restore** (BCD, ESP, bootloader)
- [ ] **Multicast** round structure (same udpcast/openssl pattern as Linux?)
- [ ] **Unicast** first; multicast after Linux multicast is boring

### C4 Integration

- [ ] Webapp: image type, validation, queue **upload**/**download** for Windows
- [ ] Agent image size / packages (ntfs-3g, partclone NTFS, optional win tools)
- [ ] Legal/licensing notes for redistributing Windows PE bits

---

## Phase D — Shared / quality bar

- [ ] End-to-end CI (pytest + one scripted QEMU PXE smoke — optional)
- [ ] Version coupling doc (min hm-webapp ↔ hm-agent per feature)
- [ ] VirtualBox lab guide (internal net, DHCP, poweroff vs reboot, unique MAC)
- [ ] Security review: open agent API on PXE VLAN

---

## Quick reference — what exists today

| Item | Linux | Windows |
|------|-------|---------|
| upload / download / wipe | Yes (Linux layout) | No |
| multicast_download | Yes | No |
| group queue actions | Yes | Same when actions exist |
| UEFI Debian path | Code + unit tests; **your Phase A proves it** | N/A |
| LUKS / BitLocker | Skipped | No |
| Image admin UI | No | No |
| Agent auth tokens | No | No |

---

## Suggested order (your queue)

1. **Phase A1–A4** on the UEFI Debian you’re building now.  
2. **Phase A5** — log failures as issues; only then **B1** (LVM/LUKS/btrfs).  
3. **B3** image library + session UI when lab workflow stabilizes.  
4. **Phase C** when Linux unicast + multicast are trusted.

Mark dates in git commits or check boxes here as you go.