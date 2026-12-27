"""C01 compatibility tests: upgrading a 0.4.0-schema catalog to 0.4.1 (double-open, rollback, no auto-write)."""
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from contextlib import closing
from pathlib import Path

from moments import archive, archive_history as ahist, archive_status as astat
from moments.library import Catalog, Control
from tests.sample import still


class TestRelease041Upgrade(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.src = self.root / "src"
        self.dst = self.root / "dst"
        self.db_dir = self.root / "db"
        for p in (self.src, self.dst, self.db_dir):
            p.mkdir()
        self.ctl = Control()

    def test_040_schema_double_open_preserves_all_data_and_flags_suspicious_cursor(self):
        p1 = self.src / "keep.JPG"
        still(p1, "2024:09:10 10:00:00", index=0)
        raw_bytes_before = p1.read_bytes()
        # Seed a real catalog, then strip `active` column from archive_targets to simulate a 0.4.0 DB schema.
        cat = Catalog(self.db_dir)
        sid = cat.add_source(self.src)
        cat.scan(self.ctl)
        items = cat.all_items()
        cat.annotate(items, on=True)
        lbl = cat.new_label("album", "升级测试相册")
        cat.annotate(items, lbl, on=True)
        cat.adjust([(items[0], "2024-09-10 11:22:33")])
        with cat.db() as db:
            db.execute("UPDATE files SET gps='31.2304,121.4737' WHERE id=?", (items[0].main.id,))
        plan = archive.prepare_for_mode(cat, self.dst, self.ctl, mode=archive.MODE_ALL, source_id=sid)
        res_ok = archive.execute(cat, plan, self.ctl, source_scope=f"src:{sid}")
        trow = astat.get_target(cat, self.dst)
        # Seed an interrupted batch, a failed batch, a suspicious cursor, and a 0.4.0-style target table without `active`.
        with cat.db() as db:
            db.execute(
                "INSERT INTO archive_batches(batch_id, started_at, entry, mode, source_scope, target_id, target_root, status, failed_count) "
                "VALUES('b_fail_040','2024-09-10 12:00:00','archive_center','all','all',?,?,'failed',1)",
                (trow["id"], str(self.dst)),
            )
            db.execute(
                "INSERT INTO archive_batches(batch_id, started_at, entry, mode, source_scope, target_id, target_root, status, unexecuted_count) "
                "VALUES('b_run_040','2024-09-10 12:05:00','library','all','all',?,?,'running',1)",
                (trow["id"], str(self.dst)),
            )
            db.execute(
                "INSERT OR REPLACE INTO archive_cursors(target_id, source_id, last_import_seq, batch_id, updated_at) "
                "VALUES(?,?,999,'','2024-09-10 12:06:00')",
                (trow["id"], sid),
            )
            # Recreate archive_targets without `active` column (exact 0.4.0 schema).
            db.execute(
                "CREATE TABLE archive_targets_old("
                "id INTEGER PRIMARY KEY, uid TEXT UNIQUE NOT NULL, root TEXT NOT NULL, root_key TEXT UNIQUE NOT NULL, "
                "volume TEXT DEFAULT '', volume_serial TEXT DEFAULT '', dir_ident TEXT DEFAULT '', label TEXT DEFAULT '', "
                "confirmed INTEGER DEFAULT 1, last_checked TEXT DEFAULT '', last_status TEXT DEFAULT '', last_note TEXT DEFAULT '')"
            )
            db.execute(
                "INSERT INTO archive_targets_old SELECT id,uid,root,root_key,volume,volume_serial,dir_ident,label,confirmed,last_checked,last_status,last_note FROM archive_targets"
            )
            db.execute("DROP TABLE archive_targets")
            db.execute("ALTER TABLE archive_targets_old RENAME TO archive_targets")

        dest_files_before = {str(p.relative_to(self.dst)): p.read_bytes() for p in self.dst.rglob("*") if p.is_file()}

        # Double-open upgrade: MUST migrate idempotently, recover running->interrupted, preserve all data, NO auto-writes!
        for _ in range(2):
            reopened = Catalog(self.db_dir)
            re_items = reopened.all_items()
            self.assertEqual(len(re_items), 1)
            self.assertTrue(re_items[0].favorite)
            self.assertIn(lbl, re_items[0].labels)
            self.assertEqual(re_items[0].stamp, "2024-09-10 11:22:33")
            self.assertEqual(re_items[0].main.gps, "31.2304,121.4737")
            self.assertIsNotNone(ahist.get_batch(reopened, res_ok["batch_id"]))
            self.assertIsNotNone(ahist.get_batch(reopened, "b_fail_040"))
            self.assertEqual(ahist.get_batch(reopened, "b_run_040")["status"], "interrupted")
            ok, _, _, unreliable = astat.scope_cursors_map(reopened, trow["id"], [sid])
            self.assertFalse(ok)
            self.assertEqual(unreliable, [sid])
            self.assertEqual(len(astat.list_targets(reopened)), 1)

        # Neither source nor destination files were modified or created automatically.
        self.assertEqual(p1.read_bytes(), raw_bytes_before)
        dest_files_after = {str(p.relative_to(self.dst)): p.read_bytes() for p in self.dst.rglob("*") if p.is_file()}
        self.assertEqual(dest_files_after, dest_files_before)

    def test_failed_migration_rolls_back_without_partial_schema(self):
        db_dir = self.root / "db_rb"
        db_dir.mkdir()
        cat = Catalog(db_dir)
        trow = astat.ensure_target(cat, self.dst)
        with cat.db() as db:
            db.execute("ALTER TABLE archive_targets DROP COLUMN active")

        def fail_after_alter(db):
            self.assertIn("active", {r[1] for r in db.execute("PRAGMA table_info(archive_targets)")})
            raise sqlite3.OperationalError("injected migration failure")

        with patch.object(ahist, "ensure_schema", fail_after_alter):
            with self.assertRaisesRegex(sqlite3.OperationalError, "injected"):
                Catalog(db_dir)
        with closing(sqlite3.connect(cat.path)) as db:
            self.assertNotIn("active", {r[1] for r in db.execute("PRAGMA table_info(archive_targets)")})
        cat = Catalog(db_dir)
        self.assertEqual(astat.get_target(cat, trow["id"])["root"], str(self.dst))


if __name__ == "__main__":
    unittest.main()
