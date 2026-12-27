"""A09 regression tests: scoped status counts and non-elided full-path inspection/copy."""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QFontMetrics, QGuiApplication
from PySide6.QtWidgets import QApplication

from moments import archive, archive_center as ac_mod, archive_status as astat
from moments.library import Catalog, Control
from tests.sample import still


class TestA09CountsPaths(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.src = self.root / "很长很长的中文照片来源目录名称" / "二〇二四年秋季旅行备份子目录"
        self.dst = self.root / "很长很长的中文归档目标目录名称" / "独立硬盘备份区"
        self.src.mkdir(parents=True)
        self.dst.mkdir(parents=True)
        self.ctl = Control()

        still(self.src / "alpha_same.JPG", "2024:08:01 10:00:00", index=0)
        still(self.src / "beta_other.JPG", "2024:08:02 10:00:00", index=1)
        still(self.src / "done_one.JPG", "2024:08:03 10:00:00", index=2)
        self.cat = Catalog(self.root / "db")
        self.cat.add_source(self.src)
        self.cat.scan(self.ctl)
        # Archive only done_one.JPG so we have 1 verified and 2 unarchived.
        done_it = next(it for it in self.cat.all_items() if Path(it.main.path).name == "done_one.JPG")
        archive.execute(self.cat, archive.prepare(self.cat, [done_it], self.dst, self.ctl), self.ctl)
        astat.verify_target(self.cat, self.dst, self.ctl)

        self.ac = ac_mod.ArchiveCenter(self.cat)
        self.ac.resize(975, 600)
        self.ac._reload_targets(select_path=str(self.dst))
        self.ac._load_current_snapshot()
        self.addCleanup(self._close_ac)

    def _close_ac(self):
        self.ac.shutdown()
        self.ac.deleteLater()
        self.app.processEvents()

    def test_large_filter_drops_late_results_and_blocks_stale_actions(self):
        from PySide6.QtTest import QTest
        import time

        ac = self.ac
        ac.snapshot["rows"] *= 2000
        ac.search_edit.setText("alpha")
        ac._apply_status_filters(clear_checked=True)
        self.assertIsNotNone(ac.filter_job)
        self.assertFalse(ac.preview_btn.isEnabled())
        ac.search_edit.setText("done_one")
        self.assertFalse(ac.preview_btn.isEnabled())
        ac._apply_status_filters(clear_checked=True)
        deadline = time.monotonic() + 5
        while (ac.filter_job or ac._retiring_jobs) and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertFalse(ac.is_busy())
        self.assertEqual(ac.status_model.rowCount(), 2000)
        self.assertEqual(ac.count_btns[astat.STATUS_VERIFIED].text(), "已校验 2,000")
        self.assertTrue(ac.preview_btn.isEnabled())

    def test_counts_match_search_exec_and_status_filters(self):
        # Full scope: total=3, unarchived=2, verified=1.
        self.assertEqual(self.ac.count_btns[""].text(), "全部 3")
        self.assertEqual(self.ac.count_btns[astat.STATUS_UNARCHIVED].text(), "未归档 2")
        self.assertEqual(self.ac.count_btns[astat.STATUS_VERIFIED].text(), "已校验 1")

        # Click Verified chip -> counts MUST still show total=3, unarchived=2, verified=1!
        self.ac._set_status_filter(astat.STATUS_VERIFIED)
        self.assertEqual(self.ac.status_model.rowCount(), 1)
        self.assertEqual(self.ac.count_btns[""].text(), "全部 3")
        self.assertEqual(self.ac.count_btns[astat.STATUS_UNARCHIVED].text(), "未归档 2")

        # Search "alpha" (1 unarchived match) -> total=1, unarchived=1, verified=0!
        self.ac._set_status_filter("")
        self.ac.search_edit.setText("alpha")
        self.ac._apply_status_filters(clear_checked=False)
        self.assertEqual(self.ac.count_btns[""].text(), "全部 1")
        self.assertEqual(self.ac.count_btns[astat.STATUS_UNARCHIVED].text(), "未归档 1")
        self.assertEqual(self.ac.count_btns[astat.STATUS_VERIFIED].text(), "已校验 0")
        self.assertEqual(self.ac.count_btns[astat.STATUS_PARTIAL].text(), "部分保存 0")
        self.assertEqual(self.ac.count_btns[astat.STATUS_REVIEW].text(), "待复核 0")

        # Search no match -> all zeros!
        self.ac.search_edit.setText("no_such_file_xyz")
        self.ac._apply_status_filters(clear_checked=False)
        for key in ("", astat.STATUS_UNARCHIVED, astat.STATUS_PARTIAL, astat.STATUS_VERIFIED, astat.STATUS_REVIEW):
            self.assertTrue(self.ac.count_btns[key].text().endswith(" 0"))

        # Clear search -> restores 3 / 2 / 1!
        self.ac.search_edit.clear()
        self.ac._apply_status_filters(clear_checked=False)
        self.assertEqual(self.ac.count_btns[""].text(), "全部 3")
        self.assertEqual(self.ac.count_btns[astat.STATUS_UNARCHIVED].text(), "未归档 2")

    def test_long_path_elision_preserves_drive_and_filename_and_copies_raw(self):
        long_path = str(self.src / "alpha_same.JPG")
        fm = QFontMetrics(self.ac.font())
        elided_narrow = ac_mod.format_elided_path(long_path, fm, 180)
        self.assertTrue(elided_narrow.startswith(long_path[:3]))
        self.assertNotEqual(elided_narrow, f"{long_path[:2]}…")
        self.assertTrue(elided_narrow.endswith(".JPG"))
        fit_w = max(180, fm.horizontalAdvance(f"{long_path[:3]}…\\alpha_same.JPG") + 8)
        elided = ac_mod.format_elided_path(long_path, fm, fit_w)
        self.assertIn("alpha_same.JPG", elided)
        self.assertTrue(elided.startswith(long_path[:3]))
        self.assertNotEqual(elided, f"{long_path[:2]}…")

        # Detail table copy MUST write raw full path, NEVER elided text.
        self.ac.reload_batches()
        self.assertGreater(self.ac.batch_model.rowCount(), 0)
        self.ac.batch_table.selectRow(0)
        self.ac._show_batch_detail(self.ac.batch_model.rows[0])
        self.assertGreater(self.ac.detail_model.rowCount(), 0)
        expected_src = self.ac.detail_model.rows[0]["source_path"]
        expected_dst = self.ac.detail_model.rows[0]["dest_path"]
        self.assertIn(expected_src, self.ac.detail_src_full.text())
        self.ac._copy_detail_row_path("source_path")
        self.assertEqual(QGuiApplication.clipboard().text(), expected_src)
        self.ac._copy_detail_row_path("dest_path")
        self.assertEqual(QGuiApplication.clipboard().text(), expected_dst)
        self.assertNotIn("…", QGuiApplication.clipboard().text())


if __name__ == "__main__":
    unittest.main()
