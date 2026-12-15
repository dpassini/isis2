# Changelog

## 0.1.2
- Agent image upload API: `POST /api/agent/upload/{artifact}` streams manifests and
  partclone artifacts to `HM_IMAGES_DIR` (default `/var/lib/hm-webapp/images`).
- nginx PXE snippet: dedicated upload location with unlimited body size and long timeouts.
- Installer creates the images directory; new installs set `HM_IMAGES_DIR` in `hm-webapp.env`.

## 0.1.1
- Local boot on BIOS hosts now uses `sanboot --drive 0x80` instead of a bare `exit`.
  With `exit`, some PXE ROMs (seen with VirtualBox) restart their network boot, and the
  second pass could fail to get a DHCP answer. UEFI hosts still use `exit`.

## 0.1.0
- Initial release: discovery, inventory, action queue, wait-mode agent API, admin UI.
