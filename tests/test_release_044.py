"""Viewer palette and layout regressions using a disposable, local catalog."""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QWidget

from moments import style
from moments.library import Catalog, Control
from moments.viewer import Viewer
from tests.sample import still


class TestViewerThemes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(style.theme, self.app, style.CURRENT_THEME)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.cat = Catalog(root / "db")
        photos = root / "photos"
        photos.mkdir()
        still(photos / "a.jpg")
        still(photos / ("b_" + "跨月旅行" * 12 + ".jpg"), stamp="", index=1)
        self.cat.add_source(photos)
        self.cat.scan(Control())
        self.items = sorted(self.cat.all_items(), key=lambda item: item.main.path)
        self.parent = QWidget()

    def viewer(self, theme, width=1504):
        style.theme(self.app, theme)
        view = Viewer(self.parent, self.items, 0, self.cat, {"default_inspector": True})
        view.resize(width, 760)
        view.show()
        self.app.processEvents()
        return view

    def test_dark_viewer_palette_in_every_theme(self):
        for key in style.THEME_ORDER:
            with self.subTest(key=key):
                view = self.viewer(key)
                try:
                    t = style.palette()
                    tools = view.findChild(QFrame, "viewerTools")
                    self.assertEqual(tools.grab().toImage().pixelColor(2, 2).name(), t["viewer_bg"])
                    self.assertEqual(view.picture.backgroundBrush().color().name(), t["viewer_bg"])
                    self.assertEqual(view.info.grab().toImage().pixelColor(2, 2).name(), t["inspector_bg"])
                    self.assertEqual(view.info.width(), 399)
                    hero = view.info.widget().findChild(QLabel, "hero")
                    self.assertEqual(hero.text(), "2024 年 10 月 01 日")
                    self.assertEqual(hero.palette().color(QPalette.WindowText).name(), t["inspector_text"])
                    self.assertEqual(view.title.text(), "a.jpg")
                    self.assertTrue(view.info_button.isChecked())
                finally:
                    view.reject()
                    view.deleteLater()
                    self.app.processEvents()

    def test_compact_viewer_keeps_controls_and_updates_title(self):
        view = self.viewer("slate", 760)
        try:
            view.resize(760, 500)
            self.app.processEvents()
            self.assertEqual(view.info.width(), 282)
            self.assertTrue(view.strip_buttons[1].isVisible())
            view.strip_buttons[1].click()
            self.app.processEvents()
            self.assertEqual(view.index, 1)
            self.assertEqual(view.info.widget().findChild(QLabel, "hero").text(), "日期待确认")
            self.assertIn("…", view.title.text())
            self.assertTrue(view.title.text().endswith(".jpg"))
            self.assertEqual(view.title.toolTip(), self.items[1].main.path)
            view.info_button.click()
            self.assertTrue(view.info.isHidden())
            QTest.keyClick(view, Qt.Key_Left)
            view.info_button.click()
            self.app.processEvents()
            self.assertEqual(view.title.text(), "a.jpg")
            self.assertEqual(view.info.widget().findChild(QLabel, "hero").text(), "2024 年 10 月 01 日")
            view.resize(1800, 850)
            self.app.processEvents()
            self.assertEqual(view.info.width(), 410)
        finally:
            view.reject()
            view.deleteLater()
