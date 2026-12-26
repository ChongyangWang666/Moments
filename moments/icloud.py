"""Read-only iCloud Photos inventory, local comparison, and resumable batch hydration.

Design guarantees:
- Never asks for or stores Apple account credentials.
- Never opens, hashes, reads EXIF from, or thumbnails a cloud placeholder file.
- Keeps iCloud inventory records in dedicated icloud_* tables separate from the local timeline.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import stat
from collections import defaultdict
from datetime import datetime
from uuid import uuid4

from . import media
from .library import Control, Stopped, identity, normalized, verified_digest, within

# Win32 file attributes relevant to Cloud Files placeholders
FILE_ATTRIBUTE_OFFLINE = 0x00001000
FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x00040000
FILE_ATTRIBUTE_PINNED = 0x00080000
FILE_ATTRIBUTE_UNPINNED = 0x00100000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x00400000
REMOTE_ATTRS = FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS

IO_REPARSE_TAG_CLOUD_MASK = 0xFFFF0FFF
IO_REPARSE_TAG_CLOUD = 0x9000001A

# Windows Cloud Filter API constants
CF_PLACEHOLDER_STATE_NO_STATES = 0x00000000
CF_PLACEHOLDER_STATE_PLACEHOLDER = 0x00000001
CF_PLACEHOLDER_STATE_SYNC_ROOT = 0x00000002
CF_PLACEHOLDER_STATE_ESSENTIAL_PROP_PRESENT = 0x00000004
CF_PLACEHOLDER_STATE_IN_SYNC = 0x00000008
CF_PLACEHOLDER_STATE_PARTIAL = 0x00000010
CF_PLACEHOLDER_STATE_PARTIALLY_ON_DISK = 0x00000020
CF_PLACEHOLDER_STATE_INVALID = 0xFFFFFFFF

CF_PIN_STATE_UNSPECIFIED = 0
CF_PIN_STATE_PINNED = 1
CF_PIN_STATE_UNPINNED = 2
CF_PIN_STATE_EXCLUDED = 3
CF_PIN_STATE_INHERIT = 4

CF_PLACEHOLDER_INFO_STANDARD = 1
CF_HYDRATE_FLAG_NONE = 0
CF_SET_PIN_FLAG_NONE = 0

FILE_READ_DATA = 0x0001
FILE_READ_ATTRIBUTES = 0x0080
FILE_WRITE_ATTRIBUTES = 0x0100
FILE_SHARE_ALL = 0x0007
OPEN_EXISTING = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
ERROR_MORE_DATA = 234

ICLOUD_DIR_NAMES = ("icloudphotos", "icloud照片", "icloud相片", "icloud相簿")

CLOUD_LABELS = {
    "cloud_only": "仅云端",
    "downloading": "下载中",
    "downloaded": "已下载",
    "pinned": "已固定",
    "unknown": "状态未知",
}
LOCAL_LABELS = {
    "verified": "已校验相同",
    "suspected": "可能已有",
    "missing": "未找到",
    "offline": "来源离线",
    "insufficient": "信息不足",
}
ARCHIVE_LABELS = {
    "unset": "未选目录",
    "verified": "已校验",
    "partial": "缺件",
    "not_copied": "未复制",
    "review": "待复核",
    "copying": "复制中",
    "failed": "失败",
}
BATCH_STATE_LABELS = {
    "pending": "待下载",
    "requested": "已提交下载",
    "downloaded": "已下载",
    "pinned": "已固定",
    "manual": "待手动下载",
    "failed": "失败",
    "skipped_local": "已有本地副本",
}
KIND_LABELS = {
    "photo": "照片",
    "video": "视频",
    "extra": "附件",
}
MODE_LABELS = {
    "sync": "同步目录",
    "manual": "手动批次",
}

_CLDAPI = None
_KERNEL32 = None
_API_TRIED = False


class _CFPlaceholderStandardInfo(ctypes.Structure):
    _fields_ = [
        ("OnDiskDataSize", ctypes.c_int64),
        ("ValidatedDataSize", ctypes.c_int64),
        ("ModifiedDataSize", ctypes.c_int64),
        ("PropertiesSize", ctypes.c_int64),
        ("PinState", ctypes.c_int32),
        ("InSyncState", ctypes.c_int32),
        ("FileId", ctypes.c_int64),
        ("SyncRootFileId", ctypes.c_int64),
        ("FileIdentityLength", ctypes.c_uint32),
        ("FileIdentity", ctypes.c_ubyte * 1),
    ]


def _win_apis():
    global _CLDAPI, _KERNEL32, _API_TRIED
    if os.name != "nt":
        return None, None
    if not _API_TRIED:
        _API_TRIED = True
        try:
            cld = ctypes.WinDLL("cldapi.dll", use_last_error=True)
            k32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)

            k32.CreateFileW.restype = wintypes.HANDLE
            k32.CreateFileW.argtypes = [
                wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
            ]
            k32.CloseHandle.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]

            cld.CfGetPlaceholderStateFromAttributeTag.restype = wintypes.DWORD
            cld.CfGetPlaceholderStateFromAttributeTag.argtypes = [wintypes.DWORD, wintypes.DWORD]

            cld.CfGetPlaceholderInfo.restype = ctypes.c_long
            cld.CfGetPlaceholderInfo.argtypes = [
                wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
            ]

            cld.CfSetPinState.restype = ctypes.c_long
            cld.CfSetPinState.argtypes = [
                wintypes.HANDLE, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p,
            ]

            cld.CfHydratePlaceholder.restype = ctypes.c_long
            cld.CfHydratePlaceholder.argtypes = [
                wintypes.HANDLE, ctypes.c_int64, ctypes.c_int64,
                wintypes.DWORD, ctypes.c_void_p,
            ]

            _CLDAPI, _KERNEL32 = cld, k32
        except OSError:
            _CLDAPI, _KERNEL32 = None, None
    return _CLDAPI, _KERNEL32


def is_cloud_reparse(tag):
    return bool(tag) and (int(tag) & IO_REPARSE_TAG_CLOUD_MASK) == IO_REPARSE_TAG_CLOUD


def is_icloud_name(path):
    return any(p.casefold().replace(" ", "") in ICLOUD_DIR_NAMES for p in Path(path).parts)


def is_hydrated(cloud_state):
    return cloud_state in ("downloaded", "pinned")


def classify_placeholder(attrs, reparse_tag, size, on_disk=-1, pin_state=0, cf_state=None):
    """Map Win32 attributes + Cloud Filter state into one of the five cloud states."""
    attrs = int(attrs or 0)
    reparse_tag = int(reparse_tag or 0)
    size = int(size or 0)
    on_disk = -1 if on_disk is None else int(on_disk)
    pin_state = int(pin_state or 0)
    remote_flag = bool(attrs & REMOTE_ATTRS)
    is_pinned = bool(attrs & FILE_ATTRIBUTE_PINNED) or pin_state == CF_PIN_STATE_PINNED
    cloud_tag = is_cloud_reparse(reparse_tag)

    if cf_state is not None and cf_state != CF_PLACEHOLDER_STATE_INVALID:
        partial_state = bool(cf_state & (CF_PLACEHOLDER_STATE_PARTIAL | CF_PLACEHOLDER_STATE_PARTIALLY_ON_DISK))
        is_ph = bool(cf_state & CF_PLACEHOLDER_STATE_PLACEHOLDER)
        partial_bytes = (is_ph or cloud_tag or partial_state or remote_flag) and (0 < on_disk < size)
        zero_cloud_bytes = is_ph and size > 0 and on_disk == 0
        if partial_bytes:
            return "downloading"
        if partial_state or remote_flag or zero_cloud_bytes:
            return "downloading" if is_pinned else "cloud_only"
        if is_ph:
            return "pinned" if is_pinned else "downloaded"

    if remote_flag:
        if is_pinned or (0 < on_disk < size):
            return "downloading"
        return "cloud_only"
    if (attrs & FILE_ATTRIBUTE_REPARSE_POINT) and not cloud_tag:
        return "unknown"
    if cloud_tag and 0 < on_disk < size:
        return "downloading"
    if cloud_tag and size > 0 and on_disk == 0:
        return "downloading" if is_pinned else "cloud_only"
    if is_pinned:
        return "pinned"
    return "downloaded"


def _win_cf_probe(path, attrs, reparse_tag):
    cld, k32 = _win_apis()
    if cld is None:
        return None, -1, 0
    try:
        cf_state = int(cld.CfGetPlaceholderStateFromAttributeTag(int(attrs), int(reparse_tag)))
        if cf_state == CF_PLACEHOLDER_STATE_INVALID:
            cf_state = None
    except OSError:
        cf_state = None
    on_disk, pin_state = -1, 0
    if not (cf_state and (cf_state & CF_PLACEHOLDER_STATE_PLACEHOLDER)) and not is_cloud_reparse(reparse_tag):
        return cf_state, on_disk, pin_state
    handle = k32.CreateFileW(
        str(path), FILE_READ_ATTRIBUTES, FILE_SHARE_ALL, None, OPEN_EXISTING,
        FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS, None,
    )
    if handle in (None, 0, INVALID_HANDLE_VALUE):
        return cf_state, on_disk, pin_state
    try:
        buf_size = 512
        for _ in range(2):
            buf = ctypes.create_string_buffer(buf_size)
            returned = wintypes.DWORD(0)
            hr = cld.CfGetPlaceholderInfo(handle, CF_PLACEHOLDER_INFO_STANDARD, buf, buf_size, ctypes.byref(returned))
            if hr >= 0:
                info = _CFPlaceholderStandardInfo.from_buffer(buf)
                on_disk = int(info.OnDiskDataSize)
                pin_state = int(info.PinState)
                break
            winerr = hr & 0xFFFF
            if winerr == ERROR_MORE_DATA and returned.value > buf_size and returned.value <= 65536:
                buf_size = int(returned.value)
                continue
            break
    finally:
        k32.CloseHandle(handle)
    return cf_state, on_disk, pin_state


def probe_file(path, cf_info_fn=None):
    """Inspect a file's cloud placeholder state without reading or hydrating its data."""
    st = os.lstat(path)
    attrs = int(getattr(st, "st_file_attributes", 0) or 0)
    reparse_tag = int(getattr(st, "st_reparse_tag", 0) or 0)
    size = int(st.st_size)
    modified = int(st.st_mtime_ns)
    if not stat.S_ISREG(st.st_mode):
        return dict(
            size=size, modified=modified, attrs=attrs, reparse_tag=reparse_tag,
            on_disk=-1, pin_state=0, cloud_state="unknown", error="非常规文件",
        )
    cf_state, on_disk, pin_state = None, -1, 0
    if cf_info_fn is not None:
        cf_state, on_disk, pin_state = cf_info_fn(path, attrs, reparse_tag)
    elif os.name == "nt" and ((attrs & FILE_ATTRIBUTE_REPARSE_POINT) or is_cloud_reparse(reparse_tag)):
        cf_state, on_disk, pin_state = _win_cf_probe(path, attrs, reparse_tag)
    state = classify_placeholder(attrs, reparse_tag, size, on_disk=on_disk, pin_state=pin_state, cf_state=cf_state)
    return dict(
        size=size, modified=modified, attrs=attrs, reparse_tag=reparse_tag,
        on_disk=on_disk, pin_state=pin_state, cloud_state=state, error="",
    )


