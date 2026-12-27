"""Regression coverage for archive safety and selection across 0.4.2 upgrades."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from moments import archive as ar, archive_status as status
from moments.library import Catalog, Control
from tests.sample import still


class Release042(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.src, self.dst = root / "src", root / "dst"
        self.src.mkdir()
        self.dst.mkdir()
        self.photo = self.src / "one.JPG"
        still(self.photo)
        self.ctl = Control()
        self.cat = Catalog(root / "index")
        self.sid = self.cat.add_source(self.src)
        self.cat.scan(self.ctl)

    def preview(self, mode=ar.MODE_ALL, **opts):
        return ar.prepare_for_mode(self.cat, self.dst, self.ctl, mode=mode, **opts)

    def execute(self, plan):
        return ar.execute(self.cat, plan, self.ctl)

    def swap(self):
        self.dst.rename(self.dst.with_name("removed"))
        self.dst.mkdir()

    def rewrite(self, path):
        old = path.stat()
        raw = path.read_bytes()
        path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))

    def test_legacy_cursor_needs_new_evidence_without_losing_history(self):
        plan = self.preview()
        result = self.execute(plan)
        self.assertTrue(result["cursor_advanced"])
        with self.cat.db() as db:
            db.execute("UPDATE archive_batches SET options_json='{}'")
        self.cat = Catalog(self.cat.folder)
        self.assertIn("重建", self.preview(ar.MODE_SINCE_LAST).empty_message)
        self.assertTrue(self.execute(self.preview())["cursor_advanced"])
        self.assertTrue(status.scope_cursors_map(self.cat, plan.target_id, [self.sid])[0])
        with self.cat.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM archive_batches").fetchone()[0], 2)

    def test_older_completion_cannot_relink_newer_cursor(self):
        self.execute(self.preview())
        older = self.preview()
        still(self.src / "two.JPG", index=2)
        self.cat.scan(self.ctl)
        recent = self.execute(self.preview())
        self.assertTrue(recent["cursor_advanced"])
        self.assertFalse(self.execute(older)["cursor_advanced"])
        row = status.target_cursor(self.cat, older.target_id, self.sid)
        self.assertEqual(row["batch_id"], recent["batch_id"])

    def test_stop_after_swap_between_copies(self):
        still(self.src / "two.JPG", index=2)
        self.cat.scan(self.ctl)
        plan = self.preview()
        copy = ar._copy_verified

        def swap_after_copy(*args):
            msg = copy(*args)
            self.swap()
            return msg

        with patch.object(ar, "_copy_verified", side_effect=swap_after_copy) as copied:
            result = self.execute(plan)
        self.assertEqual(copied.call_count, 1)
        self.assertTrue(result["failed"])
        self.assertFalse(result["cursor_advanced"])
        self.assertFalse(list(self.dst.iterdir()))

    def test_swap_during_check_invalidates_results(self):
        shutil.copy2(self.photo, self.dst / self.photo.name)
        tid = status.ensure_target(self.cat, self.dst)["id"]
        original = status._default_hash

        def swapped(path, *args, **kwargs):
            digest = original(path, *args, **kwargs)
            if Path(path).parent == self.dst:
                self.swap()
            return digest

        snap = status.verify_target(self.cat, tid, self.ctl, hash_fn=swapped)
        self.assertEqual(snap["counts"]["review"], 1)
        self.assertEqual(status.load_snapshot(self.cat, tid)["counts"]["verified"], 0)

    def test_same_metadata_change_after_preview(self):
        plan = self.preview()
        self.rewrite(self.photo)
        result = self.execute(plan)
        self.assertEqual(result["failed"], 1)
        self.assertFalse(result["cursor_advanced"])
        self.assertFalse(list(self.dst.rglob("*.JPG")))

    def test_sidecar_added_after_preview_requires_new_plan(self):
        plans = [self.preview(), self.preview(ar.MODE_MANUAL, selected_items=self.cat.all_items())]
        self.photo.with_suffix(".AAE").write_bytes(b"<plist/>")
        self.cat.scan(self.ctl)
        for plan in plans:
            with self.assertRaisesRegex(ValueError, "组件"):
                self.execute(plan)
        self.assertFalse(list(self.dst.iterdir()))

    def test_rescan_invalidates_verified_same_metadata_rewrite(self):
        tid = self.preview().target_id
        self.execute(self.preview())
        snap = status.verify_target(self.cat, tid, self.ctl)
        self.assertEqual(snap["counts"]["verified"], 1)
        self.rewrite(self.photo)
        self.cat.scan(self.ctl)
        self.assertEqual(status.load_snapshot(self.cat, tid)["counts"]["verified"], 0)

    def test_changed_pending_kept_with_reason(self):
        other = self.src / "undated.JPG"
        still(other, "", index=3)
        still(self.src / "also-undated.JPG", "", index=4)
        self.cat.scan(self.ctl)
        plan = self.preview()
        self.assertFalse(plan.will_advance_cursor)
        result = self.execute(plan)
        self.assertEqual(result["pending"], 2)
        self.rewrite(other)
        self.cat.scan(self.ctl)
        retry = self.preview(ar.MODE_MANUAL, parent_batch_id=result["batch_id"], unknown=True)
        self.assertEqual(len(retry.entries), 2)
        self.assertEqual(sum(bool(e.reason) for e in retry.entries), 1)
        self.assertEqual(self.execute(retry)["copied"], 1)

    def test_ambiguous_retry_does_not_pick_first(self):
        plan = self.preview()
        with patch.object(ar, "_copy_verified", side_effect=OSError("disk")):
            result = self.execute(plan)
        moved = self.photo.rename(self.src / "moved.JPG")
        shutil.copy2(moved, self.src / "second.JPG")
        self.cat.scan(self.ctl)
        retry = self.preview(ar.MODE_RETRY_FAILED, parent_batch_id=result["batch_id"])
        self.assertIn("多个候选", retry.entries[0].reason)
        self.assertFalse(retry.pending)

    def test_failure_does_not_leak_to_other_source(self):
        second = self.src.with_name("other")
        second.mkdir()
        shutil.copy2(self.photo, second / "second.JPG")
        other = self.cat.add_source(second)
        self.cat.scan(self.ctl)
        plan = self.preview(source_id=self.sid)
        with patch.object(ar, "_copy_verified", side_effect=OSError("disk")):
            self.execute(plan)
        self.assertTrue(status.latest_execution_map(self.cat, plan.target_id, self.sid))
        self.assertFalse(status.latest_execution_map(self.cat, plan.target_id, other))

    def test_selected_items_cannot_be_expanded_by_full_flag(self):
        with self.assertRaisesRegex(ValueError, "冲突"):
            self.preview(selected_items=self.cat.all_items(), selection_mode=ar.SCOPE_FULL)
