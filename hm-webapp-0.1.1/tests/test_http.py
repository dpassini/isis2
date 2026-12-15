"""HTTP-level tests. Need:  pip install -r requirements-dev.txt
Run:  python3 -m unittest discover -s tests -v   (skipped automatically if fastapi/httpx are missing)"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from fastapi.testclient import TestClient
except Exception:          # fastapi or httpx not installed
    TestClient = None

MAC = "08:00:27:32:68:a7"
AUTH = ("admin", "secret")


@unittest.skipIf(TestClient is None, "fastapi/httpx not installed")
class TestHttp(unittest.TestCase):
    def setUp(self):
        from hm_webapp import config, db, main
        self.tmpdir = tempfile.mkdtemp()
        config.DB_PATH = os.path.join(self.tmpdir, "t.db")
        config.UI_PASSWORD = "secret"
        db.init_db()
        self.c = TestClient(main.app)

    def test_full_flow(self):
        r = self.c.get("/boot", params={"mac": MAC, "manufacturer": "innotek GmbH", "product": "VirtualBox"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("hm.action=register", r.text)

        self.assertEqual(self.c.get("/boot", params={"mac": "garbage"}).status_code, 400)

        r = self.c.post("/api/agent/checkin", data={"mac": MAC, "cpu_count": "2", "mem_bytes": "3221225472",
                        "disks": '{"blockdevices":[{"name":"sda","size":1000000000,"type":"disk"}]}',
                        "nics": "[]", "agent_version": "0.2.0"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("host_id=1", r.text)

        self.assertIn("booting local disk", self.c.get("/boot", params={"mac": MAC}).text)

        # UI needs a login
        self.assertEqual(self.c.get("/").status_code, 401)
        r = self.c.get("/", auth=AUTH)
        self.assertEqual(r.status_code, 200)
        self.assertIn("host-3268a7", r.text)
        self.assertEqual(self.c.get("/hosts/1", auth=AUTH).status_code, 200)
        self.assertEqual(self.c.get("/hosts/999", auth=AUTH).status_code, 404)

        # queue an action, agent picks it up by polling
        r = self.c.post("/hosts/1/actions", data={"action": "wipe", "disk": "/dev/sda", "after": "wait"},
                        auth=AUTH, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        r = self.c.post("/api/agent/next", data={"mac": MAC})
        self.assertIn("action=wipe", r.text)
        self.assertIn("disk=/dev/sda", r.text)
        r = self.c.post("/api/agent/status", data={"mac": MAC, "status": "done", "detail": "ok", "action_id": "1"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("action=none", self.c.post("/api/agent/next", data={"mac": MAC}).text)

        # bad input is bounced back to the form, not stored
        r = self.c.post("/hosts/1/actions", data={"action": "wipe", "disk": "sda"}, auth=AUTH,
                        follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertIn("err=", r.headers["location"])

    def test_cross_site_post_blocked(self):
        self.c.get("/boot", params={"mac": MAC})
        r = self.c.post("/hosts/1/actions", data={"action": "info"}, auth=AUTH,
                        headers={"Origin": "http://evil.example"}, follow_redirects=False)
        self.assertEqual(r.status_code, 403)

    def test_ui_api_requires_auth(self):
        self.assertEqual(self.c.get("/api/hosts").status_code, 401)
        self.assertEqual(self.c.get("/api/hosts", auth=AUTH).status_code, 200)
        self.assertEqual(self.c.get("/healthz").status_code, 200)


if __name__ == "__main__":
    unittest.main()
