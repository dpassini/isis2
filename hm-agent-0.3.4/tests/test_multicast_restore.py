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

    def test_udpcast_sender_waits_for_receivers(self):
        cfg = restore.MulticastConfig("sender", "x" * 20, interface="enp0s3")
        args = restore._udpcast_sender_args(cfg)
        self.assertIn("--min-receivers 0", args)
        self.assertNotIn("autostart", args)

    def test_udpcast_sender_broadcast_env(self):
        cfg = restore.MulticastConfig(
            "sender", "x" * 20, interface="eth0", broadcast=True
        )
        self.assertIn("--broadcast", restore._udpcast_sender_args(cfg))


if __name__ == "__main__":
    unittest.main()