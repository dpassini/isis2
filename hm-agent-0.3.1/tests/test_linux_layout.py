"""Layout detection tests (no block devices). Run: python3 -m unittest discover -s tests -v"""
import importlib.util
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("hm_linux_layout", os.path.join(ROOT, "hm-linux-layout.py"))
layout = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(layout)


UEFI_LSBLK = {
    "blockdevices": [
        {
            "name": "sda",
            "path": "/dev/sda",
            "size": 100000000000,
            "type": "disk",
            "pttype": "gpt",
            "children": [
                {
                    "name": "sda1",
                    "path": "/dev/sda1",
                    "size": 536870912,
                    "type": "part",
                    "fstype": "vfat",
                    "uuid": "1111-2222",
                    "parttype": layout.EFI_PARTTYPE,
                    "partflags": "boot, esp",
                },
                {
                    "name": "sda2",
                    "path": "/dev/sda2",
                    "size": 99449659392,
                    "type": "part",
                    "fstype": "ext4",
                    "uuid": "aaa-bbb",
                    "partlabel": "root",
                },
            ],
        }
    ]
}

BIOS_LSBLK = {
    "blockdevices": [
        {
            "name": "sda",
            "path": "/dev/sda",
            "size": 50000000000,
            "type": "disk",
            "pttype": "dos",
            "children": [
                {
                    "name": "sda1",
                    "path": "/dev/sda1",
                    "size": 1073741824,
                    "type": "part",
                    "fstype": "ext4",
                    "partlabel": "boot",
                },
                {
                    "name": "sda2",
                    "path": "/dev/sda2",
                    "size": 48926258176,
                    "type": "part",
                    "fstype": "ext4",
                },
            ],
        }
    ]
}


class TestLinuxLayout(unittest.TestCase):
    def test_uefi_detects_esp_and_root(self):
        m = layout.analyze_lsblk("/dev/sda", UEFI_LSBLK, "label: gpt")
        self.assertEqual(m["boot_firmware"], "uefi")
        self.assertEqual(m["partition_table"], "gpt")
        arts = {v["artifact"] for v in m["volumes"]}
        self.assertIn("sda1.vfat.partclone.zst", arts)
        self.assertIn("sda2.ext4.partclone.zst", arts)
        root = [v for v in m["volumes"] if "root" in v["roles"]]
        self.assertEqual(len(root), 1)
        self.assertEqual(root[0]["id"], "sda2")
        ids = [a["id"] for a in m.get("boot_artifacts", [])]
        self.assertIn("head_2mib", ids)

    def test_bios_without_esp(self):
        m = layout.analyze_lsblk("/dev/sda", BIOS_LSBLK)
        self.assertEqual(m["boot_firmware"], "bios")
        self.assertEqual(len(m["volumes"]), 2)
        self.assertTrue(m.get("boot_artifacts"))

    def test_lvm_pv_skips_partition_images_lvs(self):
        data = {
            "blockdevices": [
                {
                    "name": "sda",
                    "path": "/dev/sda",
                    "size": 100,
                    "type": "disk",
                    "pttype": "gpt",
                    "children": [
                        {
                            "name": "sda1",
                            "path": "/dev/sda1",
                            "size": 100,
                            "type": "part",
                            "fstype": "LVM2_member",
                        }
                    ],
                }
            ]
        }
        orig = layout.lvm_volumes_from_pvs
        layout.lvm_volumes_from_pvs = lambda pvs: [
            {
                "id": "vg0-root",
                "device": "/dev/vg0/root",
                "name": "root",
                "kind": "lvm",
                "vg": "vg0",
                "lv": "root",
                "size_bytes": 99,
                "fstype": "ext4",
                "uuid": "u",
                "roles": ["linux_fs", "lvm", "root"],
                "partclone": "extfs",
                "artifact": "vg0-root.ext4.partclone.zst",
            }
        ]
        try:
            m = layout.analyze_lsblk("/dev/sda", data)
            self.assertEqual(len(m["volumes"]), 1)
            self.assertEqual(m["volumes"][0]["kind"], "lvm")
        finally:
            layout.lvm_volumes_from_pvs = orig


if __name__ == "__main__":
    unittest.main()