def _registry_icloud_roots():
    if os.name != "nt":
        return []
    import winreg
    found = []
    hives = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\SyncRootManager"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\SyncRootManager"),
    )
    for hive, subkey in hives:
        try:
            with winreg.OpenKey(hive, subkey) as root_key:
                count = winreg.QueryInfoKey(root_key)[0]
                for idx in range(count):
                    try:
                        name = winreg.EnumKey(root_key, idx)
                        with winreg.OpenKey(root_key, name) as item_key:
                            display = ""
                            try:
                                display = str(winreg.QueryValueEx(item_key, "DisplayNameResource")[0])
                            except OSError:
                                pass
                            combined = (name + " " + display).casefold()
                            if "icloud" not in combined and "apple" not in combined:
                                continue
                            with winreg.OpenKey(item_key, "UserSyncRoots") as roots_key:
                                vcount = winreg.QueryInfoKey(roots_key)[1]
                                for vi in range(vcount):
                                    _, val, _ = winreg.EnumValue(roots_key, vi)
                                    if val:
                                        found.append((str(val), "系统同步根注册表"))
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def detect_icloud_dirs(home=None, registry_fn=None):
    """Detect candidate Windows iCloud Photos directories without auto-adding them."""
    candidates = []
    seen = set()

    def consider(raw, origin):
        try:
            p = Path(raw).expanduser()
        except (OSError, ValueError):
            return
        if not p.is_dir():
            return
        # Prefer the Photos child folder when a sync root wraps Photos + Shared.
        for child in ("Photos", "照片"):
            sub = p / child
            if sub.is_dir():
                key = normalized(sub)
                if key not in seen:
                    seen.add(key)
                    candidates.append(dict(path=str(sub.resolve()), origin=origin, has_photos_subdir=True))
                return
        key = normalized(p)
        if key not in seen:
            seen.add(key)
            candidates.append(dict(path=str(p.resolve()), origin=origin, has_photos_subdir=False))

    reg_entries = registry_fn() if registry_fn is not None else _registry_icloud_roots()
    for raw, origin in reg_entries:
        consider(raw, origin)

    base = Path(home) if home is not None else Path.home()
    for rel in (
        "iCloudPhotos/Photos",
        "iCloudPhotos",
        "Pictures/iCloud Photos/Photos",
        "Pictures/iCloud Photos",
        "Pictures/iCloud照片/Photos",
        "Pictures/iCloud照片",
    ):
        consider(base / rel, "默认目录")
    return candidates


def list_roots(catalog, active=True):
    with catalog.db() as db:
        sql = "SELECT * FROM icloud_roots" + (" WHERE enabled=1" if active else "") + " ORDER BY id"
        return [dict(r) for r in db.execute(sql)]


def add_root(catalog, path, mode="sync"):
    if mode not in ("sync", "manual"):
        raise ValueError("未知的 iCloud 目录类型")
    root = Path(path).resolve()
    if not root.is_dir() or within(root, catalog.folder):
        raise ValueError("请选择有效的目录")
    if mode == "sync":
        with catalog.db() as db:
            for src in db.execute("SELECT root FROM sources WHERE archive=1 AND enabled=1"):
                aroot = Path(src["root"]).resolve()
                if within(root, aroot) or within(aroot, root):
                    raise ValueError("该目录已登记为归档目录，不能作为 iCloud 同步目录")
    note = "仅覆盖此手动下载批次，无云端全量清单" if mode == "manual" else "仅盘点 Windows 可见条目，不代表完整云端清单"
    with catalog.db() as db:
        db.execute(
            """INSERT INTO icloud_roots(root,key,mode,enabled,note) VALUES(?,?,?,1,?)
               ON CONFLICT(key) DO UPDATE SET enabled=1,mode=excluded.mode,note=excluded.note""",
            (str(root), normalized(root), mode, note),
        )
        return db.execute("SELECT id FROM icloud_roots WHERE key=?", (normalized(root),)).fetchone()[0]


