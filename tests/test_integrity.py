"""Regression cases for source-scoped actions, relocation and current copy checks."""
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from moments import archive, icloud, recycle, transfer
from moments.library import Catalog, Control, Stopped
from tests.sample import CID, clip, still


class TestIntegrity(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.a, self.b, self.dest = (self.root / name for name in ("A", "B", "archive"))
        for path in (self.a, self.b, self.dest):
            path.mkdir()
        self.cat = Catalog(self.root / "db")
        self.sid = self.cat.add_source(self.a)
        self.control = Control()

    def scan(self):
        self.cat.scan(self.control)
        return self.cat.all_items()

    def test_verified_copy_relocation_preserves_manual_edits(self):
        still(self.a / "pic.jpg")
        clip(self.a / "video.mov")
        self.cat.pair(*self.scan())
        items = self.cat.all_items()
        album = self.cat.new_label("album", "假日")
        self.cat.annotate(items, album)
        self.cat.annotate(items)
        self.cat.adjust([(items[0], "2022-10-01 12:34:56")])
        shutil.copytree(self.a, self.b, dirs_exist_ok=True)
        self.cat.edit_source(self.sid, relocate=self.b)
        item, = self.scan()
        self.assertEqual(item.kind, "live")
        self.assertTrue(item.favorite)
        self.assertIn(album, item.labels)
        self.assertEqual(item.stamp, "2022-10-01 12:34:56")
        self.assertEqual({Path(f.path).parent for f in item.files}, {self.b})

    def test_relocation_mismatch_and_cancel_are_atomic(self):
        still(self.a / "one.jpg")
        still(self.a / "two.jpg", index=1)
        self.cat.annotate(self.scan())
        shutil.copytree(self.a, self.b, dirs_exist_ok=True)
        path = self.b / "two.jpg"
        path.write_bytes(b"x" * path.stat().st_size)
        with self.assertRaisesRegex(ValueError, "保留原位置"):
            self.cat.edit_source(self.sid, relocate=self.b)
        self.control.cancel.set()
        with self.assertRaises(Stopped):
            self.cat.edit_source(self.sid, relocate=self.b, control=self.control)
        self.assertEqual(Path(self.cat.sources()[0]["root"]), self.a)
        self.assertTrue(all(i.favorite and Path(i.main.path).parent == self.a for i in self.cat.all_items()))
