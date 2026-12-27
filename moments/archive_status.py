"""Target-scoped, read-only archive verification with four mutually exclusive states.

Guarantees:
- Never modifies source files and never opens cloud placeholder files.
- Never trusts cached hashes, legacy receipts, or CSV manifests as proof;
  they are only used to locate candidates and detect vanished/tampered files.
- Excludes hard links to source files from counting as independent copies.
- Persists target identity and verification snapshots with timestamps so
  disconnected drives or interrupted runs never masquerade as fresh checks.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
import stat
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from . import media
from .library import Catalog, Control, File, Item, Stopped, identity, normalized, verified_digest, within

STATUS_VERIFIED = "verified"
STATUS_PARTIAL = "partial"
STATUS_UNARCHIVED = "unarchived"
STATUS_REVIEW = "review"
STATUS_ORDER = (STATUS_UNARCHIVED, STATUS_PARTIAL, STATUS_VERIFIED, STATUS_REVIEW)
STATUS_LABELS = {
    STATUS_VERIFIED: "已校验",
    STATUS_PARTIAL: "部分保存",
    STATUS_UNARCHIVED: "未归档",
    STATUS_REVIEW: "待复核",
}
EXEC_LABELS = {
    "copied": "已复制",
    "existing": "已存在",
    "partial": "部分保存",
    "pending": "暂缓",
    "failed": "失败",
    "unexecuted": "未执行",
}

ICLOUD_DIR_NAMES = ("icloudphotos", "icloud照片", "icloud相片", "icloud相簿")
FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400

ARCHIVE_STATUS_SCHEMA = """
CREATE TABLE IF NOT EXISTS archive_meta(
 key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS archive_targets(
 id INTEGER PRIMARY KEY,
 uid TEXT UNIQUE NOT NULL,
 root TEXT NOT NULL,
 root_key TEXT UNIQUE NOT NULL,
 volume TEXT DEFAULT '',
 volume_serial TEXT DEFAULT '',
 dir_ident TEXT DEFAULT '',
 label TEXT DEFAULT '',
 confirmed INTEGER DEFAULT 1,
 last_checked TEXT DEFAULT '',
 last_status TEXT DEFAULT '',
 last_note TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS archive_target_status(
 target_id INTEGER NOT NULL,
 source_scope TEXT NOT NULL DEFAULT 'all',
 item_key TEXT NOT NULL,
 main_file_id INTEGER DEFAULT 0,
 status TEXT NOT NULL,
 reason TEXT DEFAULT '',
 evidence_json TEXT DEFAULT '{}',
 target_paths_json TEXT DEFAULT '[]',
 checked_at TEXT DEFAULT '',
 is_snapshot INTEGER DEFAULT 0,
 PRIMARY KEY(target_id, source_scope, item_key));
CREATE INDEX IF NOT EXISTS archive_status_target ON archive_target_status(target_id, source_scope, status);
CREATE TABLE IF NOT EXISTS archive_target_orphans(
 target_id INTEGER NOT NULL,
 path TEXT NOT NULL,
 kind TEXT DEFAULT '',
 size INTEGER DEFAULT 0,
 sha TEXT DEFAULT '',
 checked_at TEXT DEFAULT '',
 PRIMARY KEY(target_id, path));
CREATE TABLE IF NOT EXISTS archive_cursors(
 target_id INTEGER NOT NULL,
 source_id INTEGER NOT NULL,
 last_import_seq INTEGER NOT NULL DEFAULT 0,
 batch_id TEXT DEFAULT '',
 updated_at TEXT DEFAULT '',
 PRIMARY KEY(target_id, source_id));
"""


def ensure_schema(db):
    """Idempotent additive migration for archive status tracking and persistent import_seq."""
    from .library import apply_schema
    apply_schema(db, ARCHIVE_STATUS_SCHEMA)
    file_cols = {r[1] for r in db.execute("PRAGMA table_info(files)")}
    if "import_seq" not in file_cols:
        db.execute("ALTER TABLE files ADD COLUMN import_seq INTEGER DEFAULT 0")
    db.execute("CREATE INDEX IF NOT EXISTS file_import_seq ON files(import_seq)")
    target_cols = {r[1] for r in db.execute("PRAGMA table_info(archive_targets)")}
    if "active" not in target_cols:
        db.execute("ALTER TABLE archive_targets ADD COLUMN active INTEGER DEFAULT 1")

    # Backfill existing rows deterministically so pre-0.4 libraries have a stable import order.
    max_seq = db.execute("SELECT COALESCE(MAX(import_seq), 0) FROM files").fetchone()[0]
    missing = db.execute(
        "SELECT id FROM files WHERE COALESCE(import_seq, 0) <= 0 ORDER BY imported, id"
    ).fetchall()
    if missing:
        seq = max_seq
        updates = []
        for row in missing:
            seq += 1
            updates.append((seq, row[0]))
        db.executemany("UPDATE files SET import_seq=? WHERE id=?", updates)
        max_seq = seq
    row = db.execute("SELECT value FROM archive_meta WHERE key='next_import_seq'").fetchone()
    if row is None or int(row[0] or 0) <= max_seq:
        db.execute(
            "INSERT INTO archive_meta(key, value) VALUES('next_import_seq', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(max_seq + 1),),
        )


def next_import_seq(db) -> int:
    row = db.execute("SELECT value FROM archive_meta WHERE key='next_import_seq'").fetchone()
    current = int(row[0]) if row else (db.execute("SELECT COALESCE(MAX(import_seq), 0) FROM files").fetchone()[0] + 1)
    db.execute(
        "INSERT INTO archive_meta(key, value) VALUES('next_import_seq', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(current + 1),),
    )
    return current


def current_max_import_seq(catalog: Catalog) -> int:
    with catalog.db() as db:
        return int(db.execute("SELECT COALESCE(MAX(import_seq), 0) FROM files WHERE trashed=0").fetchone()[0])


def item_import_seq(item: Item, ordinary_source_ids: set[int] | None = None) -> int:
    """Earliest persistent import sequence among ordinary-source media files of this item.

    Using the minimum sequence guarantees that:
    - Re-scanning or adding duplicate copies never marks an old item as new.
    - Adding a missing MOV to an already-imported Live Photo sends it to 补齐缺件,
      not 上次归档后新增.
    - Two brand-new items imported in the same second stay strictly ordered.
    """
    candidates = [
        f.import_seq for f in item.files
        if f.import_seq > 0 and (ordinary_source_ids is None or f.source in ordinary_source_ids)
    ]
    return min(candidates) if candidates else 0


def _windows_volume_info(anchor: str) -> tuple[str, str]:
    if os.name != "nt" or not anchor:
        return "", ""
    try:
        root = anchor if anchor.endswith(("\\", "/")) else anchor + "\\"
        vol_name = ctypes.create_unicode_buffer(261)
        fs_name = ctypes.create_unicode_buffer(261)
        serial = wintypes.DWORD(0)
        max_len = wintypes.DWORD(0)
        flags = wintypes.DWORD(0)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            root, vol_name, 260, ctypes.byref(serial),
            ctypes.byref(max_len), ctypes.byref(flags), fs_name, 260,
        )
        if not ok:
            return "", ""
        return f"{serial.value:08X}", vol_name.value.strip()
    except OSError:
        return "", ""


def volume_info(path) -> dict:
    p = Path(path)
    st = media.local_stat(p)
    serial, label = _windows_volume_info(p.anchor)
    return dict(dev=str(st.st_dev), serial=serial, label=label, dir_ident=identity(st))


def _has_reparse_in_chain(path: Path) -> str:
    """Detect symlink, junction, or reparse point on any existing component of path."""
    cur = Path(os.path.abspath(path))
    chain = []
    while True:
        chain.append(cur)
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    for comp in reversed(chain):
        try:
            st = os.lstat(comp)
        except FileNotFoundError:
            break
        except OSError as exc:
            return f"无法访问目标路径：{comp}（{exc}）"
        if stat.S_ISLNK(st.st_mode) or (
            getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT
            and comp != Path(comp.anchor)
        ):
            return f"目标路径包含符号链接或跳转：{comp}"
    return ""


def is_same_or_hardlink(st_a, st_b) -> bool:
    return bool(
        st_a.st_ino and st_b.st_ino
        and st_a.st_dev == st_b.st_dev
        and st_a.st_ino == st_b.st_ino
    )


def check_target_safety(catalog: Catalog, path, *, require_exists: bool = False) -> dict:
    """Validate whether path is a safe independent archive target without touching contents."""
    raw = str(path or "").strip()
    if not raw:
        return dict(safe=False, online=False, path="", reason="请选择归档目录")
    p = Path(os.path.abspath(raw))
    link_err = _has_reparse_in_chain(p)
    if link_err:
        return dict(safe=False, online=p.exists(), path=str(p), reason=link_err)
    actual = Path(os.path.normpath(os.path.abspath(raw)))
    if any(part.casefold().replace(" ", "") in ICLOUD_DIR_NAMES for part in actual.parts):
        return dict(safe=False, online=actual.exists(), path=str(actual), reason="不能将 iCloud 照片同步目录作为归档目标")
    if within(actual, catalog.folder):
        return dict(safe=False, online=actual.exists(), path=str(actual), reason="不能使用图库数据库所在目录")
    with catalog.db() as db:
        sources = db.execute("SELECT root, archive FROM sources WHERE forgotten=0").fetchall()
        sync_roots = db.execute("SELECT root FROM icloud_roots WHERE mode='sync' AND enabled=1").fetchall()
    for sr in sync_roots:
        sroot = Path(os.path.abspath(sr["root"]))
        if within(actual, sroot) or within(sroot, actual):
            return dict(safe=False, online=actual.exists(), path=str(actual), reason="不能将 iCloud 照片同步目录作为归档目标")
    for source in sources:
        sroot = Path(os.path.abspath(source["root"]))
        if source["archive"] and normalized(sroot) == normalized(actual):
            continue
        if within(actual, sroot) or within(sroot, actual):
            return dict(safe=False, online=actual.exists(), path=str(actual), reason="归档目标与照片来源重叠，请另选独立目录")
    try:
        st = media.local_stat(actual)
        online = stat.S_ISDIR(st.st_mode)
        if not online:
            return dict(safe=False, online=False, path=str(actual), reason="归档目标不是有效的本地文件夹")
    except FileNotFoundError:
        if require_exists:
            return dict(safe=True, online=False, path=str(actual), reason="目标未连接")
        return dict(safe=True, online=False, path=str(actual), reason="目标未连接")
    except OSError as exc:
        return dict(safe=False, online=False, path=str(actual), reason=f"目标无法访问：{exc}")
    return dict(safe=True, online=True, path=str(actual), reason="")


def item_key(item: Item) -> str:
    """Stable item identity derived from component roles and content evidence."""
    if len(item.parts) == 1 and not item.copies and item.main.kind in ("photo", "video"):
        f = item.main
        if f.sha:
            return f"{f.kind}|{f.kind}:sha:{f.sha}"
        if f.ident:
            return f"{f.kind}|{f.kind}:id:{f.ident}:{f.size}"
    tokens = []
    for role in ("photo", "video"):
        role_files = [f for f in item.parts if f.kind == role]
        if not role_files:
            continue
        shas = sorted({f.sha for f in item.files if f.kind == role and f.sha})
        if shas:
            tokens.append(f"{role}:sha:{shas[0]}")
            continue
        idents = sorted({f"{f.ident}:{f.size}" for f in role_files if f.ident})
        if idents:
            tokens.append(f"{role}:id:{idents[0]}")
            continue
        f0 = role_files[0]
        tokens.append(f"{role}:f:{f0.id}:{f0.size}:{f0.modified}")
    if not tokens:
        f0 = item.main
        tokens.append(f"{f0.kind}:f:{f0.id}:{f0.size}:{f0.modified}")
    return f"{item.kind}|" + "|".join(tokens)


def scope_key(source_id: int = 0) -> str:
    return f"src:{source_id}" if source_id else "all"


def ordinary_source_ids(catalog: Catalog) -> set[int]:
    with catalog.db() as db:
        return {
            r[0] for r in db.execute("SELECT id FROM sources WHERE enabled=1 AND COALESCE(archive, 0)=0")
        }


def scope_items(catalog: Catalog, items: list[Item] | None = None, source_id: int = 0) -> list[Item]:
    """Return local non-missing items in ordinary sources (or a single ordinary source)."""
    ord_ids = ordinary_source_ids(catalog)
    all_rows = items if items is not None else catalog.all_items()
    scoped = []
    for it in all_rows:
        if it.missing or it.kind == "extra":
            continue
        # Denominator excludes items that only exist in archive-target rescans.
        if not any(f.source in ord_ids and not f.missing for f in it.files):
            continue
        if source_id:
            if source_id not in ord_ids:
                continue
            view = it.at_source(source_id, missing=False)
            if view is not None:
                scoped.append(view)
        else:
            scoped.append(it)
    return scoped


def list_targets(catalog: Catalog, include_retired: bool = False) -> list[dict]:
    with catalog.db() as db:
        sql = "SELECT * FROM archive_targets ORDER BY id" if include_retired else (
            "SELECT * FROM archive_targets WHERE COALESCE(active, 1)=1 ORDER BY id"
        )
        return [dict(r) for r in db.execute(sql)]


def get_target(catalog: Catalog, target_path_or_id) -> dict | None:
    with catalog.db() as db:
        if isinstance(target_path_or_id, int):
            row = db.execute("SELECT * FROM archive_targets WHERE id=?", (target_path_or_id,)).fetchone()
        else:
            row = db.execute(
                "SELECT * FROM archive_targets WHERE (root_key=? AND COALESCE(active, 1)=1) OR uid=? "
                "ORDER BY COALESCE(active, 1) DESC, id DESC",
                (normalized(str(target_path_or_id)), str(target_path_or_id)),
            ).fetchone()
        return dict(row) if row else None


def _identity_mismatch(row: dict, info: dict) -> bool:
    if row["volume_serial"] and info.get("serial") and row["volume_serial"] != info["serial"]:
        return True
    if row["volume"] and info.get("dev") and row["volume"] != info["dev"]:
        return True
    if row["dir_ident"] and info.get("dir_ident") and row["dir_ident"] != info["dir_ident"]:
        return True
    return False


def target_matches(target, volume_fn=None):
    try:
        info = (volume_fn or volume_info)(target["root"])
    except OSError:
        return False
    if not target.get("confirmed") or not target.get("active", 1):
        return False
    if not target.get("dir_ident") or not info.get("dir_ident"):
        return False
    if target.get("volume_serial") and not info.get("serial"):
        return False
    return not _identity_mismatch(target, info)


def ensure_target(catalog: Catalog, path, *, label: str = "", volume_fn=None, confirm_identity: bool = False) -> dict:
    """Register or retrieve a target, detecting volume swaps or directory replacements."""
    raw = os.path.abspath(str(path))
    rkey = normalized(raw)
    vfn = volume_fn or volume_info
    safety = check_target_safety(catalog, raw)
    info = {}
    if safety["online"]:
        try:
            info = vfn(raw)
        except OSError:
            info = {}
    with catalog.db() as db:
        row = db.execute(
            "SELECT * FROM archive_targets WHERE root_key=? AND COALESCE(active, 1)=1", (rkey,)
        ).fetchone()
        if row is None:
            uid = uuid4().hex
            display_label = label or info.get("label") or Path(raw).name or raw
            db.execute(
                "INSERT INTO archive_targets(uid, root, root_key, volume, volume_serial, dir_ident, label, confirmed, active) "
                "VALUES(?,?,?,?,?,?,?,1,1)",
                (uid, raw, rkey, info.get("dev", ""), info.get("serial", ""), info.get("dir_ident", ""), display_label),
            )
            row = db.execute("SELECT * FROM archive_targets WHERE uid=?", (uid,)).fetchone()
            return dict(row)
        row_d = dict(row)
        if info:
            changed = _identity_mismatch(row_d, info)
            if changed and not confirm_identity:
                db.execute(
                    "UPDATE archive_targets SET confirmed=0, last_status='identity_changed', "
                    "last_note='同盘符换卷或目录已被替换，请重新确认并复查' WHERE id=?",
                    (row_d["id"],),
                )
            elif changed and confirm_identity:
                # A06: Never transfer old cursors, snapshots, or retryable batches to a replaced disk/dir.
                # Retire the old identity (preserving its history) and create a fresh target row.
                retired_key = f"{rkey}#retired:{row_d['uid']}"
                db.execute(
                    "UPDATE archive_targets SET root_key=?, confirmed=0, active=0, last_status='retired', "
                    "last_note='目录或卷已替换，原身份历史已保留供查阅' WHERE id=?",
                    (retired_key, row_d["id"]),
                )
                uid = uuid4().hex
                display_label = label or info.get("label") or Path(raw).name or raw
                db.execute(
                    "INSERT INTO archive_targets(uid, root, root_key, volume, volume_serial, dir_ident, label, confirmed, active, last_note) "
                    "VALUES(?,?,?,?,?,?,?,1,1,'已确认为新目标身份，请先完成全范围归档')",
                    (uid, raw, rkey, info.get("dev", ""), info.get("serial", ""), info.get("dir_ident", ""), display_label),
                )
                row = db.execute("SELECT * FROM archive_targets WHERE uid=?", (uid,)).fetchone()
                return dict(row)
            elif confirm_identity or (not row_d["volume"] and not row_d["volume_serial"] and not row_d["dir_ident"]):
                db.execute(
                    "UPDATE archive_targets SET root=?, volume=?, volume_serial=?, dir_ident=?, confirmed=1, "
                    "label=CASE WHEN label='' THEN ? ELSE label END, "
                    "last_note=CASE WHEN last_status='identity_changed' THEN '已重新确认目标，请复查' ELSE last_note END "
                    "WHERE id=?",
                    (raw, info.get("dev", ""), info.get("serial", ""), info.get("dir_ident", ""),
                     label or info.get("label") or Path(raw).name or raw, row_d["id"]),
                )
        row = db.execute("SELECT * FROM archive_targets WHERE id=?", (row_d["id"],)).fetchone()
        return dict(row)


def confirm_target(catalog: Catalog, target_id: int, *, volume_fn=None) -> dict:
    target = get_target(catalog, target_id)
    if not target:
        raise ValueError("未找到指定归档目标")
    return ensure_target(catalog, target["root"], volume_fn=volume_fn, confirm_identity=True)


def target_cursor(catalog: Catalog, target_id: int, source_id: int) -> dict | None:
    with catalog.db() as db:
        row = db.execute(
            "SELECT * FROM archive_cursors WHERE target_id=? AND source_id=?",
            (target_id, source_id),
        ).fetchone()
        return dict(row) if row else None


def is_cursor_reliable(catalog: Catalog, cursor_row: dict | None) -> bool:
    """Verify a cursor's linked batch actually proved full-scope completion."""
    if not cursor_row:
        return False
    bid = cursor_row.get("batch_id") or ""
    if not bid:
        return False
    with catalog.db() as db:
        has_tbl = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_batches'"
        ).fetchone()
        if not has_tbl:
            return False
        b = db.execute("SELECT * FROM archive_batches WHERE batch_id=?", (bid,)).fetchone()
    if not b:
        return False
    try:
        proof = json.loads(b["options_json"]).get("coverage_v2", {})
        if (proof.get("target") != b["target_uid"] or b["target_id"] != cursor_row["target_id"]
                or cursor_row["source_id"] not in proof.get("sources", [])
                or b["cutoff_seq"] != cursor_row["last_import_seq"]
                or b["mode"] not in ("all", "since_last")
                or b["planned_count"] <= 0 or b["planned_count"] != b["copied_count"] + b["existing_count"]):
            return False
    except (TypeError, ValueError, AttributeError):
        return False
    return bool(
        b["status"] == "completed"
        and b["full_scope"] == 1
        and b["failed_count"] == 0
        and b["partial_count"] == 0
        and b["pending_count"] == 0
        and b["unexecuted_count"] == 0
        and not (b["scan_warning"] or "")
    )


def scope_cursors_map(
    catalog: Catalog, target_id: int, source_ids: list[int] | set[int]
) -> tuple[bool, dict[int, int], list[int], list[int]]:
    """Return (all_ready, per_source_seq, missing_source_ids, unreliable_source_ids)."""
    ids = sorted(set(source_ids))
    if not ids:
        return False, {}, [], []
    with catalog.db() as db:
        rows = {
            r["source_id"]: dict(r)
            for r in db.execute(
                f"SELECT * FROM archive_cursors WHERE target_id=? "
                f"AND source_id IN ({','.join('?' for _ in ids)})",
                (target_id, *ids),
            )
        }
    per_source = {}
    missing = []
    unreliable = []
    for sid in ids:
        cr = rows.get(sid)
        if cr is None:
            missing.append(sid)
        elif not is_cursor_reliable(catalog, cr):
            unreliable.append(sid)
        else:
            per_source[sid] = int(cr["last_import_seq"])
    return (not missing and not unreliable), per_source, missing, unreliable


def scope_cursor(catalog: Catalog, target_id: int, source_ids: list[int] | set[int]) -> tuple[bool, int]:
    """Return (has_baseline, min_seq_summary) for compatibility; use scope_cursors_map for exact filtering."""
    ok, per_source, _, _ = scope_cursors_map(catalog, target_id, source_ids)
    if not ok or not per_source:
        return False, 0
    return True, min(per_source.values())


def item_is_new_for_cursors(item: Item, per_source_cursors: dict[int, int]) -> bool:
    """Compare each source against its OWN cursor, then deduplicate by item content.

    An item already covered by ANY source's baseline (duplicate copy or old Live Photo
    whose MOV arrives later) is not counted as new.
    """
    relevant = [
        f for f in item.files
        if f.source in per_source_cursors and f.import_seq > 0
    ]
    if not relevant:
        return False
    # If any copy in any included source was already <= that source's cursor, it is NOT new.
    if any(f.import_seq <= per_source_cursors[f.source] for f in relevant):
        return False
    return True


def advance_cursors(catalog: Catalog, target_id: int, source_ids: list[int] | set[int],
                    cutoff_seq: int, batch_id: str = "", *, target=None, volume_fn=None) -> bool:
    ids = sorted(set(source_ids))
    if not ids or cutoff_seq < 0:
        return False
    now = datetime.now().isoformat(" ", timespec="seconds")
    with catalog.db() as db:
        db.execute("BEGIN IMMEDIATE")
        batch = db.execute("SELECT * FROM archive_batches WHERE batch_id=?", (batch_id,)).fetchone()
        if not batch or batch["cutoff_seq"] != cutoff_seq or batch["target_id"] != target_id:
            return False
        if target is not None:
            row = db.execute("SELECT * FROM archive_targets WHERE id=?", (target_id,)).fetchone()
            if not row or row["uid"] != target["uid"] or not target_matches(dict(row), volume_fn):
                return False
        advancing = []
        for sid in ids:
            prior = db.execute("SELECT * FROM archive_cursors WHERE target_id=? AND source_id=?",
                               (target_id, sid)).fetchone()
            if prior and prior["last_import_seq"] >= cutoff_seq and is_cursor_reliable(catalog, dict(prior)):
                if prior["last_import_seq"] > cutoff_seq:
                    return False
                continue
            advancing.append(sid)
        if not advancing:
            return False
        if target is not None:
            options = json.loads(batch["options_json"])
            options["coverage_v2"] = {"target": target["uid"], "sources": ids}
            db.execute("UPDATE archive_batches SET options_json=? WHERE batch_id=?",
                       (json.dumps(options, ensure_ascii=False), batch_id))
        for sid in advancing:
            db.execute(
                "INSERT INTO archive_cursors(target_id, source_id, last_import_seq, batch_id, updated_at) "
                "VALUES(?,?,?,?,?) "
                "ON CONFLICT(target_id, source_id) DO UPDATE SET "
                "last_import_seq=excluded.last_import_seq, "
                "batch_id=excluded.batch_id, updated_at=excluded.updated_at",
                (target_id, sid, int(cutoff_seq), batch_id, now),
            )

        return True


def _counts_from_rows(rows: list[dict]) -> dict:
    counts = {k: 0 for k in STATUS_ORDER}
    for r in rows:
        st = r.get("status", STATUS_REVIEW)
        if st in counts:
            counts[st] += 1
        else:
            counts[STATUS_REVIEW] += 1
    counts["total"] = sum(counts[k] for k in STATUS_ORDER)
    return counts


def _target_file_index(root: Path, control: Control, stat_fn):
    """Read-only index of ordinary local files inside target root, keyed by (kind, size)."""
    by_kind_size = defaultdict(list)
    by_path = {}
    errors = []
    todo = [root]
    while todo:
        folder = todo.pop()
        control.check()
        try:
            with os.scandir(folder) as entries:
                for ent in entries:
                    control.check()
                    try:
                        if ent.is_symlink() or ent.is_junction():
                            errors.append(f"跳过链接或跳转：{ent.path}")
                            continue
                        if ent.is_dir(follow_symlinks=False):
                            if ent.name.lower() not in ("$recycle.bin", "system volume information"):
                                todo.append(Path(ent.path))
                            continue
                        if os.path.splitext(ent.path)[1].lower() not in media.SUPPORTED:
                            continue
                        st = stat_fn(ent.path)
                        if not stat.S_ISREG(st.st_mode):
                            continue
                        if getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
                            errors.append(f"跳过重解析点：{ent.path}")
                            continue
                        p = Path(ent.path)
                        rec = dict(
                            path=str(p),
                            norm=normalized(p),
                            parent=normalized(p.parent),
                            stem=p.stem.casefold(),
                            ext=p.suffix.lower(),
                            kind=media.kind(p),
                            size=st.st_size,
                            modified=st.st_mtime_ns,
                            stat=st,
                            ident=identity(st),
                        )
                        by_kind_size[(rec["kind"], rec["size"])].append(rec)
                        by_path[rec["norm"]] = rec
                    except OSError as exc:
                        errors.append(f"{ent.path}: {exc}")
        except OSError as exc:
            errors.append(f"{folder}: {exc}")
    return by_kind_size, by_path, errors


def _default_hash(path, checkpoint, *, size=None, modified=None, ident=""):
    return verified_digest(path, checkpoint, size=size, modified=modified, ident=ident)


def _match_complete_group(media_parts: list[File], extras: list[File], matched_by_fid: dict[int, list[dict]]) -> tuple[bool, list[str]]:
    """Require one directory + matching stem for all required media parts and associated extras."""
    if not media_parts:
        return False, []
    first_matches = matched_by_fid.get(media_parts[0].id, [])
    if not first_matches:
        return False, []
    for anchor in first_matches:
        parent = anchor["parent"]
        stem = anchor["stem"]
        chosen = [anchor["path"]]
        ok = True
        for part in media_parts[1:]:
            matches = matched_by_fid.get(part.id, [])
            hit = next((m for m in matches if m["parent"] == parent and m["stem"] == stem), None)
            if not hit:
                ok = False
                break
            chosen.append(hit["path"])
        if not ok:
            continue
        for ex in extras:
            matches = matched_by_fid.get(ex.id, [])
            ex_base = Path(ex.path).stem.casefold()
            hit = next(
                (m for m in matches if m["parent"] == parent and (
                    m["stem"] == stem or m["stem"] == ex_base or m["stem"] == Path(stem).stem
                )),
                None,
            )
            if not hit:
                ok = False
                break
            chosen.append(hit["path"])
        if ok:
            return True, chosen
    return False, []


def _load_prior_map(catalog: Catalog, target_id: int, scope: str) -> dict:
    with catalog.db() as db:
        rows = db.execute(
            "SELECT * FROM archive_target_status WHERE target_id=? AND source_scope=?",
            (target_id, scope),
        ).fetchall()
    return {r["item_key"]: dict(r) for r in rows}


def _receipts_for_target(catalog: Catalog, target_root: str) -> dict[int, list[dict]]:
    by_file = defaultdict(list)
    with catalog.db() as db:
        rows = db.execute("SELECT file, modified, dest, sha, stamp FROM receipts").fetchall()
    for r in rows:
        try:
            if within(r["dest"], target_root):
                by_file[r["file"]].append(dict(r))
        except (ValueError, OSError):
            continue
    return by_file


def _ordinary_copy(f: File, candidates: list[File], ord_ids: set[int], target_root: str = "", target_prefix: str = "") -> File:
    if len(candidates) == 1 and candidates[0].kind == f.kind and candidates[0].source in ord_ids and not candidates[0].missing:
        c = candidates[0]
        if (not target_prefix or not os.path.normcase(c.path).startswith(target_prefix)) and (
            not target_root or target_prefix or not within(c.path, target_root)
        ):
            if f.kind != "extra" or os.path.splitext(c.path)[1].lower() == os.path.splitext(f.path)[1].lower():
                if not f.sha or not c.sha or c.sha == f.sha:
                    return c
    pool = [
        x for x in candidates
        if x.kind == f.kind and x.source in ord_ids and not x.missing
        and (not target_prefix or not os.path.normcase(x.path).startswith(target_prefix))
        and (not target_root or bool(target_prefix) or not within(x.path, target_root))
        and (f.kind != "extra" or os.path.splitext(x.path)[1].lower() == os.path.splitext(f.path)[1].lower())
        and (not f.sha or not x.sha or x.sha == f.sha)
    ]
    if not pool:
        return f
    return max(pool, key=lambda x: (x.available, -x.missing, -x.id))


def _dedupe_extras(item: Item, ord_ids: set[int] | None = None, target_root: str = "", target_prefix: str = "") -> list[File]:
    if not item.extras:
        return []
    seen = {}
    for ex in item.extras:
        if ord_ids is not None and ex.source not in ord_ids:
            continue
        if target_prefix:
            if os.path.normcase(ex.path).startswith(target_prefix):
                continue
        elif target_root and within(ex.path, target_root):
            continue
        key = (os.path.splitext(ex.path)[1].lower(), ex.sha or ex.id)
        cur = seen.get(key)
        if cur is None or (ex.available and not cur.available):
            seen[key] = ex
    return list(seen.values())


def claim_verify_seq(catalog: Catalog, target_id: int, scope: str) -> int:
    """Atomically bump and return the monotonic verification token for (target_id, scope)."""
    key = f"verify_seq:{target_id}:{scope}"
    with catalog.db() as db:
        row = db.execute("SELECT value FROM archive_meta WHERE key=?", (key,)).fetchone()
        seq = (int(row[0]) if row and str(row[0]).isdigit() else 0) + 1
        db.execute(
            "INSERT INTO archive_meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(seq)),
        )
        return seq


def _verify_commit_valid(
    db, target_id: int, initial_uid: str, scope: str, my_seq: int, commit_guard=None
) -> bool:
    if commit_guard is not None and not commit_guard():
        return False
    trow = db.execute(
        "SELECT uid, COALESCE(active, 1) AS active FROM archive_targets WHERE id=?",
        (target_id,),
    ).fetchone()
    if not trow or not trow["active"] or (initial_uid and trow["uid"] != initial_uid):
        return False
    key = f"verify_seq:{target_id}:{scope}"
    mrow = db.execute("SELECT value FROM archive_meta WHERE key=?", (key,)).fetchone()
    if mrow is not None and str(mrow[0]).isdigit() and int(mrow[0]) != my_seq:
        return False
    return True


def verify_target(
    catalog: Catalog,
    target_path_or_id,
    control: Control | None = None,
    *,
    source_id: int = 0,
    items: list[Item] | None = None,
    volume_fn=None,
    stat_fn=None,
    hash_fn=None,
    commit_guard=None,
    verify_seq: int | None = None,
    expected_uid: str = "",
) -> dict:
    """Re-verify every item in scope against target using fresh SHA-256 reads."""
    ctl = control or Control()
    vfn = volume_fn or volume_info
    sfn = stat_fn or media.local_stat
    hfn = hash_fn or _default_hash
    scope = scope_key(source_id)
    now = datetime.now().isoformat(" ", timespec="seconds")

    if isinstance(target_path_or_id, int):
        target = get_target(catalog, target_path_or_id)
        if not target:
            raise ValueError("未找到指定归档目标")
        target_root = target["root"]
    else:
        target_root = os.path.abspath(str(target_path_or_id))
        target = ensure_target(catalog, target_root, volume_fn=vfn)

    target_id = target["id"]
    initial_uid = expected_uid or target["uid"]
    my_seq = verify_seq if verify_seq is not None else claim_verify_seq(catalog, target_id, scope)

    def _stale_result() -> dict:
        return dict(
            target=get_target(catalog, target_id),
            online=True, confirmed=bool(target.get("confirmed", True)),
            unsafe=False, interrupted=False, is_snapshot=True, stale=True,
            checked_at=target.get("last_checked", ""), reason="核对请求已过期",
            counts=_counts_from_rows([]), rows=[], orphans=[], scan_errors=[],
        )

    safety = check_target_safety(catalog, target_root)
    scoped = scope_items(catalog, items, source_id=source_id)
    ord_ids = ordinary_source_ids(catalog)
    allowed_ids = ({source_id} & ord_ids) if source_id else ord_ids

    if not safety["online"] and safety["safe"]:
        with catalog.db() as db:
            if not _verify_commit_valid(db, target_id, initial_uid, scope, my_seq, commit_guard):
                return _stale_result()
            db.execute(
                "UPDATE archive_targets SET last_status='offline', last_note='目标未连接' WHERE id=?",
                (target_id,),
            )
        snap = load_snapshot(catalog, target_id, source_id=source_id, items=scoped)
        snap.update(online=False, unsafe=False, reason="目标未连接", is_snapshot=True)
        return snap

    if not safety["safe"]:
        with catalog.db() as db:
            if not _verify_commit_valid(db, target_id, initial_uid, scope, my_seq, commit_guard):
                return _stale_result()
            db.execute(
                "UPDATE archive_targets SET last_status='error', last_note=? WHERE id=?",
                (safety["reason"], target_id),
            )
        rows = [
            dict(
                item_key=item_key(it),
                item=it,
                main_file_id=it.main.id,
                status=STATUS_REVIEW,
                reason=safety["reason"],
                target_paths=[],
                checked_at=now,
                is_snapshot=False,
                import_seq=item_import_seq(it, ord_ids),
                evidence={},
            )
            for it in scoped
        ]
        return dict(
            target=get_target(catalog, target_id),
            online=safety["online"],
            confirmed=bool(target["confirmed"]),
            unsafe=True,
            interrupted=False,
            is_snapshot=False,
            checked_at=now,
            reason=safety["reason"],
            counts=_counts_from_rows(rows),
            rows=rows,
            orphans=[],
            scan_errors=[safety["reason"]],
        )

    # Check volume / directory identity against stored target record.
    try:
        vinfo = vfn(target_root)
    except OSError as exc:
        with catalog.db() as db:
            if not _verify_commit_valid(db, target_id, initial_uid, scope, my_seq, commit_guard):
                return _stale_result()
            db.execute(
                "UPDATE archive_targets SET last_status='offline', last_note=? WHERE id=?",
                (f"无法读取目标卷信息：{exc}", target_id),
            )
        snap = load_snapshot(catalog, target_id, source_id=source_id, items=scoped)
        snap.update(online=False, unsafe=False, reason=f"目标无法访问：{exc}", is_snapshot=True)
        return snap

    target = get_target(catalog, target_id)
    if not target or not target.get("active", 1) or target["uid"] != initial_uid:
        return _stale_result()
    if _identity_mismatch(target, vinfo) or not target["confirmed"]:
        with catalog.db() as db:
            if not _verify_commit_valid(db, target_id, initial_uid, scope, my_seq, commit_guard):
                return _stale_result()
            db.execute(
                "UPDATE archive_targets SET confirmed=0, last_status='identity_changed', "
                "last_note='同盘符换卷或目录已被替换，请重新确认并复查' WHERE id=?",
                (target_id,),
            )
        rows = [
            dict(
                item_key=item_key(it),
                item=it,
                main_file_id=it.main.id,
                status=STATUS_REVIEW,
                reason="目标身份已变化，请重新确认并复查",
                target_paths=[],
                checked_at=now,
                is_snapshot=False,
                import_seq=item_import_seq(it, ord_ids),
                evidence={},
            )
            for it in scoped
        ]
        return dict(
            target=get_target(catalog, target_id),
            online=True,
            confirmed=False,
            unsafe=False,
            interrupted=False,
            is_snapshot=False,
            checked_at=now,
            reason="目标身份已变化，请重新确认并复查",
            counts=_counts_from_rows(rows),
            rows=rows,
            orphans=[],
            scan_errors=[],
        )

    # Backfill initial volume identity if previously empty.
    if not target["volume"] and not target["volume_serial"] and not target["dir_ident"]:
        with catalog.db() as db:
            if _verify_commit_valid(db, target_id, initial_uid, scope, my_seq, commit_guard):
                db.execute(
                    "UPDATE archive_targets SET volume=?, volume_serial=?, dir_ident=? WHERE id=?",
                    (vinfo.get("dev", ""), vinfo.get("serial", ""), vinfo.get("dir_ident", ""), target_id),
                )

    target_by_ks, target_by_path, scan_errors = _target_file_index(Path(target_root), ctl, sfn)
    prior_map = _load_prior_map(catalog, target_id, scope)
    prior_by_fid = {}
    for ik, prow in prior_map.items():
        if prow["main_file_id"]:
            prior_by_fid[prow["main_file_id"]] = prow
        try:
            ev = json.loads(prow["evidence_json"] or "{}")
            for fid in ev.get("file_ids", []):
                prior_by_fid.setdefault(fid, prow)
        except ValueError:
            pass
    receipts_map = _receipts_for_target(catalog, target_root)

    # Memoize target hashes ONLY within this single verification pass.
    dest_hash_cache: dict[str, tuple[str, str]] = {}
    def hash_target(rec: dict) -> tuple[str, str]:
        norm = rec["norm"]
        if norm in dest_hash_cache:
            return dest_hash_cache[norm]
        try:
            sha = hfn(rec["path"], ctl.check, size=rec["size"], modified=rec["modified"], ident=rec["ident"])
            res = (sha, "")
        except Stopped:
            raise
        except OSError as exc:
            res = ("", str(exc))
        dest_hash_cache[norm] = res
        return res

    # Collect allowed-source (st_dev, st_ino) to reject hard links pointing to any file in scope.
    # Never include files from archive targets, target_root, or out-of-scope sources.
    source_inodes: set[tuple[int, int]] = set()
    for it in scoped:
        for f in it.files + _dedupe_extras(it, allowed_ids, target_root):
            if not f.available or f.source not in allowed_ids or within(f.path, target_root):
                continue
            try:
                st = sfn(f.path)
                if st.st_ino:
                    source_inodes.add((st.st_dev, st.st_ino))
            except OSError:
                continue

    claimed_paths: set[str] = set()
    rows = []
    interrupted = False
    total = len(scoped)

    try:
        for idx, it in enumerate(scoped):
            ctl.check()
            ctl.progress(f"正在核对归档目标  ·  {idx+1:,} / {total:,}", idx, total)
            ik = item_key(it)
            seq = item_import_seq(it, allowed_ids)
            extras = _dedupe_extras(it, allowed_ids, target_root)
            ord_parts = [_ordinary_copy(p, it.files, allowed_ids, target_root) for p in it.parts]
            req_files = list(ord_parts) + extras
            item_fids = {f.id for f in it.files + it.extras if f.source in allowed_ids} or {f.id for f in req_files}

            prior = prior_map.get(ik) or next((prior_by_fid[fid] for fid in item_fids if fid in prior_by_fid), None)
            prior_paths = []
            if prior and prior.get("status") == STATUS_VERIFIED:
                try:
                    prior_paths = json.loads(prior.get("target_paths_json") or "[]")
                except ValueError:
                    prior_paths = []
            item_receipts = [rc for fid in item_fids for rc in receipts_map.get(fid, [])]

            # Pairing conflict cannot be treated as verified or unarchived.
            if it.warning in ("配对待确认", "实况标识冲突"):
                rows.append(dict(
                    item_key=ik, item=it, main_file_id=it.main.id,
                    status=STATUS_REVIEW, reason=it.warning,
                    target_paths=prior_paths, checked_at=now, is_snapshot=False,
                    import_seq=seq, evidence=dict(file_ids=sorted(item_fids)),
                ))
                continue

            # Compute fresh SHA-256 on readable source files without opening cloud placeholders.
            src_hashes: dict[int, str] = {}
            src_stats: dict[int, object] = {}
            source_errors = []
            offline_parts = 0
            for f in req_files:
                if not f.available:
                    offline_parts += 1
                    continue
                try:
                    st = sfn(f.path)
                    if not stat.S_ISREG(st.st_mode):
                        raise OSError("不是普通文件")
                    src_stats[f.id] = st
                    sha = hfn(f.path, ctl.check, size=st.st_size, modified=st.st_mtime_ns, ident=identity(st))
                    src_hashes[f.id] = sha
                except Stopped:
                    raise
                except OSError as exc:
                    source_errors.append(f"{Path(f.path).name}: {exc}")

            # Check prior verified target paths and historical receipts first so vanished/tampered files become 待复核.
            stale_reason = ""
            checked_hist_paths = list(dict.fromkeys([*prior_paths, *(rc["dest"] for rc in item_receipts)]))
            receipt_sha_by_path = {normalized(rc["dest"]): rc["sha"] for rc in item_receipts if rc.get("sha")}
            for hp in checked_hist_paths:
                nhp = normalized(hp)
                rec = target_by_path.get(nhp)
                if rec is None:
                    stale_reason = "曾验证的目标文件已消失"
                    break
                if (rec["stat"].st_dev, rec["stat"].st_ino) in source_inodes and rec["stat"].st_ino:
                    stale_reason = "目标与源文件为硬链接，不算独立副本"
                    break
                dsha, derr = hash_target(rec)
                if derr:
                    stale_reason = f"历史目标文件读取失败：{derr}"
                    break
                expected_shas = set(src_hashes.values())
                rsha = receipt_sha_by_path.get(nhp)
                if rsha and dsha != rsha:
                    stale_reason = "目标内容已变化"
                    break
                if expected_shas and dsha not in expected_shas:
                    stale_reason = "目标内容已变化"
                    break

            # Find matching independent verified copies on target by (kind, size) -> fresh SHA-256.
            matched_by_fid: dict[int, list[dict]] = defaultdict(list)
            hardlink_conflict = False
            target_read_error = False
            for f in req_files:
                ssha = src_hashes.get(f.id)
                if not ssha:
                    continue
                for rec in target_by_ks.get((f.kind, f.size), []):
                    rst = rec["stat"]
                    if rst.st_ino and (rst.st_dev, rst.st_ino) in source_inodes:
                        hardlink_conflict = True
                        continue
                    dsha, derr = hash_target(rec)
                    if derr:
                        target_read_error = True
                        continue
                    if dsha == ssha:
                        matched_by_fid[f.id].append(rec)
                        claimed_paths.add(rec["norm"])

            matched_paths = sorted({m["path"] for ms in matched_by_fid.values() for m in ms})
            complete_group, group_paths = _match_complete_group(ord_parts, extras, matched_by_fid)
            missing_roles = []
            for role, label_txt in (("photo", "缺静图"), ("video", "缺动态片段")):
                role_parts = [p for p in ord_parts if p.kind == role]
                if role_parts and not any(matched_by_fid.get(p.id) for p in role_parts):
                    missing_roles.append(label_txt)
            if it.partial_view:
                if it.kind == "photo" and "缺动态片段" not in missing_roles:
                    missing_roles.append("缺动态片段")
                elif it.kind == "video" and "缺静图" not in missing_roles:
                    missing_roles.append("缺静图")
            if extras and not all(matched_by_fid.get(e.id) for e in extras):
                missing_roles.append("缺关联附件")

            if stale_reason:
                status, reason = STATUS_REVIEW, stale_reason
            elif hardlink_conflict and not complete_group:
                status, reason = STATUS_REVIEW, "目标与源文件为硬链接，不算独立副本"
            elif source_errors:
                status, reason = STATUS_REVIEW, f"源文件不可读，无法核验（{source_errors[0]}）"
            elif offline_parts:
                status, reason = STATUS_REVIEW, "来源离线，无法核验"
            elif target_read_error and not complete_group:
                status, reason = STATUS_REVIEW, "目标文件读取失败，证据不足"
            elif scan_errors and not complete_group and not matched_paths:
                status, reason = STATUS_REVIEW, "目标目录部分无法访问，无法确认未归档"
            elif complete_group and not it.partial_view and not it.warning:
                status, reason = STATUS_VERIFIED, "已核对完整副本"
                matched_paths = group_paths
            elif matched_paths:
                status = STATUS_PARTIAL
                if it.kind == "live" and not missing_roles:
                    reason = "实况静图与动态片段分散在不同目录"
                elif missing_roles:
                    reason = "、".join(missing_roles)
                elif it.warning:
                    reason = it.warning
                else:
                    reason = "仅部分组件通过核对"
            else:
                status = STATUS_UNARCHIVED
                reason = "日期待确认" if not it.stamp else (it.warning or "目标中无匹配副本")

            evidence = dict(
                source_scope=scope,
                item_kind=it.kind,
                file_ids=sorted(item_fids),
                components=[
                    dict(
                        role=f.kind,
                        file_id=f.id,
                        size=f.size,
                        modified=f.modified,
                        ident=f.ident,
                        sha=src_hashes.get(f.id, ""),
                        matched=[m["path"] for m in matched_by_fid.get(f.id, [])],
                    )
                    for f in req_files
                ],
                missing_roles=missing_roles,
                hardlink_conflict=hardlink_conflict,
                source_errors=source_errors,
            )
            rows.append(dict(
                item_key=ik,
                item=it,
                main_file_id=it.main.id,
                status=status,
                reason=reason,
                target_paths=matched_paths,
                checked_at=now,
                is_snapshot=False,
                import_seq=seq,
                evidence=evidence,
            ))
    except Stopped:
        interrupted = True
        done_keys = {r["item_key"] for r in rows}
        for it in scoped:
            ik = item_key(it)
            if ik in done_keys:
                continue
            rows.append(dict(
                item_key=ik,
                item=it,
                main_file_id=it.main.id,
                status=STATUS_REVIEW,
                reason="检查中断，请重新核对",
                target_paths=[],
                checked_at=now,
                is_snapshot=False,
                import_seq=item_import_seq(it, ord_ids),
                evidence=dict(file_ids=sorted(f.id for f in it.files)),
            ))

    orphans = []
    if not interrupted:
        for rec in target_by_path.values():
            if rec["norm"] not in claimed_paths:
                orphans.append(dict(
                    path=rec["path"],
                    kind=rec["kind"],
                    size=rec["size"],
                    sha=dest_hash_cache.get(rec["norm"], ("", ""))[0],
                    checked_at=now,
                ))

    with catalog.db() as db:
        if not _verify_commit_valid(db, target_id, initial_uid, scope, my_seq, commit_guard):
            return _stale_result()
        if not target_matches(target, vfn):
            db.execute("UPDATE archive_targets SET confirmed=0,last_status='identity_changed' WHERE id=?", (target_id,))
            mark_stale(db, target_id=target_id, reason="目标身份在核对中变化，请复查")
            for row in rows:
                row.update(status=STATUS_REVIEW, reason="目标身份在核对中变化，请复查")
            return dict(target=target, online=os.path.isdir(target_root), confirmed=False,
                        unsafe=False, interrupted=True, is_snapshot=True, checked_at=target["last_checked"],
                        reason="目标身份变化", rows=rows, counts=_counts_from_rows(rows), orphans=[], scan_errors=[])
        db.execute(
            "UPDATE archive_targets SET last_checked=?, last_status=?, last_note=? WHERE id=?",
            (
                now,
                "interrupted" if interrupted else ("error" if scan_errors else "ok"),
                "检查中断，请重新核对" if interrupted else (f"目标有 {len(scan_errors)} 处异常" if scan_errors else "核对完成"),
                target_id,
            ),
        )
        db.execute("DELETE FROM archive_target_status WHERE target_id=? AND source_scope=?", (target_id, scope))
        db.executemany(
            "INSERT INTO archive_target_status("
            "target_id, source_scope, item_key, main_file_id, status, reason, "
            "evidence_json, target_paths_json, checked_at, is_snapshot) "
            "VALUES(?,?,?,?,?,?,?,?,?,0)",
            [
                (
                    target_id, scope, r["item_key"], r["main_file_id"], r["status"], r["reason"],
                    json.dumps(r["evidence"], ensure_ascii=False),
                    json.dumps(r["target_paths"], ensure_ascii=False),
                    r["checked_at"],
                )
                for r in rows
            ],
        )
        if not interrupted:
            db.execute("DELETE FROM archive_target_orphans WHERE target_id=?", (target_id,))
            db.executemany(
                "INSERT OR REPLACE INTO archive_target_orphans(target_id, path, kind, size, sha, checked_at) "
                "VALUES(?,?,?,?,?,?)",
                [(target_id, o["path"], o["kind"], o["size"], o["sha"], o["checked_at"]) for o in orphans],
            )

    return dict(
        target=get_target(catalog, target_id),
        online=True,
        confirmed=True,
        unsafe=False,
        interrupted=interrupted,
        is_snapshot=False,
        checked_at=now,
        reason="检查中断" if interrupted else "",
        counts=_counts_from_rows(rows),
        rows=rows,
        orphans=orphans,
        scan_errors=scan_errors,
    )


def _snapshot_matches_item(
    item: Item, allowed_ids: set[int], sr: dict, target_root: str = "",
    ev: dict | None = None, target_prefix: str = "",
) -> tuple[bool, str]:
    """Ensure a persisted snapshot still matches the item's full current component set and versions."""
    if sr.get("status") == STATUS_REVIEW:
        return True, ""
    if item.warning in ("配对待确认", "实况标识冲突"):
        return False, item.warning
    if ev is None:
        try:
            ev = json.loads(sr.get("evidence_json") or "{}")
        except ValueError:
            return False, "快照证据损坏，请重新核对"
    ev_comps = ev.get("components")
    if not ev_comps:
        return False, "快照缺少完整组件证据，请重新核对"
    if ev.get("item_kind") and ev["item_kind"] != item.kind:
        return False, "项目类型或配对已变化，请重新核对"
    if len(item.parts) == 1 and not item.copies and not item.extras and len(ev_comps) == 1:
        f, previous = item.main, ev_comps[0]
        if (f.available and f.source in allowed_ids and f.kind == previous.get("role")
                and f.id == previous.get("file_id") and f.size == previous.get("size")
                and f.ident == previous.get("ident") and f.modified == previous.get("modified")
                and (not f.sha or not previous.get("sha") or previous["sha"] == f.sha)):
            return True, ""
    extras = _dedupe_extras(item, allowed_ids, target_root, target_prefix)
    ord_parts = [_ordinary_copy(p, item.files, allowed_ids, target_root, target_prefix) for p in item.parts]
    req_files = list(ord_parts) + extras
    if any(not f.available or f.source not in allowed_ids for f in req_files):
        return False, "来源不可用，请重新核对"
    if len(req_files) != len(ev_comps):
        return False, "项目组件已变化，请重新核对"
    ev_sig = sorted(
        (
            str(c.get("role", "")),
            int(c.get("file_id", 0) or 0),
            int(c.get("size", 0) or 0),
            int(c.get("modified", 0) or 0),
            str(c.get("ident", "") or ""),
        )
        for c in ev_comps
    )
    cur_sig = sorted((f.kind, f.id, f.size, f.modified, f.ident) for f in req_files)
    if cur_sig != ev_sig:
        if sorted(f.kind for f in req_files) != sorted(str(c.get("role", "")) for c in ev_comps):
            return False, "项目组件已变化，请重新核对"
        return False, "组件或主副本版本已变化，请重新核对"
    ev_sha_by_fid = {int(c.get("file_id", 0) or 0): str(c.get("sha", "") or "") for c in ev_comps}
    for f in req_files:
        es = ev_sha_by_fid.get(f.id, "")
        if es and f.sha and es != f.sha:
            return False, "组件内容摘要已变化，请重新核对"
    return True, ""


def load_snapshot(catalog: Catalog, target_path_or_id, *, source_id: int = 0,
                  items: list[Item] | None = None, include_evidence: bool = True) -> dict:
    """Load persisted target status snapshot without touching source or target disks."""
    target = get_target(catalog, target_path_or_id)
    if not target:
        return dict(
            target=None, online=False, confirmed=False, unsafe=False, interrupted=False,
            is_snapshot=True, checked_at="", reason="请选择归档目录",
            counts=_counts_from_rows([]), rows=[], orphans=[], scan_errors=[],
        )
    scope = scope_key(source_id)
    scoped = scope_items(catalog, items, source_id=source_id)
    ord_ids = ordinary_source_ids(catalog)
    allowed_ids = ({source_id} & ord_ids) if source_id else ord_ids
    troot = target["root"]
    troot_prefix = normalized(troot).rstrip("\\/") + os.sep if troot else ""
    with catalog.db() as db:
        snap_rows = {}
        snap_by_fid = {}
        for r in db.execute(
            "SELECT item_key, main_file_id, status, reason, evidence_json, target_paths_json, checked_at "
            "FROM archive_target_status WHERE target_id=? AND source_scope=?",
            (target["id"], scope),
        ):
            sr = dict(r)
            snap_rows[sr["item_key"]] = sr
            if sr["main_file_id"]:
                snap_by_fid[sr["main_file_id"]] = sr
        orphans = [
            dict(r) for r in db.execute(
                "SELECT path, kind, size, sha, checked_at FROM archive_target_orphans WHERE target_id=? ORDER BY path",
                (target["id"],),
            )
        ]

    # Lazily index secondary file_ids only if any item misses exact item_key and main_file_id lookup.
    ev_by_ik: dict[str, dict] = {}
    fid_expanded = False

    def _expand_fids():
        nonlocal fid_expanded
        if fid_expanded:
            return
        fid_expanded = True
        for sr_ik, sr_v in snap_rows.items():
            raw_ev = sr_v["evidence_json"] or ""
            if not raw_ev or raw_ev == "{}":
                continue
            try:
                ev_obj = json.loads(raw_ev)
            except ValueError:
                continue
            ev_by_ik[sr_ik] = ev_obj
            for fid in ev_obj.get("file_ids", []):
                snap_by_fid.setdefault(fid, sr_v)

    rows = []
    for it in scoped:
        ik = item_key(it)
        sr = snap_rows.get(ik)
        if sr is None:
            in_scope_files = [f for f in it.files if f.source in allowed_ids] or list(it.parts)
            sr = next((snap_by_fid[f.id] for f in in_scope_files if f.id in snap_by_fid), None)
            if sr is None and snap_rows and not fid_expanded:
                _expand_fids()
                sr = next((snap_by_fid[f.id] for f in in_scope_files if f.id in snap_by_fid), None)
        if sr:
            raw_tp = sr["target_paths_json"] or "[]"
            if raw_tp == "[]":
                tpaths = []
            else:
                try:
                    tpaths = json.loads(raw_tp)
                except ValueError:
                    tpaths = []
            sr_ik = sr["item_key"]
            ev = ev_by_ik.get(sr_ik)
            if ev is None:
                raw_ev = sr["evidence_json"] or "{}"
                try:
                    ev = json.loads(raw_ev) if raw_ev != "{}" else {}
                except ValueError:
                    ev = {}
            matched_ok, mismatch_reason = _snapshot_matches_item(it, allowed_ids, sr, troot, ev=ev, target_prefix=troot_prefix)
            row_status = sr["status"] if matched_ok else STATUS_REVIEW
            row_reason = sr["reason"] if matched_ok else mismatch_reason
            rows.append(dict(
                item_key=ik,
                item=it,
                main_file_id=it.main.id,
                status=row_status,
                reason=row_reason,
                target_paths=tpaths,
                checked_at=sr["checked_at"],
                is_snapshot=True,
                import_seq=item_import_seq(it, allowed_ids),
                evidence=ev if include_evidence else {},
            ))
        else:
            rows.append(dict(
                item_key=ik,
                item=it,
                main_file_id=it.main.id,
                status=STATUS_REVIEW,
                reason="尚未核对",
                target_paths=[],
                checked_at="",
                is_snapshot=True,
                import_seq=item_import_seq(it, allowed_ids),
                evidence={},
            ))
    safety = check_target_safety(catalog, target["root"])
    confirmed = bool(target["confirmed"])
    if safety["online"] and safety["safe"]:
        confirmed = target_matches(target)
    if not safety["online"] or not confirmed or not safety["safe"]:
        for row in rows:
            row["previous_status"] = row["status"]
            row.update(status=STATUS_REVIEW, reason="目标未连接或身份未确认，请重新核对")
    return dict(
        target=target,
        online=safety["online"],
        confirmed=confirmed,
        unsafe=not safety["safe"],
        interrupted=(target["last_status"] == "interrupted"),
        is_snapshot=True,
        checked_at=target["last_checked"],
        reason=target["last_note"] if not safety["safe"] or target["last_status"] in ("offline", "identity_changed", "interrupted") else "",
        counts=_counts_from_rows(rows),
        rows=rows,
        orphans=orphans,
        scan_errors=[],
    )


def mark_stale(catalog_or_db, *, target_id: int | None = None, file_ids: list[int] | None = None,
               reason: str = "图库已变化，请重新核对") -> None:
    """Downgrade affected target snapshots to review while preserving prior target_paths."""
    def _apply(db):
        if target_id is not None:
            db.execute(
                "UPDATE archive_target_status SET status=?, reason=?, is_snapshot=1 WHERE target_id=?",
                (STATUS_REVIEW, reason, target_id),
            )
            return
        if not file_ids:
            db.execute(
                "UPDATE archive_target_status SET status=?, reason=?, is_snapshot=1",
                (STATUS_REVIEW, reason),
            )
            return
        wanted = set(file_ids)
        rows = db.execute("SELECT target_id, source_scope, item_key, main_file_id, evidence_json FROM archive_target_status").fetchall()
        updates = []
        for r in rows:
            hit = r["main_file_id"] in wanted
            if not hit:
                try:
                    ev = json.loads(r["evidence_json"] or "{}")
                    ev_ids = set(ev.get("file_ids", []))
                    for comp in ev.get("components", []):
                        if comp.get("file_id"):
                            ev_ids.add(int(comp["file_id"]))
                    hit = bool(wanted.intersection(ev_ids))
                except ValueError:
                    pass
            if hit:
                updates.append((STATUS_REVIEW, reason, r["target_id"], r["source_scope"], r["item_key"]))
        if updates:
            db.executemany(
                "UPDATE archive_target_status SET status=?, reason=?, is_snapshot=1 "
                "WHERE target_id=? AND source_scope=? AND item_key=?",
                updates,
            )

    if isinstance(catalog_or_db, Catalog):
        with catalog_or_db.db() as db:
            _apply(db)
    else:
        _apply(catalog_or_db)


def latest_execution_map(catalog: Catalog, target_id: int, source_id: int = 0) -> dict[str, dict]:
    """Return latest batch execution outcome per item_key for auxiliary filtering (non-additive)."""
    with catalog.db() as db:
        has_tbl = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_batch_items'"
        ).fetchone()
        if not has_tbl:
            return {}
        rows = db.execute(
            """SELECT bi.item_key, bi.result, bi.reason, bi.batch_id, b.started_at, b.source_scope, bi.components_snapshot_json
               FROM archive_batch_items bi
               JOIN archive_batches b ON b.batch_id = bi.batch_id
               WHERE b.target_id=? AND bi.result IN ('copied','existing','partial','pending','failed','unexecuted')
               ORDER BY b.started_at DESC, bi.id DESC""",
            (target_id,),
        ).fetchall()
    result = {}
    for r in rows:
        if source_id:
            if r["source_scope"] not in ("all", scope_key(source_id)):
                continue
            if r["source_scope"] == "all":
                try:
                    if not any(c.get("source_id") == source_id for c in json.loads(r["components_snapshot_json"])):
                        continue
                except (TypeError, ValueError, AttributeError):
                    continue
        ik = r["item_key"]
        if ik and ik not in result:
            result[ik] = dict(
                result=r["result"],
                reason=r["reason"],
                batch_id=r["batch_id"],
                started_at=r["started_at"],
            )
    return result