def remove_root(catalog, root_id):
    with catalog.db() as db:
        db.execute("UPDATE icloud_roots SET enabled=0 WHERE id=?", (root_id,))


def _safe_local_digest_and_meta(path, size, modified, prev, control, read_exif):
    """Read metadata & SHA-256 ONLY after re-confirming the file is fully local."""
    st = media.local_stat(path)
    attrs = int(getattr(st, "st_file_attributes", 0) or 0)
    if attrs & REMOTE_ATTRS:
        raise OSError("文件仍是云端占位")
    if (int(st.st_size), int(st.st_mtime_ns)) != (int(size), int(modified)):
        raise OSError("文件在盘点期间发生变化")
    # A local replacement can preserve size and timestamp. Only metadata may be
    # reused, and only when the freshly read content still matches.
    sha = media.digest(path, control.check)
    st2 = media.local_stat(path)
    if (st2.st_size, st2.st_mtime_ns, identity(st2)) != (st.st_size, st.st_mtime_ns, identity(st)):
        raise OSError("文件在校验期间发生变化")
    reuse = (
        prev is not None
        and prev["sha"] == sha
        and is_hydrated(prev["cloud_state"])
        and prev["size"] == size
        and prev["modified"] == modified
        and not prev["error"]
    )
    date_taken = prev["date_taken"] if reuse else ""
    date_source = prev["date_source"] if reuse else ""
    cid = prev["cid"] if reuse else ""
    err = ""
    if not date_taken or not cid:
        if read_exif and media.kind(path) in ("photo", "video"):
            info = media.metadata(path)
            if info.get("taken"):
                date_taken = info["taken"]
                date_source = info.get("evidence") or "内嵌拍摄时间"
            if info.get("cid"):
                cid = info["cid"]
            if info.get("error"):
                err = info["error"]
        if not date_taken:
            hint = media.date_hint(path)
            if hint:
                date_taken = hint
                date_source = "文件名/目录日期建议"
            else:
                date_taken = ""
                date_source = "日期未知（未找到拍摄信息）"
    return sha, date_taken, date_source, cid, err


def _live_relations(entries):
    """Resolve pairs in the whole root. Same stem alone is never proof."""
    by_cid = defaultdict(list)
    by_stem = defaultdict(list)
    links = {}
    for e in entries:
        if e["kind"] == "extra":
            links[e["id"]] = ("关联附件", None)
            continue
        if e["cid"]:
            by_cid[e["root_id"], e["cid"]].append(e)
        by_stem[e["root_id"], normalized(Path(e["path"]).parent), e["stem"]].append(e)
    for group in by_cid.values():
        versions = {(r["kind"], r["sha"] or r["id"]): r for r in group}
        roles = {r["kind"]: r for r in versions.values()}
        for e in group:
            photo = e["kind"] == "photo"
            if len(versions) == len(roles) == 2:
                links[e["id"]] = ("实况成对" if photo else "实况短片",
                                  roles["video" if photo else "photo"])
            elif len(versions) > 1:
                links[e["id"]] = ("配对待确认", None)
            else:
                links[e["id"]] = ("实况缺短片" if photo else "实况缺静图", None)
    for group in by_stem.values():
        unmatched = [e for e in group if not links.get(e["id"], ("", None))[1]]
        if len({r["kind"] for r in unmatched}) < 2:
            continue
        if len(unmatched) > 2:
            note = "配对待确认"
        elif all(r["cid"] for r in unmatched):
            note = "实况标识冲突"
        else:
            note = "疑似实况"
        for e in unmatched:
            links[e["id"]] = (note, None)
    return links


def reset_archive_scope(catalog, archive_target, *, rechecking=()):
    """Never reuse a comparison for a different folder, even after a cancelled job."""
    key = normalized(archive_target) if archive_target else ""
    status, detail = (("review", "请复查当前归档目录") if key else ("unset", "未选择归档目录"))
    with catalog.db() as db:
        affected = [(row["id"],) for row in db.execute("SELECT id,compared_target FROM icloud_roots")
                    if row["id"] in rechecking or row["compared_target"] != key]
        if affected:
            db.executemany("UPDATE icloud_entries SET archive_status=?,archive_detail=? WHERE root_id=?",
                           [(status, detail, rid) for rid, in affected])
            db.executemany("UPDATE icloud_roots SET compared_target=? WHERE id=?",
                           [(key, rid) for rid, in affected])


