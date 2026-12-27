"""B03 regression tests: single floating Import popup card, keyboard nav, no duplicates, and alert badges."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from moments import icloud, smb, style
from moments.library import Catalog
from moments.window import Window


class TestB03ImportMenu(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        for name in ("msyh", "msyhbd"):
            QFontDatabase.addApplicationFont(f"C:/Windows/Fonts/{name}.ttc")
        style.theme(cls.app, "sky")

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cat = Catalog(Path(self._tmp.name) / "db")
        self.win = Window(self.cat)
        self.win.resize(1250, 795)
        self.win.show()
        self.app.processEvents()
        self.addCleanup(self._close)

    def _close(self):
        self.win.close()
        self.win.deleteLater()
        self.app.processEvents()

    def test_outside_click_returns_focus_without_activating_other_control(self):
        self.win.activateWindow()
        QTest.qWait(30)
        QTest.mouseClick(self.win.add_btn, Qt.LeftButton)
        self.assertTrue(self.win.import_popup.isVisible())
        QTest.mouseClick(self.win.nav["recent"][0], Qt.LeftButton)
        self.app.processEvents()
        self.assertFalse(self.win.import_popup.isVisible())
        self.assertTrue(self.win.add_btn.hasFocus())
        self.assertEqual(self.win.tab, "all")

    def test_popup_geometry_exact_copy_keyboard_and_no_side_effects(self):
        # Opening, hovering, and closing must NOT invoke choose / open_transfer / open_icloud.
        with mock.patch.object(self.win, "choose") as m_choose, \
             mock.patch.object(self.win, "open_transfer") as m_tr, \
             mock.patch.object(self.win, "open_icloud") as m_ic:
            self.win.add_btn.click()
            self.app.processEvents()
            pop = self.win.import_popup
            self.assertTrue(pop.isVisible())
            self.assertEqual((pop.x(), pop.y(), pop.width(), pop.height()), (927, 65, 303, 207))
            self.assertEqual(
                [(r.title_lbl.text(), r.sub_lbl.text()) for r in pop.rows],
                [
                    ("本地照片与视频", "选择本地文件夹，原片保留在原处"),
                    ("手机传图", "扫码上传或通过 SMB 共享传入"),
                    ("iCloud 照片", "盘点、分批下载与复查"),
                ],
            )
            # Check exact row geometry inside window coordinates.
            for idx, exp_y in enumerate((73, 137, 201)):
                pt = pop.rows[idx].mapTo(self.win, pop.rows[idx].rect().topLeft())
                self.assertEqual((pt.x(), pt.y(), pop.rows[idx].width(), pop.rows[idx].height()), (935, exp_y, 287, 62))
            # Min window keeps popup right-aligned inside client area.
            self.win.resize(975, 600)
            self.app.processEvents()
            self.assertEqual(pop.x() + pop.width(), 975 - 20)
            # Keyboard Down -> Down -> Enter triggers row 1 (phone) ONCE.
            QTest.keyClick(pop, Qt.Key_Down)
            QTest.keyClick(pop, Qt.Key_Down)
            self.assertEqual(pop._active_idx, 1)
            QTest.keyClick(pop, Qt.Key_Return)
            self.app.processEvents()
            self.assertFalse(pop.isVisible())
            m_tr.assert_called_once()
            m_choose.assert_not_called()
            m_ic.assert_not_called()

            # Esc closes and restores focus to add_btn.
            self.win.add_btn.click()
            self.app.processEvents()
            QTest.keyClick(pop, Qt.Key_Escape)
            self.app.processEvents()
            self.assertFalse(pop.isVisible())

    def test_independent_smb_and_icloud_alert_badges_and_more_menu_clean(self):
        # Both alerts active simultaneously without adding a 4th row.
        with mock.patch.object(smb, "load_session", return_value={"share_name": "tmp"}), \
             mock.patch.object(icloud, "list_batches", return_value=[{"id": 1, "status": "partial"}]):
            self.win.refresh_import_alerts()
            self.assertEqual(len(self.win.import_popup.rows), 3)
            self.assertEqual(self.win.import_popup.rows[1].badge_lbl.text(), "待清理")
            self.assertEqual(self.win.import_popup.rows[2].badge_lbl.text(), "待复查")
            self.assertFalse(self.win.import_dot.isHidden())
            self.assertIn("待清理", self.win.add_btn.toolTip())
            self.assertIn("待复查", self.win.add_btn.toolTip())
        # Resolving SMB leaves only iCloud badge.
        with mock.patch.object(smb, "load_session", return_value=None), \
             mock.patch.object(icloud, "list_batches", return_value=[{"id": 1, "status": "partial"}]):
            self.win.refresh_import_alerts()
            self.assertEqual(self.win.import_popup.rows[1].badge_lbl.text(), "")
            self.assertEqual(self.win.import_popup.rows[2].badge_lbl.text(), "待复查")
        # Resolving both hides dot cleanly.
        with mock.patch.object(smb, "load_session", return_value=None), \
             mock.patch.object(icloud, "list_batches", return_value=[{"id": 1, "status": "done"}]):
            self.win.refresh_import_alerts()
            self.assertTrue(self.win.import_dot.isHidden())

        # Verify "..." menu has NO duplicate iCloud or phone transfer entries.
        from PySide6.QtWidgets import QMenu
        actions_seen = []

        class FakeMenu(QMenu):
            def exec(self_menu, *a, **kw):
                actions_seen.extend(act.text() for act in self_menu.actions())
                return None

        with mock.patch("moments.window.QMenu", FakeMenu):
            self.win.more()
        self.assertTrue(len(actions_seen) > 0)
        for txt in actions_seen:
            self.assertNotIn("iCloud", txt)
            self.assertNotIn("手机传图", txt)


if __name__ == "__main__":
    unittest.main()
