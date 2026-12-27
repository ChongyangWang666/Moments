"""04-02 tests (T1, T3, T4): target identity, four-state verification, safety & hard links."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from moments import archive_status as astat
from moments import icloud, media
from moments.library import Catalog, Control, normalized
from tests.sample import archive_fixture, seed_archive_receipts, still


def _unreadable_for(blocked_path, real_hash=astat._default_hash):
    blocked_norm = normalized(blocked_path)

    def _hash(path, checkpoint, *, size=None, modified=None, ident=""):
        if normalized(path) == blocked_norm:
            raise OSError("权限拒绝，文件不可读")
        return real_hash(path, checkpoint, size=size, modified=modified, ident=ident)

    return _hash


class TestArchiveStatus(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.cat = Catalog(self.root / "db")
        self.ctl = Control()

    def _setup_fixture(self):
        fx = archive_fixture(self.root)
        self.cat.add_source(fx["src_a"])
        self.cat.add_source(fx["src_b"])
        self.cat.scan(self.ctl)
        seed_archive_receipts(self.cat, fx)
        return fx

    def test_t1_four_states_on_x_and_y_and_excludes_target_only_and_archive_rescan(self):
        fx = self._setup_fixture()
        # Add a target-only orphan inside X and register X as an archive source.
        orphan = fx["dst_x"] / "2020" / "01" / "only_in_x.JPG"
        orphan.parent.mkdir(parents=True, exist_ok=True)
        still(orphan, "2020:01:01 10:00:00", index=99)
        self.cat.register_archive(fx["dst_x"])
        self.cat.scan(self.ctl)

        res_x = astat.verify_target(
            self.cat, fx["dst_x"], self.ctl, hash_fn=_unreadable_for(fx["p6"]["b"])
        )
        self.assertEqual(res_x["counts"]["total"], 6)
        self.assertEqual(res_x["counts"][astat.STATUS_UNARCHIVED], 2)
        self.assertEqual(res_x["counts"][astat.STATUS_PARTIAL], 1)
        self.assertEqual(res_x["counts"][astat.STATUS_VERIFIED], 1)
        self.assertEqual(res_x["counts"][astat.STATUS_REVIEW], 2)
        # Target-only orphan must be reported separately and not counted in denominator.
        self.assertTrue(any(Path(o["path"]).name == "only_in_x.JPG" for o in res_x["orphans"]))

        by_name = {Path(r["item"].main.path).name: r for r in res_x["rows"]}
        self.assertEqual(by_name["P1_photo.JPG"]["status"], astat.STATUS_VERIFIED)
        self.assertEqual(by_name["P2_live.JPG"]["status"], astat.STATUS_PARTIAL)
        self.assertIn("缺动态片段", by_name["P2_live.JPG"]["reason"])
        self.assertEqual(by_name["P3_video.MOV"]["status"], astat.STATUS_UNARCHIVED)
        self.assertEqual(by_name["P4_nodate.JPG"]["status"], astat.STATUS_UNARCHIVED)
        self.assertEqual(by_name["P5_replaced.JPG"]["status"], astat.STATUS_REVIEW)
        self.assertIn("变化", by_name["P5_replaced.JPG"]["reason"])
        self.assertEqual(by_name["P6_unreadable.JPG"]["status"], astat.STATUS_REVIEW)

        res_y = astat.verify_target(
            self.cat, fx["dst_y"], self.ctl, hash_fn=_unreadable_for(fx["p6"]["b"])
        )
        self.assertEqual(res_y["counts"]["total"], 6)
        self.assertEqual(res_y["counts"][astat.STATUS_UNARCHIVED], 5)
        self.assertEqual(res_y["counts"][astat.STATUS_PARTIAL], 0)
        self.assertEqual(res_y["counts"][astat.STATUS_VERIFIED], 0)
        self.assertEqual(res_y["counts"][astat.STATUS_REVIEW], 1)

    def test_t3_offline_volume_swap_receipt_replacement_and_p1_deleted(self):
        fx = self._setup_fixture()
        vol_state = {"serial": "AAAA1111"}
        fake_vol = lambda path: dict(dev="100", serial=vol_state["serial"], label="家庭硬盘", dir_ident="100:200:300")

        first = astat.verify_target(
            self.cat, fx["dst_x"], self.ctl, volume_fn=fake_vol, hash_fn=_unreadable_for(fx["p6"]["b"])
        )
        checked_at = first["checked_at"]
        self.assertEqual(first["counts"][astat.STATUS_VERIFIED], 1)

        # Disconnect X -> must report offline and preserve historical snapshot + timestamp.
        offline_dir = self.root / "X_disconnected"
        fx["dst_x"].rename(offline_dir)
        off_res = astat.verify_target(self.cat, fx["dst_x"], self.ctl, volume_fn=fake_vol)
        self.assertFalse(off_res["online"])
        self.assertTrue(off_res["is_snapshot"])
        self.assertEqual(off_res["checked_at"], checked_at)
        self.assertEqual(off_res["counts"][astat.STATUS_VERIFIED], 0)
        self.assertEqual(sum(r["previous_status"] == astat.STATUS_VERIFIED for r in off_res["rows"]), 1)
        self.assertEqual(off_res["counts"][astat.STATUS_REVIEW], len(off_res["rows"]))

        # Reconnect same path with a DIFFERENT volume serial -> must block and require re-confirmation.
        offline_dir.rename(fx["dst_x"])
        vol_state["serial"] = "BBBB2222"
        swapped = astat.verify_target(self.cat, fx["dst_x"], self.ctl, volume_fn=fake_vol)
        self.assertTrue(swapped["online"])
        self.assertFalse(swapped["confirmed"])
        self.assertEqual(swapped["counts"][astat.STATUS_REVIEW], 6)

        # Swap original volume back and confirm -> re-check recovers verified state.
        vol_state["serial"] = "AAAA1111"
        astat.confirm_target(self.cat, first["target"]["id"], volume_fn=fake_vol)
        restored = astat.verify_target(
            self.cat, fx["dst_x"], self.ctl, volume_fn=fake_vol, hash_fn=_unreadable_for(fx["p6"]["b"])
        )
        self.assertTrue(restored["confirmed"])
        self.assertEqual(restored["counts"][astat.STATUS_VERIFIED], 1)

        # Move P1's verified target file out of X -> re-check downgrades P1 to 待复核 (not 未归档).
        moved_p1 = self.root / "p1_removed.JPG"
        fx["p1"]["x"].rename(moved_p1)
        after_del = astat.verify_target(
            self.cat, fx["dst_x"], self.ctl, volume_fn=fake_vol, hash_fn=_unreadable_for(fx["p6"]["b"])
        )
        by_name = {Path(r["item"].main.path).name: r for r in after_del["rows"]}
        self.assertEqual(by_name["P1_photo.JPG"]["status"], astat.STATUS_REVIEW)
        self.assertIn("消失", by_name["P1_photo.JPG"]["reason"])
        self.assertEqual(by_name["P5_replaced.JPG"]["status"], astat.STATUS_REVIEW)

    def test_t4_unsafe_targets_hardlink_and_cloud_placeholder_never_opened(self):
        fx = self._setup_fixture()
        # Overlap with source, inside program data, custom iCloud sync directory.
        sync_dir = self.root / "custom_sync"
        sync_dir.mkdir()
        icloud.add_root(self.cat, sync_dir, mode="sync")
        for bad in (fx["src_a"], fx["src_a"] / "sub", self.cat.folder, sync_dir, self.root / "iCloud Photos"):
            res = astat.check_target_safety(self.cat, bad)
            self.assertFalse(res["safe"], f"Expected unsafe: {bad}")

        # Symlink / junction check (simulated via _has_reparse_in_chain if OS forbids creating symlinks unprivileged).
        link_target = self.root / "linked_target"
        link_target.mkdir()
        with patch.object(astat, "_has_reparse_in_chain", return_value="目标路径包含符号链接或跳转"):
            self.assertFalse(astat.check_target_safety(self.cat, link_target)["safe"])

        # Hard link pointing to source file must NOT count as independent verified copy.
        hl_dir = self.root / "hardlink_target"
        hl_dir.mkdir()
        hl_dst = hl_dir / "2024" / "08" / "P1_photo.JPG"
        hl_dst.parent.mkdir(parents=True)
        real_stat = media.local_stat
        try:
            os.link(fx["p1"]["a"], hl_dst)
            hl_stat_fn = real_stat
        except OSError:
            shutil.copy2(fx["p1"]["a"], hl_dst)
            src_st = real_stat(fx["p1"]["a"])
            hl_norm = normalized(hl_dst)

            class _FakeStat:
                def __init__(self, orig, dev, ino):
                    self.st_mode = orig.st_mode
                    self.st_size = orig.st_size
                    self.st_mtime_ns = orig.st_mtime_ns
                    self.st_atime_ns = orig.st_atime_ns
                    self.st_birthtime_ns = getattr(orig, "st_birthtime_ns", 0)
                    self.st_file_attributes = getattr(orig, "st_file_attributes", 0)
                    self.st_dev = dev
                    self.st_ino = ino

            def hl_stat_fn(path):
                st = real_stat(path)
                if normalized(path) == hl_norm:
                    return _FakeStat(st, src_st.st_dev, src_st.st_ino)
                return st

        res_hl = astat.verify_target(
            self.cat, hl_dir, self.ctl, stat_fn=hl_stat_fn, hash_fn=_unreadable_for(fx["p6"]["b"])
        )
        by_name = {Path(r["item"].main.path).name: r for r in res_hl["rows"]}
        self.assertEqual(by_name["P1_photo.JPG"]["status"], astat.STATUS_REVIEW)
        self.assertIn("硬链接", by_name["P1_photo.JPG"]["reason"])

        # Cloud placeholder file must NEVER be opened during verification.
        opened = []
        p3_norm = normalized(fx["p3"]["a"])

        def fake_stat(path):
            if normalized(path) == p3_norm:
                raise OSError("仅云端或未完整下载")
            return real_stat(path)

        def watch_hash(path, checkpoint, *, size=None, modified=None, ident=""):
            opened.append(normalized(path))
            return astat._default_hash(path, checkpoint, size=size, modified=modified, ident=ident)

        res_ph = astat.verify_target(self.cat, fx["dst_y"], self.ctl, stat_fn=fake_stat, hash_fn=watch_hash)
        self.assertNotIn(p3_norm, opened)
        by_name = {Path(r["item"].main.path).name: r for r in res_ph["rows"]}
        self.assertEqual(by_name["P3_video.MOV"]["status"], astat.STATUS_REVIEW)

    def test_interrupted_verification_marks_unchecked_as_review(self):
        fx = self._setup_fixture()
        calls = {"n": 0}
        ctl = Control()

        def stop_after_one(msg, done=0, total=0):
            calls["n"] += 1
            ctl.last = 0
            if calls["n"] >= 1:
                ctl.cancel.set()

        ctl.callback = stop_after_one
        res = astat.verify_target(self.cat, fx["dst_x"], ctl)
        self.assertTrue(res["interrupted"])
        self.assertEqual(res["target"]["last_status"], "interrupted")
        self.assertEqual(res["counts"]["total"], 6)
        self.assertGreaterEqual(res["counts"][astat.STATUS_REVIEW], 1)


if __name__ == "__main__":
    unittest.main()