def compare_entries(catalog, root_id=None, archive_target="", control: Control | None = None):
    """Recompute independent Question 2 (local copies) and Question 3 (archive status)."""
    roots = {r["id"]: r for r in list_roots(catalog, active=True)}
    if root_id is not None:
        roots = {k: v for k, v in roots.items() if k == root_id}
    if not roots:
        return dict(total=0, verified=0, suspected=0, missing=0, offline=0, insufficient=0)

    reset_archive_scope(catalog, archive_target, rechecking=roots)
    target_norm = ""
    target_exists = False
    if archive_target:
        try:
            target_path = Path(archive_target).resolve()
            target_norm = str(target_path)
            target_exists = target_path.is_dir()
        except OSError:
            target_norm = str(archive_target)
            target_exists = False

    with catalog.db() as db:
        local_sources = [dict(r) for r in db.execute("SELECT id,root,status,archive FROM sources WHERE enabled=1")]
        all_files = [
            dict(r) for r in db.execute(
                """SELECT id,source,path,kind,size,modified,ident,sha,cid,available,missing
                   FROM files WHERE trashed=0 AND missing=0
                   AND source IN (SELECT id FROM sources WHERE enabled=1)"""
            )
        ]
        receipts = [dict(r) for r in db.execute("SELECT file,dest,sha FROM receipts")] if target_norm else []
        placeholders = ",".join("?" for _ in roots)
        entries = [
            dict(r) for r in db.execute(
                f"SELECT * FROM icloud_entries WHERE root_id IN ({placeholders}) ORDER BY id",
                tuple(roots),
            )
        ]

    # Map source online state
    source_offline = {
        s["id"]: (s["status"] == "离线" or not os.path.isdir(s["root"]))
        for s in local_sources
    }
    archive_source_ids = set()
    if target_norm:
        for s in local_sources:
            if within(s["root"], target_norm) or within(target_norm, s["root"]):
                archive_source_ids.add(s["id"])

    # Recheck SHA-256 only for available local/archive files whose (kind, size)
    # matches a hydrated iCloud entry (never touches cloud placeholders or offline drives).
    hydrated_sizes = {
        (e["kind"], int(e["size"]))
        for e in entries
        if is_hydrated(e["cloud_state"]) and e["sha"] and e["size"] and int(e["size"]) > 0
    }
    sync_root_paths = [r["root"] for r in list_roots(catalog, active=True) if r["mode"] == "sync"]
    # Cached hashes and receipts only locate candidates. Recheck current bytes before
    # reporting a verified copy, including same-size replacements with preserved dates.
    sha_updates = []
    only_root = next(iter(roots.values()))["root"] if len(roots) == 1 else None
    for index, f in enumerate(all_files):
        old_sha, f["sha"] = f["sha"], ""
        if control is not None:
            control.check()
        if (f["kind"], f["size"]) not in hydrated_sizes:
            continue
        if not f["available"] or source_offline.get(f["source"]):
            continue
        if only_root and within(f["path"], only_root):
            continue
        if any(within(f["path"], sr) for sr in sync_root_paths):
            continue
        if control is not None:
            control.progress(f"核对现有副本  ·  {index+1:,} / {len(all_files):,}", index, len(all_files))
        try:
            digest = verified_digest(f["path"], control.check if control else (lambda: None),
                                     size=f["size"], modified=f["modified"], ident=f["ident"])
        except OSError:
            continue
        f["sha"] = digest
        if digest != old_sha:
            sha_updates.append((digest, f["id"], f["modified"]))
    if sha_updates:
        with catalog.db() as db:
            db.executemany("UPDATE files SET sha=? WHERE id=? AND modified=?", sha_updates)

    # Pre-index files inside the chosen archive target (Question 3)
    arch_by_sha = defaultdict(list)
    arch_by_name_size = defaultdict(list)
    arch_has_indexed = False
    if target_norm and target_exists:
        for f in all_files:
            if within(f["path"], target_norm):
                arch_has_indexed = True
                p = Path(f["path"])
                parent = normalized(p.parent)
                stem = p.stem.casefold()
                if f["sha"]:
                    arch_by_sha[(f["kind"], f["sha"])].append((f["path"], stem, parent))
                if f["size"] and f["size"] > 0:
                    arch_by_name_size[(f["kind"], p.name.casefold(), int(f["size"]))].append((f["path"], stem, parent))
    receipt_by_sha = {rc["sha"]: rc["dest"] for rc in receipts
                      if rc["sha"] and target_norm and within(rc["dest"], target_norm)}
    live_links = _live_relations(entries)

    # Build per-root local indices excluding that iCloud root itself
    local_indices_cache = {}
    def get_local_index(rid):
        if rid in local_indices_cache:
            return local_indices_cache[rid]
        sync_root = roots[rid]["root"]
        other_sources = [s for s in local_sources if not within(s["root"], sync_root)]
        other_offline = [s for s in other_sources if source_offline.get(s["id"])]
        by_sha = defaultdict(list)
        by_cid = defaultdict(list)
        by_name_size = defaultdict(list)
        by_size = defaultdict(list)
        for f in all_files:
            if within(f["path"], sync_root):
                continue
            p = Path(f["path"])
            avail = bool(f["available"]) and not source_offline.get(f["source"])
            tag = "归档副本" if f["source"] in archive_source_ids else "本地副本"
            rec = (f["id"], f["path"], avail, tag)
            if f["sha"]:
                by_sha[(f["kind"], f["sha"])].append(rec)
            if f["cid"]:
                by_cid[(f["kind"], f["cid"])].append(rec)
            sz = int(f["size"] or 0)
            if sz > 0:
                by_name_size[(f["kind"], p.name.casefold(), sz)].append(rec)
                by_size[(f["kind"], sz)].append(rec)
        idx = (len(other_sources), len(other_offline), by_sha, by_cid, by_name_size, by_size)
        local_indices_cache[rid] = idx
        return idx

    def pick_best(matches):
        # Prefer online copies first for clearer actionable display
        return sorted(matches, key=lambda r: (not r[2], r[0]))[0]

    updates = []
    counts = dict(total=0, verified=0, suspected=0, missing=0, offline=0, insufficient=0)
    for e in entries:
        if control is not None:
            control.check()
        counts["total"] += 1
        n_sources, n_offline, by_sha, by_cid, by_name_size, by_size = get_local_index(e["root_id"])
        kind = e["kind"]
        sz = int(e["size"] or 0)
        sha = e["sha"] or ""
        cid = e["cid"] or ""
        name_cf = (e["name"] or Path(e["path"]).name).casefold()
        hydrated = is_hydrated(e["cloud_state"])

        # --- Question 2: Other local copies ---
        local_status, local_detail, local_file_id = "insufficient", "", 0
        if e["cloud_state"] == "unknown" or sz <= 0:
            local_status = "insufficient"
            local_detail = e["error"] or "状态未知或缺少文件大小"
        elif n_sources == 0:
            local_status = "insufficient"
            local_detail = "尚未添加其他本地来源"
        elif hydrated and sha and (kind, sha) in by_sha:
            fid, fpath, avail, tag = pick_best(by_sha[(kind, sha)])
            local_status = "verified"
            local_file_id = fid
            local_detail = f"{tag}{'（离线）' if not avail else ''} · {fpath}"
        elif cid and (kind, cid) in by_cid:
            fid, fpath, avail, tag = pick_best(by_cid[(kind, cid)])
            local_status = "suspected"
            local_file_id = fid
            local_detail = f"实况标识一致，待核对校验 · {fpath}"
        elif (kind, name_cf, sz) in by_name_size:
            fid, fpath, avail, tag = pick_best(by_name_size[(kind, name_cf, sz)])
            local_status = "suspected"
            local_file_id = fid
            local_detail = f"同名同大小，待下载校验 · {fpath}"
        elif (kind, sz) in by_size:
            fid, fpath, avail, tag = pick_best(by_size[(kind, sz)])
            local_status = "suspected"
            local_file_id = fid
            local_detail = f"体积相同，待下载校验 · {fpath}"
        elif n_offline > 0:
            local_status = "offline"
            local_detail = f"已扫描范围未找到，另有 {n_offline} 个本地来源离线"
        else:
            local_status = "missing"
            local_detail = "在已扫描的本地来源中未找到"
        counts[local_status] += 1

        # --- Question 3: Archive target status ---
        if not target_norm:
            arch_status, arch_detail = "unset", "未选择归档目录"
        elif not target_exists:
            arch_status, arch_detail = "review", "归档目录离线或不存在"
        elif within(e["path"], target_norm):
            arch_status, arch_detail = "review", "归档目录包含当前盘点文件，请选择独立副本"
        elif hydrated and sha and (kind, sha) in arch_by_sha:
            matches = arch_by_sha[(kind, sha)]
            note, partner = live_links.get(e["id"], ("", None))
            match_path = matches[0][0]
            if partner:
                locations = {(s, p) for _, s, p in arch_by_sha.get((partner["kind"], partner["sha"]), [])}
                match_path = next((path for path, s, p in matches if (s, p) in locations), "")
            if note and kind != "extra" and (not partner or not match_path):
                arch_status = "partial"
                arch_detail = f"实况另一组件未核实 · {matches[0][0]}"
            else:
                arch_status = "verified"
                arch_detail = f"已校验一致 · {match_path}"
        elif hydrated and sha and sha in receipt_by_sha:
            arch_status = "review"
            arch_detail = f"仅有历史回执，当前文件未通过核对 · {receipt_by_sha[sha]}"
        elif (kind, name_cf, sz) in arch_by_name_size:
            match_path = arch_by_name_size[(kind, name_cf, sz)][0][0]
            arch_status = "review"
            arch_detail = f"目标有同名同大小文件，待下载后校验 · {match_path}"
        elif not arch_has_indexed:
            arch_status = "review"
            arch_detail = "归档目录尚未加入图库来源，请刷新后再核对"
        else:
            arch_status = "not_copied"
            arch_detail = "指定归档目录中未找到已校验副本"

        updates.append((local_status, local_detail, local_file_id, arch_status, arch_detail, e["id"]))

    if control is not None:
        control.check()
    with catalog.db() as db:
        db.executemany(
            """UPDATE icloud_entries
               SET local_status=?, local_detail=?, local_file_id=?, archive_status=?, archive_detail=?
               WHERE id=?""",
            updates,
        )
    return counts


