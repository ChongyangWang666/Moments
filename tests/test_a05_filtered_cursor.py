"""A05 regression tests: filtered/selected/shrunk incremental runs must never advance cursor."""
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from moments import archive, archive_status as astat
from moments.dialogs import ArchiveDialog
from moments.library import Catalog, Control
from moments.window import Window
from tests.sample import still


class TestA05FilteredCursor(unittest.TestCase):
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

    def _confirm_dialog(self, trigger_fn):
        box = {}

        def drive():
            dlg = self.app.activeModalWidget()
            if not isinstance(dlg, ArchiveDialog):
                QTimer.singleShot(40, drive)
                return
            self._wait(lambda: dlg.job is None and dlg.plan is not None)
            box["will_advance"] = dlg.plan.will_advance_cursor
            box["cursor_note"] = dlg.cursor_note.text()
            dlg.start.click()
            self._wait(lambda: dlg.job is None and dlg.result_info is not None)
            box["result"] = dict(dlg.result_info)
            dlg.accept()

        QTimer.singleShot(50, drive)
        trigger_fn()
        return box

    def test_since_last_plus_verified_search_checked_and_misflagged_full_never_advance(self):
        src = self.root / "src"
        dst_x = self.root / "X"
        for p in (src, dst_x):
            p.mkdir()
        still(src / "base.JPG", "2024:01:01 10:00:00", index=0)
        cat = Catalog(self.root / "db")
        sid = cat.add_source(src)
        cat.scan(self.ctl)

        # Build baseline cursor via full MODE_ALL.
        p0 = archive.prepare_for_mode(cat, dst_x, self.ctl, mode=archive.MODE_ALL, source_id=sid)
        r0 = archive.execute(cat, p0, self.ctl, source_scope=f"src:{sid}")
        self.assertTrue(r0["cursor_advanced"])
        tx = astat.get_target(cat, dst_x)
        base_cur = astat.target_cursor(cat, tx["id"], sid)

        # Import newdone.jpg (already copied in X) and missed.jpg (NOT in X).
        still(src / "newdone.jpg", "2024:02:01 10:00:00", index=1)
        still(src / "missed.jpg", "2024:02:02 10:00:00", index=2)
        nd_dst = dst_x / "2024" / "02" / "newdone.jpg"
        nd_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / "newdone.jpg", nd_dst)
        cat.scan(self.ctl)
        astat.verify_target(cat, dst_x, self.ctl, source_id=sid)

        # Direct engine test: shrunk list misflagged full_scope=True must NOT advance cursor!
        all_items = astat.scope_items(cat, source_id=sid)
        only_newdone = [it for it in all_items if Path(it.main.path).name == "newdone.jpg"]
        misflagged = archive.prepare(
            cat, only_newdone, dst_x, self.ctl,
            mode=archive.MODE_SINCE_LAST, source_ids=[sid],
            cutoff_seq=astat.current_max_import_seq(cat),
            cursor_seq_at_preview=base_cur["last_import_seq"],
            full_scope=True, selection_mode=archive.SCOPE_FULL,
        )
        res_mis = archive.execute(cat, misflagged, self.ctl, source_scope=f"src:{sid}")
        self.assertFalse(res_mis["cursor_advanced"])
        self.assertEqual(astat.target_cursor(cat, tx["id"], sid)["last_import_seq"], base_cur["last_import_seq"])

        # UI test: 新增 + 已校验 -> executes existing item, must NOT advance cursor, missed.jpg remains!
        win = Window(cat)
        try:
            win.show()
            self._wait(lambda: not win.startup_refresh and not win.loading and not win.job)
            win.navigate("archive_center")
            ac = win.archive_center
            ac._reload_targets(select_path=str(dst_x))
            ac.source_box.setCurrentIndex(ac.source_box.findData(sid))
            ac._on_source_changed()
            self._wait(lambda: not ac.snapshot_loading)
            ac.since_btn.setChecked(True)
            ac._toggle_since_last()
            ac._set_status_filter(astat.STATUS_VERIFIED)
            self.assertEqual(len(ac.status_model.rows), 1)
            self.assertEqual(Path(ac.status_model.rows[0]["item"].main.path).name, "newdone.jpg")
            self.assertEqual(ac.preview_btn.text(), "预览当前结果")

            out = self._confirm_dialog(ac.preview_btn.click)
            self.assertFalse(out["will_advance"])
            self.assertIn("不更新", out["cursor_note"])
            self.assertFalse(out["result"]["cursor_advanced"])
            cur_after = astat.target_cursor(cat, tx["id"], sid)
            self.assertEqual(cur_after["last_import_seq"], base_cur["last_import_seq"])
            self.assertEqual(cur_after["batch_id"], base_cur["batch_id"])
            self.assertFalse(list(dst_x.rglob("missed.jpg")))

            # Clearing status filter keeps missed.jpg in 新增.
            self._wait(lambda: ac.check_job is None)
            ac._set_status_filter("")
            names = {Path(r["item"].main.path).name for r in ac.status_model.rows}
            self.assertEqual(names, {"newdone.jpg", "missed.jpg"})

            # Search filter also blocks advancement.
            ac.search_edit.setText("newdone")
            ac._apply_status_filters(clear_checked=True)
            self._wait(lambda: ac.check_job is None and ac.preview_btn.isEnabled())
            out_s = self._confirm_dialog(ac.preview_btn.click)
            self.assertFalse(out_s["result"]["cursor_advanced"])
            self._wait(lambda: ac.check_job is None)
            ac.search_edit.clear()
            ac._apply_status_filters(clear_checked=True)

            # Manual checkbox selection of ALL visible rows still blocks advancement!
            ac.status_model.checked = {r["item_key"] for r in ac.status_model.rows}
            ac._update_bottom_bar()
            self._wait(lambda: ac.check_job is None and ac.preview_btn.isEnabled())
            out_c = self._confirm_dialog(ac.preview_btn.click)
            self.assertFalse(out_c["result"]["cursor_advanced"])
            self._wait(lambda: ac.check_job is None)
            ac.status_model.checked.clear()
            ac._update_bottom_bar()

            # Now run true full incremental (no status filter, no search, no checkbox) -> advances cursor!
            # Also inject a brand-new arrival *during* execution -> must be left for NEXT incremental.
            arrival = src / "during_exec.jpg"
            real_scan = cat.scan
            injected = {"done": False}

            def scan_and_arrive(ctl, ids=None):
                res = real_scan(ctl, ids)
                if not injected["done"]:
                    injected["done"] = True
                    still(arrival, "2024:02:03 10:00:00", index=3)
                    real_scan(ctl, {sid})
                return res

            self._wait(lambda: ac.check_job is None and ac.preview_btn.isEnabled())
            with patch.object(cat, "scan", side_effect=scan_and_arrive):
                out_full = self._confirm_dialog(ac.preview_btn.click)
            self._wait(lambda: ac.check_job is None)
            self.assertTrue(out_full["will_advance"])
            self.assertTrue(out_full["result"]["cursor_advanced"])
            self.assertTrue(list(dst_x.rglob("missed.jpg")))
        finally:
            win.close()
            self._wait(lambda: not win.grid.jobs)
            win.deleteLater()
            self.app.processEvents()

        # Brand-new file imported during execution remains visible for the NEXT incremental!
        next_inc = archive.prepare_for_mode(cat, dst_x, self.ctl, mode=archive.MODE_SINCE_LAST, source_id=sid)
        self.assertEqual([Path(e.item.main.path).name for e in next_inc.entries], ["during_exec.jpg"])


if __name__ == "__main__":
    unittest.main()
