"""A06 regression tests: per-source cursors, target replacement isolation, and legacy cursor audit."""
import shutil
import tempfile
import unittest
from pathlib import Path

from moments import archive, archive_history as ahist, archive_status as astat
from moments.library import Catalog, Control
from tests.sample import still


class TestA06CursorIsolation(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.ctl = Control()

    def test_per_source_cursors_merge_without_replaying_b_and_isolate_targets(self):
        src_a = self.root / "A"
        src_b = self.root / "B"
        dst_x = self.root / "X"
        dst_y = self.root / "Y"
        for p in (src_a, src_b, dst_x, dst_y):
            p.mkdir()
        cat = Catalog(self.root / "db")
        sid_a = cat.add_source(src_a)
        sid_b = cat.add_source(src_b)

        # Import A#1 -> full baseline for A->X (cursor A=1).
        still(src_a / "a1.JPG", "2024:01:01 10:00:00", index=0)
        cat.scan(self.ctl)
        res_a1 = archive.execute(
            cat, archive.prepare_for_mode(cat, dst_x, self.ctl, mode=archive.MODE_ALL, source_id=sid_a),
            self.ctl, source_scope=f"src:{sid_a}",
        )
        self.assertTrue(res_a1["cursor_advanced"])

        # Import A#2 (NOT archived yet) and B#3 (archived cleanly -> cursor B=3).
        still(src_a / "a2_new.JPG", "2024:01:02 10:00:00", index=1)
        cat.scan(self.ctl)
        still(src_b / "b3_done.JPG", "2024:01:03 10:00:00", index=2)
        cat.scan(self.ctl)
        res_b3 = archive.execute(
            cat, archive.prepare_for_mode(cat, dst_x, self.ctl, mode=archive.MODE_ALL, source_id=sid_b),
            self.ctl, source_scope=f"src:{sid_b}",
        )
        self.assertTrue(res_b3["cursor_advanced"])

        # Combined since_last across A+B MUST show ONLY A#2, NOT B#3!
        merged = archive.prepare_for_mode(cat, dst_x, self.ctl, mode=archive.MODE_SINCE_LAST, source_id=0)
        self.assertTrue(merged.has_baseline)
        self.assertEqual([Path(e.item.main.path).name for e in merged.entries], ["a2_new.JPG"])

        # Target Y has no baseline for A or B!
        y_inc = archive.prepare_for_mode(cat, dst_y, self.ctl, mode=archive.MODE_SINCE_LAST, source_id=sid_a)
        self.assertFalse(y_inc.has_baseline)
        self.assertIn("A", y_inc.empty_message)

        # Replacing directory X at the same path and confirming creates a FRESH target identity with NO inherited cursor!
        old_tx = astat.get_target(cat, dst_x)
        old_x = self.root / "X_old"
        dst_x.rename(old_x)
        dst_x.mkdir()
        blocked = astat.verify_target(cat, dst_x, self.ctl)
        self.assertFalse(blocked["confirmed"])
        new_tx = astat.confirm_target(cat, old_tx["id"])
        self.assertNotEqual(new_tx["id"], old_tx["id"])
        self.assertNotEqual(new_tx["uid"], old_tx["uid"])
        after_inc = archive.prepare_for_mode(cat, dst_x, self.ctl, mode=archive.MODE_SINCE_LAST)
        self.assertFalse(after_inc.has_baseline)
        # Old identity's historical batch stays intact for inspection!
        self.assertIsNotNone(ahist.get_batch(cat, res_a1["batch_id"]))

        # Same volume & dir briefly disconnected then reconnected keeps SAME target identity & cursor!
        dst_y_off = self.root / "Y_off"
        y_res = archive.execute(
            cat, archive.prepare_for_mode(cat, dst_y, self.ctl, mode=archive.MODE_ALL, source_id=sid_a),
            self.ctl, source_scope=f"src:{sid_a}",
        )
        self.assertTrue(y_res["cursor_advanced"])
        ty_before = astat.get_target(cat, dst_y)
        dst_y.rename(dst_y_off)
        self.assertFalse(astat.verify_target(cat, dst_y, self.ctl)["online"])
        dst_y_off.rename(dst_y)
        ty_after = astat.get_target(cat, dst_y)
        self.assertEqual(ty_after["uid"], ty_before["uid"])
        self.assertTrue(archive.prepare_for_mode(cat, dst_y, self.ctl, mode=archive.MODE_SINCE_LAST, source_id=sid_a).has_baseline)

        # Same drive letter / path with swapped volume serial must pause and isolate after confirm.
        dst_z = self.root / "Z"
        dst_z.mkdir()
        vol_a = lambda _p: {"dev": "D:", "serial": "VOL-1111", "dir_ident": "dir-1", "label": "盘1"}
        vol_b = lambda _p: {"dev": "D:", "serial": "VOL-2222", "dir_ident": "dir-1", "label": "盘2"}
        tz_a = astat.ensure_target(cat, dst_z, volume_fn=vol_a)
        res_z = archive.execute(
            cat,
            archive.prepare_for_mode(cat, dst_z, self.ctl, mode=archive.MODE_ALL, source_id=sid_a, volume_fn=vol_a),
            self.ctl, source_scope=f"src:{sid_a}", volume_fn=vol_a,
        )
        self.assertTrue(res_z["cursor_advanced"])
        swapped = astat.verify_target(cat, dst_z, self.ctl, volume_fn=vol_b)
        self.assertFalse(swapped["confirmed"])
        tz_b = astat.confirm_target(cat, tz_a["id"], volume_fn=vol_b)
        self.assertNotEqual(tz_a["uid"], tz_b["uid"])
        self.assertFalse(archive.prepare_for_mode(cat, dst_z, self.ctl, mode=archive.MODE_SINCE_LAST, volume_fn=vol_b).has_baseline)
        self.assertIsNotNone(ahist.get_batch(cat, res_z["batch_id"]))

    def test_same_second_dup_copy_and_late_mov_go_to_missing_parts(self):
        from tests.sample import clip
        src_a = self.root / "A2"
        src_b = self.root / "B2"
        dst_x = self.root / "X2"
        for p in (src_a, src_b, dst_x):
            p.mkdir()
        cat = Catalog(self.root / "db3")
        sid_a = cat.add_source(src_a)
        sid_b = cat.add_source(src_b)

        # Baseline with a normal photo that will later be paired with a Live Photo MOV.
        live_jpg = src_a / "IMG_100.JPG"
        still(live_jpg, "2024:05:01 12:00:00", index=10)
        base_jpg = src_a / "base.JPG"
        still(base_jpg, "2024:05:01 12:00:00", index=11)
        still(src_b / "b0.JPG", "2024:05:01 12:00:00", index=12)
        cat.scan(self.ctl)
        res = archive.execute(
            cat, archive.prepare_for_mode(cat, dst_x, self.ctl, mode=archive.MODE_ALL),
            self.ctl, source_scope="all",
        )
        self.assertTrue(res["cursor_advanced"])

        # Add duplicate copy of base.JPG into B, late MOV paired to IMG_100.JPG, and two new photos with identical timestamp.
        shutil.copy2(base_jpg, src_b / "base_dup.JPG")
        clip(src_a / "IMG_100.MOV")
        still(src_a / "same_sec_1.JPG", "2024:05:01 12:00:00", index=13)
        cat.scan(self.ctl)
        all_now = cat.all_items()
        jpg_it = next(it for it in all_now if Path(it.main.path).name == "IMG_100.JPG")
        mov_it = next(it for it in all_now if Path(it.main.path).name == "IMG_100.MOV")
        cat.pair(jpg_it, mov_it)
        inc_1 = archive.prepare_for_mode(cat, dst_x, self.ctl, mode=archive.MODE_SINCE_LAST)
        self.assertEqual([Path(e.item.main.path).name for e in inc_1.entries], ["same_sec_1.JPG"])
        # Advance after same_sec_1, then import same_sec_2 with exact same timestamp.
        self.assertTrue(archive.execute(cat, inc_1, self.ctl, source_scope="all")["cursor_advanced"])
        still(src_a / "same_sec_2.JPG", "2024:05:01 12:00:00", index=14)
        cat.scan(self.ctl)
        inc_2 = archive.prepare_for_mode(cat, dst_x, self.ctl, mode=archive.MODE_SINCE_LAST)
        self.assertEqual([Path(e.item.main.path).name for e in inc_2.entries], ["same_sec_2.JPG"])
        # Late MOV must NOT show in since_last, MUST show in missing_parts!
        astat.verify_target(cat, dst_x, self.ctl)
        miss = archive.prepare_for_mode(cat, dst_x, self.ctl, mode=archive.MODE_COMPLETE_MISSING)
        miss_names = {Path(p.path).name for e in miss.entries for p in e.item.parts}
        self.assertIn("IMG_100.MOV", miss_names)
        # Ensure live_jpg itself was referenced cleanly.
        self.assertTrue(live_jpg.exists())

    def test_unreliable_legacy_cursor_is_flagged_without_deleting_history(self):
        src = self.root / "src"
        dst = self.root / "dst"
        src.mkdir()
        dst.mkdir()
        still(src / "p1.JPG", "2024:03:01 10:00:00", index=0)
        cat = Catalog(self.root / "db2")
        sid = cat.add_source(src)
        cat.scan(self.ctl)
        trow = astat.ensure_target(cat, dst)
        # Seed suspicious legacy cursor without valid completed full_scope batch.
        with cat.db() as db:
            db.execute(
                "INSERT INTO archive_cursors(target_id, source_id, last_import_seq, batch_id, updated_at) "
                "VALUES(?,?,99,'','2024-03-01 12:00:00')",
                (trow["id"], sid),
            )
        ok, per_src, missing, unreliable = astat.scope_cursors_map(cat, trow["id"], [sid])
        self.assertFalse(ok)
        self.assertEqual(unreliable, [sid])
        plan = archive.prepare_for_mode(cat, dst, self.ctl, mode=archive.MODE_SINCE_LAST, source_id=sid)
        self.assertFalse(plan.has_baseline)
        self.assertIn("不可靠", plan.empty_message)


if __name__ == "__main__":
    unittest.main()
