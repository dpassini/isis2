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
        self.assertIn("-aes-256-cbc", restore._openssl_decrypt_pipe())
        self.assertNotIn("-cipher", restore._openssl_encrypt_filter())
        self.assertIn("-aes-256-cbc", restore._openssl_encrypt_filter())

    def test_udpcast_pipe_is_bash_script(self):
        p = restore._materialize_udpcast_pipe("cat")
        try:
            self.assertTrue(p.exists())
            cli = restore._udpcast_pipe_cli(p)
            self.assertTrue(cli.startswith("/bin/bash "))
            self.assertIn("hm-pipe-", p.name)
        finally:
            p.unlink(missing_ok=True)

    def test_mcast_config_roles(self):
        with self.assertRaises(ValueError):
            restore.MulticastConfig("both", "x" * 20)

    def test_udpcast_sender_waits_for_receivers(self):
        cfg = restore.MulticastConfig("sender", "x" * 20, interface="enp0s3")
        args = restore._udpcast_sender_args(cfg)
        self.assertIn("--min-receivers 0", args)
        self.assertNotIn("autostart", args)

    def test_udpcast_no_progress_during_partclone_tui(self):
        cfg = restore.MulticastConfig("sender", "x" * 20)
        quiet = restore._udpcast_sender_args(cfg, quiet=True)
        self.assertIn("--no-progress", quiet)
        dd = "dd of=/dev/sda bs=1M"
        self.assertFalse(restore._udpcast_progress_quiet(dd))
        pcl = "partclone.extfs -r -s - -o /dev/sda1"
        self.assertTrue(restore._udpcast_progress_quiet(pcl))

    def test_udpcast_sender_broadcast_env(self):
        cfg = restore.MulticastConfig(
            "sender", "x" * 20, interface="eth0", broadcast=True
        )
        args = restore._udpcast_sender_args(cfg)
        self.assertIn("--broadcast", args)
        self.assertIn("--ttl 1", args)

    def test_udpcast_receiver_lab_ttl(self):
        cfg = restore.MulticastConfig(
            "receiver", "x" * 20, interface="eth0", broadcast=True
        )
        self.assertIn("--ttl 1", restore._udpcast_receiver_args(cfg))
        self.assertNotIn("--broadcast", restore._udpcast_receiver_args(cfg))

    def test_receiver_wait_timeout(self):
        cfg = restore.MulticastConfig("receiver", "x" * 20, min_wait=20, max_wait=80)
        self.assertEqual(restore._receiver_wait_timeout(cfg), 300)


if __name__ == "__main__":
    unittest.main()