def inventory(catalog, control: Control, root_ids=None, archive_target="", probe_fn=None, read_exif=True):
    """Safely inventory visible entries in configured iCloud roots without hydrating cloud stubs."""
    probe = probe_fn or probe_file
    roots = list_roots(catalog, active=True)
    if root_ids is not None:
        roots = [r for r in roots if r["id"] in set(root_ids)]
    now = datetime.now().isoformat(" ", timespec="seconds")
    total_seen = 0
    totals = dict(cloud_only=0, downloading=0, downloaded=0, pinned=0, unknown=0)
    with catalog.db() as db:
        for src in roots:
            control.check()
            rid, base = src["id"], src["root"]
            if not os.path.isdir(base):
                db.execute("UPDATE icloud_roots SET status='离线',checked=? WHERE id=?", (now, rid))
                db.commit()
                continue
            token = uuid4().int >> 65
            prev_map = {
                r["key"]: dict(r)
                for r in db.execute("SELECT * FROM icloud_entries WHERE root_id=?", (rid,))
            }
            referenced = {
                r[0] for r in db.execute(
                    """SELECT DISTINCT bi.entry_id FROM icloud_batch_items bi
                       JOIN icloud_entries e ON e.id=bi.entry_id WHERE e.root_id=?""",
                    (rid,),
                )
            }
            errors = []
            counts = dict(cloud_only=0, downloading=0, downloaded=0, pinned=0, unknown=0)
            root_seen = 0
            todo = [base]
            while todo:
                folder = todo.pop()
                control.check()
                try:
                    with os.scandir(folder) as entries:
                        for ent in entries:
                            control.check()
                            path = ent.path
                            try:
                                if ent.is_symlink() or ent.is_junction():
                                    continue
                                if ent.is_dir(follow_symlinks=False):
                                    if (normalized(path) != normalized(catalog.folder)
                                            and ent.name.lower() not in ("$recycle.bin", "system volume information")):
                                        todo.append(path)
                                    continue
                                if os.path.splitext(path)[1].lower() not in media.SUPPORTED:
                                    continue
                                info = probe(path)
                            except OSError as exc:
                                errors.append(str(exc))
                                continue
                            root_seen += 1
                            total_seen += 1
                            key = normalized(path)
                            prev = prev_map.get(key)
                            cloud_state = info["cloud_state"]
                            size = info["size"]
                            modified = info["modified"]
                            sha = ""
                            cid = ""
                            date_taken = ""
                            date_source = ""
                            err = info.get("error", "")

                            if is_hydrated(cloud_state):
                                try:
                                    sha, date_taken, date_source, cid, meta_err = _safe_local_digest_and_meta(
                                        path, size, modified, prev, control, read_exif
                                    )
                                    err = err or meta_err
                                except OSError as exc:
                                    # State changed mid-scan (e.g., dehydrated) — never force a download.
                                    cloud_state = "cloud_only"
                                    date_taken = media.date_hint(path)
                                    date_source = "文件名/目录日期建议" if date_taken else "云端占位（未读正文）"
                                    err = str(exc)
                            else:
                                hint = media.date_hint(path)
                                if hint:
                                    date_taken = hint
                                    date_source = "文件名/目录日期建议"
                                else:
                                    date_source = "云端占位（未读正文）" if cloud_state != "unknown" else (err or "状态未知")

                            counts[cloud_state] = counts.get(cloud_state, 0) + 1
                            totals[cloud_state] = totals.get(cloud_state, 0) + 1
                            month = date_taken[:7] if len(date_taken) >= 7 else ""
                            try:
                                rel = str(Path(path).relative_to(base))
                            except ValueError:
                                rel = Path(path).name
                            p_obj = Path(path)
                            db.execute(
                                """INSERT INTO icloud_entries(
                                   root_id,path,key,rel,name,stem,kind,size,modified,month,
                                   date_taken,date_source,cloud_state,attrs,reparse_tag,
                                   on_disk,pin_state,sha,cid,error,seen)
                                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                                   ON CONFLICT(key) DO UPDATE SET
                                   root_id=excluded.root_id,path=excluded.path,rel=excluded.rel,
                                   name=excluded.name,stem=excluded.stem,kind=excluded.kind,
                                   size=excluded.size,modified=excluded.modified,month=excluded.month,
                                   date_taken=excluded.date_taken,date_source=excluded.date_source,
                                   cloud_state=excluded.cloud_state,attrs=excluded.attrs,
                                   reparse_tag=excluded.reparse_tag,on_disk=excluded.on_disk,
                                   pin_state=excluded.pin_state,sha=excluded.sha,cid=excluded.cid,
                                   error=excluded.error,seen=excluded.seen""",
                                (
                                    rid, path, key, rel, p_obj.name, p_obj.stem.casefold(),
                                    media.kind(path), size, modified, month,
                                    date_taken, date_source, cloud_state, info["attrs"], info["reparse_tag"],
                                    info["on_disk"], info["pin_state"], sha, cid, err, token,
                                ),
                            )
                            if root_seen % 200 == 0:
                                db.commit()
                            control.progress(f"正在盘点 {Path(base).name or base}  ·  已检查 {root_seen:,} 项")
                except OSError as exc:
                    errors.append(str(exc))
            control.check()
            if not errors:
                stale = db.execute(
                    "SELECT id FROM icloud_entries WHERE root_id=? AND seen<>?",
                    (rid, token),
                ).fetchall()
                for row in stale:
                    eid = row[0]
                    if eid in referenced:
                        db.execute(
                            "UPDATE icloud_entries SET cloud_state='unknown',sha='',error='目录中已不可见' WHERE id=?",
                            (eid,),
                        )
                    else:
                        db.execute("DELETE FROM icloud_entries WHERE id=?", (eid,))
            status = f"有 {len(errors)} 处无法访问" if errors else "在线"
            db.execute(
                """UPDATE icloud_roots SET checked=?,status=?,total=?,cloud_only=?,downloading=?,
                   downloaded=?,pinned=?,unknown=? WHERE id=?""",
                (
                    now, status, root_seen, counts["cloud_only"], counts["downloading"],
                    counts["downloaded"], counts["pinned"], counts["unknown"], rid,
                ),
            )
            db.commit()

    diff = compare_entries(catalog, archive_target=archive_target, control=control)
    parts = [f"已盘点 {total_seen:,} 项"]
    if totals["cloud_only"]:
        parts.append(f"仅云端 {totals['cloud_only']:,}")
    if totals["downloading"]:
        parts.append(f"下载中 {totals['downloading']:,}")
    if totals["downloaded"] + totals["pinned"]:
        parts.append(f"本地已下载 {totals['downloaded'] + totals['pinned']:,}")
    if diff["missing"]:
        parts.append(f"本地未找到 {diff['missing']:,}")
    if diff["offline"]:
        parts.append(f"来源离线待确认 {diff['offline']:,}")
    if totals["unknown"]:
        parts.append(f"未知 {totals['unknown']:,}")
    return "  ·  ".join(parts)


def list_entries(
    catalog,
    *,
    root_id=None,
    month=None,
    kind=None,
    cloud_state=None,
    local_status=None,
    archive_status=None,
    term="",
):
    where = ["r.enabled=1"]
    params = []
    if root_id:
        where.append("e.root_id=?")
        params.append(root_id)
    sql = f"""SELECT e.*, r.mode AS root_mode, r.root AS root_path
              FROM icloud_entries e JOIN icloud_roots r ON r.id=e.root_id
              WHERE {' AND '.join(where)}
              ORDER BY CASE WHEN e.month='' THEN 1 ELSE 0 END, e.month DESC, e.date_taken DESC, e.name ASC"""
    with catalog.db() as db:
        rows = [dict(r) for r in db.execute(sql, params)]
    live_links = _live_relations(rows)
    q = term.casefold().strip()
    out = []
    for r in rows:
        if month is not None and r["month"] != month:
            continue
        if kind and r["kind"] != kind or cloud_state and r["cloud_state"] != cloud_state:
            continue
        if local_status == "need_local":
            if r["local_status"] not in ("missing", "offline", "suspected", "insufficient"):
                continue
        elif local_status and r["local_status"] != local_status:
            continue
        if archive_status and r["archive_status"] != archive_status:
            continue
        r["live_note"] = live_links.get(r["id"], ("", None))[0]
        if q:
            hay = " ".join((
                r["name"], r["rel"], r["month"], r["date_taken"], r["live_note"],
                CLOUD_LABELS.get(r["cloud_state"], ""),
                LOCAL_LABELS.get(r["local_status"], ""),
                ARCHIVE_LABELS.get(r["archive_status"], ""),
                r["local_detail"], r["error"],
            )).casefold()
            if q not in hay:
                continue
        out.append(r)
    return out


