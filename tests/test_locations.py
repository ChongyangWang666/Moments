"""04-01 tests (T2): per-source/per-directory location groups, pairing, and playback status."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from moments import archive, recycle
from moments.inspector import Inspector
from moments.library import Catalog, Control, normalized
from moments.viewer import Viewer
from tests.sample import CID, archive_fixture, clip, still


class TestLocations(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.cat = Catalog(self.root / "db")
        self.ctl = Control()

    def test_t2_p2_scoped_to_b_never_borrows_from_a(self):
        fx = archive_fixture(self.root)
        sid_a = self.cat.add_source(fx["src_a"])
        sid_b = self.cat.add_source(fx["src_b"])
        sid_x = self.cat.register_archive(fx["dst_x"])
        self.cat.scan(self.ctl)
        source_map = {s["id"]: s for s in self.cat.sources(False)}

        p2 = next(it for it in self.cat.all_items() if Path(it.main.path).name == "P2_live.JPG")
        self.assertEqual(p2.kind, "live")
        groups = {g.source_id: g for g in p2.location_groups(source_map)}
        self.assertEqual(set(groups), {sid_a, sid_b, sid_x})
        self.assertEqual(groups[sid_a].status, "组件齐全")
        self.assertEqual(groups[sid_b].status, "缺动态片段、缺关联附件")
        self.assertEqual(groups[sid_x].status, "缺动态片段")
        self.assertTrue(groups[sid_x].is_archive)

        scoped_b = p2.at_source(sid_b)
        self.assertTrue(scoped_b.partial_view)
        self.assertEqual(scoped_b.component_status, "缺动态片段")
        self.assertEqual({f.source for f in scoped_b.parts}, {sid_b})
        self.assertFalse(archive.prepare(self.cat, [scoped_b], fx["dst_y"], self.ctl).pending)
        self.assertEqual(recycle.default_targets(scoped_b), [scoped_b.main])
        with self.assertRaises(ValueError):
            recycle.inspect_removal(self.cat, scoped_b, [p2.parts[1]])

        b_groups = scoped_b.location_groups(source_map)
        self.assertEqual(b_groups[0].source_id, sid_b)
        self.assertFalse(b_groups[0].scoped_out)
        self.assertEqual(b_groups[0].status, "缺动态片段、缺关联附件")
        self.assertTrue(all(g.scoped_out for g in b_groups[1:]))
        self.assertTrue(all(not g.pair_files for g in b_groups[1:]))

    def test_t2_same_disk_split_directories_show_missing_each(self):
        src = self.root / "disk"
        d1 = src / "dir1"
        d2 = src / "dir2"
        d1.mkdir(parents=True)
        d2.mkdir(parents=True)
        still(d1 / "split.JPG", cid=CID, index=1)
        clip(d2 / "split.MOV", CID, index=1, seconds=1)
        sid = self.cat.add_source(src)
        self.cat.scan(self.ctl)
        item, = self.cat.all_items()
        self.assertEqual(item.kind, "live")
        groups = item.location_groups({s["id"]: s for s in self.cat.sources(False)})
        self.assertEqual(len(groups), 2)
        by_dir = {Path(g.parent).name: g for g in groups}
        self.assertEqual(by_dir["dir1"].source_id, sid)
        self.assertEqual(by_dir["dir2"].source_id, sid)
        self.assertEqual(by_dir["dir1"].status, "缺动态片段")
        self.assertEqual(by_dir["dir2"].status, "缺静图")
        self.assertFalse(by_dir["dir1"].pair_files)
        self.assertFalse(by_dir["dir2"].pair_files)

    def test_t2_conflict_ambiguous_manual_pair_decode_error_and_missing_extra(self):
        src = self.root / "mix"
        other = self.root / "other"
        src.mkdir()
        other.mkdir()
        # Same filename, conflicting CIDs
        still(src / "clash.JPG", cid=CID, index=0)
        clip(src / "clash.MOV", CID.replace("B", "E"), index=0, seconds=1)
        # Ambiguous multi-candidate CID (2 distinct photos + 1 video)
        amb_cid = "11111111-2222-3333-4444-555555555555"
        still(src / "amb_a.JPG", cid=amb_cid, index=1)
        still(other / "amb_b.JPG", cid=amb_cid, index=2)
        clip(src / "amb.MOV", amb_cid, index=1, seconds=1)
        # Manual pair with different filenames and no CID
        still(src / "man_p.JPG", index=3)
        clip(src / "man_m.MOV", index=3, seconds=1)
        # Attachment-only missing in second directory
        att_cid = "99999999-8888-7777-6666-555555555555"
        still(src / "att.JPG", cid=att_cid, index=4)
        clip(src / "att.MOV", att_cid, index=4, seconds=1)
        (src / "att.AAE").write_bytes(b"<plist/>")
        shutil.copy2(src / "att.JPG", other / "att.JPG")
        shutil.copy2(src / "att.MOV", other / "att.MOV")
        # File with metadata read error (must show 读取异常, not 缺失)
        err_file = src / "err.JPG"
        still(err_file, index=5)

        self.cat.add_source(src)
        self.cat.add_source(other)
        self.cat.scan(self.ctl)
        with self.cat.db() as db:
            db.execute("UPDATE files SET error='corrupt header' WHERE key=?", (normalized(err_file),))

        items = self.cat.all_items()
        man_p = next(it for it in items if Path(it.main.path).name == "man_p.JPG")
        man_m = next(it for it in items if Path(it.main.path).name == "man_m.MOV")
        self.cat.pair(man_p, man_m)
        items = self.cat.all_items()
        source_map = {s["id"]: s for s in self.cat.sources(False)}

        clash_items = [it for it in items if Path(it.main.path).stem == "clash"]
        self.assertEqual(len(clash_items), 2)
        self.assertTrue(all(it.warning == "实况标识冲突" for it in clash_items))

        amb_items = [it for it in items if it.main.cid == amb_cid.lower()]
        self.assertEqual(len(amb_items), 3)
        self.assertTrue(all(it.warning == "配对待确认" for it in amb_items))
        self.assertTrue(all(g.status == "配对待确认" for it in amb_items for g in it.location_groups(source_map)))

        paired = next(it for it in items if Path(it.main.path).name == "man_p.JPG")
        self.assertEqual(paired.kind, "live")
        self.assertEqual(paired.location_groups(source_map)[0].status, "组件齐全")

        att_item = next(it for it in items if it.main.cid == att_cid.lower())
        att_groups = {Path(g.parent).name: g for g in att_item.location_groups(source_map)}
        self.assertEqual(att_groups["mix"].status, "组件齐全")
        self.assertEqual(att_groups["other"].status, "缺关联附件")

        err_item = next(it for it in items if Path(it.main.path).name == "err.JPG")
        self.assertEqual(err_item.main.health, "读取异常")
        self.assertFalse(err_item.missing)
        self.assertEqual(err_item.location_groups(source_map)[0].status, "读取异常")

    def test_inspector_and_viewer_separate_component_and_playback_status(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        fx = archive_fixture(self.root)
        self.cat.add_source(fx["src_a"])
        sid_b = self.cat.add_source(fx["src_b"])
        self.cat.scan(self.ctl)
        p2 = next(it for it in self.cat.all_items() if Path(it.main.path).name == "P2_live.JPG")

        class _Host:
            def __init__(self):
                self.job = None
                self.loading = None

        from PySide6.QtWidgets import QWidget
        host = QWidget()
        host.job = None
        host.loading = None

        # Scoped Inspector hides delete button on other source (仅供参考)
        insp = Inspector(self.cat, lambda files: None)
        insp.display(p2.at_source(sid_b))
        trash_btns = insp.widget().findChildren(QPushButton, "trash")
        self.assertEqual(len(trash_btns), 1)
        self.assertIn("来源B", trash_btns[0].accessibleName())
        texts = [w.original if hasattr(w, "original") else w.text() for w in insp.widget().findChildren(QLabel)]
        self.assertIn("未检查", texts)
        self.assertTrue(any("仅供参考" in t for t in texts))
        insp.deleteLater()

        # Viewer keeps still image when playback fails and updates playback status cleanly
        viewer = Viewer(host, [p2], 0, self.cat, {"live_preload": False})
        try:
            viewer.show()
            app.processEvents()
            # Simulate valid still loaded
            from PySide6.QtGui import QImage
            viewer.loaded(QImage(64, 64, QImage.Format_RGB32), "")
            self.assertEqual(viewer._playback_info(), ("untested", ""))
            # Simulate playback failure on live photo
            from PySide6.QtCore import QUrl
            viewer.want_video = True
            viewer.player.setSource(QUrl.fromLocalFile(str(p2.parts[1].path)))
            viewer.failed(QMediaPlayer.Error.FormatError, "测试解码器不支持")
            self.assertEqual(viewer._playback_info(), ("failed", "测试解码器不支持"))
            self.assertIs(viewer.stack.currentWidget(), viewer.picture)
            self.assertIn("播放失败", viewer.caption.text())
            self.assertFalse(p2.parts[1].missing)
            v_texts = [w.original if hasattr(w, "original") else w.text() for w in viewer.info.widget().findChildren(QLabel)]
            self.assertIn("播放失败", v_texts)
            self.assertIn("组件齐全", v_texts)
        finally:
            viewer.reject()
            viewer.deleteLater()
            host.deleteLater()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
