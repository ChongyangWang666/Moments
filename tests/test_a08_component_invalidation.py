"""A08 regression tests: component changes immediately invalidate stale verified snapshots."""
import json
import tempfile
import unittest
from pathlib import Path

from moments import archive, archive_status as astat
from moments.library import Catalog, Control
from tests.sample import clip, still


def _status_by_name(snap: dict) -> dict[str, dict]:
    return {Path(r["item"].main.path).name: r for r in snap["rows"]}


class TestA08ComponentInvalidation(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.src = self.root / "src"
        self.dst = self.root / "dst"
        self.src.mkdir()
        self.dst.mkdir()
        self.ctl = Control()

        still(self.src / "IMG_100.JPG", "2024:07:01 10:00:00", index=0)
        still(self.src / "KEEP_OK.JPG", "2024:07:02 10:00:00", index=1)
        self.cat = Catalog(self.root / "db")
        self.cat.add_source(self.src)
        self.cat.scan(self.ctl)
        plan = archive.prepare_for_mode(self.cat, self.dst, self.ctl, mode=archive.MODE_ALL)
        archive.execute(self.cat, plan, self.ctl)
        snap = astat.verify_target(self.cat, self.dst, self.ctl)
        self.assertEqual(snap["counts"][astat.STATUS_VERIFIED], 2)

    def test_add_replace_remove_aae_only_invalidates_affected_item(self):
        # 1) Add AAE next to IMG_100.JPG -> scan MUST immediately flip IMG_100 to review, KEEP_OK stays verified!
        aae = self.src / "IMG_100.AAE"
        aae.write_bytes(b"<plist><v>1</v></plist>")
        self.cat.scan(self.ctl)
        by_name = _status_by_name(astat.load_snapshot(self.cat, self.dst))
        self.assertEqual(by_name["IMG_100.JPG"]["status"], astat.STATUS_REVIEW)
        self.assertEqual(by_name["KEEP_OK.JPG"]["status"], astat.STATUS_VERIFIED)

        # 2) Verify -> IMG_100 becomes partial (missing extra). Complete missing writes ONLY AAE!
        v1 = _status_by_name(astat.verify_target(self.cat, self.dst, self.ctl))
        self.assertEqual(v1["IMG_100.JPG"]["status"], astat.STATUS_PARTIAL)
        self.assertIn("附件", v1["IMG_100.JPG"]["reason"])
        comp = archive.prepare_for_mode(self.cat, self.dst, self.ctl, mode=archive.MODE_COMPLETE_MISSING)
        res = archive.execute(self.cat, comp, self.ctl)
        self.assertEqual(res["written_files"], 1)
        v2 = _status_by_name(astat.verify_target(self.cat, self.dst, self.ctl))
        self.assertEqual(v2["IMG_100.JPG"]["status"], astat.STATUS_VERIFIED)
        self.assertEqual(v2["KEEP_OK.JPG"]["status"], astat.STATUS_VERIFIED)

        # 3) Replace AAE content/size -> scan -> immediately review!
        aae.write_bytes(b"<plist><v>222222</v></plist>")
        self.cat.scan(self.ctl)
        by_name = _status_by_name(astat.load_snapshot(self.cat, self.dst))
        self.assertEqual(by_name["IMG_100.JPG"]["status"], astat.STATUS_REVIEW)
        self.assertEqual(by_name["KEEP_OK.JPG"]["status"], astat.STATUS_VERIFIED)

        # 4) Remove AAE -> re-verify first then remove -> immediately review!
        aae.write_bytes(b"<plist><v>1</v></plist>")
        self.cat.scan(self.ctl)
        astat.verify_target(self.cat, self.dst, self.ctl)
        aae.unlink()
        self.cat.scan(self.ctl)
        by_name = _status_by_name(astat.load_snapshot(self.cat, self.dst))
        self.assertEqual(by_name["IMG_100.JPG"]["status"], astat.STATUS_REVIEW)
        self.assertEqual(by_name["KEEP_OK.JPG"]["status"], astat.STATUS_VERIFIED)

    def test_mov_pair_primary_replace_and_legacy_snapshot_missing_evidence(self):
        # 1) Add MOV and pair manually -> IMG_100 immediately flips to review, KEEP_OK stays verified!
        clip(self.src / "IMG_100.MOV")
        self.cat.scan(self.ctl)
        all_it = self.cat.all_items()
        jpg = next(it for it in all_it if Path(it.main.path).name == "IMG_100.JPG")
        mov = next(it for it in all_it if Path(it.main.path).name == "IMG_100.MOV")
        self.cat.pair(jpg, mov)
        by_name = _status_by_name(astat.load_snapshot(self.cat, self.dst))
        self.assertEqual(by_name["IMG_100.JPG"]["status"], astat.STATUS_REVIEW)
        self.assertEqual(by_name["KEEP_OK.JPG"]["status"], astat.STATUS_VERIFIED)

        # 2) Strip components from KEEP_OK's stored evidence_json (simulate legacy snapshot lacking component evidence).
        trow = astat.get_target(self.cat, self.dst)
        with self.cat.db() as db:
            db.execute(
                "UPDATE archive_target_status SET evidence_json=? WHERE target_id=? AND status='verified'",
                (json.dumps({"file_ids": [next(it for it in all_it if Path(it.main.path).name == "KEEP_OK.JPG").main.id]}), trow["id"]),
            )
        by_name = _status_by_name(astat.load_snapshot(self.cat, self.dst))
        self.assertEqual(by_name["KEEP_OK.JPG"]["status"], astat.STATUS_REVIEW)
        self.assertIn("证据", by_name["KEEP_OK.JPG"]["reason"])

        # 3) Replace IMG_100.JPG primary content after re-verify -> scan -> immediately review!
        self.cat.pair(jpg, reset=True)
        astat.verify_target(self.cat, self.dst, self.ctl)
        still(self.src / "IMG_100.JPG", "2024:07:01 10:00:00", index=5)
        self.cat.scan(self.ctl)
        by_name = _status_by_name(astat.load_snapshot(self.cat, self.dst))
        self.assertEqual(by_name["IMG_100.JPG"]["status"], astat.STATUS_REVIEW)


if __name__ == "__main__":
    unittest.main()
