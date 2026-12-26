"""A01 regression tests: strict source isolation across verify, preview, execute & UI switching."""
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from moments import archive, archive_history as ahist, archive_status as astat, media
from moments.library import Catalog, Control, normalized
from moments.window import Window
from tests.sample import regression_fixture_041


class TestA01SourceScope(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.cat = Catalog(self.root / "db")
        self.ctl = Control()

    def _wait(self, pred, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            self.app.processEvents()
            if pred():
                return
            time.sleep(0.02)
        self.fail("Timed out waiting for condition")

    def test_unique_photos_ui_source_switch_clears_old_rows_and_isolates_history(self):
        fx = regression_fixture_041(self.root)
        # Keep only A_only.JPG and B_only.JPG for the 2->1 check.
        for p in (fx["same_a"], fx["same_b"], fx["live_a_jpg"], fx["live_a_mov"], fx["live_b_jpg"]):
            p.unlink()
        sid_a = self.cat.add_source(fx["src_a"])
        sid_b = self.cat.add_source(fx["src_b"])
        self.cat.scan(self.ctl)
        astat.verify_target(self.cat, fx["dst_x"], self.ctl, source_id=0)

        win = Window(self.cat)
        try:
            win.show()
            self._wait(lambda: not win.startup_refresh and not win.loading and not win.job)
            win.navigate("archive_center")
            ac = win.archive_center
            ac._reload_targets(select_path=str(fx["dst_x"]))
            ac._load_current_snapshot()
            self.assertEqual(len(ac.status_model.rows), 2)

            # Switch source combo to B -> must immediately drop A and load B's own snapshot (unverified -> review).
            b_idx = ac.source_box.findData(sid_b)
            ac.source_box.setCurrentIndex(b_idx)
            ac._on_source_changed()
            self.assertEqual(len(ac.status_model.rows), 0)  # Immediately cleared while loading async!
            self.assertFalse(ac.preview_btn.isEnabled())
            self._wait(lambda: not ac.snapshot_loading)
            self.assertEqual(len(ac.status_model.rows), 1)
            self.assertEqual(Path(ac.status_model.rows[0]["item"].main.path).name, "B_only.JPG")
            self.assertEqual(ac.status_model.rows[0]["status"], astat.STATUS_REVIEW)
            self.assertIn("尚未核对", ac.status_model.rows[0]["reason"])

            # Verify B only -> 1 unarchived item; prepare & execute strictly writes B_only.JPG.
            ac.start_recheck()
            self._wait(lambda: ac.check_job is None)
            self.assertEqual(ac.snapshot["counts"]["total"], 1)
            self.assertEqual(ac.snapshot["counts"][astat.STATUS_UNARCHIVED], 1)

            plan = archive.prepare_for_mode(
                self.cat, fx["dst_x"], self.ctl, mode=archive.MODE_ALL, source_id=sid_b
            )
            self.assertEqual([Path(c.source.path).name for c in plan.pending], ["B_only.JPG"])
            res = archive.execute(self.cat, plan, self.ctl, entry="archive_center",
                                  mode=archive.MODE_ALL, source_scope=f"src:{sid_b}")
            batch = ahist.get_batch(self.cat, res["batch_id"])
            self.assertEqual(batch["source_scope"], f"src:{sid_b}")
            b_files = ahist.list_batch_files(self.cat, res["batch_id"])
            self.assertEqual([Path(f["source_path"]).name for f in b_files], ["B_only.JPG"])
            self.assertFalse(list(fx["dst_x"].rglob("A_only.JPG")))
        finally:
            win.close()
            self._wait(lambda: not win.grid.jobs)
            win.deleteLater()
            self.app.processEvents()

    def test_same_content_different_name_reads_only_b_never_a(self):
        fx = regression_fixture_041(self.root)
        for p in (fx["a_only"], fx["b_only"], fx["live_a_jpg"], fx["live_a_mov"], fx["live_b_jpg"]):
            p.unlink()
        self.cat.add_source(fx["src_a"])
        sid_b = self.cat.add_source(fx["src_b"])
        self.cat.scan(self.ctl)

        read_paths = []
        real_hash = astat._default_hash

        def spy_hash(path, checkpoint, *, size=None, modified=None, ident=""):
            read_paths.append(normalized(path))
            return real_hash(path, checkpoint, size=size, modified=modified, ident=ident)

        astat.verify_target(self.cat, fx["dst_x"], self.ctl, source_id=sid_b, hash_fn=spy_hash)
        self.assertIn(normalized(fx["same_b"]), read_paths)
        self.assertNotIn(normalized(fx["same_a"]), read_paths)

        # Prepare strictly writes beta_name.JPG from B, not alpha_name.JPG from A.
        plan = archive.prepare_for_mode(self.cat, fx["dst_x"], self.ctl, mode=archive.MODE_ALL, source_id=sid_b)
        self.assertEqual([normalized(c.source.path) for c in plan.pending], [normalized(fx["same_b"])])

    def test_b_offline_with_a_online_reports_review_and_missing_mov_never_borrows_a(self):
        fx = regression_fixture_041(self.root)
        for p in (fx["a_only"], fx["b_only"]):
            p.unlink()
        self.cat.add_source(fx["src_a"])
        sid_b = self.cat.add_source(fx["src_b"])
        self.cat.scan(self.ctl)

        # Seed identical copy of same_b inside X.
        x_same = fx["dst_x"] / "2024" / "04" / "beta_name.JPG"
        x_same.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(fx["same_b"], x_same)

        # Online B: live_041 lacks MOV -> prepare must NOT borrow A's MOV!
        plan_b = archive.prepare_for_mode(self.cat, fx["dst_x"], self.ctl, mode=archive.MODE_ALL, source_id=sid_b)
        live_entry = next(e for e in plan_b.entries if Path(e.item.main.path).name == "live_041.JPG")
        self.assertIn("缺动态片段", live_entry.reason)
        self.assertFalse(live_entry.copies)
        self.assertFalse(any(normalized(c.source.path).startswith(normalized(fx["src_a"])) for e in plan_b.entries for c in e.copies))

        # Disconnect B while A remains online -> X has identical copy, yet B must report 待复核 (来源离线).
        with self.cat.db() as db:
            db.execute("UPDATE sources SET status='离线' WHERE id=?", (sid_b,))
            db.execute("UPDATE files SET available=0 WHERE source=?", (sid_b,))
        res_b = astat.verify_target(self.cat, fx["dst_x"], self.ctl, source_id=sid_b)
        by_name = {Path(r["item"].main.path).name: r for r in res_b["rows"]}
        self.assertEqual(by_name["beta_name.JPG"]["status"], astat.STATUS_REVIEW)
        self.assertIn("离线", by_name["beta_name.JPG"]["reason"])
        self.assertEqual(by_name["live_041.JPG"]["status"], astat.STATUS_REVIEW)

        # Original files must remain byte-for-byte untouched.
        for p, expected in fx["digests"].items():
            if p.exists():
                self.assertEqual(media.digest(p), expected)


if __name__ == "__main__":
    unittest.main()
