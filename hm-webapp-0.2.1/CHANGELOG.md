# Changelog

## 0.2.5
- **Tasks** page (`/tasks`): all actions with filters (all / active / finished);
  **Delete** removes a row from the database; cancel/mark-failed from the same page.

## 0.2.4
- Deploy groups: **queue an action on all members** (wipe, download, wait, shell, etc.) from the
  group page.

## 0.2.3
- Multicast deploy default **when finished → poweroff** (VirtualBox warm reboot iPXE/DHCP).
- Successful multicast session sets each host **default boot → local disk**.

## 0.2.2
- Multicast deploy: **sender start delay** (default 120s) and **udpcast lab mode** checkbox
  (default on): sender `--broadcast` + `--ttl 1` on both sides for VirtualBox internal network.

## 0.2.1
- Reject queuing `multicast_download` from the per-host form (use Deploy groups only).
- Multicast deploy: action status **`missed`** for hosts that never join before the sender
  finishes; **`failed`** unchanged for real errors (sender abort marks in-flight receivers failed).
- DB schema v3; `multicast_session_actions` links session ↔ queued actions.

## 0.2.0
- **Deploy groups** UI (`/groups`): one sender + receivers, **multicast deploy** queues
  `multicast_download` on all members with a per-session stream passphrase.
- DB schema v2: `deploy_groups`, `deploy_group_members`, `multicast_sessions`.

## 0.1.12
- **wipe** no longer requires a disk in the UI/API; the agent zeros **all** local disks.

## 0.1.11
- Accept `*.raw.zst` upload artifacts; `GET /api/agent/download/{image}/{artifact}` for restore.

## 0.1.10
- `PUT /api/agent/upload/{artifact}` (same handler as POST) for streamed partclone uploads.

## 0.1.9
- Fix upload HTTP 500: SQLite check runs in a worker thread (`check_upload_request`);
  connections use `check_same_thread=False` for async-safe use.

## 0.1.8
- Installer detects `/srv/http/images` as a **mount point** (does not `rm` it) and sets
  `HM_IMAGES_DIR` to that path; `ReadWritePaths` includes `/srv/http/images` again.

## 0.1.7
- Image store reverted to `/var/lib/hm-webapp/images` for systemd `ProtectSystem`
  compatibility; `/srv/http/images` is a symlink (uploads still live under `/srv/http`).
- Installer migrates a real `/srv/http/images` directory, forces `HM_IMAGES_DIR` to
  `/var/lib/hm-webapp/images`, and fails if the upload probe does not return `ok bytes=`.

## 0.1.6
- Fix upload HTTP 500: `hm-webapp.service` now allows writes to `/srv/http/images`
  (was only `/var/lib/hm-webapp` under `ProtectSystem=strict`).
- Upload errors on I/O failure return 503 with a short hint instead of a bare 500.

## 0.1.5
- `install.sh` skips apt when Debian dependencies are already installed; tolerates a
  failed `apt-get update` (clock skew) and documents `SKIP_APT=1`.

## 0.1.4
- Default image store is `/srv/http/images` (`HM_IMAGES_DIR`), alongside PXE static content under `/srv/http`.
- Installer creates that directory and migrates `HM_IMAGES_DIR` from `/var/lib/hm-webapp/images` on upgrade.

## 0.1.3
- Upload check uses `upsert_host` (same as other agent APIs) instead of 404 unknown host.
- Installer verifies `/api/agent/upload/` exists and reports a running version match.
- nginx: prefix `location /api/agent/upload/` for upload proxying.

## 0.1.2
- Agent image upload API: `POST /api/agent/upload/{artifact}` streams manifests and
  partclone artifacts to `HM_IMAGES_DIR` (default `/srv/http/images` since 0.1.4).
- nginx PXE snippet: dedicated upload location with unlimited body size and long timeouts.
- Installer creates the images directory; new installs set `HM_IMAGES_DIR` in `hm-webapp.env`.

## 0.1.1
- Local boot on BIOS hosts now uses `sanboot --drive 0x80` instead of a bare `exit`.
  With `exit`, some PXE ROMs (seen with VirtualBox) restart their network boot, and the
  second pass could fail to get a DHCP answer. UEFI hosts still use `exit`.

## 0.1.0
- Initial release: discovery, inventory, action queue, wait-mode agent API, admin UI.
