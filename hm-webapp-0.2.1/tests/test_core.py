"""Logic tests. Run:  python3 -m unittest discover -s tests -v
(no web framework needed; test_templates needs jinja2)"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hm_webapp import config, core, db, ipxe  # noqa: E402

MAC = "08:00:27:32:68:a7"

DISKS = json.dumps({"blockdevices": [
    {"name": "sda", "size": 107374182400, "type": "disk", "model": "VBOX HARDDISK",
     "serial": "VB123", "rota": True, "tran": "sata"},
    {"name": "sr0", "size": 1024, "type": "rom"},
    {"name": "zram0", "size": 0, "type": "disk"},
]})
NICS = json.dumps([
    {"ifname": "lo", "address": "00:00:00:00:00:00", "operstate": "UNKNOWN", "addr_info": []},
    {"ifname": "enp0s3", "address": MAC, "operstate": "UP",
     "addr_info": [{"family": "inet", "local": "10.0.0.170", "prefixlen": 24},
                   {"family": "inet6", "local": "fe80::1", "prefixlen": 64}]},
])
CHECKIN = dict(manufacturer="innotek GmbH", product="VirtualBox", serial="0", uuid="abc",
               cpu_model="Intel(R) Core(TM)", cpu_count="2", mem_bytes=str(3 * 2**30),
               disks=DISKS, nics=NICS, agent_version="0.2.1")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        db.init_db(self.tmp.name)
        self.conn = db.connect(self.tmp.name)

    def tearDown(self):
        self.conn.close()
        os.unlink(self.tmp.name)
        for ext in ("-wal", "-shm"):
            if os.path.exists(self.tmp.name + ext):
                os.unlink(self.tmp.name + ext)

    def boot(self, **kw):
        with db.tx(self.conn):
            host, created = core.upsert_host(self.conn, MAC, "10.0.0.170", **kw)
            return host, created, core.decide_boot(self.conn, host)

    def checkin(self):
        with db.tx(self.conn):
            return core.agent_checkin(self.conn, MAC, "10.0.0.170", CHECKIN)

    def host_id(self):
        return self.conn.execute("SELECT id FROM hosts WHERE mac=?", (MAC,)).fetchone()["id"]


class TestValidation(unittest.TestCase):
    def test_norm_mac(self):
        self.assertEqual(core.norm_mac("08-00-27-32-68-A7"), MAC)
        self.assertEqual(core.norm_mac(" 08:00:27:32:68:a7 "), MAC)
        for bad in ("", "nonsense", "00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff",
                    "08:00:27:32:68", "08:00:27:32:68:a7\nfoo"):
            self.assertIsNone(core.norm_mac(bad), bad)

    def test_validate_action(self):
        self.assertEqual(core.validate_action("wipe"), ("wipe", {}, "wait"))
        self.assertEqual(core.validate_action("wipe", disk="/dev/sda"), ("wipe", {}, "wait"))
        self.assertEqual(core.validate_action("download", "/dev/nvme0n1", "win11-base", "reboot"),
                         ("download", {"disk": "/dev/nvme0n1", "image": "win11-base"}, "reboot"))
        for args in [("upload", ""), ("upload", "sda"), ("upload", "/dev/sda\nkernel evil"),
                     ("upload", "/dev/../etc/passwd"), ("upload", "/dev/sda extra=1"),
                     ("upload", "/dev/sda", ""), ("upload", "/dev/sda", "bad name"),
                     ("format", "/dev/sda"), ("shell", "", "", "explode")]:
            with self.assertRaises(core.ValidationError, msg=str(args)):
                core.validate_action(*args)


class TestIpxe(unittest.TestCase):
    def test_agent_script(self):
        s = ipxe.agent_script("host-3268a7", {"action": "wipe", "action_id": 4,
                              "disk": "/dev/sda", "after": "wait"}, "running queued action wipe")
        self.assertTrue(s.startswith("#!ipxe\n"))
        self.assertIn("hm.action=wipe", s)
        self.assertIn("hm.action_id=4", s)
        self.assertIn("hm.disk=/dev/sda", s)
        self.assertIn(f"hm.server={config.SERVER_IP}", s)
        self.assertIn("ip=dhcp", s)
        self.assertIn("boot || goto failed", s)

    def test_local_script_boots_disk_on_bios_and_exits_on_efi(self):
        s = ipxe.local_script("host-3268a7")
        self.assertIn("iseq ${platform} pcbios || exit", s)
        self.assertIn("sanboot --no-describe --drive 0x80", s)
        self.assertLess(s.index("iseq"), s.index("sanboot"))   # EFI must exit before sanboot
        self.assertTrue(s.rstrip().endswith("exit"))

    def test_injection_rejected(self):
        for params in ({"disk": "/dev/sda\nchain http://evil"}, {"disk": "a b"}, {"x y": "1"}):
            with self.assertRaises(ValueError):
                ipxe.cmdline(params)
        with self.assertRaises(ValueError):
            ipxe.local_script("host\nchain http://evil")


class TestDiscovery(Base):
    def test_unknown_host_is_registered_and_booted_into_agent(self):
        host, created, d = self.boot(manufacturer="innotek GmbH", product="VirtualBox", uuid="u1")
        self.assertTrue(created)
        self.assertEqual(host["name"], "host-3268a7")
        self.assertEqual(d["kind"], "agent")
        self.assertEqual(d["params"]["action"], "register")
        self.assertEqual(host["manufacturer"], "innotek GmbH")

    def test_host_that_never_checked_in_still_registers(self):
        self.boot()
        _, created, d = self.boot()
        self.assertFalse(created)
        self.assertEqual(d["params"]["action"], "register")

    def test_checked_in_host_boots_local(self):
        self.boot()
        self.checkin()
        _, _, d = self.boot()
        self.assertEqual(d["kind"], "local")

    def test_default_boot_agent_waits(self):
        self.boot()
        self.checkin()
        with db.tx(self.conn):
            core.update_host_settings(self.conn, self.host_id(), "lab1", "agent", "")
        _, _, d = self.boot()
        self.assertEqual(d["kind"], "agent")
        self.assertEqual(d["params"]["action"], "wait")

    def test_inventory_parsed(self):
        self.boot()
        h = core.decorate_host(self.conn, self.checkin())
        inv = h["inv"]
        self.assertEqual([d["path"] for d in inv["disks"]], ["/dev/sda"])   # sr0 (rom) and zram0 (0 bytes) dropped
        self.assertEqual(inv["disks"][0]["size"], 107374182400)
        self.assertTrue(inv["disks"][0]["rotational"])
        self.assertEqual([n["name"] for n in inv["nics"]], ["enp0s3"])      # lo dropped
        self.assertEqual(inv["nics"][0]["addrs"], ["10.0.0.170/24"])
        self.assertEqual(inv["mem_bytes"], 3 * 2**30)
        self.assertEqual(h["state"], "agent: waiting")

    def test_garbage_inventory_is_survivable(self):
        inv = core.build_inventory({"disks": "{not json", "nics": "[1,2,3]", "cpu_count": "x"})
        self.assertEqual(inv["disks"], [])
        self.assertEqual(inv["nics"], [])
        self.assertEqual(inv["cpu_count"], 0)


class TestActions(Base):
    def setUp(self):
        super().setUp()
        self.boot()
        self.checkin()
        self.hid = self.host_id()

    def queue(self, *a, **k):
        with db.tx(self.conn):
            return core.queue_action(self.conn, self.hid, *a, **k)

    def status(self, aid):
        return self.conn.execute("SELECT status FROM actions WHERE id=?", (aid,)).fetchone()["status"]

    def test_pxe_dispatch_is_one_shot(self):
        aid = self.queue("wipe", disk="/dev/sda", user="admin")
        _, _, d = self.boot()
        self.assertEqual(d["kind"], "agent")
        self.assertEqual(d["params"]["action"], "wipe")
        self.assertNotIn("disk", d["params"])
        self.assertEqual(d["params"]["action_id"], aid)
        self.assertEqual(self.status(aid), "dispatched")
        _, _, d2 = self.boot()                       # reboot: must NOT wipe again
        self.assertEqual(d2["kind"], "local")

    def test_actions_run_in_fifo_order(self):
        a1 = self.queue("info")
        a2 = self.queue("shell")
        self.assertEqual(self.boot()[2]["params"]["action_id"], a1)
        self.assertEqual(self.boot()[2]["params"]["action_id"], a2)

    def test_agent_poll_flow(self):
        with db.tx(self.conn):
            r = core.agent_next(self.conn, MAC, "10.0.0.170")
        self.assertEqual(r["action"], "none")
        aid = self.queue("download", disk="/dev/sda", image="base1", after="reboot")
        with db.tx(self.conn):
            r = core.agent_next(self.conn, MAC, "10.0.0.170")
        self.assertEqual((r["action"], r["action_id"], r["disk"], r["image"], r["after"]),
                         ("download", aid, "/dev/sda", "base1", "reboot"))
        with db.tx(self.conn):
            self.assertEqual(core.agent_next(self.conn, MAC, "")["action"], "none")   # not twice
        for st, expect in (("running", "running"), ("progress", "running"), ("done", "done")):
            with db.tx(self.conn):
                core.agent_status(self.conn, MAC, st, "50%", aid)
            self.assertEqual(self.status(aid), expect)

    def test_failed_status_and_event_level(self):
        aid = self.queue("wipe", disk="/dev/sda")
        self.boot()
        with db.tx(self.conn):
            core.agent_status(self.conn, MAC, "failed", "disk busy", aid)
        self.assertEqual(self.status(aid), "failed")
        self.assertEqual(core.list_events(self.conn, self.hid)[0]["level"], "error")

    def test_cancel(self):
        a1 = self.queue("info")
        with db.tx(self.conn):
            core.cancel_action(self.conn, a1, "admin")
        self.assertEqual(self.status(a1), "canceled")
        self.assertEqual(self.boot()[2]["kind"], "local")        # canceled action not dispatched
        a2 = self.queue("info")
        self.boot()
        with db.tx(self.conn):
            core.cancel_action(self.conn, a2, "admin")           # stale dispatched -> failed
        self.assertEqual(self.status(a2), "failed")

    def test_list_all_actions_and_delete(self):
        a1 = self.queue("info")
        a2 = self.queue("wipe", disk="/dev/sda")
        with db.tx(self.conn):
            core.agent_status(self.conn, MAC, "done", "ok", a1)
        active = core.list_all_actions(self.conn, filter="active")
        self.assertEqual([x["id"] for x in active], [a2])
        all_rows = core.list_all_actions(self.conn, filter="all")
        self.assertEqual(len(all_rows), 2)
        self.assertTrue(all_rows[0]["host_name"])
        self.assertEqual(all_rows[0]["host_id"], self.hid)
        with db.tx(self.conn):
            core.delete_action(self.conn, a1, "admin")
        self.assertIsNone(
            self.conn.execute("SELECT id FROM actions WHERE id=?", (a1,)).fetchone()
        )

    def test_status_from_unknown_host(self):
        with self.assertRaises(core.NotFound):
            with db.tx(self.conn):
                core.agent_status(self.conn, "aa:bb:cc:dd:ee:ff", "done")

    def test_unregistered_poll_asks_for_checkin(self):
        with db.tx(self.conn):
            core.upsert_host(self.conn, "aa:bb:cc:dd:ee:01")
            self.assertEqual(core.agent_next(self.conn, "aa:bb:cc:dd:ee:01", "")["action"], "checkin")

    def test_rename_conflict_and_delete_cascade(self):
        with db.tx(self.conn):
            core.upsert_host(self.conn, "aa:bb:cc:dd:ee:02")
        with self.assertRaises(core.ValidationError):
            with db.tx(self.conn):
                core.update_host_settings(self.conn, self.hid, "host-ddee02", "local", "")
        with self.assertRaises(core.ValidationError):
            with db.tx(self.conn):
                core.update_host_settings(self.conn, self.hid, "bad name!", "local", "")
        self.queue("info")
        with db.tx(self.conn):
            core.delete_host(self.conn, self.hid)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM events WHERE host_id=?", (self.hid,)).fetchone()[0], 0)


class TestTemplates(Base):
    """Render the real templates (without FastAPI) to catch template errors."""

    def setUp(self):
        super().setUp()
        try:
            import jinja2
        except ImportError:
            self.skipTest("jinja2 not installed")
        from hm_webapp import filters
        self.env = jinja2.Environment(
            loader=jinja2.FileSystemLoader(str(config.APP_DIR / "templates")),
            autoescape=True, undefined=jinja2.StrictUndefined)
        filters.register(self.env)
        self.env.globals.update(version=config.VERSION, ACTIONS=core.ACTIONS, NEEDS_DISK=core.NEEDS_DISK,
                                NEEDS_IMAGE=core.NEEDS_IMAGE, AFTER_CHOICES=core.AFTER_CHOICES)

    def page_data(self, hid):
        h = core.decorate_host(self.conn, core.get_host(self.conn, hid))
        return dict(h=h, inv=h["inv"], actions=core.list_actions(self.conn, hid),
                    events=core.list_events(self.conn, hid), msg="", err="")

    def test_pages_render(self):
        self.boot(manufacturer="<script>alert(1)</script>")
        self.checkin()
        hid = self.host_id()
        with db.tx(self.conn):
            core.queue_action(self.conn, hid, "wipe", disk="/dev/sda", user="admin")
        rows = [core.decorate_host(self.conn, r) for r in self.conn.execute("SELECT * FROM hosts")]
        html = self.env.get_template("hosts.html").render(hosts=rows, msg="", err="")
        self.assertIn("host-3268a7", html)
        self.assertNotIn("<script>alert(1)</script>", html)       # escaped
        html = self.env.get_template("host.html").render(**self.page_data(hid))
        self.assertIn("/dev/sda", html)
        self.assertIn("VBOX HARDDISK", html)
        self.assertIn("wipe", html)
        html = self.env.get_template("_panel.html").render(**self.page_data(hid))
        self.assertIn("Cancel", html)

    def test_empty_and_unregistered(self):
        html = self.env.get_template("hosts.html").render(hosts=[], msg="", err="")
        self.assertIn("No hosts yet", html)
        self.boot()
        self.env.get_template("host.html").render(**self.page_data(self.host_id()))


if __name__ == "__main__":
    unittest.main()