def available_months(catalog, root_id=None):
    where = "WHERE r.enabled=1" + (" AND e.root_id=?" if root_id else "")
    params = (root_id,) if root_id else ()
    with catalog.db() as db:
        rows = db.execute(
            f"""SELECT DISTINCT e.month FROM icloud_entries e
                JOIN icloud_roots r ON r.id=e.root_id {where}
                ORDER BY CASE WHEN e.month='' THEN 1 ELSE 0 END, e.month DESC""",
            params,
        ).fetchall()
    return [r[0] for r in rows]


def summary_stats(catalog, root_id=None):
    where = "WHERE r.enabled=1" + (" AND e.root_id=?" if root_id else "")
    params = (root_id,) if root_id else ()
    with catalog.db() as db:
        rows = [
            dict(r) for r in db.execute(
                f"SELECT e.cloud_state, e.local_status, e.archive_status, e.month, e.size "
                f"FROM icloud_entries e JOIN icloud_roots r ON r.id=e.root_id {where}",
                params,
            )
        ]
    stats = dict(
        total=len(rows), unknown_date=0, unknown_size=0,
        cloud=defaultdict(int), local=defaultdict(int), archive=defaultdict(int),
        cloud_only_bytes=0, missing_bytes=0,
    )
    for r in rows:
        stats["cloud"][r["cloud_state"]] += 1
        stats["local"][r["local_status"]] += 1
        stats["archive"][r["archive_status"]] += 1
        if not r["month"]:
            stats["unknown_date"] += 1
        sz = r["size"]
        if sz is None or sz <= 0:
            stats["unknown_size"] += 1
        else:
            if r["cloud_state"] in ("cloud_only", "downloading"):
                stats["cloud_only_bytes"] += int(sz)
            if r["local_status"] == "missing":
                stats["missing_bytes"] += int(sz)
    return stats


def month_summary(catalog, root_id=None):
    where = "WHERE r.enabled=1" + (" AND e.root_id=?" if root_id else "")
    params = (root_id,) if root_id else ()
    with catalog.db() as db:
        rows = [
            dict(r) for r in db.execute(
                f"SELECT e.month, e.size, e.cloud_state, e.local_status, e.archive_status "
                f"FROM icloud_entries e JOIN icloud_roots r ON r.id=e.root_id {where}",
                params,
            )
        ]
    buckets = {}
    for r in rows:
        m = r["month"] or ""
        b = buckets.setdefault(m, dict(
            month=m, label=m or "日期未知", total=0, bytes=0, unknown_size=0,
            cloud_only=0, cloud_only_bytes=0, downloading=0, hydrated=0, unknown=0,
            local_missing=0, local_missing_bytes=0, local_verified=0, local_suspected=0, local_offline=0,
            archive_pending=0,
        ))
        b["total"] += 1
        sz = int(r["size"] or 0)
        if sz > 0:
            b["bytes"] += sz
        else:
            b["unknown_size"] += 1
        cs = r["cloud_state"]
        if cs == "cloud_only":
            b["cloud_only"] += 1
            b["cloud_only_bytes"] += sz
        elif cs == "downloading":
            b["downloading"] += 1
            b["cloud_only_bytes"] += sz
        elif is_hydrated(cs):
            b["hydrated"] += 1
        else:
            b["unknown"] += 1
        ls = r["local_status"]
        if ls == "missing":
            b["local_missing"] += 1
            b["local_missing_bytes"] += sz
        elif ls == "verified":
            b["local_verified"] += 1
        elif ls == "suspected":
            b["local_suspected"] += 1
        elif ls == "offline":
            b["local_offline"] += 1
        if r["archive_status"] in ("not_copied", "partial", "failed"):
            b["archive_pending"] += 1
    def sort_key(x):
        m = x["month"]
        if not m:
            return (1, 0, "")
        digits = m.replace("-", "")
        return (0, -int(digits) if digits.isdigit() else 0, m)

    return sorted(buckets.values(), key=sort_key)


def select_by_capacity(entries, max_bytes, eligible_only=True):
    """Select entries within a byte budget; unknown-size items are reported separately."""
    chosen = []
    unknown_ids = []
    skipped_over = 0
    used = 0
    for e in entries:
        if eligible_only and is_hydrated(e["cloud_state"]):
            continue
        sz = e.get("size")
        if sz is None or int(sz) <= 0:
            unknown_ids.append(e["id"])
            continue
        sz = int(sz)
        if max_bytes and max_bytes > 0:
            if used + sz > max_bytes:
                skipped_over += 1
                continue
        chosen.append(e["id"])
        used += sz
    return dict(chosen=chosen, bytes=used, unknown_ids=unknown_ids, skipped_over=skipped_over)


def create_batch(catalog, root_id, entry_ids, *, name="", filter_desc="", target_archive=""):
    entry_ids = list(dict.fromkeys(int(i) for i in entry_ids))
    if not entry_ids:
        raise ValueError("请先勾选或筛选要下载的项目")
    now = datetime.now().isoformat(" ", timespec="seconds")
    placeholders = ",".join("?" for _ in entry_ids)
    with catalog.db() as db:
        rows = [
            dict(r) for r in db.execute(
                f"SELECT id, root_id, size, cloud_state, local_status FROM icloud_entries WHERE id IN ({placeholders})",
                tuple(entry_ids),
            )
        ]
        if not rows:
            raise ValueError("所选项目已不存在，请重新盘点")
        root_ids = {r["root_id"] for r in rows}
        if not root_id:
            root_id = next(iter(root_ids))
        root_row = db.execute("SELECT mode FROM icloud_roots WHERE id=?", (root_id,)).fetchone()
        method = "manual" if (root_row and root_row["mode"] == "manual") else "hydrate"
        total_bytes = sum(int(r["size"]) for r in rows if r["size"] and int(r["size"]) > 0)
        unknown_size = sum(1 for r in rows if not r["size"] or int(r["size"]) <= 0)
        if not name:
            name = f"批次 {now[5:16]} · {len(rows)} 项"
        cur = db.execute(
            """INSERT INTO icloud_batches(
               created,updated,name,root_id,filter_desc,method,target_archive,status,
               total_count,total_bytes,unknown_size)
               VALUES(?,?,?,?,?,?,?,'ready',?,?,?)""",
            (now, now, name, root_id, filter_desc, method, target_archive, len(rows), total_bytes, unknown_size),
        )
        bid = cur.lastrowid
        for r in rows:
            if r["cloud_state"] == "pinned":
                st = "pinned"
            elif r["cloud_state"] == "downloaded":
                st = "downloaded"
            elif r["local_status"] == "verified":
                st = "skipped_local"
            else:
                st = "pending"
            db.execute(
                "INSERT INTO icloud_batch_items(batch_id,entry_id,state,error,updated) VALUES(?,?,?,'',?)",
                (bid, r["id"], st, now),
            )
        return bid


