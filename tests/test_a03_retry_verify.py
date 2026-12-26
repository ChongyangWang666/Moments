"""A03 regression tests: retry must verify original content and never copy replacements."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from moments import archive, archive_history as ahist, media
from moments.library import Catalog, Control
from tests.sample import CID, clip, still


class TestA03RetryVerify(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.src = self.root / "src"
        self.src_b = self.root / "src_b"
        self.dst = self.root / "dst"
        for p in (self.src, self.src_b, self.dst):
            p.mkdir()
        self.cat = Catalog(self.root / "db")
        self.ctl = Control()

    def _fail_batch(self, items, fail_predicate):
        plan = archive.prepare(self.cat, items, self.dst, self.ctl)
        real_copy = archive._copy_verified

        def injector(c, ctl, report):
            if fail_predicate(c):
                raise OSError("模拟写入失败")
            return real_copy(c, ctl, report)

        with patch.object(archive, "_copy_verified", side_effect=injector):
            return archive.execute(self.cat, plan, self.ctl)

    def test_replaced_same_size_same_mtime_and_diff_size_rejected_on_retry(self):
        p_same = self.src / "same_meta.JPG"
        p_diff = self.src / "diff_size.JPG"
        still(p_same, "2024:06:01 10:00:00", index=0)
        still(p_diff, "2024:06:02 10:00:00", index=1)
        orig_same_st = p_same.stat()
        orig_same_len = orig_same_st.st_size
        self.cat.add_source(self.src)
        self.cat.scan(self.ctl)
        res = self._fail_batch(self.cat.all_items(), lambda c: True)
        self.assertEqual(res["failed"], 2)

        # Replace p_same with DIFFERENT bytes of EXACT same length & restored mtime_ns.
        p_same.write_bytes(b"Z" * orig_same_len)
        os.utime(p_same, ns=(orig_same_st.st_atime_ns, orig_same_st.st_mtime_ns))
        # Replace p_diff with different size.
        still(p_diff, "2024:06:02 10:00:00", index=9)
        self.cat.scan(self.ctl)

        retry_plan = archive.prepare_for_mode(
            self.cat, self.dst, self.ctl, mode=archive.MODE_RETRY_FAILED, parent_batch_id=res["batch_id"]
        )
        self.assertEqual(len(retry_plan.entries), 2)
        self.assertEqual(len(retry_plan.pending), 0)
        self.assertTrue(all("源文件已变更" in e.reason for e in retry_plan.entries))
        res2 = archive.execute(self.cat, retry_plan, self.ctl)
        self.assertEqual(res2["copied"], 0)
        self.assertEqual(res2["pending"], 2)
        self.assertFalse(list(self.dst.rglob("*.JPG")))

    def test_rename_primary_copy_switch_and_confirm_time_swap(self):
        orig = self.src / "orig.JPG"
        still(orig, "2024:06:03 10:00:00", index=2)
        orig_sha = media.digest(orig)
        orig_bytes = orig.read_bytes()
        orig_st = orig.stat()
        self.cat.add_source(self.src)
        self.cat.scan(self.ctl)
        res = self._fail_batch(self.cat.all_items(), lambda c: True)

        # Rename original -> retry must find and copy exact original.
        renamed = self.src / "renamed_orig.JPG"
        orig.rename(renamed)
        self.cat.scan(self.ctl)
        rp = archive.prepare_for_mode(
            self.cat, self.dst, self.ctl, mode=archive.MODE_RETRY_FAILED, parent_batch_id=res["batch_id"]
        )
        self.assertEqual(len(rp.pending), 1)
        self.assertEqual(Path(rp.pending[0].source.path).name, "renamed_orig.JPG")

        # Swap bytes (same size + same mtime) AFTER preview, BEFORE confirm -> must block copy!
        renamed.write_bytes(b"Q" * orig_st.st_size)
        os.utime(renamed, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))
        res_swap = archive.execute(self.cat, rp, self.ctl)
        self.assertEqual(res_swap["failed"], 1)
        self.assertEqual(res_swap["copied"], 0)
        self.assertFalse(list(self.dst.rglob("*.JPG")))

        # Put identical copy into source B while source A holds tampered file (unscoped batch).
        copy_b = self.src_b / "alt_copy.JPG"
        copy_b.write_bytes(orig_bytes)
        self.cat.add_source(self.src_b)
        self.cat.scan(self.ctl)
        rp_b = archive.prepare_for_mode(
            self.cat, self.dst, self.ctl, mode=archive.MODE_RETRY_FAILED, parent_batch_id=res["batch_id"]
        )
        self.assertEqual(len(rp_b.pending), 1)
        self.assertEqual(Path(rp_b.pending[0].source.path).name, "alt_copy.JPG")
        res_ok = archive.execute(self.cat, rp_b, self.ctl)
        self.assertEqual(res_ok["copied"], 1)
        copied = list(self.dst.rglob("*.JPG"))
        self.assertEqual(media.digest(copied[0]), orig_sha)

    def test_live_partial_retry_and_legacy_missing_evidence_not_dropped(self):
        still(self.src / "lv.JPG", "2024:06:04 10:00:00", cid=CID, index=3)
        clip(self.src / "lv.MOV", CID, index=3, seconds=1)
        self.cat.add_source(self.src)
        self.cat.scan(self.ctl)
        res = self._fail_batch(self.cat.all_items(), lambda c: c.source.kind == "video")
        still_dst = list(self.dst.rglob("lv.JPG"))[0]
        still_sha = media.digest(still_dst)
        still_mtime = still_dst.stat().st_mtime_ns

        rp = archive.prepare_for_mode(
            self.cat, self.dst, self.ctl, mode=archive.MODE_RETRY_FAILED, parent_batch_id=res["batch_id"]
        )
        self.assertEqual([c.source.kind for c in rp.pending], ["video"])
        res2 = archive.execute(self.cat, rp, self.ctl)
        self.assertEqual(res2["copied"], 1)
        self.assertEqual(media.digest(still_dst), still_sha)
        self.assertEqual(still_dst.stat().st_mtime_ns, still_mtime)

        # Legacy batch lacking component snapshot must remain visibly unresolved, not silently dropped.
        legacy_bid = "legacy-no-ev"
        ahist.create_batch(
            self.cat, batch_id=legacy_bid,
            planned_entries=[dict(item_ref="999", item_key="legacy-k", components_snapshot=[], files=[])],
            target_root=str(self.dst),
        )
        with self.cat.db() as db:
            db.execute("UPDATE archive_batches SET status='failed', failed_count=1 WHERE batch_id=?", (legacy_bid,))
            db.execute("UPDATE archive_batch_items SET result='failed' WHERE batch_id=?", (legacy_bid,))
        lrp = archive.prepare_for_mode(
            self.cat, self.dst, self.ctl, mode=archive.MODE_RETRY_FAILED, parent_batch_id=legacy_bid
        )
        self.assertEqual(len(lrp.entries), 1)
        self.assertEqual(len(lrp.pending), 0)
        self.assertIn("无法确认原文件", lrp.entries[0].reason)


if __name__ == "__main__":
    unittest.main()
