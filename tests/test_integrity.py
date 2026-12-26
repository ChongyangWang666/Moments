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

    def test_only_recycle_the_selected_source(self):
        still(self.a / "pic.jpg", cid=CID)
        clip(self.a / "pic.mov", CID)
        shutil.copytree(self.a, self.b, dirs_exist_ok=True)
        sid = self.cat.add_source(self.b)
        item, = self.scan()
        scoped = item.at_source(sid)
        self.assertEqual({f.source for f in scoped.parts}, {sid})
        self.assertEqual(scoped.copy_badge, "2/2")
        with self.assertRaises(ValueError):
            recycle.inspect_removal(self.cat, scoped, [item.main])
        batch = recycle.inspect_batch_removal(self.cat, [scoped])
        self.assertEqual({Path(f.path).parent for f in batch.files}, {self.b})
        self.assertEqual(len(batch.files), 2)
        self.assertEqual(batch.last_count, 0)
        self.assertEqual(Path(batch.requests[0].scope_root), self.b)
        result = recycle.execute_batch_removal(
            self.cat, batch, move=lambda path: Path(path).rename(self.dest / Path(path).name))
        self.assertEqual(result["removed_files"], 2)
        self.assertEqual(len(list(self.a.iterdir())), 2)
        self.assertIsNone(self.cat.all_items()[0].at_source(sid))

    def test_source_with_missing_component_does_not_borrow_other_movie(self):
        still(self.a / "pic.jpg", cid=CID)
        clip(self.a / "pic.mov", CID)
        shutil.copy2(self.a / "pic.jpg", self.b)
        sid = self.cat.add_source(self.b)
        item, = self.scan()
        self.assertEqual(item.copy_badge, "2/1")
        scoped = item.at_source(sid)
        self.assertTrue(scoped.partial_view)
        self.assertEqual(scoped.issue, "缺动态片段")
        self.assertFalse(archive.prepare(self.cat, [scoped], self.dest, self.control).pending)
        self.assertEqual(recycle.default_targets(scoped), [scoped.main])
        self.b.rename(self.root / "disconnected")
        item, = self.scan()
        self.assertTrue(item.available)
        self.assertFalse(item.at_source(sid, missing=True).available)

    def test_ambiguous_source_requires_explicit_path(self):
        still(self.a / "pic.jpg")
        shutil.copy2(self.a / "pic.jpg", self.a / "another.jpg")
        scoped = self.scan()[0].at_source(self.sid)
        with self.assertRaisesRegex(ValueError, "多个副本"):
            recycle.inspect_batch_removal(self.cat, [scoped])
        self.assertFalse(recycle.inspect_removal(self.cat, scoped, [scoped.main]).last)

    def test_custom_sync_directory_registered_after_confirmation(self):
        still(self.a / "sync.jpg")
        item, = self.scan()
        request = recycle.inspect_removal(self.cat, item, [item.main])
        icloud.add_root(self.cat, self.a)
        with self.assertRaisesRegex(ValueError, "iCloud"):
            recycle.execute_removal(self.cat, request, move=lambda _: self.fail("unsafe move"))
        with self.assertRaisesRegex(ValueError, "iCloud"):
            recycle.inspect_batch_removal(self.cat, [item])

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
