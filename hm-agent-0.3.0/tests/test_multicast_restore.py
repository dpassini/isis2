"""Multicast restore helper tests."""
import importlib.util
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


class TestMulticastHelpers(unittest.TestCase):
    def test_openssl_pipe_contains_env_pass(self):
        self.assertIn("HM_MCAST_PASS", restore._openssl_decrypt_pipe())

    def test_mcast_config_roles(self):
        with self.assertRaises(ValueError):
            restore.MulticastConfig("both", "x" * 20)


if __name__ == "__main__":
    unittest.main()