def list_batches(catalog):
    with catalog.db() as db:
        batches = [
            dict(r) for r in db.execute(
                """SELECT b.*, r.root AS root_path, r.mode AS root_mode
                   FROM icloud_batches b LEFT JOIN icloud_roots r ON r.id=b.root_id
                   ORDER BY b.id DESC"""
            )
        ]
        for b in batches:
            counts = defaultdict(int)
            for row in db.execute(
                "SELECT state, count(*) FROM icloud_batch_items WHERE batch_id=? GROUP BY state",
                (b["id"],),
            ):
                counts[row[0]] = row[1]
            b["counts"] = dict(counts)
    return batches


def get_batch_items(catalog, batch_id):
    with catalog.db() as db:
        return [
            dict(r) for r in db.execute(
                """SELECT bi.batch_id, bi.entry_id, bi.state, bi.error AS batch_error, bi.updated,
                          e.path, e.name, e.month, e.kind, e.size, e.cloud_state,
                          e.local_status, e.local_detail, e.archive_status, e.archive_detail,
                          e.root_id, e.sha, e.date_taken
                   FROM icloud_batch_items bi
                   JOIN icloud_entries e ON e.id=bi.entry_id
                   WHERE bi.batch_id=?
                   ORDER BY CASE bi.state
                       WHEN 'failed' THEN 0
                       WHEN 'manual' THEN 1
                       WHEN 'pending' THEN 2
                       WHEN 'requested' THEN 3
                       ELSE 4 END,
                       CASE WHEN e.month='' THEN 1 ELSE 0 END, e.month DESC, e.name ASC""",
                (batch_id,),
            )
        ]


def delete_batch(catalog, batch_id):
    with catalog.db() as db:
        db.execute("DELETE FROM icloud_batch_items WHERE batch_id=?", (batch_id,))
        db.execute("DELETE FROM icloud_batches WHERE id=?", (batch_id,))


def _win_hydrate_file(path, probe_fn=None):
    """Ask Windows Cloud Files (iCloud for Windows) to pin and hydrate a placeholder."""
    probe = probe_fn or probe_file
    info = probe(path)
    if is_hydrated(info["cloud_state"]):
        return "hydrated", "本地已就绪"
    if not is_cloud_reparse(info["reparse_tag"]) and not (info["attrs"] & REMOTE_ATTRS):
        return "manual", "非云端占位文件，请在目录中核对"
    cld, k32 = _win_apis()
    if cld is None:
        return "manual", "当前系统不支持 Cloud Files 接口，请在资源管理器中选择“始终保留在此设备上”"
    pinned_ok = False
    pin_handle = k32.CreateFileW(
        str(path), FILE_WRITE_ATTRIBUTES, FILE_SHARE_ALL, None, OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS, None,
    )
    if pin_handle not in (None, 0, INVALID_HANDLE_VALUE):
        try:
            hr_pin = cld.CfSetPinState(pin_handle, CF_PIN_STATE_PINNED, CF_SET_PIN_FLAG_NONE, None)
            pinned_ok = hr_pin >= 0
        finally:
            k32.CloseHandle(pin_handle)
    data_handle = k32.CreateFileW(
        str(path), FILE_READ_ATTRIBUTES | FILE_READ_DATA, FILE_SHARE_ALL, None, OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS, None,
    )
    if data_handle in (None, 0, INVALID_HANDLE_VALUE):
        if pinned_ok:
            return "requested", "已标记始终保留，等待客户端完成下载"
        return "manual", "无法打开占位文件，请在资源管理器中选择“始终保留在此设备上”"
    try:
        hr = cld.CfHydratePlaceholder(data_handle, 0, -1, CF_HYDRATE_FLAG_NONE, None)
    finally:
        k32.CloseHandle(data_handle)
    if hr >= 0:
        after = probe(path)
        if is_hydrated(after["cloud_state"]):
            return "hydrated", "已通过官方云文件接口下载"
        return "requested", "已通知客户端下载，稍后请复查"
    code = f"0x{hr & 0xFFFFFFFF:08X}"
    if pinned_ok:
        return "requested", f"已标记始终保留，等待客户端下载（{code}）"
    return "manual", f"当前客户端无法直接触发下载，请在资源管理器中手动选择下载（{code}）"


def _refresh_entry_after_probe(db, entry, info, control, read_exif):
    cloud_state = info["cloud_state"]
    size = info["size"]
    modified = info["modified"]
    sha = ""
    date_taken = ""
    date_source = ""
    cid = ""
    err = info.get("error", "")
    if is_hydrated(cloud_state):
        try:
            sha, date_taken, date_source, cid, meta_err = _safe_local_digest_and_meta(
                entry["path"], size, modified, entry, control, read_exif
            )
            err = err or meta_err
        except OSError as exc:
            cloud_state = "cloud_only"
            sha = ""
            err = str(exc)
    month = date_taken[:7] if len(date_taken) >= 7 else ""
    if date_taken:
        db.execute(
            """UPDATE icloud_entries
               SET size=?, modified=?, cloud_state=?, attrs=?, reparse_tag=?,
                   on_disk=?, pin_state=?, sha=?, cid=?, month=?, date_taken=?, date_source=?, error=?
               WHERE id=?""",
            (
                size, modified, cloud_state, info["attrs"], info["reparse_tag"],
                info["on_disk"], info["pin_state"], sha, cid, month, date_taken, date_source, err,
                entry["id"],
            ),
        )
    else:
        db.execute(
            """UPDATE icloud_entries
               SET size=?, modified=?, cloud_state=?, attrs=?, reparse_tag=?,
                   on_disk=?, pin_state=?, sha=?, error=?
               WHERE id=?""",
            (
                size, modified, cloud_state, info["attrs"], info["reparse_tag"],
                info["on_disk"], info["pin_state"], sha, err, entry["id"],
            ),
        )
    return cloud_state, sha


