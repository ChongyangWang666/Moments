"""A07 regression tests: check switching, late worker isolation, pause/stop/error/shutdown."""
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from moments import archive, archive_center as ac_mod, archive_status as astat
from moments.library import Catalog, Control, Stopped
from tests.sample import still


def _pump(app, predicate, timeout=5.0):
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return predicate()


class TestA07CheckSwitch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.src_a = self.root / "src_a"
        self.src_b = self.root / "src_b"
        self.dst_x = self.root / "dst_x"
        self.dst_y = self.root / "dst_y"
        for p in (self.src_a, self.src_b, self.dst_x, self.dst_y):
            p.mkdir()
        still(self.src_a / "a1.JPG", "2024:06:01 10:00:00", index=0)
        still(self.src_b / "b1.JPG", "2024:06:02 10:00:00", index=1)
        self.cat = Catalog(self.root / "db")
        self.sid_a = self.cat.add_source(self.src_a)
        self.sid_b = self.cat.add_source(self.src_b)
        self.cat.scan(Control())
        self.tx = astat.ensure_target(self.cat, self.dst_x)
        self.ty = astat.ensure_target(self.cat, self.dst_y)
        self.ac = ac_mod.ArchiveCenter(self.cat)
        self.addCleanup(self._close_ac)

    def _close_ac(self):
        self.ac.shutdown()
        self.ac.deleteLater()
        self.app.processEvents()

    def _select_target(self, tid: int):
        idx = self.ac.target_box.findData(tid)
        self.assertGreaterEqual(idx, 0)
        self.ac.target_box.setCurrentIndex(idx)
        self.ac._on_target_combo()
        self.assertTrue(_pump(self.app, lambda: not self.ac.snapshot_loading))

    def _select_source(self, sid: int):
        idx = self.ac.source_box.findData(sid)
        self.assertGreaterEqual(idx, 0)
        self.ac.source_box.setCurrentIndex(idx)
        self.ac._on_source_changed()
        self.assertTrue(_pump(self.app, lambda: not self.ac.snapshot_loading))

    def test_switch_x_to_y_and_x_to_y_to_x_blocks_stale_ui_and_db(self):
        x1_entered = threading.Event()
        x1_release = threading.Event()
        self.addCleanup(x1_release.set)
        orig_verify = astat.verify_target
        call_count = {"x": 0}
        threads_seen = []

        def fake_verify(catalog, target_path_or_id, control=None, **kwargs):
            tid = target_path_or_id if isinstance(target_path_or_id, int) else astat.get_target(catalog, target_path_or_id)["id"]
            if tid == self.tx["id"]:
                call_count["x"] += 1
                if call_count["x"] == 1:
                    x1_entered.set()
                    x1_release.wait(timeout=3.0)
                    # Even if old X ignored cancel and tried to commit, DB token + guard MUST reject it!
                    return orig_verify(catalog, target_path_or_id, control=Control(), **kwargs)
            return orig_verify(catalog, target_path_or_id, control=control, **kwargs)

        with mock.patch.object(astat, "verify_target", side_effect=fake_verify):
            self.ac._reload_sources()
            self.ac._reload_targets(select_path=str(self.dst_x))
            self.ac.start_recheck()
            self.assertTrue(x1_entered.wait(timeout=2.0))
            t_old = self.ac.check_job
            threads_seen.append(t_old)
            self.assertFalse(self.ac.progress.isHidden())
            self.assertEqual(self.ac.bottom_summary.text(), "计算中…")

            # Switch X -> Y while X is blocked! UI MUST recover immediately without waiting for X.
            self._select_target(self.ty["id"])
            self.assertIsNone(self.ac.check_job)
            self.assertTrue(self.ac.progress.isHidden())
            self.assertTrue(self.ac.pause_btn.isHidden())
            self.assertTrue(self.ac.stop_btn.isHidden())
            self.assertTrue(self.ac.recheck_btn.isEnabled())
            self.assertNotEqual(self.ac.bottom_summary.text(), "计算中…")

            # Y MUST be able to start and finish its own check while X is still blocked!
            self.ac.start_recheck()
            t_y = self.ac.check_job
            threads_seen.append(t_y)
            self.assertIsNotNone(t_y)
            self.assertTrue(_pump(self.app, lambda: self.ac.check_job is None and self.ac.recheck_btn.isEnabled()))
            self.assertTrue(self.ac.preview_btn.isEnabled())
            self.assertEqual(self.ac.snapshot["target"]["id"], self.ty["id"])

            # Switch Y -> X and run NEW X (gen=2) to completion BEFORE releasing old X (gen=1).
            self._select_target(self.tx["id"])
            # Archive a1.JPG and b1.JPG to X first so NEW X sees 2 verified, while old X would have seen UNARCHIVED if it won!
            archive.execute(self.cat, archive.prepare_for_mode(self.cat, self.dst_x, Control(), mode=archive.MODE_ALL), Control())
            self.ac.start_recheck()
            threads_seen.append(self.ac.check_job)
            self.assertTrue(_pump(self.app, lambda: self.ac.check_job is None and self.ac.recheck_btn.isEnabled()))
            new_counts = dict(self.ac.snapshot["counts"])
            self.assertEqual(new_counts[astat.STATUS_VERIFIED], 2)

            # Now release stale X1! Must NOT overwrite new X's verified DB snapshot or UI!
            x1_release.set()
            from shiboken6 import isValid
            self.assertTrue(_pump(
                self.app,
                lambda: len(self.ac._retiring_jobs) == 0 and all((not isValid(t) or not t.isRunning()) for t in threads_seen),
            ))
            self.assertEqual(self.ac.snapshot["counts"][astat.STATUS_VERIFIED], 2)
            reloaded = astat.load_snapshot(self.cat, self.tx["id"])
            self.assertEqual(reloaded["counts"][astat.STATUS_VERIFIED], 2)
            self.assertTrue(self.ac.progress.isHidden())
            self.assertTrue(self.ac.recheck_btn.isEnabled())

    def test_source_switch_pause_stop_error_and_shutdown(self):
        entered = threading.Event()
        release = threading.Event()
        orig_verify = astat.verify_target
        mode = {"kind": "block"}

        def fake_verify(catalog, target_path_or_id, control=None, **kwargs):
            if mode["kind"] == "block":
                entered.set()
                while not release.is_set():
                    if control:
                        control.check()
                    release.wait(0.02)
                return orig_verify(catalog, target_path_or_id, control=control, **kwargs)
            if mode["kind"] == "error":
                raise RuntimeError("模拟核对异常")
            if mode["kind"] == "stop":
                raise Stopped()
            return orig_verify(catalog, target_path_or_id, control=control, **kwargs)

        with mock.patch.object(astat, "verify_target", side_effect=fake_verify):
            self.ac._reload_sources()
            self.ac._reload_targets(select_path=str(self.dst_x))
            # Source A -> pause -> switch to B!
            self._select_source(self.sid_a)
            self.ac.start_recheck()
            self.assertTrue(entered.wait(2.0))
            self.ac.toggle_pause()
            self.assertEqual(self.ac.pause_btn.text(), "继续")
            self._select_source(self.sid_b)
            self.assertIsNone(self.ac.check_job)
            self.assertTrue(self.ac.pause_btn.isHidden())
            self.assertEqual(self.ac.pause_btn.text(), "暂停")
            release.set()
            self.assertTrue(_pump(self.app, lambda: len(self.ac._retiring_jobs) == 0))

            # Explicit error recovers UI controls.
            mode["kind"] = "error"
            with mock.patch.object(ac_mod, "warn") as mock_warn:
                self.ac.start_recheck()
                self.assertTrue(_pump(self.app, lambda: self.ac.check_job is None and self.ac.recheck_btn.isEnabled()))
                mock_warn.assert_called_once()
                self.assertIn("模拟核对异常", self.ac.target_state_lbl.text())
                self.assertTrue(self.ac.progress.isHidden())

            # Explicit stop on same target recovers UI controls and loads snapshot.
            mode["kind"] = "stop"
            self.ac.start_recheck()
            self.assertTrue(_pump(self.app, lambda: self.ac.check_job is None and self.ac.recheck_btn.isEnabled()))
            self.assertIn("已停止", self.ac.target_state_lbl.text())
            self.assertTrue(self.ac.progress.isHidden())

            # Shutdown while blocked exits cleanly without leaving running threads.
            entered.clear()
            release.clear()
            mode["kind"] = "block"
            self.ac.start_recheck()
            self.assertTrue(entered.wait(2.0))
            job = self.ac.check_job
            self.ac.shutdown()
            self.assertFalse(job.isRunning())


if __name__ == "__main__":
    unittest.main()
