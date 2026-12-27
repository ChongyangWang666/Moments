"""Persistent three-layer archive execution history (batches -> items -> files).

Guarantees:
- Preview and pure verification never create a copy batch.
- Upon execution confirmation, batch + all planned items + all planned files are
  persisted before any bytes are copied.
- Every component outcome is committed immediately; unverified digests remain empty.
- Startup recovery marks leftover running batches as interrupted without auto-writing.
- Historical batches are frozen; later status re-checks never mutate past outcomes.
"""
from __future__ import annotations

import json
import os
import stat
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from . import media
from .archive_status import is_same_or_hardlink
from .library import Catalog, Control, normalized, verified_digest

BATCH_STATUS_LABELS = {
    "running": "执行中",
    "completed": "已完成",
    "partial": "部分完成",
    "failed": "含失败项",
    "interrupted": "已中断",
    "canceled": "已停止",
}
ITEM_RESULT_LABELS = {
    "planned": "计划中",
    "copied": "已复制",
    "existing": "已存在",
    "partial": "部分保存",
    "pending": "暂缓",
    "failed": "失败",
    "unexecuted": "未执行",
}
FILE_STATUS_LABELS = {
    "planned": "计划中",
    "copied": "已复制",
    "skipped": "已核验跳过",
    "failed": "失败",
    "pending": "暂缓",
    "unexecuted": "未执行",
    "detected_existing": "已发现匹配文件",
}
ENTRY_LABELS = {
    "library": "主图库",
    "archive_center": "归档中心",
    "icloud": "iCloud 盘点",
    "transfer_lan": "扫码传图",
    "transfer_smb": "SMB 传图",
    "retry": "重试失败项",
    "resume": "继续未完成",
}
ITEM_OUTCOMES = ("copied", "existing", "partial", "pending", "failed", "unexecuted")

