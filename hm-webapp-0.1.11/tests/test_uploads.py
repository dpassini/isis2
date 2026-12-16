"""Upload storage tests."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hm_webapp import config, core, db, uploads  # noqa: E402

MAC = "08:00:27:32:68:a7"


class TestUploads(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        config.IMAGES_DIR = os.path.join(self.tmpdir, "images")
        self.dbfile = os.path.join(self.tmpdir, "t.db")
        db.init_db(self.dbfile)
        self.conn = db.connect(self.dbfile)
        with db.tx(self.conn):
            core.upsert_host(self.conn, MAC, "10.0.0.1")

    def tearDown(self):
        self.conn.close()

    def test_artifact_names(self):
        uploads.validate_artifact("manifest.json")
        uploads.validate_artifact("sda2.ext4.partclone.zst")
        uploads.validate_artifact("disk.head_2mib.raw.zst")
        for bad in ("../x", "evil.exe", "sda2/partclone.zst"):
            with self.assertRaises(core.ValidationError):
                uploads.validate_artifact(bad)

    def test_sync_save(self):
        import asyncio

        async def run():
            uploads.check_upload(self.conn, MAC, "ubuntu-uefi", "manifest.json", "10.0.0.1")
            return await uploads.save_artifact(
                "ubuntu-uefi",
                "manifest.json",
                self._chunks(b'{"format":1}'),
            )

        nbytes = asyncio.run(run())
        self.assertEqual(nbytes, 12)
        path = os.path.join(config.IMAGES_DIR, "ubuntu-uefi", "manifest.json")
        self.assertTrue(os.path.isfile(path))

    async def _chunks(self, data):
        yield data


if __name__ == "__main__":
    unittest.main()