"""Updating the app itself. Temporary folders only; GitHub is never contacted."""
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from manager import updates  # noqa: E402

NEW = b"the new program"


def release(**more):
    asset = {"name": updates.ASSET, "browser_download_url": updates.DOWNLOADS + "v9.0.0/" + updates.ASSET,
             "digest": "sha256:" + hashlib.sha256(NEW).hexdigest(), "size": len(NEW), **more.pop("asset", {})}
    return {"tag_name": "v9.0.0", "body": "Notes", "assets": [asset], **more}


class Updates(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.exe = os.path.join(self.dir, "My Manager.exe")
        with open(self.exe, "wb") as f:
            f.write(b"the old program")

    def answer(self, data):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        return mock.patch.object(updates, "_open", side_effect=lambda url: io.BytesIO(raw))

    def files(self):
        return {n: open(os.path.join(self.dir, n), "rb").read() for n in os.listdir(self.dir)}

    def test_versions(self):
        self.assertEqual(updates.numbers("v1.10.2"), (1, 10, 2))
        self.assertGreater(updates.numbers("1.10.0"), updates.numbers("v1.9.9"))
        for bad in ("", None, "v1.2", "v1.2.3-beta"):
            self.assertIsNone(updates.numbers(bad))
        self.assertTrue(updates.numbers(updates.__version__))

    def test_check(self):
        with self.answer(release()):
            found = updates.check()
        self.assertEqual((found.version, found.notes, found.size), ("9.0.0", "Notes", len(NEW)))
        for tag in ("v" + updates.__version__, "v0.0.1", "nightly"):
            with self.answer(release(tag_name=tag)):
                self.assertIsNone(updates.check())

    def test_release_that_cannot_be_trusted(self):
        for asset in ({"digest": None}, {"digest": "sha256:12"}, {"name": "other.exe"},
                      {"browser_download_url": "https://example.com/" + updates.ASSET}):
            with self.subTest(asset), self.answer(release(asset=asset)):
                with self.assertRaisesRegex(updates.UpdateError, "no download this app can check"):
                    updates.check()

    def test_no_answer(self):
        for error, text in ((urllib.error.HTTPError("", 404, "", {}, None), "may not be public"),
                            (urllib.error.HTTPError("", 403, "", {}, None), "error 403"),
                            (urllib.error.URLError("no network"), "no network")):
            with mock.patch.object(updates, "_open", side_effect=error):
                with self.assertRaisesRegex(updates.UpdateError, text):
                    updates.check()
        with self.answer(b"<html>"), self.assertRaisesRegex(updates.UpdateError, "Couldn't reach"):
            updates.check()

    def get(self, data, version="9.0.0", code=0):
        def self_test(args, **kw):
            with open(args[2], "w") as f:
                json.dump({"version": version}, f)
            return mock.Mock(returncode=code)
        with self.answer(release()):
            found = updates.check()
        with self.answer(data), mock.patch.object(updates.subprocess, "run", side_effect=self_test) as run:
            try:
                return updates.download(found, lambda _: None, self.exe)
            finally:
                self.ran = run.called

    def test_update(self):
        new = self.get(NEW)
        updates.swap(new, self.exe)
        self.assertEqual(self.files(), {"My Manager.exe": NEW, "My Manager.old.exe": b"the old program"})
        updates.clean_up(self.exe)
        self.assertEqual(self.files(), {"My Manager.exe": NEW})

    def test_changed_download_is_never_run(self):
        with self.assertRaisesRegex(updates.UpdateError, "doesn't match"):
            self.get(b"something else")
        self.assertFalse(self.ran)
        self.assertEqual(self.files(), {"My Manager.exe": b"the old program"})

    def test_version_that_does_not_work(self):
        for more in ({"code": 1}, {"version": "8.0.0"}):
            with self.assertRaisesRegex(updates.UpdateError, "didn't pass"):
                self.get(NEW, **more)
            self.assertEqual(self.files(), {"My Manager.exe": b"the old program"})

    def test_failed_swap_puts_the_old_one_back(self):
        with self.assertRaisesRegex(updates.UpdateError, "still in place"):
            updates.swap(os.path.join(self.dir, "missing.exe"), self.exe)
        self.assertEqual(self.files(), {"My Manager.exe": b"the old program"})


if __name__ == "__main__":
    unittest.main()
