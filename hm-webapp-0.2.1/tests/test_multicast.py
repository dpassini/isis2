"""Deploy groups and multicast queue tests."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hm_webapp import core, db, multicast  # noqa: E402

MAC = "08:00:27:32:68:a7"
PASS = "a" * 20


class TestMulticast(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.conn = db.connect(os.path.join(self.tmp, "t.db"))
        db.init_db(os.path.join(self.tmp, "t.db"))
        with db.tx(self.conn):
            host, _ = core.upsert_host(self.conn, MAC, "10.0.0.1")
            self.h1 = host["id"]
            host2, _ = core.upsert_host(self.conn, "08:00:27:6a:fd:31", "10.0.0.2")
            self.h2 = host2["id"]
            host3, _ = core.upsert_host(self.conn, "08:00:27:6a:fd:32", "10.0.0.3")
            self.h3 = host3["id"]

    def tearDown(self):
        self.conn.close()

    def test_queue_wipe_on_group(self):
        with db.tx(self.conn):
            gid = multicast.create_group(self.conn, "lab", user="admin")
            multicast.set_member(self.conn, gid, self.h1, "sender")
            multicast.set_member(self.conn, gid, self.h2, "receiver")
            aids = multicast.queue_action_on_group(
                self.conn, gid, "wipe", after="wait", user="admin"
            )
        self.assertEqual(len(aids), 2)
        rows = self.conn.execute(
            "SELECT host_id, action FROM actions WHERE action='wipe' ORDER BY host_id"
        ).fetchall()
        self.assertEqual(len(rows), 2)

    def test_start_multicast_queues_sender_and_receivers(self):
        with db.tx(self.conn):
            gid = multicast.create_group(self.conn, "g1", user="admin")
            multicast.set_member(self.conn, gid, self.h1, "sender")
            multicast.set_member(self.conn, gid, self.h2, "receiver")
            multicast.set_member(self.conn, gid, self.h3, "receiver")
            sid = multicast.start_multicast_deploy(
                self.conn, gid, "debian.img", "/dev/sda", min_wait=10, max_wait=60, user="admin"
            )
        self.assertGreater(sid, 0)
        rows = self.conn.execute(
            "SELECT host_id, action, args FROM actions WHERE action='multicast_download' ORDER BY host_id"
        ).fetchall()
        self.assertEqual(len(rows), 3)
        roles = set()
        passes = set()
        for r in rows:
            import json

            args = json.loads(r["args"])
            roles.add(args["role"])
            passes.add(args["mcast_pass"])
            self.assertEqual(args["session_id"], sid)
        self.assertEqual(roles, {"sender", "receiver"})
        self.assertEqual(len(passes), 1)
        self.assertRegex(list(passes)[0], core.MCAST_PASS_RE)

    def test_validate_multicast_args(self):
        good = core.validate_multicast_args(
            {
                "role": "sender",
                "disk": "/dev/sda",
                "image": "debian.img",
                "mcast_pass": PASS,
                "session_id": 1,
                "min_wait": 20,
                "max_wait": 80,
            }
        )
        self.assertEqual(good["role"], "sender")

    def test_finalize_marks_non_joiners_missed(self):
        with db.tx(self.conn):
            gid = multicast.create_group(self.conn, "g2", user="admin")
            multicast.set_member(self.conn, gid, self.h1, "sender")
            multicast.set_member(self.conn, gid, self.h2, "receiver")
            multicast.set_member(self.conn, gid, self.h3, "receiver")
            sid = multicast.start_multicast_deploy(
                self.conn, gid, "debian.img", "/dev/sda", user="admin"
            )
            rows = multicast.session_actions(self.conn, sid)
            sender_id = next(r["id"] for r in rows if r["mcast_role"] == "sender")
        with db.tx(self.conn):
            core.agent_status(self.conn, MAC, "running", "", sender_id)
            core.agent_status(self.conn, MAC, "done", "ok", sender_id)
        st = {
            r["host_id"]: r["status"]
            for r in multicast.session_actions(self.conn, sid)
        }
        self.assertEqual(st[self.h1], "done")
        self.assertEqual(st[self.h2], "missed")
        self.assertEqual(st[self.h3], "missed")

    def test_prefer_local_boot_after_deploy(self):
        with db.tx(self.conn):
            gid = multicast.create_group(self.conn, "g3", user="admin")
            multicast.set_member(self.conn, gid, self.h1, "sender")
            multicast.set_member(self.conn, gid, self.h2, "receiver")
            sid = multicast.start_multicast_deploy(
                self.conn, gid, "debian.img", "/dev/sda", user="admin"
            )
            self.conn.execute(
                "UPDATE hosts SET default_boot='agent' WHERE id IN (?,?)",
                (self.h1, self.h2),
            )
            multicast._prefer_local_boot_after_deploy(self.conn, sid)
        for hid in (self.h1, self.h2):
            row = self.conn.execute(
                "SELECT default_boot FROM hosts WHERE id=?", (hid,)
            ).fetchone()
            self.assertEqual(row["default_boot"], "local")


if __name__ == "__main__":
    unittest.main()