# Changelog

## 0.1.1
- Local boot on BIOS hosts now uses `sanboot --drive 0x80` instead of a bare `exit`.
  With `exit`, some PXE ROMs (seen with VirtualBox) restart their network boot, and the
  second pass could fail to get a DHCP answer. UEFI hosts still use `exit`.

## 0.1.0
- Initial release: discovery, inventory, action queue, wait-mode agent API, admin UI.
