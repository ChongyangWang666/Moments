"""04-03 tests (T5/T6): three-layer history, immediate component persistence, crash recovery."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from moments import archive, archive_history as ahist, archive_status as astat
from moments.library import Catalog, Control
from tests.sample import CID, archive_fixture, clip, seed_archive_receipts, still


class TestArchiveHistory(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.cat = Catalog(self.root / "db")
        self.ctl = Control()

    def test_preview_creates_no_batch_and_mixed_batch_sums_six_outcomes(self):
        fx = archive_fixture(self.root)
        self.cat.add_source(fx["src_a"])
        self.cat.add_source(fx["src_b"])
        self.cat.scan(self.ctl)
        seed_archive_receipts(self.cat, fx)

        items = [it for it in self.cat.all_items() if Path(it.main.path).name in (
            "P1_photo.JPG", "P2_live.JPG", "P3_video.MOV", "P4_nodate.JPG"
        )]
        plan = archive.prepare(self.cat, items, fx["dst_x"], self.ctl)
        # Preview must NOT create a copy batch.
        self.assertEqual(ahist.list_batches(self.cat), [])
        astat.verify_target(self.cat, fx["dst_x"], self.ctl)
        self.assertEqual(ahist.list_batches(self.cat), [])

        res = archive.execute(self.cat, plan, self.ctl, entry="archive_center", mode="selected")
        self.assertEqual(res["copied"], 2)
        self.assertEqual(res["existing"], 1)
        self.assertEqual(res["pending"], 1)
        self.assertEqual(res["partial"], 0)
        self.assertEqual(res["failed"], 0)
        self.assertEqual(res["unexecuted"], 0)
        self.assertEqual(res["written_files"], 2)
        self.assertEqual(res["written_bytes"], fx["p2"]["mov_a"].stat().st_size + fx["p3"]["a"].stat().st_size)

        batch = ahist.get_batch(self.cat, res["batch_id"])
        self.assertEqual(batch["entry"], "archive_center")
        self.assertEqual(batch["status"], "partial")
        total6 = sum(batch[f"{k}_count"] for k in ahist.ITEM_OUTCOMES)
        self.assertEqual(total6, batch["planned_count"])
        self.assertEqual(total6, 4)

        # Delete CSV manifest -> DB batch record remains intact and readable.
        Path(res["manifest"]).unlink()
        batch_after = ahist.get_batch(self.cat, res["batch_id"])
        self.assertIsNotNone(batch_after)
        self.assertFalse(batch_after["manifest_exists"])
        self.assertEqual(len(ahist.list_batch_items(self.cat, res["batch_id"])), 4)

        # Immediate re-run writes 0 new files.
        plan2 = archive.prepare(self.cat, self.cat.all_items(), fx["dst_x"], self.ctl)
        p1_p4 = [e for e in plan2.entries if Path(e.item.main.path).name in (
            "P1_photo.JPG", "P2_live.JPG", "P3_video.MOV", "P4_nodate.JPG"
        )]
        self.assertEqual(sum(len([c for c in e.copies if not c.skip]) for e in p1_p4), 0)

    def test_component_failure_persists_success_and_unverified_sha_stays_empty(self):
        src = self.root / "src"
        dst = self.root / "dst"
        src.mkdir()
        dst.mkdir()
        still(src / "live.JPG", cid=CID)
        clip(src / "live.MOV", CID, seconds=1)
        self.cat.add_source(src)
        self.cat.scan(self.ctl)
        plan = archive.prepare(self.cat, self.cat.all_items(), dst, self.ctl)

        real_copy = archive._copy_verified

        def fail_mov(c, ctl, report):
            if c.source.kind == "video":
                raise OSError("磁盘写入失败")
            return real_copy(c, ctl, report)

        with patch.object(archive, "_copy_verified", side_effect=fail_mov):
            res = archive.execute(self.cat, plan, self.ctl, entry="library")

        self.assertEqual(res["failed"], 1)
        self.assertEqual(res["copied"], 0)
        self.assertEqual(res["written_files"], 1)
        files = ahist.list_batch_files(self.cat, res["batch_id"])
        by_role = {f["role"]: f for f in files}
        self.assertEqual(by_role["photo"]["status"], "copied")
        self.assertTrue(by_role["photo"]["dest_sha"])
        self.assertEqual(by_role["video"]["status"], "failed")
        self.assertEqual(by_role["video"]["dest_sha"], "")
        self.assertIn("磁盘写入失败", by_role["video"]["error"])

        # Re-checking target does NOT mutate the frozen historical batch result.
        astat.verify_target(self.cat, dst, self.ctl)
        frozen = ahist.get_batch(self.cat, res["batch_id"])
        self.assertEqual(frozen["failed_count"], 1)
        self.assertEqual(frozen["status"], "failed")

    def test_crash_recovery_marks_running_interrupted_and_detects_existing_written_file(self):
        src = self.root / "src"
        dst = self.root / "dst"
        src.mkdir()
        dst.mkdir()
        p1 = src / "a.JPG"
        p2 = src / "b.JPG"
        still(p1, index=0)
        still(p2, index=1)
        self.cat.add_source(src)
        self.cat.scan(self.ctl)
        items = self.cat.all_items()
        dest1 = dst / "2024" / "10" / "a.JPG"
        dest1.parent.mkdir(parents=True)
        shutil.copy2(p1, dest1)  # Simulated bytes flushed before DB row committed.

        bid = "crash-batch-001"
        item_ids, file_ids = ahist.create_batch(
            self.cat,
            batch_id=bid,
            planned_entries=[
                dict(item_ref=str(items[0].id), item_key="k1", stamp=items[0].stamp,
                     files=[dict(role="photo", source_file_id=items[0].main.id,
                                 source_path=str(p1), dest_path=str(dest1), size=p1.stat().st_size)]),
                dict(item_ref=str(items[1].id), item_key="k2", stamp=items[1].stamp,
                     files=[dict(role="photo", source_file_id=items[1].main.id,
                                 source_path=str(p2), dest_path=str(dst / "2024/10/b.JPG"), size=p2.stat().st_size)]),
            ],
            target_root=str(dst),
        )
        # Simulate crash restart by reopening Catalog.
        reopened = Catalog(self.root / "db")
        batch = ahist.get_batch(reopened, bid)
        self.assertEqual(batch["status"], "interrupted")
        self.assertEqual(batch["unexecuted_count"], 2)
        found, sha, err = ahist.detect_existing_file(p1, dest1, self.ctl)
        self.assertTrue(found)
        self.assertTrue(sha)
        self.assertEqual(err, "")
        self.assertFalse((dst / "2024/10/b.JPG").exists())

    def test_scan_failure_sets_independent_warning_and_legacy_csv_not_retryable(self):
        src = self.root / "src"
        dst = self.root / "dst"
        src.mkdir()
        dst.mkdir()
        still(src / "ok.JPG")
        self.cat.add_source(src)
        self.cat.scan(self.ctl)
        plan = archive.prepare(self.cat, self.cat.all_items(), dst, self.ctl)

        with patch.object(self.cat, "scan", side_effect=OSError("刷新失败模拟")):
            res = archive.execute(self.cat, plan, self.ctl)
        self.assertEqual(res["copied"], 1)
        self.assertEqual(res["failed"], 0)
        self.assertIn("刷新索引失败", res["scan_warning"])
        self.assertIn("刷新索引失败", ahist.get_batch(self.cat, res["batch_id"])["scan_warning"])

        # Legacy CSV without DB batch record is listed as non-retryable.
        legacy = self.cat.folder / "归档记录" / "old-030.csv"
        legacy.write_text("项目编号,源路径\n1,=cmd\n", encoding="utf-8-sig")
        legacies = ahist.list_legacy_manifests(self.cat)
        self.assertEqual(len(legacies), 1)
        self.assertFalse(legacies[0]["can_retry"])

        # Backward compatibility of result_summary with dict missing new keys.
        self.assertIn("未执行 2", archive.result_summary(dict(copied=1, existing=0, partial=0, pending=0, failed=0, unexecuted=2, canceled=True)))
        self.assertIn("已复制 1", archive.result_summary(dict(copied=1, existing=0, partial=0, pending=0, failed=0, canceled=False)))


if __name__ == "__main__":
    unittest.main()
