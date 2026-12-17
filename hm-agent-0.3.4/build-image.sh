#!/bin/bash
# build-image.sh -- build the netboot "host manager" image (Debian 13 live-boot)
# Version: see the VERSION file (stamped into the image as /etc/hm-version)
#
# Output: vmlinuz, initrd.img, filesystem.squashfs -> /srv/http/live
#
# Commands:
#   all       rootfs + pack + install            (default)
#   rootfs    debootstrap + install packages     (slow, first time only)
#   pack      pack rootfs into squashfs, copy kernel/initrd to $BUILD_DIR/out
#   install   copy $BUILD_DIR/out/* to $DEST (/srv/http/live)
#   agent     refresh hm-agent in the rootfs, then pack + install   (fast loop)
#   chroot    shell inside the rootfs (apt install, edit files); then run: pack install
#
# Useful environment variables:
#   BUILD_DIR=/srv/build   SUITE=trixie   MIRROR=http://deb.debian.org/debian
#   FAST=1                 fast, larger squashfs while developing
#   REBUILD=1              wipe and rebuild an existing rootfs
#   SSH_PUBKEY_FILE=~/.ssh/id_ed25519.pub   allow root ssh with this key
#   EXTRA_PKGS="mdadm cryptsetup"           extra packages
#   FIRMWARE_PKGS="..."    override firmware packages
#   INITRAMFS_MODULES=most (or "netboot" for a smaller initrd)

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD_DIR="${BUILD_DIR:-/srv/build}"
SUITE="${SUITE:-trixie}"
MIRROR="${MIRROR:-http://deb.debian.org/debian}"
SECURITY_MIRROR="${SECURITY_MIRROR:-http://security.debian.org/debian-security}"
DEST="${DEST:-/srv/http/live}"
LIVE_HOSTNAME="${LIVE_HOSTNAME:-hm-live}"
INITRAMFS_MODULES="${INITRAMFS_MODULES:-most}"
SSH_PUBKEY_FILE="${SSH_PUBKEY_FILE:-}"
EXTRA_PKGS="${EXTRA_PKGS:-}"
FIRMWARE_PKGS="${FIRMWARE_PKGS:-firmware-realtek firmware-misc-nonfree firmware-bnx2 firmware-bnx2x}"
if [[ "${FAST:-0}" == 1 ]]; then SQUASH_LEVEL=3; else SQUASH_LEVEL="${SQUASH_LEVEL:-15}"; fi

ROOT="$BUILD_DIR/rootfs"
OUT="$BUILD_DIR/out"

BASE_PKGS="linux-image-amd64 initramfs-tools live-boot systemd-sysv udev dbus kmod procps
  iproute2 iputils-ping curl wget ca-certificates openssh-server less nano kbd"
DISK_PKGS="partclone zstd pigz parted gdisk fdisk dosfstools e2fsprogs xfsprogs btrfs-progs
  ntfs-3g nvme-cli hdparm smartmontools lvm2 pciutils usbutils dmidecode ethtool
  nfs-common cifs-utils rsync python3-minimal udpcast openssl"

log()  { echo -e "\n==> $*"; }
die()  { echo "ERROR: $*" >&2; exit 1; }

# ---------------------------------------------------------------- helpers
preflight() {
  [[ $EUID -eq 0 ]] || die "Run as root."
  local c
  for c in debootstrap mksquashfs chroot curl mountpoint findmnt; do
    command -v "$c" >/dev/null || die "Missing '$c'. Try: apt install debootstrap squashfs-tools curl"
  done
  mkdir -p "$BUILD_DIR"
  local opts
  opts="$(findmnt -no OPTIONS -T "$BUILD_DIR")"
  if [[ ",$opts," == *,noexec,* || ",$opts," == *,nodev,* ]]; then
    die "$BUILD_DIR is mounted with noexec/nodev ($opts); debootstrap will fail. Remount without them."
  fi
  local avail
  avail="$(df -BG --output=avail "$BUILD_DIR" | tail -n1 | tr -dc 0-9)"
  (( avail >= 8 )) || die "Only ${avail}G free in $BUILD_DIR; need at least 8G."
}

mount_chroot() {
  mountpoint -q "$ROOT/proc"    || mount -t proc proc "$ROOT/proc"
  mountpoint -q "$ROOT/sys"     || mount -t sysfs sys "$ROOT/sys"
  mountpoint -q "$ROOT/dev"     || mount --bind /dev "$ROOT/dev"
  mountpoint -q "$ROOT/dev/pts" || mount --bind /dev/pts "$ROOT/dev/pts"
}

