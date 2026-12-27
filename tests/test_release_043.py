"""Source identity, deletion boundaries and desktop interactions for 0.4.3."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from moments import archive, archive_status, style
from moments.dialogs import ForgetDialog, SourceDialog
from moments.library import Catalog, Control, Stopped
from moments.settings import SettingsDialog, load_settings
from moments.viewer import Viewer
from tests.sample import still


class TestSourceRemoval(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        style.theme(cls.app, "sky")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cat = Catalog(self.root / "db")
        self.photos = []
        for i in range(3):
            directory = self.root / str(i)
            directory.mkdir()
            photo = directory / f"IMG_{i}.jpg"
            still(photo, index=i)
            self.photos.append(photo)
            self.cat.add_source(directory)
        self.cat.scan(Control())
        with self.cat.db() as db:
            db.execute("UPDATE sources SET status='离线' WHERE id=2")
        self.cat.edit_source(3, enabled=False)

    def test_upgrade_from_previous_schema_and_readd(self):
        cat = self.cat
        rows = cat.sources(False)
        with cat.db() as db:
            db.execute("ALTER TABLE sources DROP COLUMN forgotten")
        cat = Catalog(cat.folder)
        self.assertEqual(rows, cat.sources(False))
        originals = [p.read_bytes() for p in self.photos]
        items = cat.all_items()
        lid = cat.new_label("album", "纪念")
        cat.annotate(items)
        cat.annotate(items, label=lid)
        cat.adjust([(item, "2026-10-02 12:00:00") for item in items])
        cat.forget_sources(rows)
        self.assertFalse(cat.all_items())
        self.assertFalse(Catalog(cat.folder).sources(False))
        with self.assertRaises(ValueError):
            cat.edit_source(1, enabled=True)
        self.assertEqual(1, cat.add_source(self.photos[0].parent))
        cat.scan(Control())
        item, = cat.all_items()
        self.assertTrue(item.favorite)
        self.assertIn(lid, item.labels)
        self.assertEqual(item.stamp, "2026-10-02 12:00:00")
        self.assertEqual([p.read_bytes() for p in self.photos], originals)

    def test_failed_or_cancelled_group_is_atomic(self):
        rows = self.cat.sources(False)
        with self.assertRaises(ValueError):
            self.cat.forget_sources([rows[0], dict(rows[1], root="已重新定位")])
        self.assertEqual(self.cat.sources(False), rows)
        ctl = Control()
        ctl.cancel.set()
        with self.assertRaises(Stopped):
            self.cat.forget_sources(rows, ctl)
        self.assertEqual(self.cat.sources(False), rows)

    def test_archive_history_survives_but_source_cursor_expires(self):
        cat = self.cat
        target = self.root / "archive"
        target.mkdir()
        plan = archive.prepare_for_mode(cat, target, Control(), mode=archive.MODE_ALL, source_id=1)
        result = archive.execute(cat, plan, Control(), source_scope="src:1")
        self.assertTrue(result["cursor_advanced"])
        tid = archive_status.list_targets(cat)[0]["id"]
        self.assertIsNotNone(archive_status.target_cursor(cat, tid, 1))
        rows = cat.sources(False)
        archived, = [r for r in rows if r["archive"]]
        cat.forget_sources([rows[0], archived])
        self.assertEqual(len(cat.sources(False)), 2)
        self.assertTrue(any(f.is_file() for f in target.rglob("*")))
        self.assertIsNone(archive_status.target_cursor(cat, tid, 1))
        self.assertEqual(archive_status.list_targets(cat)[0]["id"], tid)
        with cat.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM archive_batches").fetchone()[0], 1)
        self.assertEqual(cat.register_archive(target), archived["id"])

    def test_source_dialog_row_and_batch_actions(self):
        d = SourceDialog(None, self.cat)
        self.addCleanup(d.close)
        d.show()
        QTest.qWait(25)
        for idx in range(3):
            with patch.object(d, "forget") as forget:
                d.actions[idx].click()
                forget.assert_called_once_with([d.rows[idx]])
        d.checks[0].click()
        d.checks[1].click()
        self.assertEqual(len(d.selected()), 2)
        self.assertTrue(d.batch.isVisible())
        with patch.object(ForgetDialog, "exec", return_value=QDialog.Rejected):
            d.batch.click()
        self.assertEqual(len(self.cat.sources(False)), 3)
        d.all_check.click()
        self.assertEqual(len(d.selected()), 3)
        d.all_check.click()
        self.assertFalse(d.selected())
        d.group.button(2).click()
        self.assertEqual(len(d.rows), 1)
        with patch.object(ForgetDialog, "exec", return_value=QDialog.Accepted):
            d.actions[0].click()
        self.assertTrue(d.dirty)
        self.assertFalse(d.rows)
        self.assertEqual(len(self.cat.sources(False)), 2)

    def test_confirmation_defaults_to_cancel(self):
        dlg = ForgetDialog(None, self.cat.sources(False))
        dlg.show()
        QTest.keyClick(dlg, Qt.Key_Return)
        self.assertFalse(dlg.isVisible())
        self.assertEqual(dlg.result(), QDialog.Rejected)

    def test_help_and_theme_cancel(self):
        dlg = SettingsDialog(None, self.cat.folder, {})
        dlg.show()
        QTest.qWait(30)
        dlg.choose_theme("charcoal")
        QTest.keyClick(dlg, Qt.Key_F1)
        self.assertEqual(dlg.pages.currentIndex(), 2)
        for row, detail, _ in dlg.topics:
            if detail.isHidden():
                row.click()
            self.assertEqual(sum(w.isVisible() for _, w, _ in dlg.topics), 1)
        dlg.reject()
        self.assertEqual(load_settings(self.cat.folder)["theme"], "sky")

    def test_viewer_strip_follows_selection(self):
        self.cat.edit_source(3, enabled=True)
        self.cat.scan(Control())
        parent = QDialog()
        dlg = Viewer(parent, self.cat.all_items(), 0, self.cat)
        try:
            dlg.show()
            dlg.strip_buttons[2].click()
            self.assertEqual(dlg.index, 2)
            dlg.move_by(1)
            self.assertEqual(dlg.index, 0)
        finally:
            dlg.reject()
        self.assertFalse(dlg.thumbs.isRunning())
