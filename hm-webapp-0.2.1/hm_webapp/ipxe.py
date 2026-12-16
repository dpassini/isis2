"""iPXE script generation.

Everything that ends up in a script or on the kernel command line is validated
against a strict whitelist: a newline or space in a value could inject commands.
"""
import re

from . import config

_KEY = re.compile(r"^[a-z_]+$")
_VAL = re.compile(r"^[A-Za-z0-9._/:@+-]+$")
# token_urlsafe passphrase for multicast stream crypto
_VAL_MCAST_PASS = re.compile(r"^[A-Za-z0-9_-]+$")
_TEXT = re.compile(r"^[A-Za-z0-9 ._:,()-]*$")


def cmdline(params: dict) -> str:
    args = {"server": config.SERVER_IP, "port": config.AGENT_PORT}
    args.update(params)
    parts = []
    for k, v in args.items():
        v = str(v)
        ok = _VAL_MCAST_PASS.match(v) if k == "mcast_pass" else _VAL.match(v)
        if not _KEY.match(k) or not ok:
            raise ValueError(f"unsafe kernel parameter {k!r}={v!r}")
        parts.append(f"hm.{k}={v}")
    return " ".join(parts)


def agent_script(host_name: str, params: dict, reason: str = "") -> str:
    if not _TEXT.match(host_name) or not _TEXT.match(reason):
        raise ValueError("unsafe text in iPXE script")
    base = config.HTTP_BASE.rstrip("/")
    return (
        "#!ipxe\n"
        f"echo hm: {host_name}: {reason}\n"
        f"kernel {base}/live/vmlinuz boot=live components "
        f"fetch={base}/live/filesystem.squashfs ip=dhcp {cmdline(params)}\n"
        f"initrd {base}/live/initrd.img\n"
        "boot || goto failed\n"
        "exit\n"
        ":failed\n"
        "echo hm: boot failed, falling back to local disk in 10s\n"
        "sleep 10\n"
        "exit\n"
    )


def local_script(host_name: str) -> str:
    """Boot the local disk.

    BIOS: boot the first hard disk directly with sanboot. Using plain `exit` makes
    the PXE ROM re-run its network boot in some setups (e.g. VirtualBox), which is
    flaky: the second pass can fail to get an address.
    UEFI: `exit` hands control back to the firmware, which continues with its
    next boot entry.
    """
    if not _TEXT.match(host_name):
        raise ValueError("unsafe host name")
    return (
        "#!ipxe\n"
        f"echo hm: {host_name} is known, booting local disk\n"
        "iseq ${platform} pcbios || exit\n"
        "sanboot --no-describe --drive 0x80\n"
        "echo hm: local disk is not bootable\n"
        "sleep 5\n"
        "exit\n"
    )