umount_chroot() {
  local m
  for m in dev/pts dev sys proc; do
    if mountpoint -q "$ROOT/$m" 2>/dev/null; then umount -l "$ROOT/$m" || true; fi
  done
}

write_agent_files() {
  install -D -m755 "$HERE/hm-agent" "$ROOT/usr/local/bin/hm-agent"
  install -D -m755 "$HERE/hm-linux-layout.py" "$ROOT/usr/local/bin/hm-linux-layout"
  install -D -m755 "$HERE/hm-linux-restore.py" "$ROOT/usr/local/bin/hm-linux-restore"
  tr -d '[:space:]' < "$HERE/VERSION" > "$ROOT/etc/hm-version"     # shown in the web UI after check-in
  mkdir -p "$ROOT/etc/systemd/network"
  cat > "$ROOT/etc/systemd/network/20-wired.network" <<'EOF'
[Match]
Name=en* eth*

[Network]
DHCP=ipv4

[DHCPv4]
ClientIdentifier=mac
EOF
  cat > "$ROOT/etc/systemd/system/hm-agent.service" <<'EOF'
[Unit]
Description=Host manager agent
After=systemd-networkd-wait-online.service network-online.target
Wants=systemd-networkd-wait-online.service network-online.target

[Service]
Type=simple
StandardInput=null
StandardOutput=journal+console
StandardError=journal+console
ExecStart=/usr/local/bin/hm-agent
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
}

# ---------------------------------------------------------------- rootfs
build_rootfs() {
  preflight
  log "Checking that the Debian mirror is reachable"
  curl -fsI --max-time 15 "$MIRROR/dists/$SUITE/Release" >/dev/null \
    || die "Cannot reach $MIRROR. Does this server have internet access (e.g. a NAT NIC besides the PXE one)?"

  if [[ -d "$ROOT/etc" ]]; then
    [[ "${REBUILD:-0}" == 1 ]] || die "$ROOT already exists. Use REBUILD=1 to start over, or '$0 chroot' to modify it."
    umount_chroot
    [[ "$ROOT" == */rootfs && -n "$BUILD_DIR" ]] || die "refusing to rm -rf '$ROOT'"
    rm -rf "$ROOT"
  fi
  mkdir -p "$ROOT" "$OUT"

  log "debootstrap $SUITE (this takes a few minutes)"
  debootstrap --variant=minbase --components=main,non-free-firmware "$SUITE" "$ROOT" "$MIRROR"

  cat > "$ROOT/etc/apt/sources.list" <<EOF
deb $MIRROR $SUITE main non-free-firmware
deb $MIRROR $SUITE-updates main non-free-firmware
deb $SECURITY_MIRROR $SUITE-security main non-free-firmware
EOF

  write_agent_files

  if [[ -n "$SSH_PUBKEY_FILE" ]]; then
    [[ -f "$SSH_PUBKEY_FILE" ]] || die "SSH_PUBKEY_FILE '$SSH_PUBKEY_FILE' not found"
    install -d -m700 "$ROOT/root/.ssh"
    install -m600 "$SSH_PUBKEY_FILE" "$ROOT/root/.ssh/authorized_keys"
  fi

  # Script that runs INSIDE the chroot
  cat > "$ROOT/tmp/hm-setup.sh" <<'SETUP'
#!/bin/bash
set -eux
export DEBIAN_FRONTEND=noninteractive LC_ALL=C

# keep package postinsts from starting daemons inside the chroot
printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d
chmod +x /usr/sbin/policy-rc.d

apt-get update
# shellcheck disable=SC2086
apt-get install -y --no-install-recommends $PKGS

sed -i "s/^MODULES=.*/MODULES=${INITRAMFS_MODULES}/" /etc/initramfs-tools/initramfs.conf

echo "$LIVE_HOSTNAME" > /etc/hostname
printf '127.0.0.1\tlocalhost\n127.0.1.1\t%s\n' "$LIVE_HOSTNAME" > /etc/hosts
passwd -d root

# DHCP on every wired NIC
mkdir -p /etc/systemd/network
cat > /etc/systemd/network/20-wired.network <<'EOF'
[Match]
Name=en* eth*

[Network]
DHCP=ipv4

# PXE boots share one squashfs (same /etc/machine-id). Default DUID makes every VM
# look like one DHCP client, so dnsmasq hands out the same lease. Use the NIC MAC.
[DHCPv4]
ClientIdentifier=mac
EOF

# ifupdown defaults can clash with systemd-networkd; keep loopback only
cat > /etc/network/interfaces <<'EOF'
auto lo
iface lo inet loopback
EOF
rm -f /etc/machine-id
systemd-machine-id-setup

# don't stall boot waiting for unplugged NICs
mkdir -p /etc/systemd/system/systemd-networkd-wait-online.service.d
cat > /etc/systemd/system/systemd-networkd-wait-online.service.d/any.conf <<'EOF'
[Service]
ExecStart=
ExecStart=/usr/lib/systemd/systemd-networkd-wait-online --any --timeout=30
EOF

# root autologin on tty1 (the "shell" / "rescue" console)
mkdir -p /etc/systemd/system/getty@tty1.service.d
cat > /etc/systemd/system/getty@tty1.service.d/autologin.conf <<'EOF'
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin root --noclear %I $TERM
EOF

systemctl enable systemd-networkd hm-agent.service

update-initramfs -u -k all
rm -f /usr/sbin/policy-rc.d
SETUP

  mount_chroot
  trap umount_chroot EXIT
  log "Installing packages inside the chroot"
  chroot "$ROOT" /usr/bin/env \
    PKGS="$BASE_PKGS $DISK_PKGS $FIRMWARE_PKGS $EXTRA_PKGS" \
    INITRAMFS_MODULES="$INITRAMFS_MODULES" \
    LIVE_HOSTNAME="$LIVE_HOSTNAME" \
    /bin/bash /tmp/hm-setup.sh
  rm -f "$ROOT/tmp/hm-setup.sh"
  umount_chroot
  trap - EXIT
  log "rootfs done: $ROOT"
}

