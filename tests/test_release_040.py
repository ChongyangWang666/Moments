"""04-06 tests (T10 & remaining T1/T2 edge cases): 0.3.0 double-open upgrade, rollback, GPS & source invariance."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from moments import archive, archive_history as ahist, archive_status as astat, media, settings
from moments.library import Catalog, Control, SCHEMA, normalized
from tests.sample import CID, clip, still

OLD_030_FILES_COLS = """
 id INTEGER PRIMARY KEY, source INTEGER NOT NULL, path TEXT NOT NULL, kind TEXT NOT NULL,
 size INTEGER, modified INTEGER, imported TEXT, taken TEXT, zone TEXT, evidence TEXT,
 cid TEXT, model TEXT, gps TEXT, width INTEGER, height INTEGER, duration REAL,
 error TEXT, sha TEXT DEFAULT '', available INTEGER DEFAULT 1,
 corrected TEXT DEFAULT '', favorite INTEGER DEFAULT 0, partner INTEGER DEFAULT 0,
 key TEXT UNIQUE, seen INTEGER,
 missing INTEGER DEFAULT 0, trashed INTEGER DEFAULT 0, ident TEXT DEFAULT '', camera TEXT DEFAULT ''
"""


class TestRelease040(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.ctl = Control()

    def test_t10_030_catalog_double_open_preserves_all_edits_gps_csv_settings_and_originals(self):
        src = self.root / "originals"
        dst = self.root / "archive_dst"
        db_dir = self.root / "legacy_data"
        log_dir = db_dir / "归档记录"
        for p in (src, dst, db_dir, log_dir):
            p.mkdir(parents=True)

        p1 = src / "gps_photo.JPG"
        p2 = src / "pair_p.JPG"
        m2 = src / "pair_m.MOV"
        still(p1, "2024:06:01 10:00:00", index=0)
        still(p2, "2024:06:02 11:00:00", index=1)
        clip(m2, index=1, seconds=1)

        orig_digests = {p: media.digest(p) for p in (p1, p2, m2)}

        # Build authentic 0.3.0 schema WITHOUT 0.4.0 import_seq column or archive_* tables.
        with closing(sqlite3.connect(db_dir / "library.sqlite3")) as db:
            db.executescript("""
                CREATE TABLE sources(
                 id INTEGER PRIMARY KEY, root TEXT NOT NULL, key TEXT UNIQUE, enabled INTEGER DEFAULT 1,
                 checked TEXT DEFAULT '', status TEXT DEFAULT '未扫描', excluded TEXT DEFAULT '[]',
                 archive INTEGER DEFAULT 0, volume TEXT DEFAULT '');
                CREATE TABLE files(""" + OLD_030_FILES_COLS + """);
                CREATE TABLE labels(id INTEGER PRIMARY KEY, kind TEXT, name TEXT, UNIQUE(kind,name));
                CREATE TABLE memberships(file INTEGER,label INTEGER,PRIMARY KEY(file,label));
                CREATE TABLE adjustments(id INTEGER PRIMARY KEY, changes TEXT NOT NULL);
                CREATE TABLE receipts(file INTEGER, modified INTEGER, dest TEXT, sha TEXT, stamp TEXT,
                 PRIMARY KEY(file,modified,dest));
            """)
            db.execute("INSERT INTO sources(id,root,key) VALUES(1,?,?)", (str(src), normalized(src)))
            for fid, p, kind, taken, gps, fav, corr, partner in (
                (1, p1, "photo", "2024-06-01 10:00:00", "30.24305, 120.14893", 1, "2023-01-02 03:04:05", 0),
                (2, p2, "photo", "2024-06-02 11:00:00", "", 0, "", 3),
                (3, m2, "video", "2024-06-02 11:00:00", "", 0, "", 2),
            ):
                st = p.stat()
                db.execute(
                    """INSERT INTO files(id,source,path,kind,size,modified,imported,taken,gps,favorite,corrected,partner,key,seen)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,1)""",
                    (fid, 1, str(p), kind, st.st_size, st.st_mtime_ns, "2024-06-05 09:00:00",
                     taken, gps, fav, corr, partner, normalized(p)),
                )
            db.execute("INSERT INTO labels VALUES(1,'album','西湖')")
            db.execute("INSERT INTO memberships VALUES(1,1)")
            db.execute("INSERT INTO receipts VALUES(1,?,?,?,?)", (p1.stat().st_mtime_ns, str(dst / "2023/01/gps_photo.JPG"), orig_digests[p1], "20240605-100000"))
            db.commit()

        legacy_csv = log_dir / "20240605-legacy.csv"
        legacy_csv.write_text("项目编号,拍摄时间,源路径\n1,2023-01-02 03:04:05,=test\n", encoding="utf-8-sig")
        settings.save_settings(db_dir, dict(theme="sage", decode="software", volume=42))

        # Open twice to confirm idempotent migration preserves all user state.
        for _ in range(2):
            cat = Catalog(db_dir)
            items = cat.all_items()
            self.assertEqual(len(items), 2)
            gps_it = next(it for it in items if Path(it.main.path).name == "gps_photo.JPG")
            pair_it = next(it for it in items if Path(it.main.path).name == "pair_p.JPG")
            self.assertTrue(gps_it.favorite)
            self.assertEqual(gps_it.labels, {1})
            self.assertEqual(gps_it.stamp, "2023-01-02 03:04:05")
            self.assertEqual(gps_it.main.gps, "30.24305, 120.14893")
            self.assertEqual(pair_it.kind, "live")
            self.assertEqual(settings.load_settings(db_dir)["theme"], "sage")
            self.assertEqual(settings.load_settings(db_dir)["decode"], "software")
            self.assertEqual(settings.load_settings(db_dir)["volume"], 42)
            with cat.db() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0], 1)
                seqs = [r[0] for r in db.execute("SELECT import_seq FROM files ORDER BY id")]
                self.assertEqual(seqs, [1, 2, 3])
            legacies = ahist.list_legacy_manifests(cat)
            self.assertEqual(len(legacies), 1)
            self.assertFalse(legacies[0]["can_retry"])

        # Perform full verify + archive and verify original files' SHA-256 unchanged.
        astat.verify_target(cat, dst, self.ctl)
        plan = archive.prepare_for_mode(cat, dst, self.ctl, mode=archive.MODE_ALL)
        archive.execute(cat, plan, self.ctl, entry="library")
        for p, expected in orig_digests.items():
            self.assertEqual(media.digest(p), expected)

    def test_t10_migration_failure_rolls_back_preserving_old_data(self):
        db_dir = self.root / "rollback_db"
        db_dir.mkdir()
        with closing(sqlite3.connect(db_dir / "library.sqlite3")) as db:
            db.executescript(SCHEMA)
            db.execute("INSERT INTO labels VALUES(1,'album','保留')")
            db.commit()
        with patch.object(ahist, "ensure_schema", side_effect=RuntimeError("磁盘写入失败")):
            with self.assertRaises(RuntimeError):
                Catalog(db_dir)
        # Reopen normally -> original album record must still be intact.
        cat = Catalog(db_dir)
        self.assertEqual(cat.labels(), [(1, "album", "保留")])

    def test_t1_target_split_live_photo_reports_partial(self):
        src = self.root / "src"
        dst = self.root / "dst"
        src.mkdir()
        (dst / "2024/09").mkdir(parents=True)
        (dst / "2024/10").mkdir(parents=True)
        still(src / "s.JPG", "2024:09:01 10:00:00", cid=CID)
        clip(src / "s.MOV", CID, seconds=1)
        (dst / "2024/09/s.JPG").write_bytes((src / "s.JPG").read_bytes())
        (dst / "2024/10/s.MOV").write_bytes((src / "s.MOV").read_bytes())
        cat = Catalog(self.root / "db")
        cat.add_source(src)
        cat.scan(self.ctl)
        res = astat.verify_target(cat, dst, self.ctl)
        self.assertEqual(res["counts"][astat.STATUS_PARTIAL], 1)
        self.assertIn("分散在不同目录", res["rows"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
