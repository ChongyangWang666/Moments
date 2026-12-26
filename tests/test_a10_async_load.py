"""A10 regression tests: async snapshot loading, distinct hints, write guard while loading, and QImage thumbs."""
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from moments import archive_center as ac_mod, archive_status as astat
from moments.library import Catalog, Control
from tests.sample import still


def _pump(app, predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return predicate()


class TestA10AsyncLoad(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.src = self.root / "src"
        self.dst_x = self.root / "dst_x"
        self.dst_y = self.root / "dst_y"
        for p in (self.src, self.dst_x, self.dst_y):
            p.mkdir()
        still(self.src / "p1.JPG", "2024:09:01 10:00:00", index=0)
        self.cat = Catalog(self.root / "db")
        self.cat.add_source(self.src)
        self.cat.scan(Control())
        self.tx = astat.ensure_target(self.cat, self.dst_x)
        self.ty = astat.ensure_target(self.cat, self.dst_y)
        self.ac = ac_mod.ArchiveCenter(self.cat)
        self.addCleanup(self._close_ac)

    def _close_ac(self):
        self.ac.shutdown()
        self.ac.deleteLater()
        self.app.processEvents()

    def test_async_load_disables_writes_and_drops_stale_target_load(self):
        entered_x = threading.Event()
        release_x = threading.Event()
        self.addCleanup(release_x.set)
        orig_load = astat.load_snapshot

        def fake_load(catalog, target_path_or_id, **kwargs):
            tid = target_path_or_id if isinstance(target_path_or_id, int) else astat.get_target(catalog, target_path_or_id)["id"]
            if tid == self.tx["id"]:
                entered_x.set()
                release_x.wait(timeout=3.0)
            return orig_load(catalog, target_path_or_id, **kwargs)

        with mock.patch.object(astat, "load_snapshot", side_effect=fake_load):
            self.ac._reload_targets(select_path=str(self.dst_x))
            self.ac._load_current_snapshot_async()
            self.assertTrue(entered_x.wait(2.0))
            self.assertTrue(self.ac.snapshot_loading)
            self.assertFalse(self.ac.preview_btn.isEnabled())
            self.assertIn("载入上次快照", self.ac.target_state_lbl.text())
            self.assertIn("载入上次快照", self.ac.bottom_summary.text())
            self.assertEqual(self.ac.status_model.rowCount(), 0)

            # Switch to Y while X's snapshot load is still blocked! Y loads immediately.
            idx_y = self.ac.target_box.findData(self.ty["id"])
            self.ac.target_box.setCurrentIndex(idx_y)
            self.ac._on_target_combo()
            self.assertTrue(_pump(self.app, lambda: not self.ac.snapshot_loading))
            self.assertEqual(self.ac.snapshot["target"]["id"], self.ty["id"])
            self.assertEqual(self.ac.status_model.rowCount(), 1)
            self.assertTrue(self.ac.preview_btn.isEnabled())

            # Release stale X load -> must NOT overwrite Y!
            release_x.set()
            self.assertTrue(_pump(self.app, lambda: len(self.ac._retiring_jobs) == 0))
            self.assertEqual(self.ac.snapshot["target"]["id"], self.ty["id"])


if __name__ == "__main__":
    unittest.main()
