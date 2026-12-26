"""B02 regression tests: media type dropdown under photo wall title and archive scope guard."""
import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from moments import archive, archive_status as astat
from moments.dialogs import ArchiveDialog
from moments.library import Catalog, Control
from moments.window import Window
from tests.sample import fixture


class TestB02MediaType(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _wait(self, pred, timeout=10.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if pred():
                return True
            time.sleep(0.01)
        self.app.processEvents()
        return pred()

    def test_dropdown_counts_compose_restore_and_block_archive_cursor(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            src = fixture(root / "photos")
            dst = root / "archive_dst"
            dst.mkdir()
            cat = Catalog(root / "db")
            win = Window(cat)
            try:
                win.show()
                win.add_dirs([src])
                self.assertTrue(self._wait(lambda: not win.job and not win.loading and len(win.items) == 15))
                # 1) Exact menu order and 15 / 13 / 1 / 1 counts (Live Photo = 1, MOV not double-counted).
                self.assertEqual([a.text() for a in win.type_menu.actions()], ["全部类型", "照片", "实况照片", "视频"])
                self.assertIn("15 项", win.count.text())
                win.type_actions["photo"].trigger()
                self.assertEqual(len(win.grid.data), 13)
                self.assertIn("13 项", win.count.text())
                win.type_actions["live"].trigger()
                self.assertEqual(len(win.grid.data), 1)
                self.assertEqual(win.grid.data[0].kind, "live")
                win.type_actions["video"].trigger()
                self.assertEqual(len(win.grid.data), 1)
                self.assertEqual(win.grid.data[0].kind, "video")
                win.type_actions[""].trigger()
                self.assertEqual(len(win.grid.data), 15)

                # 2) Favorite + video keeps sidebar tab='favorite', restoring type restores both items.
                photo_it = next(it for it in win.items if it.kind == "photo")
                video_it = next(it for it in win.items if it.kind == "video")
                cat.annotate([photo_it, video_it], on=True)
                win.navigate("favorite")
                self.assertEqual(len(win.grid.data), 2)
                win.type_actions["video"].trigger()
                self.assertEqual(win.tab, "favorite")
                self.assertEqual([it.id for it in win.grid.data], [video_it.id])

                # 3) Empty result keeps dropdown usable to clear back to all types.
                win.search.setText("definitely_no_match_zzz")
                win.filter()
                self.assertEqual(len(win.grid.data), 0)
                self.assertTrue(win.summary.isVisible())
                win.search.clear()
                win.filter()
                self.assertEqual(len(win.grid.data), 1)

                # 4) Return from Archive Center preserves media_type filter.
                win.navigate("archive_center")
                win.return_to_wall()
                self.assertEqual(win.tab, "favorite")
                self.assertEqual(win.media_type, "video")
                self.assertEqual(len(win.grid.data), 1)

                # 5) Navigating sidebar resets media_type.
                win.navigate("all")
                self.assertEqual(win.media_type, "")
                self.assertEqual(len(win.grid.data), 15)

                # 6) Media type dropdown restriction MUST block full_scope cursor advancement!
                win.type_actions["photo"].trigger()
                (cat.folder / "last-target.txt").write_text(str(dst), encoding="utf8")
                captured = {}

                def inspect_and_cancel():
                    dlg = self.app.activeModalWidget()
                    if isinstance(dlg, ArchiveDialog):
                        captured["full_scope"] = dlg.full_scope
                        captured["selection_mode"] = dlg.selection_mode
                        captured["filter_summary"] = dlg.filter_summary
                        dlg.reject()

                QTimer.singleShot(80, inspect_and_cancel)
                win.archive()
                self.assertFalse(captured["full_scope"])
                self.assertEqual(captured["selection_mode"], archive.SCOPE_FILTERED)
                self.assertIn("type=photo", captured["filter_summary"])
                self.assertFalse(astat.scope_cursors_map(cat, astat.ensure_target(cat, dst)["id"], [1])[0])
            finally:
                win.close()
                self._wait(lambda: not win.grid.jobs)
                win.deleteLater()
                self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
