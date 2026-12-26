"""A02 regression tests: retry, resume & pending lock original target/source and validate plan identity."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from moments import archive, archive_history as ahist, archive_status as astat
from moments.dialogs import ArchiveDialog
from moments.library import Catalog, Control
from tests.sample import still


class TestA02RetryLock(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.src = self.root / "src"
        self.x = self.root / "X"
        self.y = self.root / "Y"
        for p in (self.src, self.x, self.y):
            p.mkdir()
        self.cat = Catalog(self.root / "db")
        self.ctl = Control()

    def _wait(self, pred, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            self.app.processEvents()
            if pred():
                return
            time.sleep(0.02)
        self.fail("Timed out")

    def test_retry_resume_pending_lock_target_and_reject_mismatched_dest(self):
        still(self.src / "ok.JPG", "2024:05:01 10:00:00", index=0)
        still(self.src / "fail.JPG", "2024:05:02 10:00:00", index=1)
        still(self.src / "nodate.JPG", "", index=2)
        sid = self.cat.add_source(self.src)
        self.cat.scan(self.ctl)

        plan = archive.prepare_for_mode(self.cat, self.x, self.ctl, mode=archive.MODE_ALL, source_id=sid)
        real_copy = archive._copy_verified

        def fail_one(c, ctl, report):
            if Path(c.source.path).name == "fail.JPG":
                raise OSError("模拟失败")
            return real_copy(c, ctl, report)

        with patch.object(archive, "_copy_verified", side_effect=fail_one):
            res = archive.execute(
                self.cat, plan, self.ctl, entry="archive_center",
                mode=archive.MODE_ALL, source_scope=f"src:{sid}",
            )
        self.assertEqual((res["copied"], res["failed"], res["pending"]), (1, 1, 1))

        # Engine must refuse retrying to Y.
        with self.assertRaisesRegex(ValueError, "锁定原目标"):
            archive.prepare_for_mode(
                self.cat, self.y, self.ctl, mode=archive.MODE_RETRY_FAILED,
                parent_batch_id=res["batch_id"],
            )

        # UI retry dialog locks target picker, shows mode once, and updates count to 1 项.
        dlg = ArchiveDialog(
            None, self.cat, [], "仅重试失败项", str(self.x),
            mode=archive.MODE_RETRY_FAILED, entry_point="archive_center",
            parent_batch_id=res["batch_id"], source_id=sid,
        )
        try:
            self.assertFalse(dlg.pick.isEnabled())
            dlg.prepare()
            self._wait(lambda: dlg.job is None)
            title_txt = dlg.scope_lbl.text()
            self.assertEqual(title_txt.count("仅重试失败项"), 1)
            self.assertIn("1 项", title_txt)

            # Simulate display path tampered to Y while plan points to X -> must refuse write!
            dlg.dest.blockSignals(True)
            dlg.dest.setText(str(self.y))
            dlg.dest.blockSignals(False)
            with patch("moments.dialogs.warn") as mock_warn:
                dlg.copy()
                self.assertTrue(mock_warn.called)
            self.assertFalse(list(self.y.rglob("*")))
            self.assertFalse(list(self.x.rglob("fail.JPG")))
        finally:
            dlg.deleteLater()
            self.app.processEvents()

        # Also verify execute refuses expected_dest != plan.root directly.
        rp = archive.prepare_for_mode(
            self.cat, self.x, self.ctl, mode=archive.MODE_RETRY_FAILED,
            parent_batch_id=res["batch_id"],
        )
        with self.assertRaisesRegex(ValueError, "不一致"):
            archive.execute(self.cat, rp, self.ctl, expected_dest=str(self.y))
        self.assertFalse(list(self.y.rglob("*")))

        # Offline original target refuses retry.
        moved_x = self.root / "X_off"
        self.x.rename(moved_x)
        with self.assertRaisesRegex(ValueError, "未连接"):
            archive.prepare_for_mode(
                self.cat, self.x, self.ctl, mode=archive.MODE_RETRY_FAILED,
                parent_batch_id=res["batch_id"],
            )
        moved_x.rename(self.x)

        # Normal retry writes ONLY to X, leaves Y empty, preserves parent link & source scope.
        res2 = archive.execute(self.cat, rp, self.ctl)
        self.assertEqual(res2["copied"], 1)
        self.assertTrue(list(self.x.rglob("fail.JPG")))
        self.assertFalse(list(self.y.rglob("*")))
        child = ahist.get_batch(self.cat, res2["batch_id"])
        self.assertEqual(child["parent_batch_id"], res["batch_id"])
        self.assertEqual(child["source_scope"], f"src:{sid}")


if __name__ == "__main__":
    unittest.main()
