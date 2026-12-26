import ctypes
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from moments import archive, icloud, media
from moments.library import Catalog, Control
from tests.sample import CID, clip, still


class TestICloud(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.local_src = self.root / "local_photos"
        self.archive_dst = self.root / "archive_out"
        self.sync_dir = self.root / "fake_sync"
        self.manual_dir = self.root / "manual_batch"
        for d in (self.local_src, self.archive_dst, self.sync_dir, self.manual_dir):
            d.mkdir()
        self.cat = Catalog(self.root / "db")
        self.ctrl = Control()

    def _fake_probe(self, states):
        """Return a probe_fn that overrides cloud attributes by filename without reading content."""
        def probe(path):
            st = os.lstat(path)
            name = Path(path).name
            cfg = states.get(name, {})
            if isinstance(cfg, str):
                cfg = {"cloud_state": cfg}
            return dict(
                size=cfg.get("size", st.st_size),
                modified=st.st_mtime_ns,
                attrs=cfg.get("attrs", 0),
                reparse_tag=cfg.get("reparse_tag", 0),
                on_disk=cfg.get("on_disk", -1),
                pin_state=cfg.get("pin_state", 0),
                cloud_state=cfg.get("cloud_state", "downloaded"),
                error=cfg.get("error", ""),
            )
        return probe

    def test_cf_struct_size_on_windows(self):
        if os.name == "nt":
            self.assertEqual(ctypes.sizeof(icloud._CFPlaceholderStandardInfo), 64)

    def test_classify_placeholder_states(self):
        cloud_tag = 0x9000001A
        # Pure cloud placeholder
        self.assertEqual(
            icloud.classify_placeholder(
                icloud.FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS | icloud.FILE_ATTRIBUTE_REPARSE_POINT,
                cloud_tag, 1000, on_disk=0, pin_state=0,
                cf_state=icloud.CF_PLACEHOLDER_STATE_PLACEHOLDER | icloud.CF_PLACEHOLDER_STATE_PARTIAL,
            ),
            "cloud_only",
        )
        # Pinned but not yet downloaded -> downloading
        self.assertEqual(
            icloud.classify_placeholder(
                icloud.FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS | icloud.FILE_ATTRIBUTE_PINNED | icloud.FILE_ATTRIBUTE_REPARSE_POINT,
                cloud_tag, 1000, on_disk=0, pin_state=icloud.CF_PIN_STATE_PINNED,
                cf_state=icloud.CF_PLACEHOLDER_STATE_PLACEHOLDER | icloud.CF_PLACEHOLDER_STATE_PARTIAL,
            ),
            "downloading",
        )
        # Partially hydrated -> downloading
        self.assertEqual(
            icloud.classify_placeholder(
                icloud.FILE_ATTRIBUTE_REPARSE_POINT,
                cloud_tag, 1000, on_disk=400, pin_state=0,
                cf_state=icloud.CF_PLACEHOLDER_STATE_PLACEHOLDER | icloud.CF_PLACEHOLDER_STATE_PARTIALLY_ON_DISK,
            ),
            "downloading",
        )
        # Hydrated and pinned -> pinned
        self.assertEqual(
            icloud.classify_placeholder(
                icloud.FILE_ATTRIBUTE_PINNED | icloud.FILE_ATTRIBUTE_REPARSE_POINT,
                cloud_tag, 1000, on_disk=1000, pin_state=icloud.CF_PIN_STATE_PINNED,
                cf_state=icloud.CF_PLACEHOLDER_STATE_PLACEHOLDER | icloud.CF_PLACEHOLDER_STATE_IN_SYNC,
            ),
            "pinned",
        )
        # Hydrated placeholder without pin -> downloaded
        self.assertEqual(
            icloud.classify_placeholder(
                icloud.FILE_ATTRIBUTE_REPARSE_POINT,
                cloud_tag, 1000, on_disk=1000, pin_state=0,
                cf_state=icloud.CF_PLACEHOLDER_STATE_PLACEHOLDER | icloud.CF_PLACEHOLDER_STATE_IN_SYNC,
            ),
            "downloaded",
        )
        # Non-cloud reparse point -> unknown (never read blindly)
        self.assertEqual(
            icloud.classify_placeholder(icloud.FILE_ATTRIBUTE_REPARSE_POINT, 0xA000000C, 500),
            "unknown",
        )
        # Plain local file even with smaller on-disk size (NTFS compression) -> downloaded
        self.assertEqual(icloud.classify_placeholder(0, 0, 1000, on_disk=600), "downloaded")

    def test_detect_icloud_dirs_prefers_photos_and_deduplicates(self):
        home = self.root / "user"
        photos = home / "iCloudPhotos" / "Photos"
        photos.mkdir(parents=True)
        alt = self.root / "custom_cloud"
        (alt / "Photos").mkdir(parents=True)
        cands = icloud.detect_icloud_dirs(
            home=home,
            registry_fn=lambda: [(str(home / "iCloudPhotos"), "reg"), (str(alt), "reg")],
        )
        paths = [Path(c["path"]).resolve() for c in cands]
        self.assertEqual(paths, [photos.resolve(), (alt / "Photos").resolve()])
        self.assertTrue(all(c["has_photos_subdir"] for c in cands))

    def test_sync_root_cannot_be_archive_target_and_vice_versa(self):
        still(self.local_src / "a.jpg")
        self.cat.add_source(self.local_src)
        items = self.cat.scan(self.ctrl)
        all_items = self.cat.all_items()
        icloud.add_root(self.cat, self.sync_dir, mode="sync")
        with self.assertRaises(ValueError):
            archive.prepare(self.cat, all_items, self.sync_dir, self.ctrl)
        # Register archive dir, verify sync root registration rejects it
        self.cat.register_archive(self.archive_dst)
        with self.assertRaises(ValueError):
            icloud.add_root(self.cat, self.archive_dst, mode="sync")

    def test_inventory_never_reads_cloud_placeholders_and_compares_three_questions(self):
        # Local copy (verified match against hydrated file)
        local_match = self.local_src / "local_same.jpg"
        still(local_match, stamp="2024:10:01 12:00:00")
        # Local copy that matches cloud-only file by name+size -> suspected
        local_suspect = self.local_src / "20241002_cloud_dup.jpg"
        local_suspect.write_bytes(b"X" * 2048)
        self.cat.add_source(self.local_src)
        self.cat.scan(self.ctrl)

        # Populate iCloud sync folder
        synced_same = self.sync_dir / "synced_same.jpg"
        synced_same.write_bytes(local_match.read_bytes())
        cloud_dup = self.sync_dir / "20241002_cloud_dup.jpg"
        cloud_dup.write_bytes(b"X" * 2048)
        cloud_missing = self.sync_dir / "cloud_only_no_date.jpg"
        cloud_missing.write_bytes(b"M" * 4096)
        cloud_unk = self.sync_dir / "zero_unknown.heic"
        cloud_unk.write_bytes(b"")

        # Also add the sync dir itself as a normal source to confirm we EXCLUDE self copies
        self.cat.add_source(self.sync_dir)
        self.cat.scan(self.ctrl)

        # Archive only synced_same.jpg
        self.cat.register_archive(self.archive_dst)
        arch_file = self.archive_dst / "2024" / "10" / "synced_same.jpg"
        arch_file.parent.mkdir(parents=True)
        arch_file.write_bytes(local_match.read_bytes())
        self.cat.scan(self.ctrl)

        rid = icloud.add_root(self.cat, self.sync_dir, mode="sync")
        probe = self._fake_probe({
            "synced_same.jpg": "pinned",
            "20241002_cloud_dup.jpg": "cloud_only",
            "cloud_only_no_date.jpg": "cloud_only",
            "zero_unknown.heic": {"cloud_state": "unknown", "size": 0, "error": "无法读取属性"},
        })

        orig_digest = media.digest
        orig_meta = media.metadata
        opened = []

        def guard_digest(path, checkpoint=lambda: None):
            opened.append(Path(path))
            if Path(path) not in (synced_same, local_match, arch_file):
                raise AssertionError(f"Must never hash placeholder: {path}")
            return orig_digest(path, checkpoint)

        def guard_meta(path):
            if Path(path).name != "synced_same.jpg":
                raise AssertionError(f"Must never read EXIF from placeholder: {path}")
            return orig_meta(path)

        with mock.patch.object(media, "digest", side_effect=guard_digest), \
             mock.patch.object(media, "metadata", side_effect=guard_meta):
            icloud.inventory(self.cat, self.ctrl, {rid}, archive_target=str(self.archive_dst), probe_fn=probe)

        self.assertCountEqual(opened, [synced_same, local_match, arch_file])
        by_name = {r["name"]: r for r in icloud.list_entries(self.cat, root_id=rid)}

        # Hydrated + identical SHA in local & archive
        self.assertEqual(by_name["synced_same.jpg"]["cloud_state"], "pinned")
        self.assertEqual(by_name["synced_same.jpg"]["local_status"], "verified")
        self.assertEqual(by_name["synced_same.jpg"]["archive_status"], "verified")
        self.assertEqual(by_name["synced_same.jpg"]["month"], "2024-10")

        # Cloud-only with filename date hint + name/size match
        self.assertEqual(by_name["20241002_cloud_dup.jpg"]["cloud_state"], "cloud_only")
        self.assertEqual(by_name["20241002_cloud_dup.jpg"]["sha"], "")
        self.assertEqual(by_name["20241002_cloud_dup.jpg"]["month"], "2024-10")
        self.assertEqual(by_name["20241002_cloud_dup.jpg"]["local_status"], "suspected")
        self.assertEqual(by_name["20241002_cloud_dup.jpg"]["archive_status"], "not_copied")

        # Cloud-only without hint -> 日期未知 and local missing (excluded self sync_dir copy!)
        self.assertEqual(by_name["cloud_only_no_date.jpg"]["month"], "")
        self.assertEqual(by_name["cloud_only_no_date.jpg"]["date_source"], "云端占位（未读正文）")
        self.assertEqual(by_name["cloud_only_no_date.jpg"]["local_status"], "missing")
        self.assertEqual(by_name["cloud_only_no_date.jpg"]["archive_status"], "not_copied")

        # Unknown state / 0 bytes -> insufficient
        self.assertEqual(by_name["zero_unknown.heic"]["local_status"], "insufficient")

        # Clearing archive_target sets archive_status to unset independently
        icloud.compare_entries(self.cat, rid, archive_target="")
        self.assertEqual(
            {r["archive_status"] for r in icloud.list_entries(self.cat, root_id=rid)},
            {"unset"},
        )

    def test_offline_local_source_prevents_false_missing_and_live_partial_archive(self):
        # Local source exists then goes offline
        off_src = self.root / "usb_drive"
        off_src.mkdir()
        still(off_src / "usb_only.jpg")
        sid = self.cat.add_source(off_src)
        self.cat.scan(self.ctrl)
        # Live Photo pair in iCloud sync folder; only photo is archived -> partial
        photo = self.sync_dir / "IMG_100.HEIC"
        movie = self.sync_dir / "IMG_100.MOV"
        still(photo, cid=CID)
        clip(movie, CID)
        self.cat.register_archive(self.archive_dst)
        (self.archive_dst / "2024" / "10").mkdir(parents=True)
        (self.archive_dst / "2024" / "10" / "IMG_100.HEIC").write_bytes(photo.read_bytes())
        self.cat.scan(self.ctrl)
        with self.cat.db() as db:
            db.execute("UPDATE sources SET status='离线' WHERE id=?", (sid,))

        rid = icloud.add_root(self.cat, self.sync_dir, mode="sync")
        icloud.inventory(self.cat, self.ctrl, {rid}, archive_target=str(self.archive_dst), probe_fn=self._fake_probe({
            "IMG_100.HEIC": "downloaded",
            "IMG_100.MOV": "cloud_only",
        }))
        by_name = {r["name"]: r for r in icloud.list_entries(self.cat, root_id=rid)}
        self.assertEqual(by_name["IMG_100.HEIC"]["live_note"], "疑似实况")
        self.assertEqual(by_name["IMG_100.MOV"]["live_note"], "疑似实况")
        self.assertEqual(by_name["IMG_100.HEIC"]["archive_status"], "partial")
        self.assertEqual(by_name["IMG_100.MOV"]["local_status"], "offline")

    def test_no_local_sources_marks_insufficient_and_months_summary(self):
        (self.sync_dir / "20240901_a.jpg").write_bytes(b"a" * 100)
        (self.sync_dir / "20241001_b.jpg").write_bytes(b"b" * 200)
        (self.sync_dir / "nodate.mp4").write_bytes(b"c" * 300)
        rid = icloud.add_root(self.cat, self.sync_dir, mode="sync")
        probe = self._fake_probe({
            "20240901_a.jpg": "cloud_only",
            "20241001_b.jpg": "cloud_only",
            "nodate.mp4": {"cloud_state": "cloud_only", "size": 0},
        })
        icloud.inventory(self.cat, self.ctrl, {rid}, probe_fn=probe)
        entries = icloud.list_entries(self.cat, root_id=rid)
        self.assertTrue(all(e["local_status"] == "insufficient" for e in entries))
        self.assertEqual(icloud.available_months(self.cat, rid), ["2024-10", "2024-09", ""])
        months = icloud.month_summary(self.cat, rid)
        self.assertEqual([m["label"] for m in months], ["2024-10", "2024-09", "日期未知"])
        self.assertEqual(months[2]["unknown_size"], 1)

        # Capacity selection skips oversized and separates unknown-size items
        sel = icloud.select_by_capacity(entries, max_bytes=250, eligible_only=True)
        self.assertEqual(sel["bytes"], 200)
        self.assertEqual(len(sel["chosen"]), 1)
        self.assertEqual(sel["skipped_over"], 1)
        self.assertEqual(len(sel["unknown_ids"]), 1)

    def test_batch_create_run_resume_recheck_and_manual_mode(self):
        # Local source exists so local_status computes missing accurately
        self.cat.add_source(self.local_src)
        self.cat.scan(self.ctrl)

        f1 = self.sync_dir / "20241001_first.jpg"
        f2 = self.sync_dir / "20241002_second.jpg"
        f3 = self.sync_dir / "20241003_third.jpg"
        still(f1, stamp="2024:10:01 10:00:00")
        still(f2, stamp="2024:10:02 10:00:00")
        f3.write_bytes(b"z" * 1024)

        rid = icloud.add_root(self.cat, self.sync_dir, mode="sync")
        state = {
            f1.name: "cloud_only",
            f2.name: "cloud_only",
            f3.name: "cloud_only",
        }
        icloud.inventory(self.cat, self.ctrl, {rid}, probe_fn=self._fake_probe(state))
        entries = icloud.list_entries(self.cat, root_id=rid)
        bid = icloud.create_batch(self.cat, rid, [e["id"] for e in entries], name="十月补齐")

        # Insufficient disk space stops safely before hydration
        with self.assertRaises(OSError):
            icloud.run_batch(
                self.cat, bid, self.ctrl,
                probe_fn=self._fake_probe(state),
                free_space_fn=lambda _: 10,
                hydrate_fn=lambda _: self.fail("must not hydrate when disk is full"),
            )

        calls = []
        def fake_hydrate(path):
            name = Path(path).name
            calls.append(name)
            if name == f1.name:
                state[name] = "downloaded"
                return "hydrated", "ok"
            if name == f2.name:
                return "manual", "请手动下载"
            return "requested", "等待客户端"

        res = icloud.run_batch(
            self.cat, bid, self.ctrl,
            probe_fn=self._fake_probe(state),
            hydrate_fn=fake_hydrate,
            free_space_fn=lambda _: 10**9,
        )
        self.assertEqual((res["downloaded"], res["manual"], res["requested"]), (1, 1, 1))
        self.assertEqual(len(calls), 3)

        # Resume skips f1 (already downloaded)
        calls.clear()
        res2 = icloud.run_batch(
            self.cat, bid, self.ctrl,
            probe_fn=self._fake_probe(state),
            hydrate_fn=fake_hydrate,
            free_space_fn=lambda _: 10**9,
        )
        self.assertEqual(res2["skipped"], 1)
        self.assertNotIn(f1.name, calls)

        # User finishes f2 in Explorer; recheck detects it and verifies SHA
        state[f2.name] = "pinned"
        rc = icloud.recheck_batch(self.cat, bid, self.ctrl, probe_fn=self._fake_probe(state))
        self.assertEqual((rc["ready"], rc["newly_hydrated"], rc["cloud_only"]), (2, 1, 1))
        self.assertEqual(len(icloud.ready_local_paths(self.cat, batch_id=bid)), 2)

        # Revert f1 back to cloud_only -> SHA cleared cleanly on recheck
        state[f1.name] = "cloud_only"
        rc2 = icloud.recheck_batch(self.cat, bid, self.ctrl, probe_fn=self._fake_probe(state))
        self.assertEqual(rc2["ready"], 1)
        f1_row = next(r for r in icloud.list_entries(self.cat, root_id=rid) if r["name"] == f1.name)
        self.assertEqual(f1_row["sha"], "")

        # Delete batch removes only DB tracking rows, leaving files untouched
        icloud.delete_batch(self.cat, bid)
        self.assertFalse(icloud.list_batches(self.cat))
        self.assertTrue(f1.is_file() and f2.is_file() and f3.is_file())

    def test_manual_batch_mode_and_offline_root_preservation(self):
        mf = self.manual_dir / "20240815_web.jpg"
        still(mf, stamp="2024:08:15 09:00:00")
        mrid = icloud.add_root(self.cat, self.manual_dir, mode="manual")
        icloud.inventory(self.cat, self.ctrl, {mrid})
        rows = icloud.list_entries(self.cat, root_id=mrid)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["root_mode"], "manual")
        self.assertEqual(rows[0]["cloud_state"], "downloaded")
        self.assertTrue(rows[0]["sha"])

        # Temporarily move folder away -> root marked offline and entries preserved
        moved = self.root / "manual_moved"
        self.manual_dir.rename(moved)
        icloud.inventory(self.cat, self.ctrl, {mrid})
        root_row = next(r for r in icloud.list_roots(self.cat) if r["id"] == mrid)
        self.assertEqual(root_row["status"], "离线")
        self.assertEqual(len(icloud.list_entries(self.cat, root_id=mrid)), 1)


if __name__ == "__main__":
    unittest.main()
