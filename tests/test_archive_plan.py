"""04-04 tests (T5, T6, T7, T8): incremental cursors, completion, retries, group rename & cross-month."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from moments import archive, archive_history as ahist, archive_status as astat, media
from moments.library import Catalog, Control
from tests.sample import CID, archive_fixture, clip, seed_archive_receipts, still


class TestArchivePlan(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.cat = Catalog(self.root / "db")
        self.ctl = Control()

    def test_t5_p1_to_p4_minimal_delta_and_repeat_zero(self):
        fx = archive_fixture(self.root)
        self.cat.add_source(fx["src_a"])
        self.cat.scan(self.ctl)
        items = [it for it in self.cat.all_items() if Path(it.main.path).name in (
            "P1_photo.JPG", "P2_live.JPG", "P3_video.MOV", "P4_nodate.JPG"
        )]
        plan = archive.prepare(self.cat, items, fx["dst_x"], self.ctl)
        self.assertEqual(len(plan.pending), 2)
        expected_bytes = fx["p2"]["mov_a"].stat().st_size + fx["p3"]["a"].stat().st_size
        self.assertEqual(plan.size, expected_bytes)

        res = archive.execute(self.cat, plan, self.ctl)
        self.assertEqual((res["copied"], res["existing"], res["partial"], res["pending"], res["failed"], res["unexecuted"]),
                         (2, 1, 0, 1, 0, 0))
        self.assertEqual(res["written_bytes"], expected_bytes)

        # Immediately repeat same scope -> 0 new files.
        plan2 = archive.prepare(self.cat, items, fx["dst_x"], self.ctl)
        self.assertEqual(len(plan2.pending), 0)

    def test_t6_retry_failed_live_keeps_still_and_writes_only_mov(self):
        src = self.root / "src"
        dst = self.root / "dst"
        src.mkdir()
        dst.mkdir()
        still(src / "sea.JPG", cid=CID)
        clip(src / "sea.MOV", CID, seconds=1)
        self.cat.add_source(src)
        self.cat.scan(self.ctl)

        plan = archive.prepare_for_mode(self.cat, dst, self.ctl, mode=archive.MODE_ALL)
        real_copy = archive._copy_verified

        def fail_mov(c, ctl, report):
            if c.source.kind == "video":
                raise OSError("空间写入中断")
            return real_copy(c, ctl, report)

        with patch.object(archive, "_copy_verified", side_effect=fail_mov):
            res1 = archive.execute(self.cat, plan, self.ctl)
        self.assertEqual(res1["failed"], 1)
        self.assertEqual(res1["written_files"], 1)

        # Retry failed items strictly from batch 1 -> reuses sea.JPG and writes ONLY sea.MOV.
        retry_plan = archive.prepare_for_mode(
            self.cat, dst, self.ctl, mode=archive.MODE_RETRY_FAILED, parent_batch_id=res1["batch_id"]
        )
        self.assertEqual(retry_plan.parent_batch_id, res1["batch_id"])
        self.assertEqual(len(retry_plan.pending), 1)
        self.assertEqual(retry_plan.pending[0].source.kind, "video")
        res2 = archive.execute(self.cat, retry_plan, self.ctl)
        self.assertEqual(res2["copied"], 1)
        self.assertEqual(res2["written_files"], 1)
        child = ahist.get_batch(self.cat, res2["batch_id"])
        self.assertEqual(child["parent_batch_id"], res1["batch_id"])

    def test_t7_since_last_same_second_tiebreak_duplicate_and_live_mov_completion(self):
        src = self.root / "src"
        dst_a = self.root / "dst_a"
        dst_b = self.root / "dst_b"
        for p in (src, dst_a, dst_b):
            p.mkdir()
        still(src / "init_photo.JPG", "2024:05:01 10:00:00", index=0)
        still(src / "old_live.JPG", "2024:06:01 12:00:00", cid=CID, index=1)
        self.cat.add_source(src)
        self.cat.scan(self.ctl)

        # Before baseline: since_last guides to 预览全部.
        no_base = archive.prepare_for_mode(self.cat, dst_a, self.ctl, mode=archive.MODE_SINCE_LAST)
        self.assertFalse(no_base.has_baseline)
        self.assertTrue(no_base.empty_message.startswith("尚未完成首次全范围归档"))
        self.assertIn("src", no_base.empty_message)

        # Complete full archive allowing partial? No: old_live lacks MOV, so add MOV later;
        # first complete baseline with a clean dated source.
        clean_src = self.root / "clean"
        clean_src.mkdir()
        still(clean_src / "base1.JPG", "2024:01:01 08:00:00", index=2)
        still(clean_src / "base_live.JPG", "2024:02:02 09:00:00", cid="AAAAAAAA-1111-2222-3333-444444444444", index=3)
        cat2 = Catalog(self.root / "db2")
        sid = cat2.add_source(clean_src)
        cat2.scan(self.ctl)
        # First archive base_live partially so it stays out of baseline? Even better:
        # test baseline on clean_src with base1 + complete base_live, then add another partial later or test seq directly.
        live_cid = "BBBBBBBB-1111-2222-3333-444444444444"
        still(clean_src / "old_pair.JPG", "2020:03:03 07:00:00", index=4)
        cat2.scan(self.ctl)
        p_all = archive.prepare_for_mode(cat2, dst_a, self.ctl, mode=archive.MODE_ALL, source_id=sid)
        self.assertFalse(p_all.will_advance_cursor)
        res_all = archive.execute(cat2, p_all, self.ctl)
        # base_live lacks MOV so it's pending -> cursor must NOT advance yet!
        self.assertFalse(res_all["cursor_advanced"])

        # Add base_live's missing MOV now so full baseline completes cleanly.
        clip(clean_src / "base_live.MOV", "AAAAAAAA-1111-2222-3333-444444444444", index=3, seconds=1)
        cat2.scan(self.ctl)
        p_all2 = archive.prepare_for_mode(cat2, dst_a, self.ctl, mode=archive.MODE_ALL, source_id=sid)
        res_all2 = archive.execute(cat2, p_all2, self.ctl)
        self.assertTrue(res_all2["cursor_advanced"])

        # Same-second import: 2 brand-new photos with old EXIF dates + 1 duplicate copy of base1.JPG.
        still(clean_src / "new_old_1.JPG", "2019:01:01 00:00:01", index=5)
        still(clean_src / "new_old_2.JPG", "2018:05:05 00:00:02", index=6)
        shutil.copy2(clean_src / "base1.JPG", clean_src / "base1_dup.JPG")
        cat2.scan(self.ctl)

        inc = archive.prepare_for_mode(cat2, dst_a, self.ctl, mode=archive.MODE_SINCE_LAST, source_id=sid)
        self.assertTrue(inc.has_baseline)
        self.assertEqual({Path(e.item.main.path).name for e in inc.entries}, {"new_old_1.JPG", "new_old_2.JPG"})

        # Partial subset (only 1 of 2 items) must NOT advance cursor!
        one_item = [inc.entries[0].item]
        sub_plan = archive.prepare(cat2, one_item, dst_a, self.ctl, mode=archive.MODE_SINCE_LAST,
                                   source_ids=[sid], cutoff_seq=inc.cutoff_seq, full_scope=False)
        res_sub = archive.execute(cat2, sub_plan, self.ctl)
        self.assertFalse(res_sub["cursor_advanced"])

        # Switching to dst_b has no baseline yet.
        self.assertFalse(archive.prepare_for_mode(cat2, dst_b, self.ctl, mode=archive.MODE_SINCE_LAST, source_id=sid).has_baseline)

        # Full incremental batch completes -> advances cursor; next incremental is empty.
        inc2 = archive.prepare_for_mode(cat2, dst_a, self.ctl, mode=archive.MODE_SINCE_LAST, source_id=sid)
        self.assertEqual(len(inc2.entries), 2)
        res_inc2 = archive.execute(cat2, inc2, self.ctl)
        self.assertTrue(res_inc2["cursor_advanced"])
        # Add an unarchived Live Photo's still only later? Even better, seed an already-archived
        # Live Photo still before baseline, then add its MOV after baseline -> must enter 补齐缺件, NOT 新增!
        live_late_cid = "CCCCCCCC-1111-2222-3333-444444444444"
        still(clean_src / "late_live.JPG", "2021:07:07 10:00:00", cid=live_late_cid, index=7)
        cat2.scan(self.ctl)
        late_it = next(it for it in astat.scope_items(cat2, source_id=sid) if Path(it.main.path).name == "late_live.JPG")
        # Treat the still as standalone until its missing counterpart arrives.
        late_dest_dir = dst_a / "2021" / "07"
        with cat2.db() as db:
            db.execute("UPDATE files SET partner=-1 WHERE id=?", (late_it.main.id,))
        baseline = archive.prepare_for_mode(cat2, dst_a, self.ctl, mode=archive.MODE_ALL, source_id=sid)
        self.assertTrue(archive.execute(cat2, baseline, self.ctl)["cursor_advanced"])
        cat2.pair(next(it for it in cat2.all_items() if it.id == late_it.id), reset=True)
        clip(clean_src / "late_live.MOV", live_late_cid, index=7, seconds=1)
        cat2.scan(self.ctl)
        astat.verify_target(cat2, dst_a, self.ctl, source_id=sid)
        inc_after_mov = archive.prepare_for_mode(cat2, dst_a, self.ctl, mode=archive.MODE_SINCE_LAST, source_id=sid)
        self.assertEqual(inc_after_mov.entries, [])
        comp_plan = archive.prepare_for_mode(cat2, dst_a, self.ctl, mode=archive.MODE_COMPLETE_MISSING, source_id=sid)
        self.assertEqual(len(comp_plan.pending), 1)
        self.assertEqual(comp_plan.pending[0].source.kind, "video")
        self.assertEqual(comp_plan.pending[0].dest.parent, late_dest_dir)
        self.assertEqual(comp_plan.pending[0].dest.stem, "late_live")

        inc3 = archive.prepare_for_mode(cat2, dst_a, self.ctl, mode=archive.MODE_SINCE_LAST, source_id=sid)
        self.assertEqual(inc3.empty_message, "没有新导入的项目")

    def test_t8_group_rename_cross_month_and_mixed_retry_isolation(self):
        src = self.root / "src"
        dst = self.root / "dst"
        src.mkdir()
        dst.mkdir()
        # Live Photo where target already has matching still, but MOV slot is occupied by different bytes!
        still(src / "IMG_1.JPG", "2024:10:01 10:00:00", cid=CID, index=0)
        clip(src / "IMG_1.MOV", CID, index=0, seconds=1)
        # Cross-month clock-adjusted photo already archived in 2024/08.
        cross = src / "cross.JPG"
        still(cross, "2024:08:15 09:00:00", index=1)
        # Undated photo (deferred in mixed batch).
        still(src / "nodate.JPG", "", index=2)
        # Failing photo.
        fail_p = src / "will_fail.JPG"
        still(fail_p, "2024:10:02 10:00:00", index=3)

        self.cat.add_source(src)
        self.cat.scan(self.ctl)
        # Pre-seed IMG_1.JPG (matching) and IMG_1.MOV (different occupied bytes) in dst/2024/10.
        folder = dst / "2024" / "10"
        folder.mkdir(parents=True)
        shutil.copy2(src / "IMG_1.JPG", folder / "IMG_1.JPG")
        occupied = folder / "IMG_1.MOV"
        occupied.write_bytes(b"OCCUPIED-CONTENT")
        occupied_sha = media.digest(occupied)

        # Pre-archive cross.JPG in 2024/08, then adjust its clock to 2024/11.
        cross_item = next(it for it in self.cat.all_items() if Path(it.main.path).name == "cross.JPG")
        archive.execute(self.cat, archive.prepare(self.cat, [cross_item], dst, self.ctl), self.ctl)
        cross_archived = dst / "2024" / "08" / "cross.JPG"
        self.assertTrue(cross_archived.is_file())
        self.cat.adjust([(cross_item, "2024-11-20 12:00:00")])

        items = astat.scope_items(self.cat)
        # Without explicit confirmation, IMG_1 must report 需整组另存 and NOT write.
        p1 = archive.prepare(self.cat, items, dst, self.ctl, allow_group_rename=False)
        e_live = next(e for e in p1.entries if Path(e.item.main.path).name == "IMG_1.JPG")
        self.assertTrue(e_live.needs_group_rename)
        self.assertEqual(e_live.rename_suffix, "_2")
        self.assertIn("需整组另存", e_live.reason)

        e_cross = next(e for e in p1.entries if Path(e.item.main.path).name == "cross.JPG")
        self.assertTrue(e_cross.copies and all(c.skip for c in e_cross.copies))
        self.assertIn("2024/08", e_cross.note)
        self.assertFalse((dst / "2024" / "11" / "cross.JPG").exists())

        # With allow_group_rename=True, whole group saves as IMG_1_2 without modifying occupied MOV.
        p2 = archive.prepare(self.cat, items, dst, self.ctl, allow_group_rename=True)
        e_live2 = next(e for e in p2.entries if Path(e.item.main.path).name == "IMG_1.JPG")
        self.assertEqual({c.dest.stem for c in e_live2.copies}, {"IMG_1_2"})

        real_copy = archive._copy_verified

        def fail_one(c, ctl, report):
            if Path(c.source.path).name == "will_fail.JPG":
                raise OSError("权限不足模拟")
            return real_copy(c, ctl, report)

        with patch.object(archive, "_copy_verified", side_effect=fail_one):
            res = archive.execute(self.cat, p2, self.ctl)
        self.assertEqual(media.digest(occupied), occupied_sha)
        self.assertEqual(res["failed"], 1)
        self.assertEqual(res["pending"], 1)

        # Retry ONLY failed items -> nodate.JPG (pending) MUST NOT be mixed in!
        retry_p = archive.prepare_for_mode(
            self.cat, dst, self.ctl, mode=archive.MODE_RETRY_FAILED, parent_batch_id=res["batch_id"]
        )
        self.assertEqual([Path(e.item.main.path).name for e in retry_p.entries], ["will_fail.JPG"])

        # Insufficient disk space & volume swap after preview must block execution.
        fake_vol = {"serial": "VOL-1111"}
        vfn = lambda path: dict(dev="10", serial=fake_vol["serial"], label="盘", dir_ident="10:1:1")
        fresh_dst = self.root / "fresh_dst"
        fresh_dst.mkdir()
        swap_plan = archive.prepare_for_mode(self.cat, fresh_dst, self.ctl, mode=archive.MODE_ALL, volume_fn=vfn)
        with patch.object(shutil, "disk_usage", return_value=shutil._ntuple_diskusage(100, 99, 1)):
            with self.assertRaisesRegex(OSError, "空间不足"):
                archive.execute(self.cat, swap_plan, self.ctl, volume_fn=vfn)
        fake_vol["serial"] = "VOL-2222"
        with self.assertRaisesRegex(ValueError, "身份已变化"):
            archive.execute(self.cat, swap_plan, self.ctl, volume_fn=vfn)

        # Resume incomplete batch: stop mid-batch, write nothing automatically, resume skips already-copied.
        stop_ctl = Control()
        seen = {"n": 0}
        real_copy_2 = archive._copy_verified

        def stop_on_second(c, ctl, report):
            seen["n"] += 1
            if seen["n"] >= 2:
                stop_ctl.cancel.set()
            return real_copy_2(c, ctl, report)

        fake_vol["serial"] = "VOL-1111"
        res_src = self.root / "resume_src"
        res_dst = self.root / "resume_dst"
        res_src.mkdir()
        res_dst.mkdir()
        still(res_src / "r1.JPG", "2024:03:01 10:00:00", index=10)
        still(res_src / "r2.JPG", "2024:03:02 10:00:00", index=11)
        rcat = Catalog(self.root / "rdb")
        rcat.add_source(res_src)
        rcat.scan(self.ctl)
        rplan = archive.prepare_for_mode(rcat, res_dst, self.ctl, mode=archive.MODE_ALL)
        with patch.object(archive, "_copy_verified", side_effect=stop_on_second):
            rres = archive.execute(rcat, rplan, stop_ctl)
        self.assertTrue(rres["canceled"])
        self.assertEqual(rres["copied"], 1)
        self.assertEqual(rres["unexecuted"], 1)
        resume_p = archive.prepare_for_mode(
            rcat, res_dst, self.ctl, mode=archive.MODE_RESUME_INCOMPLETE, parent_batch_id=rres["batch_id"]
        )
        self.assertEqual(len(resume_p.pending), 1)
        rres2 = archive.execute(rcat, resume_p, self.ctl)
        self.assertEqual(rres2["copied"], 1)
        self.assertEqual(ahist.get_batch(rcat, rres2["batch_id"])["parent_batch_id"], rres["batch_id"])


if __name__ == "__main__":
    unittest.main()