def run_batch(
    catalog,
    batch_id,
    control: Control,
    *,
    hydrate_fn=None,
    probe_fn=None,
    free_space_fn=None,
    read_exif=True,
    archive_target=None,
):
    """Execute or resume a persisted iCloud download batch, skipping already hydrated items."""
    probe = probe_fn or probe_file
    hydrate = hydrate_fn or (lambda p: _win_hydrate_file(p, probe_fn=probe))
    free_fn = free_space_fn or (lambda p: shutil.disk_usage(p).free)
    with catalog.db() as db:
        batch = db.execute(
            """SELECT b.*, r.root AS root_path, r.mode AS root_mode
               FROM icloud_batches b JOIN icloud_roots r ON r.id=b.root_id WHERE b.id=?""",
            (batch_id,),
        ).fetchone()
        if not batch:
            raise ValueError("下载批次不存在")
        batch = dict(batch)
        items = [
            dict(r) for r in db.execute(
                """SELECT bi.entry_id, bi.state AS batch_state, e.*
                   FROM icloud_batch_items bi JOIN icloud_entries e ON e.id=bi.entry_id
                   WHERE bi.batch_id=? ORDER BY e.id""",
                (batch_id,),
            )
        ]
    root_path = batch["root_path"]
    if not os.path.isdir(root_path):
        raise OSError("iCloud 目录离线或不可访问")

    todo = [it for it in items if it["batch_state"] not in ("downloaded", "pinned", "skipped_local")]
    needed_bytes = sum(int(it["size"]) for it in todo if it["size"] and int(it["size"]) > 0 and not is_hydrated(it["cloud_state"]))
    try:
        free_bytes = int(free_fn(root_path))
    except OSError:
        free_bytes = -1
    if free_bytes >= 0 and needed_bytes > 0 and free_bytes < needed_bytes:
        raise OSError(
            f"iCloud 目录所在磁盘可用空间不足（需要 {media.human_size(needed_bytes)}，剩余 {media.human_size(free_bytes)}）"
        )

    now = datetime.now().isoformat(" ", timespec="seconds")
    res = dict(
        downloaded=0, pinned=0, requested=0, manual=0, failed=0,
        skipped=len(items) - len(todo), canceled=False, first_error="",
    )
    target = (batch["target_archive"] or "") if archive_target is None else archive_target
    with catalog.db() as db:
        db.execute("UPDATE icloud_batches SET status='running', updated=? WHERE id=?", (now, batch_id))
        db.commit()
        for idx, it in enumerate(todo):
            try:
                control.check()
            except Stopped:
                res["canceled"] = True
                break
            control.progress(f"处理下载批次  ·  {idx + 1:,} / {len(todo):,}  ·  {it['name']}", idx, len(todo))
            stamp = datetime.now().isoformat(" ", timespec="seconds")
            try:
                if batch["root_mode"] == "manual":
                    info = probe(it["path"])
                    cstate, _ = _refresh_entry_after_probe(db, it, info, control, read_exif)
                    if is_hydrated(cstate):
                        new_state, err = ("pinned" if cstate == "pinned" else "downloaded"), ""
                        res[new_state] += 1
                    else:
                        new_state, err = "manual", "手动批次请从 iCloud.com 下载解压后复查"
                        res["manual"] += 1
                else:
                    outcome, detail = hydrate(it["path"])
                    if outcome == "hydrated":
                        info = probe(it["path"])
                        cstate, _ = _refresh_entry_after_probe(db, it, info, control, read_exif)
                        if is_hydrated(cstate):
                            new_state, err = ("pinned" if cstate == "pinned" else "downloaded"), ""
                            res[new_state] += 1
                        else:
                            new_state, err = "requested", detail or "等待客户端写入本地"
                            res["requested"] += 1
                    elif outcome == "requested":
                        new_state, err = "requested", detail
                        res["requested"] += 1
                    elif outcome == "manual":
                        new_state, err = "manual", detail
                        res["manual"] += 1
                    else:
                        new_state, err = "failed", detail
                        res["failed"] += 1
                        res["first_error"] = res["first_error"] or detail
            except Stopped:
                res["canceled"] = True
                break
            except OSError as exc:
                new_state, err = "failed", str(exc)
                res["failed"] += 1
                res["first_error"] = res["first_error"] or str(exc)
            db.execute(
                "UPDATE icloud_batch_items SET state=?, error=?, updated=? WHERE batch_id=? AND entry_id=?",
                (new_state, err, stamp, batch_id, it["entry_id"]),
            )
            db.commit()

        final_status = (
            "canceled" if res["canceled"]
            else "partial" if (res["failed"] or res["manual"] or res["requested"])
            else "done"
        )
        db.execute(
            "UPDATE icloud_batches SET status=?, updated=? WHERE id=?",
            (final_status, datetime.now().isoformat(" ", timespec="seconds"), batch_id),
        )
        db.commit()

    compare_entries(catalog, root_id=batch["root_id"], archive_target=target, control=control)
    return res


def recheck_batch(catalog, batch_id, control: Control, *, probe_fn=None, read_exif=True, archive_target=None):
    """Re-probe placeholder states in a batch (no hydration) and recompute local/archive diffs."""
    probe = probe_fn or probe_file
    with catalog.db() as db:
        batch = db.execute("SELECT * FROM icloud_batches WHERE id=?", (batch_id,)).fetchone()
        if not batch:
            raise ValueError("下载批次不存在")
        batch = dict(batch)
        rows = [
            dict(r) for r in db.execute(
                """SELECT bi.entry_id, bi.state AS batch_state, e.*
                   FROM icloud_batch_items bi JOIN icloud_entries e ON e.id=bi.entry_id
                   WHERE bi.batch_id=? ORDER BY e.id""",
                (batch_id,),
            )
        ]
    target = (batch["target_archive"] or "") if archive_target is None else archive_target
    res = dict(total=len(rows), ready=0, cloud_only=0, downloading=0, manual=0, failed=0,
               skipped_local=0, newly_hydrated=0, archivable=0)
    with catalog.db() as db:
        for i, it in enumerate(rows):
            control.check()
            control.progress(f"复查批次  ·  {i + 1:,} / {len(rows):,}", i, len(rows))
            stamp = datetime.now().isoformat(" ", timespec="seconds")
            was_ready = is_hydrated(it["cloud_state"])
            try:
                info = probe(it["path"])
                cstate, _ = _refresh_entry_after_probe(db, it, info, control, read_exif)
            except OSError as exc:
                res["failed"] += 1
                db.execute(
                    "UPDATE icloud_batch_items SET state='failed', error=?, updated=? WHERE batch_id=? AND entry_id=?",
                    (str(exc), stamp, batch_id, it["entry_id"]),
                )
                continue
            if is_hydrated(cstate):
                new_state = "pinned" if cstate == "pinned" else "downloaded"
                res["ready"] += 1
                if not was_ready:
                    res["newly_hydrated"] += 1
                db.execute(
                    "UPDATE icloud_batch_items SET state=?, error='', updated=? WHERE batch_id=? AND entry_id=?",
                    (new_state, stamp, batch_id, it["entry_id"]),
                )
            elif it["batch_state"] == "skipped_local":
                res["skipped_local"] += 1
            elif cstate == "downloading":
                res["downloading"] += 1
                db.execute(
                    "UPDATE icloud_batch_items SET state='requested', updated=? WHERE batch_id=? AND entry_id=?",
                    (stamp, batch_id, it["entry_id"]),
                )
            elif cstate == "cloud_only":
                res["cloud_only"] += 1
                if it["batch_state"] == "manual":
                    res["manual"] += 1
                elif it["batch_state"] not in ("pending", "requested"):
                    db.execute(
                        "UPDATE icloud_batch_items SET state='pending', updated=? WHERE batch_id=? AND entry_id=?",
                        (stamp, batch_id, it["entry_id"]),
                    )
            else:
                res["failed"] += 1
        db.commit()

    compare_entries(catalog, root_id=batch["root_id"], archive_target=target, control=control)
    with catalog.db() as db:
        res["archivable"] = db.execute(
            """SELECT count(*) FROM icloud_batch_items bi
               JOIN icloud_entries e ON e.id=bi.entry_id
               WHERE bi.batch_id=? AND e.cloud_state IN ('downloaded','pinned')
               AND e.archive_status IN ('unset','not_copied','partial','failed','review')""",
            (batch_id,),
        ).fetchone()[0]
        final_status = "done" if (res["ready"] + res["skipped_local"] == res["total"]) else "partial"
        db.execute(
            "UPDATE icloud_batches SET status=?, updated=? WHERE id=?",
            (final_status, datetime.now().isoformat(" ", timespec="seconds"), batch_id),
        )
    return res


def ready_local_paths(catalog, batch_id=None, root_id=None):
    """Return confirmed-local hydrated file paths (never cloud stubs) for safe import/archive."""
    with catalog.db() as db:
        if batch_id is not None:
            rows = db.execute(
                """SELECT e.path FROM icloud_batch_items bi
                   JOIN icloud_entries e ON e.id=bi.entry_id
                   WHERE bi.batch_id=? AND e.cloud_state IN ('downloaded','pinned')""",
                (batch_id,),
            ).fetchall()
        elif root_id is not None:
            rows = db.execute(
                "SELECT path FROM icloud_entries WHERE root_id=? AND cloud_state IN ('downloaded','pinned')",
                (root_id,),
            ).fetchall()
        else:
            rows = []
    return [r[0] for r in rows]