ARCHIVE_HISTORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS archive_batches(
 batch_id TEXT PRIMARY KEY,
 parent_batch_id TEXT DEFAULT '',
 entry TEXT DEFAULT 'library',
 mode TEXT DEFAULT 'manual',
 source_scope TEXT DEFAULT 'all',
 target_id INTEGER DEFAULT 0,
 target_uid TEXT DEFAULT '',
 target_root TEXT DEFAULT '',
 target_volume TEXT DEFAULT '',
 options_json TEXT DEFAULT '{}',
 started_at TEXT NOT NULL,
 finished_at TEXT DEFAULT '',
 status TEXT NOT NULL DEFAULT 'running',
 manifest_path TEXT DEFAULT '',
 planned_count INTEGER DEFAULT 0,
 copied_count INTEGER DEFAULT 0,
 existing_count INTEGER DEFAULT 0,
 partial_count INTEGER DEFAULT 0,
 pending_count INTEGER DEFAULT 0,
 failed_count INTEGER DEFAULT 0,
 unexecuted_count INTEGER DEFAULT 0,
 written_files INTEGER DEFAULT 0,
 written_bytes INTEGER DEFAULT 0,
 first_error TEXT DEFAULT '',
 scan_warning TEXT DEFAULT '',
 source_id INTEGER DEFAULT 0,
 cutoff_seq INTEGER DEFAULT 0,
 full_scope INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS archive_batches_target ON archive_batches(target_id, started_at DESC);
CREATE TABLE IF NOT EXISTS archive_batch_items(
 id INTEGER PRIMARY KEY,
 batch_id TEXT NOT NULL,
 seq INTEGER NOT NULL,
 item_ref TEXT DEFAULT '',
 item_key TEXT DEFAULT '',
 source_scope INTEGER DEFAULT 0,
 stamp TEXT DEFAULT '',
 evidence TEXT DEFAULT '',
 expected_dest TEXT DEFAULT '',
 components_snapshot_json TEXT DEFAULT '[]',
 result TEXT NOT NULL DEFAULT 'planned',
 reason TEXT DEFAULT '',
 updated_at TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS archive_batch_items_batch ON archive_batch_items(batch_id, result);
CREATE TABLE IF NOT EXISTS archive_batch_files(
 id INTEGER PRIMARY KEY,
 batch_item_id INTEGER NOT NULL,
 batch_id TEXT NOT NULL,
 role TEXT NOT NULL,
 source_file_id INTEGER DEFAULT 0,
 source_path TEXT DEFAULT '',
 dest_path TEXT DEFAULT '',
 size INTEGER DEFAULT 0,
 source_sha TEXT DEFAULT '',
 dest_sha TEXT DEFAULT '',
 status TEXT NOT NULL DEFAULT 'planned',
 verified_at TEXT DEFAULT '',
 error TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS archive_batch_files_batch ON archive_batch_files(batch_id, status);
CREATE INDEX IF NOT EXISTS archive_batch_files_item ON archive_batch_files(batch_item_id);
"""


def _now() -> str:
    return datetime.now().isoformat(" ", timespec="seconds")


def new_batch_id() -> str:
    return f"{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}-{uuid4().hex[:8]}"


def ensure_schema(db):
    """Idempotent migration creating the three archive history tables."""
    from .library import apply_schema
    apply_schema(db, ARCHIVE_HISTORY_SCHEMA)


def _recompute_counts(db, batch_id: str) -> dict:
    counts = {k: 0 for k in ITEM_OUTCOMES}
    for row in db.execute(
        "SELECT result, COUNT(*) FROM archive_batch_items WHERE batch_id=? GROUP BY result",
        (batch_id,),
    ):
        res, cnt = row[0], int(row[1])
        if res in counts:
            counts[res] = cnt
    frow = db.execute(
        "SELECT COUNT(*), COALESCE(SUM(size), 0) FROM archive_batch_files "
        "WHERE batch_id=? AND status='copied'",
        (batch_id,),
    ).fetchone()
    counts["written_files"] = int(frow[0] or 0)
    counts["written_bytes"] = int(frow[1] or 0)
    return counts


def recover_interrupted_batches(catalog_or_db) -> int:
    """Mark any leftover running batches as interrupted while preserving completed rows."""
    now = _now()

    def _run(db) -> int:
        running = db.execute(
            "SELECT batch_id FROM archive_batches WHERE status='running'"
        ).fetchall()
        for row in running:
            bid = row["batch_id"]
            db.execute(
                "UPDATE archive_batch_files SET status='unexecuted', error=CASE WHEN error='' THEN '任务意外中断，请先复查目标目录' ELSE error END "
                "WHERE batch_id=? AND status='planned'",
                (bid,),
            )
            db.execute(
                "UPDATE archive_batch_items SET result='unexecuted', reason=CASE WHEN reason='' THEN '任务意外中断，请先复查目标目录' ELSE reason END, "
                "updated_at=? WHERE batch_id=? AND result='planned'",
                (now, bid),
            )
            counts = _recompute_counts(db, bid)
            db.execute(
                "UPDATE archive_batches SET status='interrupted', finished_at=?, "
                "copied_count=?, existing_count=?, partial_count=?, pending_count=?, "
                "failed_count=?, unexecuted_count=?, written_files=?, written_bytes=? "
                "WHERE batch_id=?",
                (
                    now,
                    counts["copied"], counts["existing"], counts["partial"],
                    counts["pending"], counts["failed"], counts["unexecuted"],
                    counts["written_files"], counts["written_bytes"],
                    bid,
                ),
            )
        return len(running)

    if isinstance(catalog_or_db, Catalog):
        with catalog_or_db.db() as db:
            return _run(db)
    return _run(catalog_or_db)


def create_batch(
    catalog: Catalog,
    *,
    batch_id: str,
    planned_entries: list[dict],
    target_id: int = 0,
    target_uid: str = "",
    target_root: str = "",
    target_volume: str = "",
    entry: str = "library",
    mode: str = "manual",
    parent_batch_id: str = "",
    source_scope: str = "all",
    options: dict | None = None,
    manifest_path: str = "",
    cutoff_seq: int = 0,
    full_scope: bool = False,
) -> tuple[list[int], list[list[int]]]:
    """Persist batch header + all planned items + all planned files before copying."""
    now = _now()
    item_ids = []
    file_ids_by_item = []
    with catalog.db() as db:
        db.execute(
            """INSERT INTO archive_batches(
                batch_id, parent_batch_id, entry, mode, source_scope,
                target_id, target_uid, target_root, target_volume,
                options_json, started_at, status, manifest_path,
                planned_count, cutoff_seq, full_scope
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,'running',?,?,?,?)""",
            (
                batch_id, parent_batch_id or "", entry or "library", mode or "manual",
                str(source_scope or "all"), int(target_id or 0), target_uid or "",
                target_root or "", target_volume or "",
                json.dumps(options or {}, ensure_ascii=False),
                now, manifest_path or "", len(planned_entries),
                int(cutoff_seq or 0), 1 if full_scope else 0,
            ),
        )
        for seq, spec in enumerate(planned_entries):
            cur = db.execute(
                """INSERT INTO archive_batch_items(
                    batch_id, seq, item_ref, item_key, source_scope,
                    stamp, evidence, expected_dest, components_snapshot_json,
                    result, reason, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,'planned','',?)""",
                (
                    batch_id, seq, str(spec.get("item_ref", "")),
                    str(spec.get("item_key", "")), int(spec.get("source_scope", 0) or 0),
                    str(spec.get("stamp", "")), str(spec.get("evidence", "")),
                    str(spec.get("expected_dest", "")),
                    json.dumps(spec.get("components_snapshot", []), ensure_ascii=False),
                    now,
                ),
            )
            bi_id = int(cur.lastrowid)
            item_ids.append(bi_id)
            bf_ids = []
            for fspec in spec.get("files", []):
                fcur = db.execute(
                    """INSERT INTO archive_batch_files(
                        batch_item_id, batch_id, role, source_file_id,
                        source_path, dest_path, size, source_sha, dest_sha,
                        status, verified_at, error
                    ) VALUES(?,?,?,?,?,?,?,'','','planned','','')""",
                    (
                        bi_id, batch_id, str(fspec.get("role", "photo")),
                        int(fspec.get("source_file_id", 0) or 0),
                        str(fspec.get("source_path", "")),
                        str(fspec.get("dest_path", "")),
                        int(fspec.get("size", 0) or 0),
                    ),
                )
                bf_ids.append(int(fcur.lastrowid))
            file_ids_by_item.append(bf_ids)
    return item_ids, file_ids_by_item


def update_file(
    catalog: Catalog,
    bf_id: int,
    *,
    status: str,
    source_sha: str = "",
    dest_sha: str = "",
    verified_at: str = "",
    error: str = "",
) -> None:
    """Immediately persist a single component result (never fabricate unverified digests)."""
    with catalog.db() as db:
        db.execute(
            "UPDATE archive_batch_files SET status=?, source_sha=?, dest_sha=?, verified_at=?, error=? WHERE id=?",
            (status, source_sha or "", dest_sha or "", verified_at or "", error or "", int(bf_id)),
        )


def update_item(catalog: Catalog, bi_id: int, *, result: str, reason: str = "") -> None:
    with catalog.db() as db:
        db.execute(
            "UPDATE archive_batch_items SET result=?, reason=?, updated_at=? WHERE id=?",
            (result, reason or "", _now(), int(bi_id)),
        )


def finalize_batch(
    catalog: Catalog,
    batch_id: str,
    *,
    canceled: bool = False,
    interrupted: bool = False,
    first_error: str = "",
    scan_warning: str = "",
    source_id: int = 0,
) -> dict:
    """Convert any remaining planned entries to unexecuted and freeze batch totals."""
    now = _now()
    stop_reason = "任务已停止，请先复查后再继续" if canceled else "任务已中断，请先复查目标目录"
    with catalog.db() as db:
        db.execute(
            "UPDATE archive_batch_files SET status='unexecuted', error=CASE WHEN error='' THEN ? ELSE error END "
            "WHERE batch_id=? AND status='planned'",
            (stop_reason, batch_id),
        )
        db.execute(
            "UPDATE archive_batch_items SET result='unexecuted', reason=CASE WHEN reason='' THEN ? ELSE reason END, "
            "updated_at=? WHERE batch_id=? AND result='planned'",
            (stop_reason, now, batch_id),
        )
        counts = _recompute_counts(db, batch_id)
        if interrupted:
            bstatus = "interrupted"
        elif canceled:
            bstatus = "canceled"
        elif counts["failed"] > 0:
            bstatus = "failed"
        elif counts["partial"] > 0 or counts["pending"] > 0 or counts["unexecuted"] > 0:
            bstatus = "partial"
        else:
            bstatus = "completed"
        db.execute(
            """UPDATE archive_batches SET
                finished_at=?, status=?,
                copied_count=?, existing_count=?, partial_count=?,
                pending_count=?, failed_count=?, unexecuted_count=?,
                written_files=?, written_bytes=?,
                first_error=?, scan_warning=?, source_id=?
               WHERE batch_id=?""",
            (
                now, bstatus,
                counts["copied"], counts["existing"], counts["partial"],
                counts["pending"], counts["failed"], counts["unexecuted"],
                counts["written_files"], counts["written_bytes"],
                first_error or "", scan_warning or "", int(source_id or 0),
                batch_id,
            ),
        )
    counts["status"] = bstatus
    return counts


def set_scan_result(catalog: Catalog, batch_id: str, *, source_id: int = 0, scan_warning: str = "") -> None:
    with catalog.db() as db:
        db.execute(
            "UPDATE archive_batches SET source_id=CASE WHEN ?>0 THEN ? ELSE source_id END, scan_warning=? WHERE batch_id=?",
            (int(source_id or 0), int(source_id or 0), scan_warning or "", batch_id),
        )


def detect_existing_file(src_path, dest_path, control: Control | None = None) -> tuple[bool, str, str]:
    """Check whether dest_path already holds a verified independent copy of src_path.

    Used after crashes where bytes reached disk before the SQLite row committed.
    """
    ctl = control or Control()
    dst = Path(dest_path)
    src = Path(src_path)
    if not os.path.lexists(dst):
        return False, "", ""
    try:
        dst_st = media.local_stat(dst)
        src_st = media.local_stat(src)
        if dst.is_symlink() or not stat.S_ISREG(dst_st.st_mode):
            return False, "", "目标不是普通本地文件"
        if is_same_or_hardlink(src_st, dst_st):
            return False, "", "目标与源文件为硬链接，不算独立副本"
        if dst_st.st_size != src_st.st_size:
            return False, "", "目标存在同名不同大小文件"
        src_sha = verified_digest(src, ctl.check, size=src_st.st_size, modified=src_st.st_mtime_ns)
        dst_sha = verified_digest(dst, ctl.check, size=dst_st.st_size, modified=dst_st.st_mtime_ns)
        if src_sha == dst_sha:
            return True, src_sha, ""
        return False, "", "目标存在同名异内容文件"
    except OSError as exc:
        return False, "", f"复核已落盘文件失败：{exc}"


def list_batches(
    catalog: Catalog,
    *,
    target_id: int | None = None,
    target_root: str = "",
    entry: str = "",
    status: str = "",
) -> list[dict]:
    clauses = []
    params = []
    if target_id:
        clauses.append("target_id=?")
        params.append(int(target_id))
    elif target_root:
        clauses.append("LOWER(target_root)=LOWER(?)")
        params.append(os.path.abspath(target_root))
    if entry:
        clauses.append("entry=?")
        params.append(entry)
    if status:
        clauses.append("status=?")
        params.append(status)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with catalog.db() as db:
        rows = [
            dict(r) for r in db.execute(
                f"SELECT * FROM archive_batches {where} ORDER BY started_at DESC, rowid DESC",
                params,
            )
        ]
    for r in rows:
        mp = r.get("manifest_path") or ""
        r["manifest_exists"] = bool(mp and Path(mp).is_file())
        r["can_retry_failed"] = r["failed_count"] > 0
        r["can_resume"] = r["unexecuted_count"] > 0
        r["has_pending"] = r["pending_count"] > 0
    return rows


def get_batch(catalog: Catalog, batch_id: str) -> dict | None:
    with catalog.db() as db:
        row = db.execute("SELECT * FROM archive_batches WHERE batch_id=?", (batch_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    mp = d.get("manifest_path") or ""
    d["manifest_exists"] = bool(mp and Path(mp).is_file())
    d["can_retry_failed"] = d["failed_count"] > 0
    d["can_resume"] = d["unexecuted_count"] > 0
    d["has_pending"] = d["pending_count"] > 0
    try:
        d["options"] = json.loads(d["options_json"] or "{}")
    except ValueError:
        d["options"] = {}
    return d


def list_batch_items(catalog: Catalog, batch_id: str, *, result: str = "") -> list[dict]:
    sql = "SELECT * FROM archive_batch_items WHERE batch_id=?"
    params: list = [batch_id]
    if result:
        sql += " AND result=?"
        params.append(result)
    sql += " ORDER BY seq, id"
    with catalog.db() as db:
        rows = [dict(r) for r in db.execute(sql, params)]
    for r in rows:
        try:
            r["components_snapshot"] = json.loads(r["components_snapshot_json"] or "[]")
        except ValueError:
            r["components_snapshot"] = []
    return rows


def list_batch_files(catalog: Catalog, batch_id: str, *, batch_item_id: int | None = None) -> list[dict]:
    sql = "SELECT * FROM archive_batch_files WHERE batch_id=?"
    params: list = [batch_id]
    if batch_item_id is not None:
        sql += " AND batch_item_id=?"
        params.append(int(batch_item_id))
    sql += " ORDER BY id"
    with catalog.db() as db:
        return [dict(r) for r in db.execute(sql, params)]


def list_legacy_manifests(catalog: Catalog) -> list[dict]:
    """List CSV manifests without structured DB batch records (no direct retry allowed)."""
    logdir = catalog.folder / "归档记录"
    if not logdir.is_dir():
        return []
    with catalog.db() as db:
        known = {
            normalized(r[0]) for r in db.execute("SELECT manifest_path FROM archive_batches WHERE manifest_path<>''")
        }
    out = []
    for f in sorted(logdir.glob("*.csv"), key=lambda p: p.stat().st_mtime_ns, reverse=True):
        if normalized(f) in known:
            continue
        st = f.stat()
        out.append(dict(
            name=f.name,
            path=str(f),
            size=st.st_size,
            modified=datetime.fromtimestamp(st.st_mtime).isoformat(" ", timespec="seconds"),
            legacy=True,
            can_retry=False,
        ))
    return out