# ---------------------------------------------------------------- pack
pack() {
  preflight
  [[ -d "$ROOT/etc" ]] || die "No rootfs at $ROOT. Run: $0 rootfs"
  umount_chroot
  mkdir -p "$OUT"

  local kver
  kver="$(ls -1 "$ROOT"/boot/vmlinuz-* 2>/dev/null | sed 's|.*/vmlinuz-||' | sort -V | tail -n1)"
  [[ -n "$kver" ]] || die "No kernel found in $ROOT/boot"
  [[ -f "$ROOT/boot/initrd.img-$kver" ]] || die "No initrd for kernel $kver (run '$0 chroot' then: update-initramfs -u -k all)"
  log "Kernel $kver"
  cp -f "$ROOT/boot/vmlinuz-$kver"    "$OUT/vmlinuz"
  cp -f "$ROOT/boot/initrd.img-$kver" "$OUT/initrd.img"

  log "Creating squashfs (zstd level $SQUASH_LEVEL)"
  rm -f "$OUT/filesystem.squashfs"
  # NOTE: -e must be the last option (it takes the rest of the arguments)
  mksquashfs "$ROOT" "$OUT/filesystem.squashfs" \
    -noappend -comp zstd -Xcompression-level "$SQUASH_LEVEL" -b 1M \
    -wildcards -e 'proc/*' 'sys/*' 'dev/*' 'run/*' 'tmp/*' \
      'boot/vmlinuz-*' 'boot/initrd.img-*' \
      'var/cache/apt/*' 'var/lib/apt/lists/*'
  ls -lh "$OUT"
}

install_out() {
  [[ -f "$OUT/filesystem.squashfs" && -f "$OUT/vmlinuz" && -f "$OUT/initrd.img" ]] \
    || die "Nothing to install in $OUT. Run: $0 pack"
  log "Installing to $DEST"
  mkdir -p "$DEST"
  local f
  for f in vmlinuz initrd.img filesystem.squashfs; do
    cp -f "$OUT/$f" "$DEST/$f.new" && mv -f "$DEST/$f.new" "$DEST/$f"
  done
  chmod a+r "$DEST"/*
  ls -lh "$DEST"
}

do_chroot() {
  [[ -d "$ROOT/etc" ]] || die "No rootfs at $ROOT. Run: $0 rootfs"
  cp -fL /etc/resolv.conf "$ROOT/etc/resolv.conf"
  mount_chroot
  trap umount_chroot EXIT
  echo "Entering chroot. Useful: apt-get update; apt-get install <pkg>. Type 'exit' when done."
  echo "Then run: $0 pack && $0 install"
  chroot "$ROOT" /bin/bash -l || true
}

# ---------------------------------------------------------------- main
case "${1:-all}" in
  rootfs)  build_rootfs ;;
  pack)    pack ;;
  install) install_out ;;
  agent)   preflight; [[ -d "$ROOT/etc" ]] || die "No rootfs"; write_agent_files; pack; install_out ;;
  chroot)  preflight; do_chroot ;;
  all)     build_rootfs; pack; install_out ;;
  *)       sed -n '2,22p' "$0"; exit 1 ;;
esac

log "Done."
