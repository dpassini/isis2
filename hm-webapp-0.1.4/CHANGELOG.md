# Changelog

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
