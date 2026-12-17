"""Restore plan tests."""
import importlib.util
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "hm_linux_restore", os.path.join(ROOT, "hm-linux-restore.py")
)
restore = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(restore)


MANIFEST = {
    "kind": "linux-disk",
    "source_disk": "/dev/sda",
    "partition_table_dump": "label: gpt",
    "boot_artifacts": [
        {"id": "head_2mib", "apply": "instead_of_partition_table", "artifact": "disk.head_2mib.raw.zst"},
    ],
    "volumes": [{"device": "/dev/sda1", "partclone": "extfs", "artifact": "sda1.ext4.partclone.zst"}],
}


class TestRestore(unittest.TestCase):
    def test_plan_uses_head_not_sfdisk(self):
        steps = restore.restore_plan(MANIFEST)
        self.assertIn("disk-head", steps[0])
        self.assertNotIn("sfdisk", steps[0].lower())

    def test_partclone_restore_argv(self):
        argv = restore.partclone_restore_argv("extfs", "/dev/sda1")
        self.assertEqual(argv[0], "partclone.extfs")
        self.assertIn("-r", argv)
        self.assertIn("-N", argv)
        self.assertNotIn("-b", argv)
        self.assertEqual(argv[argv.index("-o") + 1], "/dev/sda1")


if __name__ == "__main__":
    unittest.main()