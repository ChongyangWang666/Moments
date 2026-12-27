"""A04 regression tests: real Qt '预览全部' creates baseline cursor from Archive Center, wall & single source."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from moments import archive, archive_history as ahist, archive_status as astat
from moments.dialogs import ArchiveDialog
from moments.library import Catalog, Control
from moments.window import Window
from tests.sample import still


class TestA04FullBaseline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.ctl = Control()

    def _wait(self, pred, timeout=12):
        end = time.time() + timeout
        while time.time() < end:
            self.app.processEvents()
            if pred():
                return
            time.sleep(0.02)
        self.fail("Timed out")

    def _run_preview_and_confirm(self, trigger_fn, dest_path=None):
        """Drive a real modal ArchiveDialog: wait for preview, assert cursor note, click 确认复制, wait done."""
        outcomes = {}

        def drive():
            dlg = self.app.activeModalWidget()
            if not isinstance(dlg, ArchiveDialog):
                QTimer.singleShot(40, drive)
                return
            if dest_path and not dlg.dest.text():
                dlg.dest.setText(str(dest_path))
                dlg.prepare()
            self._wait(lambda: dlg.job is None and dlg.plan is not None)
            outcomes["will_advance"] = dlg.plan.will_advance_cursor
            outcomes["cursor_note"] = dlg.cursor_note.text()
            self.assertTrue(dlg.start.isEnabled(), dlg.details.text())
            dlg.start.click()
            self._wait(lambda: dlg.job is None and dlg.result_info is not None)
            outcomes["result"] = dict(dlg.result_info)
            dlg.accept()

        QTimer.singleShot(60, drive)
        trigger_fn()
        return outcomes

    def test_archive_center_preview_all_builds_cursor_and_tracks_older_new_photo(self):
        src = self.root / "src"
        dst_x = self.root / "X"
        db_dir = self.root / "db"
        for p in (src, dst_x):
            p.mkdir()
        still(src / "first.JPG", "2024:08:01 10:00:00", index=0)
        cat = Catalog(db_dir)
        sid = cat.add_source(src)
        cat.scan(self.ctl)
        astat.verify_target(cat, dst_x, self.ctl)

        win = Window(cat)
        try:
            win.show()
            self._wait(lambda: not win.startup_refresh and not win.loading and not win.job)
            win.navigate("archive_center")
            ac = win.archive_center
            ac._reload_targets(select_path=str(dst_x))
            ac._load_current_snapshot()
            self.assertEqual(ac.preview_btn.text(), "预览全部")

            out = self._run_preview_and_confirm(ac.preview_btn.click)
            self.assertTrue(out["will_advance"])
            self.assertIn("将更新", out["cursor_note"])
            self.assertTrue(out["result"]["cursor_advanced"])
            self.assertEqual(out["result"]["copied"], 1)
        finally:
            win.close()
            self._wait(lambda: not win.isVisible() and not win.grid.jobs)
            win.deleteLater()
            self.app.processEvents()

        # Reopen Catalog -> since_last must be empty (0 new items).
        cat2 = Catalog(db_dir)
        p_empty = archive.prepare_for_mode(cat2, dst_x, self.ctl, mode=archive.MODE_SINCE_LAST)
        self.assertTrue(p_empty.has_baseline)
        self.assertEqual(p_empty.empty_message, "没有新导入的项目")

        # Import an older-dated photo -> since_last must show exactly 1 item!
        still(src / "older.JPG", "2019:01:02 03:04:05", index=1)
        cat2.scan(self.ctl)
        p_inc = archive.prepare_for_mode(cat2, dst_x, self.ctl, mode=archive.MODE_SINCE_LAST)
        self.assertEqual([Path(e.item.main.path).name for e in p_inc.entries], ["older.JPG"])
        res_inc = archive.execute(cat2, p_inc, self.ctl)
        self.assertTrue(res_inc["cursor_advanced"])

        cat3 = Catalog(db_dir)
        self.assertEqual(
            archive.prepare_for_mode(cat3, dst_x, self.ctl, mode=archive.MODE_SINCE_LAST).empty_message,
            "没有新导入的项目",
        )
        cur = astat.target_cursor(cat3, astat.get_target(cat3, dst_x)["id"], sid)
        self.assertIsNotNone(cur)
        self.assertEqual(cur["batch_id"], res_inc["batch_id"])

    def test_photo_wall_and_single_source_full_scope_create_cursors(self):
        src_a = self.root / "A"
        src_b = self.root / "B"
        dst_y = self.root / "Y"
        for p in (src_a, src_b, dst_y):
            p.mkdir()
        still(src_a / "a1.JPG", "2024:02:01 10:00:00", index=2)
        still(src_b / "b1.JPG", "2024:02:02 10:00:00", index=3)
        cat = Catalog(self.root / "db2")
        sid_a = cat.add_source(src_a)
        sid_b = cat.add_source(src_b)
        cat.scan(self.ctl)

        # Single source B full-scope only establishes cursor for B (NOT A).
        p_b = archive.prepare_for_mode(
            cat, dst_y, self.ctl, mode=archive.MODE_ALL, source_id=sid_b, selection_mode=archive.SCOPE_FULL
        )
        res_b = archive.execute(cat, p_b, self.ctl, source_scope=f"src:{sid_b}")
        self.assertTrue(res_b["cursor_advanced"])
        ty = astat.get_target(cat, dst_y)
        self.assertIsNotNone(astat.target_cursor(cat, ty["id"], sid_b))
        self.assertIsNone(astat.target_cursor(cat, ty["id"], sid_a))

        # Photo wall full archive with no filters/selection establishes cursor for both A and B.
        win = Window(cat)
        try:
            win.show()
            self._wait(lambda: not win.startup_refresh and not win.loading and not win.job)
            out = self._run_preview_and_confirm(win.archive, dest_path=dst_y)
            self.assertTrue(out["will_advance"])
            self.assertTrue(out["result"]["cursor_advanced"])
        finally:
            win.close()
            self._wait(lambda: not win.isVisible() and not win.grid.jobs)
            win.deleteLater()
            self.app.processEvents()

        self.assertIsNotNone(astat.target_cursor(cat, ty["id"], sid_a))
        self.assertIsNotNone(astat.target_cursor(cat, ty["id"], sid_b))


if __name__ == "__main__":
    unittest.main()
