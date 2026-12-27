"""Preview and verify non-overwriting copies, keeping Live Photo stems together."""
from __future__ import annotations

import csv
import hashlib
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from . import archive_history, archive_status, media
from .library import Catalog, Control, File, Item, Stopped, normalized, within


MODE_ALL = "all"
MODE_UNARCHIVED = "unarchived"
MODE_SINCE_LAST = "since_last"
MODE_COMPLETE_MISSING = "complete_missing"
MODE_RETRY_FAILED = "retry_failed"
MODE_RESUME_INCOMPLETE = "resume_incomplete"
MODE_MANUAL = "manual"

MODE_LABELS = {
    MODE_ALL: "全部项目",
    MODE_UNARCHIVED: "未归档",
    MODE_SINCE_LAST: "上次归档后新增",
    MODE_COMPLETE_MISSING: "补齐缺件",
    MODE_RETRY_FAILED: "仅重试失败项",
    MODE_RESUME_INCOMPLETE: "继续未完成",
    MODE_MANUAL: "手动选择",
}

SCOPE_FULL = "full"
SCOPE_FILTERED = "filtered"
SCOPE_SELECTED = "selected"


@dataclass(slots=True)
class Copy:
    source: File
    dest: Path
    sha: str = ""
    skip: bool = False
    guard: object = None


@dataclass(slots=True)
class Entry:
    item: Item
    copies: list[Copy] = field(default_factory=list)
    reason: str = ""
    partial: bool = False
    renamed: bool = False
    note: str = ""
    needs_group_rename: bool = False
    rename_suffix: str = ""
    extra_bytes: int = 0
    digests: dict = field(default_factory=dict)

    @property
    def action(self):
        if self.needs_group_rename:
            return "需整组另存"
        if self.reason:
            return self.reason
        if self.copies and all(c.skip for c in self.copies):
            return "已存在" if not self.partial else "已有部分文件"
        return "仅存已有部分" if self.partial else ("重名另存" if self.renamed else "复制")


@dataclass
class Plan:
    root: Path
    entries: list[Entry]
    mode: str = MODE_MANUAL
    entry_point: str = "library"
    source_ids: list[int] = field(default_factory=list)
    cutoff_seq: int = 0
    full_scope: bool = False
    parent_batch_id: str = ""
    target_id: int = 0
    target_uid: str = ""
    target_dir_ident: str = ""
    component_sets: dict = field(default_factory=dict)
    target_volume: str = ""
    target_volume_serial: str = ""
    free_bytes: int = -1
    options: dict = field(default_factory=dict)
    has_baseline: bool = True
    empty_message: str = ""
    incomplete_count: int = 0
    selection_mode: str = SCOPE_SELECTED
    cursor_seq_at_preview: int = 0
    expected_keys: list[str] = field(default_factory=list)
    filter_summary: str = ""

    @property
    def pending(self):
        return [c for e in self.entries for c in e.copies if not c.skip]

    @property
    def size(self):
        return sum(c.source.size for c in self.pending)

    @property
    def will_advance_cursor(self):
        return (
            self.selection_mode == SCOPE_FULL
            and self.full_scope
            and self.mode in (MODE_ALL, MODE_SINCE_LAST)
            and bool(self.source_ids)
            and self.has_baseline
            and bool(self.entries)
            and all(e.copies and not e.partial and not e.reason for e in self.entries)
        )

    def month_groups(self):
        buckets = {}
        for e in self.entries:
            stamp = e.item.stamp
            key = stamp[:7] if stamp and len(stamp) >= 7 else "日期未知"
            if e.copies:
                rel_parent = str(e.copies[0].dest.parent.relative_to(self.root)).replace("\\", "/")
                if rel_parent == "日期未知":
                    key = "日期未知"
                elif len(rel_parent) >= 7 and rel_parent[4] == "/":
                    key = f"{rel_parent[:4]}-{rel_parent[5:7]}"
            g = buckets.setdefault(key, dict(key=key, items=0, new_files=0, new_bytes=0, entries=[]))
            g["items"] += 1
            new_copies = [c for c in e.copies if not c.skip]
            g["new_files"] += len(new_copies)
            g["new_bytes"] += sum(c.source.size for c in new_copies)
            g["entries"].append(e)
        return [buckets[k] for k in sorted(buckets, key=lambda x: (x == "日期未知", x))]


def safe_folder(catalog: Catalog, path, base=None):
    p = Path(path)
    actual = Path(os.path.normpath(os.path.abspath(p)))
    link_err = archive_status._has_reparse_in_chain(actual)
    if link_err:
        raise ValueError(link_err)
    resolved = p.resolve()
    if base and (not within(resolved, base) or normalized(resolved) != normalized(p)):
        raise ValueError("目标子目录包含链接或已改变")
    if any(part.casefold().replace(" ", "") in archive_status.ICLOUD_DIR_NAMES for part in resolved.parts):
        raise ValueError("不能将 iCloud 照片同步目录作为归档目标")
    if within(resolved, catalog.folder):
        raise ValueError("不能使用图库数据库所在目录")
    if base:
        return resolved
    safety = archive_status.check_target_safety(catalog, resolved)
    if not safety["safe"]:
        raise ValueError(safety["reason"])
    return resolved


def _files(item, partial):
    if item.kind == "extra":
        return [], "附件待关联"
    if not item.available and not partial:
        return [], item.issue or "来源离线"
    if item.warning and not partial:
        return [], item.warning
    parts = [p for p in item.parts if p.available]
    if not parts:
        return [], "无本地文件"
    attachments={}
    for p in item.extras:
        if p.available:
            attachments.setdefault((Path(p.path).suffix.lower(),p.sha or p.id),p)
    return parts + list(attachments.values()), ""


def _same_inode(src_path, dest_path) -> bool:
    try:
        return archive_status.is_same_or_hardlink(media.local_stat(src_path), media.local_stat(dest_path))
    except OSError:
        return False


def _existing_group(item, files, folder, reserved, control):
    """A different source copy may now be primary. Reuse verified destinations by content."""
    if not folder.is_dir():
        return []
    available = {}
    for f in item.files + item.extras:
        p = Path(f.path)
        if f.available and f.sha and p.parent == folder and normalized(p) not in reserved:
            available.setdefault((f.kind, f.sha), []).append(p)
    if not all((f.kind, f.sha) in available for f in files):
        return []
    for first in available[(files[0].kind, files[0].sha)]:
        group = []
        for f in files:
            matches = available[(f.kind, f.sha)]
            dest = next((p for p in matches if p.stem.casefold() == first.stem.casefold()), None)
            if not dest or dest.is_symlink() or not dest.is_file() or _same_inode(f.path, dest):
                break
            f.verify()
            if media.local_stat(dest).st_size != f.size or media.digest(dest, control.check) != f.sha:
                break
            group.append(Copy(f, dest, f.sha, True))
        if len(group) == len(files):
            return group
    return []


def _candidate_old_folders(catalog: Catalog, item: Item, root: Path, current_folder: Path) -> list[Path]:
    """Find prior YYYY/MM folders inside target root when clock adjustment moved across months."""
    folders = []
    seen = {normalized(current_folder)}
    # Check original embedded taken date if user adjusted stamp across months.
    orig_stamp = item.main.taken
    if item.main.corrected and orig_stamp and len(orig_stamp) >= 7:
        old_f = root / orig_stamp[:4] / orig_stamp[5:7]
        if old_f.is_dir() and normalized(old_f) not in seen:
            seen.add(normalized(old_f))
            folders.append(old_f)
    # Also check verified paths stored in archive_target_status / receipts for this target.
    fids = [f.id for f in item.files + item.extras]
    if fids:
        with catalog.db() as db:
            for r in db.execute(
                f"SELECT dest FROM receipts WHERE file IN ({','.join('?' for _ in fids)})", fids
            ):
                p = Path(r[0])
                if within(p, root) and p.parent.is_dir() and normalized(p.parent) not in seen:
                    seen.add(normalized(p.parent))
                    folders.append(p.parent)
    for f in item.files + item.extras:
        p = Path(f.path)
        if within(p, root) and p.parent.is_dir() and normalized(p.parent) not in seen:
            seen.add(normalized(p.parent))
            folders.append(p.parent)
    return folders


def _partial_matches_in_folder(item, files, folder, reserved, control, checksums):
    """Find verified independent files in folder matching at least one component of item.

    Returns (anchors_by_stem, ambiguous_flag).
    """
    if not folder.is_dir():
        return {}, False
    by_stem = {}
    scanned = []
    try:
        with os.scandir(folder) as it:
            for ent in it:
                if ent.is_symlink() or not ent.is_file(follow_symlinks=False):
                    continue
                if os.path.splitext(ent.name)[1].lower() not in media.SUPPORTED:
                    continue
                p = Path(ent.path)
                if normalized(p) in reserved:
                    continue
                try:
                    st = media.local_stat(p)
                except OSError:
                    continue
                scanned.append((p, st))
    except OSError:
        return {}, False
    for f in files:
        for p, st in scanned:
            if media.kind(p) != f.kind or st.st_size != f.size or _same_inode(f.path, p):
                continue
            if f.id not in checksums:
                checksums[f.id] = media.digest(f.path, control.check)
            try:
                dsha = media.digest(p, control.check)
            except OSError:
                continue
            if dsha == checksums[f.id]:
                key = p.stem.casefold()
                slot = by_stem.setdefault(key, dict(stem=p.stem, matched={}))
                slot["matched"].setdefault(f.id, (p, dsha))
    # Filter to stems that have at least one matching component.
    return by_stem, len(by_stem) > 1


def _find_free_group(folder, base, files, endings, reserved, control, checksums, start_num=1):
    for num in range(start_num, 100001):
        control.check()
        suffix = "" if num == 1 else f"_{num}"
        batch = []
        for f, ext in zip(files, endings):
            dest = folder / (base + suffix + ext)
            if normalized(dest) in reserved:
                break
            same = False
            if os.path.lexists(dest):
                if (dest.is_symlink() or not dest.is_file() or _same_inode(f.path, dest)
                        or media.local_stat(dest).st_size != f.size):
                    break
                if f.id not in checksums:
                    checksums[f.id] = media.digest(f.path, control.check)
                if checksums[f.id] != media.digest(dest, control.check):
                    break
                same = True
            batch.append(Copy(f, dest, checksums.get(f.id, ""), same))
        if len(batch) == len(files):
            return num, batch
    return 0, []


def _components(item, allowed):
    return tuple(sorted((f.id, f.source, f.kind, f.ident, f.size, f.modified, f.partner)
                        for f in item.files + item.extras if f.source in allowed and not f.missing))


def _changed_groups(catalog, plan):
    if not plan.component_sets:
        return set()
    wanted = set(plan.component_sets)
    allowed = set(plan.source_ids)
    for item in catalog.all_items():
        parts = _components(item, allowed)
        for fid, *_ in parts:
            if fid in wanted and parts == plan.component_sets[fid]:
                wanted.discard(fid)
    return wanted


def _freeze_versions(plan, control, allowed):
    for entry in plan.entries:
        item = entry.item
        components = _components(item, allowed)
        if components and not entry.reason:
            plan.component_sets[components[0][0]] = components
        if entry.reason:
            for f in item.parts + item.extras:
                if f.source not in allowed or not f.available or f.missing:
                    continue
                try:
                    entry.digests[f.id] = archive_status.verified_digest(
                        f.path, control.check, size=f.size, modified=f.modified, ident=f.ident)
                except OSError:
                    continue
            continue
        try:
            for c in entry.copies:
                f = c.source
                digest = archive_status.verified_digest(f.path, control.check, size=f.size,
                                                        modified=f.modified, ident=f.ident)
                if (c.sha and c.sha != digest) or (f.sha and f.sha != digest):
                    raise OSError("源文件已变更，请重新扫描")
                c.sha = digest
                entry.digests[f.id] = digest
        except OSError as exc:
            entry.reason = f"暂缓 · {exc}"
            entry.copies.clear()


def prepare(
    catalog: Catalog,
    items,
    target,
    control: Control,
    *,
    unknown=False,
    partial=False,
    prefix=False,
    allow_group_rename=False,
    mode=MODE_MANUAL,
    entry_point="library",
    source_ids=None,
    cutoff_seq=0,
    full_scope=False,
    parent_batch_id="",
    volume_fn=None,
    selection_mode=SCOPE_SELECTED,
    cursor_seq_at_preview=0,
    expected_keys=None,
    filter_summary="",
):
    root = safe_folder(catalog, target)
    if not root.is_dir():
        raise ValueError("归档目标未连接或不存在")
    vfn = volume_fn or archive_status.volume_info
    target_row = archive_status.ensure_target(catalog, root, volume_fn=vfn)
    if not target_row["confirmed"]:
        raise ValueError("目标卷或目录身份已变化，请先重新确认并复查")
    try:
        free_bytes = shutil.disk_usage(root).free
    except OSError:
        free_bytes = -1
    if source_ids is None:
        source_ids = sorted(archive_status.ordinary_source_ids(catalog))
    plan = Plan(
        root, [],
        mode=mode,
        entry_point=entry_point,
        source_ids=list(source_ids),
        cutoff_seq=int(cutoff_seq or 0),
        full_scope=bool(full_scope and selection_mode == SCOPE_FULL and mode in (MODE_ALL, MODE_SINCE_LAST)),
        parent_batch_id=parent_batch_id or "",
        target_id=target_row["id"],
        target_uid=target_row["uid"],
        target_dir_ident=target_row["dir_ident"],
        target_volume=target_row["volume"],
        target_volume_serial=target_row["volume_serial"],
        free_bytes=free_bytes,
        options=dict(
            unknown=bool(unknown),
            partial=bool(partial),
            prefix=bool(prefix),
            allow_group_rename=bool(allow_group_rename),
            selection_mode=selection_mode,
            filter_summary=filter_summary,
        ),
        selection_mode=selection_mode,
        cursor_seq_at_preview=int(cursor_seq_at_preview or 0),
        expected_keys=list(expected_keys) if expected_keys is not None else [archive_status.item_key(it) for it in items],
        filter_summary=filter_summary,
    )
    ord_ids = archive_status.ordinary_source_ids(catalog)
    scope_allowed = (set(source_ids) & ord_ids) if source_ids else ord_ids
    reserved = set()
    checked = set()
    for i, item in enumerate(items):
        control.check()
        control.progress(f"正在核对目标  ·  {i+1:,} / {len(items):,}", i, len(items))
        entry = Entry(item)
        plan.entries.append(entry)
        # Strictly restrict reads to the item's scoped source (or plan's allowed ordinary sources).
        item_allowed = ({item.scope} & ord_ids) if item.scope else scope_allowed
        files, entry.reason = _files(item, partial)
        if entry.reason:
            continue
        if all(within(f.path, root) for f in files) and not source_ids and not item.scope:
            entry.reason = "已位于归档目录"
            continue
        # Retry resolution has already checked the exact bytes of each candidate.
        # A stale catalog hash must not substitute a different duplicate here.
        if not parent_batch_id:
            files = [archive_status._ordinary_copy(f, item.files + item.extras, item_allowed, str(root)) for f in files]
        if any(f.source not in item_allowed for f in files):
            entry.reason = "所选来源中缺少可用原文件"
            continue
        if all(within(f.path, root) for f in files):
            entry.reason = "已位于归档目录"
            continue
        stamp = item.stamp
        if not stamp and not unknown:
            entry.reason = "日期待确认"
            continue
        entry.partial = bool(item.warning or not item.available or any(not f.available for f in item.extras))
        folder = root / stamp[:4] / stamp[5:7] if stamp else root / "日期未知"
        if folder not in checked:
            safe_folder(catalog, folder, root)
            checked.add(folder)
        base = Path(item.main.path).stem
        if prefix and stamp:
            marker = datetime.fromisoformat(stamp).strftime("%Y%m%d_%H%M%S_")
            if not base.startswith(marker):
                base = marker + base
        counts = {}
        endings = []
        for f in files:
            ext = Path(f.path).suffix
            n = counts.get(ext.lower(), 0) + 1
            counts[ext.lower()] = n
            endings.append((f"_{n}" if n > 1 else "") + ext)
        try:
            existing = _existing_group(item, files, folder, reserved, control)
            if existing:
                entry.copies = existing
                reserved.update(normalized(c.dest) for c in existing)
                continue
            for f in files:
                f.verify()
            checksums = {}

            # Check prior YYYY/MM folders when clock adjustment crossed months: reuse without moving.
            reused_old = False
            for old_folder in _candidate_old_folders(catalog, item, root, folder):
                if old_folder not in checked:
                    safe_folder(catalog, old_folder, root)
                    checked.add(old_folder)
                old_existing = _existing_group(item, files, old_folder, reserved, control)
                if old_existing:
                    rel_old = str(old_folder.relative_to(root)).replace("\\", "/")
                    entry.copies = old_existing
                    entry.note = f"已校验副本位于旧目录 {rel_old}（校时跨月，未移动旧文件）"
                    reserved.update(normalized(c.dest) for c in old_existing)
                    reused_old = True
                    break
                old_partial, old_amb = _partial_matches_in_folder(item, files, old_folder, reserved, control, checksums)
                if old_partial and not old_amb:
                    stem_info = next(iter(old_partial.values()))
                    old_batch = []
                    can_complete = True
                    for f, ext in zip(files, endings):
                        hit = stem_info["matched"].get(f.id)
                        if hit:
                            old_batch.append(Copy(f, hit[0], hit[1], True))
                        else:
                            cand = old_folder / (stem_info["stem"] + ext)
                            if normalized(cand) in reserved or os.path.lexists(cand):
                                can_complete = False
                                break
                            old_batch.append(Copy(f, cand, checksums.get(f.id, ""), False))
                    if can_complete and len(old_batch) == len(files):
                        rel_old = str(old_folder.relative_to(root)).replace("\\", "/")
                        entry.copies = old_batch
                        entry.note = f"沿用旧目录 {rel_old} 补齐缺件（校时跨月，未移动旧文件）"
                        reserved.update(normalized(c.dest) for c in old_batch)
                        reused_old = True
                        break
            if reused_old:
                continue

            # Detect partial match inside the target folder (e.g. still exists, MOV missing or occupied).
            anchors, ambiguous = _partial_matches_in_folder(item, files, folder, reserved, control, checksums)
            if ambiguous:
                entry.reason = "待复核 · 目标存在多组候选文件"
                continue
            if anchors:
                stem_info = next(iter(anchors.values()))
                matched_map = stem_info["matched"]
                batch = []
                blocked_slot = False
                for f, ext in zip(files, endings):
                    hit = matched_map.get(f.id)
                    if hit:
                        batch.append(Copy(f, hit[0], hit[1], True))
                        continue
                    dest = folder / (stem_info["stem"] + ext)
                    if normalized(dest) in reserved:
                        blocked_slot = True
                        break
                    if os.path.lexists(dest):
                        # Occupied by different content (or symlink/hardlink).
                        blocked_slot = True
                        break
                    batch.append(Copy(f, dest, checksums.get(f.id, ""), False))
                if not blocked_slot and len(batch) == len(files):
                    entry.copies = batch
                    reserved.update(normalized(c.dest) for c in batch)
                    continue
                if blocked_slot and len(files) > 1:
                    # Target has matching still (or part), but required companion slot is occupied!
                    num, group_batch = _find_free_group(folder, base, files, endings, reserved, control, checksums, start_num=2)
                    if not num:
                        entry.reason = "重名过多"
                        continue
                    extra_bytes = sum(f.size for f in files)
                    if not allow_group_rename:
                        entry.needs_group_rename = True
                        entry.rename_suffix = f"_{num}"
                        entry.extra_bytes = extra_bytes
                        entry.reason = f"需整组另存（{base}_{num}，额外 {media.human_size(extra_bytes)}）"
                        continue
                    entry.copies = group_batch
                    entry.renamed = True
                    entry.note = f"已确认整组另存为 {base}_{num}"
                    reserved.update(normalized(c.dest) for c in group_batch)
                    continue

            num, batch = _find_free_group(folder, base, files, endings, reserved, control, checksums, start_num=1)
            if num:
                entry.copies = batch
                entry.renamed = num > 1
                reserved.update(normalized(c.dest) for c in batch)
            else:
                entry.reason = "重名过多"
        except OSError as exc:
            entry.reason = f"暂缓 · {exc}"
    _freeze_versions(plan, control, scope_allowed)
    return plan


def _candidate_matches_snapshot(
    f: File,
    cs: dict,
    expected_sha: str,
    control: Control,
    hash_cache: dict[str, str],
) -> tuple[bool, bool, str]:
    """Verify candidate file f against component snapshot cs.

    Returns (matched, changed_flag, verified_sha).
    """
    if f.kind != cs.get("role", f.kind) or not f.available or f.missing:
        return False, False, ""
    if cs.get("size") is not None and f.size != cs["size"]:
        return False, True, ""
    if expected_sha:
        try:
            key = normalized(f.path)
            if key not in hash_cache:
                st = media.local_stat(f.path)
                hash_cache[key] = archive_status.verified_digest(
                    f.path, control.check, size=st.st_size, modified=st.st_mtime_ns
                )
            actual_sha = hash_cache[key]
        except OSError:
            return False, False, ""
        if actual_sha == expected_sha:
            return True, False, actual_sha
        return False, True, actual_sha
    # Metadata alone cannot distinguish an in-place rewrite with restored timestamps.
    return False, False, ""


def _resolve_batch_items(
    catalog: Catalog,
    batch_id: str,
    wanted_result: str,
    control: Control | None = None,
) -> tuple[dict, list[Item]]:
    batch, items, _ = _resolve_batch_entries(catalog, batch_id, wanted_result, control)
    return batch, items


def _resolve_batch_entries(
    catalog: Catalog,
    batch_id: str,
    wanted_result: str,
    control: Control | None = None,
) -> tuple[dict, list[Item], list[tuple[dict, str]]]:
    """Resolve historical batch items back to verified current source files.

    Never trusts file_id or path alone: validates role, source scope, size, modified,
    identity, and current SHA-256 (when known). Unresolvable/changed items are returned
    separately so callers retain them visibly instead of dropping or replacing them.
    """
    ctl = control or Control()
    batch = archive_history.get_batch(catalog, batch_id)
    if not batch:
        raise ValueError("未找到指定的归档批次")
    saved_items = archive_history.list_batch_items(catalog, batch_id, result=wanted_result)
    all_files_rows = archive_history.list_batch_files(catalog, batch_id)
    bf_by_item = {}
    for bf in all_files_rows:
        bf_by_item.setdefault(bf["batch_item_id"], []).append(bf)

    ord_ids = archive_status.ordinary_source_ids(catalog)
    all_now = catalog.all_items()
    files_by_kind_size = {}
    groups_by_id = {}
    files_by_id = {}
    files_by_path = {}
    for it in all_now:
        for f in it.files + it.extras:
            groups_by_id[f.id] = it
            files_by_id[f.id] = f
            files_by_path[normalized(f.path)] = f
            if f.source in ord_ids and not f.missing:
                files_by_kind_size.setdefault((f.kind, f.size), []).append(f)

    resolved: list[Item] = []
    unresolved: list[tuple[dict, str]] = []
    hash_cache: dict[str, str] = {}
    batch_scope_str = str(batch.get("source_scope") or "all")
    forced_sid = int(batch_scope_str[4:]) if batch_scope_str.startswith("src:") and batch_scope_str[4:].isdigit() else 0

    for si in saved_items:
        comp_snaps = list(si.get("components_snapshot") or [])
        bf_rows = bf_by_item.get(si["id"], [])
        if not comp_snaps:
            unresolved.append((si, "无法确认原文件（缺少组件版本证据，请重新选择并预览）"))
            continue
        scope = forced_sid or int(si.get("source_scope") or 0)
        matched_parts: list[File] = []
        matched_extras: list[File] = []
        fail_reason = ""
        for cs in comp_snaps:
            role = cs.get("role", "photo")
            # Merge digest evidence from component snapshot and persisted file row.
            bf_match = next(
                (
                    b for b in bf_rows
                    if b["role"] == role and (
                        (cs.get("file_id") and b["source_file_id"] == cs["file_id"])
                        or (cs.get("source_path") and normalized(b["source_path"]) == normalized(cs["source_path"]))
                    )
                ),
                None,
            )
            expected_sha = (
                cs.get("sha")
                or (bf_match.get("source_sha") if bf_match else "")
                or (bf_match.get("dest_sha") if bf_match else "")
                or ""
            )
            if not expected_sha:
                fail_reason = "无法确认原文件（缺少历史摘要，请重新选择并预览）"
                break
            # Build candidate pool: check original path/id first, then same (kind, size) in allowed ordinary sources.
            cands = []
            seen_ids = set()
            for f in (
                files_by_id.get(cs.get("file_id")),
                files_by_path.get(normalized(cs.get("source_path", ""))) if cs.get("source_path") else None,
            ):
                if f and f.id not in seen_ids and f.source in ord_ids and (not scope or f.source == scope):
                    seen_ids.add(f.id)
                    cands.append(f)
            if expected_sha or cs.get("ident"):
                for f in files_by_kind_size.get((role, cs.get("size")), []):
                    if f.id not in seen_ids and (not scope or f.source == scope):
                        seen_ids.add(f.id)
                        cands.append(f)

            # Evaluate candidates; note if original path changed while no identical copy exists.
            orig_changed = False
            hits = []
            for f in cands:
                is_orig = bool(
                    (cs.get("file_id") and f.id == cs["file_id"])
                    or (cs.get("source_path") and normalized(f.path) == normalized(cs["source_path"]))
                )
                ok, changed, vsha = _candidate_matches_snapshot(f, cs, expected_sha, ctl, hash_cache)
                if ok:
                    if vsha and not f.sha:
                        f.sha = vsha
                    hits.append(f)
                elif changed and is_orig:
                    orig_changed = True

            if not hits:
                if orig_changed:
                    fail_reason = "源文件已变更（原路径内容或版本与原批次不一致，请重新选择并预览）"
                elif not expected_sha and not cs.get("ident"):
                    fail_reason = "无法确认原文件（缺少内容摘要与文件身份，请重新选择并预览）"
                else:
                    fail_reason = "无法确认原文件（原文件缺失或不可读，请重新选择并预览）"
                break
            exact = [f for f in hits if normalized(f.path) == normalized(cs.get("source_path", ""))
                     and f.source == cs.get("source_id")]
            if len(hits) > 1 and len(exact) != 1:
                fail_reason = "无法确认原文件（存在多个候选，请重新选择并预览）"
                break
            chosen_f = (exact or hits)[0]
            if role == "extra":
                matched_extras.append(chosen_f)
            else:
                matched_parts.append(chosen_f)

        if fail_reason or not matched_parts:
            unresolved.append((si, fail_reason or "无法确认原文件"))
            continue
        # A historical still must not silently become a partial Live Photo,
        # and a new sidecar must not be dropped on retry.
        group = groups_by_id[matched_parts[0].id]
        sources = {scope} if scope else ord_ids
        if (any(groups_by_id[f.id] is not group for f in matched_parts + matched_extras)
                or {f.kind for f in group.files if f.source in sources and not f.missing}
                != {f.kind for f in matched_parts}
                or {f.id for f in group.extras if f.source in sources and not f.missing}
                != {f.id for f in matched_extras}):
            unresolved.append((si, "组件集合已变化，请重新选择并预览"))
            continue
        # Ensure photo precedes video for Live Photos.
        matched_parts.sort(key=lambda x: (x.kind != "photo", x.id))
        others = [f for f in group.files if f not in matched_parts]
        rebuilt = Item(matched_parts, others, matched_extras, group.warning, 0, scope)
        resolved.append(rebuilt)
    return batch, resolved, unresolved


def prepare_for_mode(
    catalog: Catalog,
    target,
    control: Control,
    *,
    mode: str = MODE_ALL,
    source_id: int = 0,
    selected_items: list[Item] | None = None,
    parent_batch_id: str = "",
    prefix: bool = False,
    unknown: bool = False,
    partial: bool = False,
    allow_group_rename: bool = False,
    full_scope: bool | None = None,
    entry_point: str = "archive_center",
    volume_fn=None,
    selection_mode: str = "",
    filter_summary: str = "",
) -> Plan:
    """Unified preview builder for all 6 archive workflows."""
    ord_all = archive_status.ordinary_source_ids(catalog)
    ord_ids = sorted([source_id] if (source_id and source_id in ord_all) else ord_all)
    cutoff_seq = archive_status.current_max_import_seq(catalog)
    parent_batch = None
    if parent_batch_id:
        parent_batch = archive_history.get_batch(catalog, parent_batch_id)
        if not parent_batch:
            raise ValueError("未找到原批次记录")
        if not parent_batch.get("target_root"):
            raise ValueError("原批次缺少目标路径，无法继续重试")
        if target and normalized(str(target)) != normalized(parent_batch["target_root"]):
            raise ValueError("重试或续做已锁定原目标，如需写入其他目录请新建普通归档预览")
        target = parent_batch["target_root"]
        pscope = str(parent_batch.get("source_scope") or "all")
        if pscope.startswith("src:") and pscope[4:].isdigit():
            source_id = int(pscope[4:])
            ord_ids = [source_id]
    target_row = archive_status.ensure_target(catalog, target, volume_fn=volume_fn)
    if parent_batch:
        if not Path(parent_batch["target_root"]).is_dir():
            raise ValueError("原目标未连接，无法重试或续做")
        if not target_row["confirmed"]:
            raise ValueError("原目标卷或目录身份已变化，已阻止写入，请先重新确认并复查")
        if parent_batch.get("target_uid") and target_row["uid"] != parent_batch["target_uid"]:
            raise ValueError("原目标稳定身份已变化，已阻止写入")
        pvol = parent_batch.get("target_volume") or ""
        tvol = target_row["volume_serial"] or target_row["volume"] or ""
        if pvol and tvol and pvol != tvol:
            raise ValueError("原目标磁盘卷已变化，已阻止写入")

    pending_retry = bool(parent_batch_id and mode == MODE_MANUAL)
    if mode in (MODE_RETRY_FAILED, MODE_RESUME_INCOMPLETE) or pending_retry:
        if not parent_batch_id:
            raise ValueError("缺少原批次编号")
        wanted = "pending" if pending_retry else ("failed" if mode == MODE_RETRY_FAILED else "unexecuted")
        batch, items, unresolved = _resolve_batch_entries(catalog, parent_batch_id, wanted, control)
        opts = batch.get("options") or {}
        plan = prepare(
            catalog, items, batch["target_root"], control,
            prefix=prefix or bool(opts.get("prefix")),
            unknown=unknown or bool(opts.get("unknown")),
            partial=partial or bool(opts.get("partial")),
            allow_group_rename=allow_group_rename,
            mode=mode,
            entry_point=("resume" if mode == MODE_RESUME_INCOMPLETE else "retry"),
            source_ids=ord_ids,
            cutoff_seq=cutoff_seq,
            full_scope=False,
            parent_batch_id=parent_batch_id,
            volume_fn=volume_fn,
        )
        # Retain unresolved / changed items visibly so nothing is silently dropped or replaced.
        for si, ureason in unresolved:
            cs0 = (si.get("components_snapshot") or [{}])[0]
            stub_file = File(
                id=int(cs0.get("file_id") or 0),
                source=int(cs0.get("source_id") or 0),
                path=str(cs0.get("source_path") or si.get("item_key") or "未知原文件"),
                kind=str(cs0.get("role") or "photo"),
                size=int(cs0.get("size") or 0),
                modified=int(cs0.get("modified") or 0),
                imported="", taken=str(si.get("stamp") or ""), zone="",
                evidence=str(si.get("evidence") or ""), cid=str(cs0.get("cid") or ""),
                model="", gps="", width=0, height=0, duration=0.0,
                error=ureason, sha=str(cs0.get("sha") or ""), available=0,
                corrected="", favorite=0, partner=0, ident=str(cs0.get("ident") or ""),
            )
            plan.entries.append(Entry(Item([stub_file], [], [], ureason, 0, int(si.get("source_scope") or 0)), reason=ureason))
        if not items and not unresolved:
            plan.empty_message = "该批次没有可重试的失败项" if mode == MODE_RETRY_FAILED else "该批次没有未完成的项目"
        return plan

    eff_sel_mode = selection_mode or (
        SCOPE_SELECTED if selected_items is not None else (
            SCOPE_FULL if mode in (MODE_ALL, MODE_SINCE_LAST) else SCOPE_FILTERED
        )
    )
    if eff_sel_mode == SCOPE_FULL and selected_items is not None:
        raise ValueError("手选列表与全范围标记冲突，请重新预览")

    if selected_items is not None:
        if source_id:
            scoped = [v for it in selected_items if (v := it.at_source(source_id, missing=False)) is not None]
        else:
            scoped = list(selected_items)
    else:
        scoped = archive_status.scope_items(catalog, source_id=source_id)
    is_full = (
        eff_sel_mode == SCOPE_FULL
        and mode in (MODE_ALL, MODE_SINCE_LAST)
        and not filter_summary
        and (True if full_scope is None else bool(full_scope))
    )

    if mode == MODE_SINCE_LAST:
        has_base, per_src_cursors, missing_sids, unreliable_sids = archive_status.scope_cursors_map(
            catalog, target_row["id"], ord_ids
        )
        if not has_base:
            src_names = {s["id"]: (Path(s["root"]).name or s["root"]) for s in catalog.sources(False)}
            parts = []
            if missing_sids:
                parts.append("缺少全量起点：" + "、".join(src_names.get(i, f"#{i}") for i in missing_sids))
            if unreliable_sids:
                parts.append("起点不可靠需重建：" + "、".join(src_names.get(i, f"#{i}") for i in unreliable_sids))
            msg = "尚未完成首次全范围归档" + (f"（{'；'.join(parts)}）" if parts else "")
            plan = Plan(
                safe_folder(catalog, target), [],
                mode=MODE_SINCE_LAST, entry_point=entry_point,
                source_ids=ord_ids, cutoff_seq=cutoff_seq, full_scope=False,
                target_id=target_row["id"], target_uid=target_row["uid"],
                target_volume=target_row["volume"], target_volume_serial=target_row["volume_serial"],
                has_baseline=False, empty_message=msg,
                selection_mode=eff_sel_mode,
            )
            return plan
        new_items = [it for it in scoped if archive_status.item_is_new_for_cursors(it, per_src_cursors)]
        incomplete = sum(
            b["failed_count"] + b["unexecuted_count"] + b["pending_count"]
            for b in archive_history.list_batches(catalog, target_id=target_row["id"])
        )
        plan = prepare(
            catalog, new_items, target, control,
            prefix=prefix, unknown=unknown, partial=partial, allow_group_rename=allow_group_rename,
            mode=MODE_SINCE_LAST, entry_point=entry_point, source_ids=ord_ids,
            cutoff_seq=cutoff_seq, full_scope=is_full, volume_fn=volume_fn,
            selection_mode=eff_sel_mode,
            cursor_seq_at_preview=min(per_src_cursors.values()) if per_src_cursors else 0,
            expected_keys=[archive_status.item_key(it) for it in new_items],
            filter_summary=filter_summary,
        )
        plan.options["per_source_cursors"] = {str(k): v for k, v in per_src_cursors.items()}
        plan.incomplete_count = incomplete
        if not new_items:
            plan.empty_message = "没有新导入的项目"
        return plan

    if mode in (MODE_UNARCHIVED, MODE_COMPLETE_MISSING) and selected_items is None:
        snap = archive_status.load_snapshot(catalog, target_row["id"], source_id=source_id)
        wanted_status = archive_status.STATUS_UNARCHIVED if mode == MODE_UNARCHIVED else archive_status.STATUS_PARTIAL
        filtered = [r["item"] for r in snap["rows"] if r["status"] == wanted_status]
        return prepare(
            catalog, filtered, target, control,
            prefix=prefix, unknown=unknown, partial=partial, allow_group_rename=allow_group_rename,
            mode=mode, entry_point=entry_point, source_ids=ord_ids,
            cutoff_seq=cutoff_seq, full_scope=False, volume_fn=volume_fn,
            selection_mode=SCOPE_FILTERED, filter_summary=filter_summary,
        )

    return prepare(
        catalog, scoped, target, control,
        prefix=prefix, unknown=unknown, partial=partial, allow_group_rename=allow_group_rename,
        mode=mode, entry_point=entry_point, source_ids=ord_ids,
        cutoff_seq=cutoff_seq, full_scope=is_full, volume_fn=volume_fn,
        selection_mode=eff_sel_mode,
        expected_keys=[archive_status.item_key(it) for it in scoped],
        filter_summary=filter_summary,
    )


def _copy_verified(c, control, report):
    f, dest = c.source, c.dest
    f.verify()
    expected_sha = c.sha or f.sha
    if c.skip:
        if dest.is_symlink() or media.local_stat(dest).st_size != f.size:
            raise OSError("已存在的文件发生变化")
        if expected_sha != media.digest(dest, control.check) or expected_sha != media.digest(f.path, control.check):
            raise OSError("已存在的文件或源文件发生变化")
        c.sha = expected_sha
        return "已有相同文件"
    if os.path.lexists(dest):
        raise FileExistsError("预览后出现同名文件，请重新预览")
    handle, temp = tempfile.mkstemp(prefix=".album-", suffix=".part", dir=dest.parent)
    try:
        h = hashlib.sha256()
        with os.fdopen(handle, "wb") as out, open(f.path, "rb") as src:
            while True:
                control.check()
                data = src.read(2**20)
                if not data:
                    break
                h.update(data)
                out.write(data)
                report(len(data))
            out.flush()
            os.fsync(out.fileno())
        f.verify()
        actual_sha = h.hexdigest()
        if (expected_sha and actual_sha != expected_sha) or os.path.getsize(temp) != f.size or actual_sha != media.digest(temp, control.check):
            raise OSError("源文件已变更或文件校验未通过")
        c.sha = actual_sha
        os.utime(temp, ns=(f.modified, f.modified))
        control.check()
        if c.guard:
            c.guard()
        # On Windows rename is atomic and refuses to replace an existing file.
        if os.name == "nt":
            os.rename(temp, dest)
        else:
            os.link(temp, dest)
        return "复制并校验"
    finally:
        try:
            os.unlink(temp)
        except FileNotFoundError:
            pass


def _csv_row(writer, values):
    writer.writerow(["'"+x if isinstance(x,str) and x.startswith(("=","+","-","@","\t","\r")) else x for x in values])


def result_summary(result):
    counts = [("copied", "已复制"), ("existing", "已存在"), ("partial", "部分保存"),
              ("pending", "暂缓"), ("failed", "失败"), ("unexecuted", "未执行")]
    title = "已停止" if result.get("canceled") else "归档结果"
    return "  ·  ".join([title] + [f"{label} {result.get(key, 0):,}" for key, label in counts if result.get(key, 0)])


def _item_planned_spec(entry: Entry, root: Path) -> dict:
    item = entry.item
    ik = archive_status.item_key(item)
    expected = " · ".join(str(c.dest.relative_to(root)) for c in entry.copies) if entry.copies else ""
    comp_snap = [
        dict(
            role=c.source.kind,
            file_id=c.source.id,
            source_id=c.source.source,
            source_path=c.source.path,
            dest_path=str(c.dest),
            size=c.source.size,
            modified=c.source.modified,
            ident=c.source.ident,
            cid=c.source.cid,
            sha=c.sha or c.source.sha or "",
            skip=bool(c.skip),
        )
        for c in entry.copies
    ] or [
        dict(
            role=f.kind,
            file_id=f.id,
            source_id=f.source,
            source_path=f.path,
            dest_path="",
            size=f.size,
            modified=f.modified,
            ident=f.ident,
            cid=f.cid,
            sha=entry.digests.get(f.id, ""),
            skip=False,
        )
        for f in item.parts + item.extras
    ]
    return dict(
        item_ref=str(item.id),
        item_key=ik,
        source_scope=item.scope,
        stamp=item.stamp,
        evidence=item.evidence,
        expected_dest=expected,
        components_snapshot=comp_snap,
        files=[
            dict(
                role=c.source.kind,
                source_file_id=c.source.id,
                source_path=c.source.path,
                dest_path=str(c.dest),
                size=c.source.size,
            )
            for c in entry.copies
        ],
    )


def execute(
    catalog: Catalog,
    plan: Plan,
    control: Control,
    *,
    entry: str = "",
    mode: str = "",
    parent_batch_id: str = "",
    source_scope: str = "all",
    options: dict | None = None,
    volume_fn=None,
    expected_dest: str = "",
):
    if expected_dest and normalized(str(expected_dest)) != normalized(str(plan.root)):
        raise ValueError("显示的目标路径与计划目录不一致，已阻止写入，请重新预览")
    root = safe_folder(catalog, plan.root)
    if root != plan.root or not root.is_dir():
        raise ValueError("目标路径已改变，请重新预览")
    vfn = volume_fn or archive_status.volume_info
    vinfo = vfn(root)
    if (getattr(plan, "target_volume_serial", "") and vinfo.get("serial")
            and plan.target_volume_serial != vinfo["serial"]):
        raise ValueError("目标卷身份已变化，已阻止写入，请重新确认并复查")
    if (getattr(plan, "target_volume", "") and vinfo.get("dev")
            and plan.target_volume != vinfo["dev"]):
        raise ValueError("目标卷身份已变化，已阻止写入，请重新确认并复查")
    total, done = plan.size, 0
    if shutil.disk_usage(root).free < total:
        raise OSError("目标磁盘可用空间不足")
    entry = entry or getattr(plan, "entry_point", "library") or "library"
    mode = mode or getattr(plan, "mode", MODE_MANUAL) or MODE_MANUAL
    parent_batch_id = parent_batch_id or getattr(plan, "parent_batch_id", "")
    options = options if options is not None else getattr(plan, "options", {})
    target_row = archive_status.ensure_target(catalog, root, volume_fn=vfn)
    if not target_row["confirmed"]:
        raise ValueError("目标卷身份已变化，已阻止写入，请重新确认并复查")
    if getattr(plan, "target_uid", "") and target_row["uid"] != plan.target_uid:
        raise ValueError("目标稳定身份已变化，已阻止写入，请重新确认并复查")
    if parent_batch_id:
        pbatch = archive_history.get_batch(catalog, parent_batch_id)
        if not pbatch:
            raise ValueError("原批次不存在，已阻止写入")
        if normalized(pbatch["target_root"]) != normalized(str(root)):
            raise ValueError("重试或续做目标与原批次不一致，已阻止写入")
        if pbatch.get("target_uid") and target_row["uid"] != pbatch["target_uid"]:
            raise ValueError("原批次目标稳定身份已变化，已阻止写入")
        pvol = pbatch.get("target_volume") or ""
        tvol = target_row["volume_serial"] or target_row["volume"] or ""
        if pvol and tvol and pvol != tvol:
            raise ValueError("原批次目标磁盘卷已变化，已阻止写入")
        if pbatch.get("source_scope"):
            source_scope = pbatch["source_scope"]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    logdir = catalog.folder / "归档记录"
    logdir.mkdir(exist_ok=True)
    batch_id = archive_history.new_batch_id()
    manifest = logdir / f"{stamp}-{batch_id[-8:]}.csv"
    result = dict(
        copied=0, existing=0, partial=0, pending=0, failed=0, unexecuted=0,
        canceled=False, manifest=str(manifest), target=str(root), first_error="",
        batch_id=batch_id, written_files=0, written_bytes=0, scan_warning="",
        cursor_advanced=False,
    )
    def guard():
        if (target_row["dir_ident"] != plan.target_dir_ident
                or not archive_status.target_matches(target_row, vfn)):
            raise OSError("目标卷身份已变化或目录已替换，已停止后续写入")

    guard()
    if _changed_groups(catalog, plan):
        raise ValueError("原件或组件集合已变化，请重新预览")
    options = dict(options or {})
    options.pop("coverage_v2", None)
    planned_specs = [_item_planned_spec(e, root) for e in plan.entries]
    item_ids, file_ids_by_item = archive_history.create_batch(
        catalog,
        batch_id=batch_id,
        planned_entries=planned_specs,
        target_id=target_row["id"],
        target_uid=target_row["uid"],
        target_root=str(root),
        target_volume=target_row["volume_serial"] or target_row["volume"],
        entry=entry,
        mode=mode,
        parent_batch_id=parent_batch_id,
        source_scope=source_scope,
        options=options,
        manifest_path=str(manifest),
        cutoff_seq=getattr(plan, "cutoff_seq", 0),
        full_scope=bool(getattr(plan, "full_scope", False)),
    )

    def report(size):
        nonlocal done
        done += size
        control.progress(f"复制并校验  ·  {media.human_size(done)} / {media.human_size(total)}", done, total)

    with manifest.open("x", encoding="utf-8-sig", newline="") as fp:
        writer = csv.writer(fp)
        writer.writerow(["项目编号", "拍摄时间", "时间来源", "源路径", "目标路径", "字节", "SHA256", "文件结果", "项目状态"])
        for entry_obj, bi_id, bf_ids in zip(plan.entries, item_ids, file_ids_by_item):
            item = entry_obj.item

            def record(c, status, group):
                _csv_row(writer, [
                    item.id, item.stamp, item.evidence,
                    c.source.path if c else item.main.path,
                    str(c.dest) if c else "",
                    c.source.size if c else "",
                    c.sha if c else "",
                    status, group,
                ])

            if entry_obj.reason:
                result["pending"] += 1
                archive_history.update_item(catalog, bi_id, result="pending", reason=entry_obj.reason)
                record(None, entry_obj.reason, "暂缓")
                fp.flush()
                continue

            completed = []
            try:
                control.check()
                if not root.is_dir():
                    raise OSError("目标磁盘已断开，已停止后续写入")
                guard()
                folder = entry_obj.copies[0].dest.parent
                safe_folder(catalog, folder, root)
                folder.mkdir(exist_ok=True, parents=True)
                safe_folder(catalog, folder, root)
                for c, bf_id in zip(entry_obj.copies, bf_ids):
                    control.check()
                    try:
                        guard()
                        c.guard = guard
                        msg = _copy_verified(c, control, report)
                        guard()
                    except Stopped:
                        archive_history.update_file(catalog, bf_id, status="unexecuted", error="已停止")
                        raise
                    except (OSError, ValueError) as fexc:
                        archive_history.update_file(catalog, bf_id, status="failed", error=str(fexc))
                        raise
                    finally:
                        c.guard = None
                    now_ts = datetime.now().isoformat(" ", timespec="seconds")
                    archive_history.update_file(
                        catalog, bf_id,
                        status=("skipped" if c.skip else "copied"),
                        source_sha=c.sha, dest_sha=c.sha, verified_at=now_ts,
                    )
                    completed.append((c, msg))
                if entry_obj.partial:
                    key, state = "partial", "部分保存"
                elif all(c.skip for c in entry_obj.copies):
                    key, state = "existing", "已存在"
                else:
                    key, state = "copied", "完整"
                with catalog.db() as db:
                    for c, msg in completed:
                        record(c, msg, state)
                        db.execute(
                            "UPDATE files SET sha=? WHERE id=? AND modified=?",
                            (c.sha, c.source.id, c.source.modified),
                        )
                        if not entry_obj.partial:
                            db.execute(
                                "INSERT OR REPLACE INTO receipts VALUES(?,?,?,?,?)",
                                (c.source.id, c.source.modified, str(c.dest), c.sha, stamp),
                            )
                archive_history.update_item(
                    catalog, bi_id, result=key,
                    reason=("仅存已有部分" if key == "partial" else ("已有相同文件" if key == "existing" else "")),
                )
                result[key] += 1
            except (OSError, ValueError, Stopped) as exc:
                for c, msg in completed:
                    record(c, msg, "未完成")
                for c, bf_id in zip(entry_obj.copies[len(completed):], bf_ids[len(completed):]):
                    record(c, str(exc) or "已停止", "未完成")
                    if isinstance(exc, Stopped):
                        archive_history.update_file(catalog, bf_id, status="unexecuted", error="已停止")
                if isinstance(exc, Stopped):
                    archive_history.update_item(catalog, bi_id, result="unexecuted", reason="任务已停止")
                    result["canceled"] = True
                    break
                for bf_id in bf_ids[len(completed) + 1:]:
                    archive_history.update_file(catalog, bf_id, status="unexecuted", error="前序文件失败未执行")
                archive_history.update_item(catalog, bi_id, result="failed", reason=str(exc))
                result["failed"] += 1
                result["first_error"] = result["first_error"] or str(exc)
                if "目标磁盘已断开" in str(exc) or "目标卷身份已变化" in str(exc):
                    break
            finally:
                fp.flush()

    final_counts = archive_history.finalize_batch(
        catalog, batch_id, canceled=result["canceled"], first_error=result["first_error"],
    )
    for k in ("copied", "existing", "partial", "pending", "failed", "unexecuted", "written_files", "written_bytes"):
        result[k] = final_counts[k]

    if not archive_status.target_matches(target_row, vfn):
        result["scan_warning"] = "目标身份发生变化，已停止写入和回扫，请重新核对"
        archive_history.set_scan_result(catalog, batch_id, source_id=0, scan_warning=result["scan_warning"])
        return result
    if result["copied"] or result["existing"] or result["partial"]:
        control.progress("正在关联归档目录", force=True)
        sid = catalog.register_archive(root)
        result["source"] = sid
        try:
            catalog.scan(control, {sid})
            archive_history.set_scan_result(catalog, batch_id, source_id=sid, scan_warning="")
        except Stopped:
            result["canceled"] = True
            archive_history.set_scan_result(catalog, batch_id, source_id=sid, scan_warning="归档已写入，但刷新索引已停止，请重新扫描")
        except (OSError, ValueError) as exc:
            warning = f"归档已写入，但刷新索引失败：{exc}"
            result["scan_warning"] = warning
            result["first_error"] = result["first_error"] or warning
            archive_history.set_scan_result(catalog, batch_id, source_id=sid, scan_warning=warning)
    _finalize_cursor_if_eligible(catalog, plan, target_row, result, mode, vfn)
    return result


def _can_advance_cursor(catalog: Catalog, plan: Plan, target_row: dict, result: dict, mode: str) -> bool:
    """Independently verify full-scope coverage and clean completion before advancing cursors."""
    if not (
        getattr(plan, "full_scope", False)
        and getattr(plan, "selection_mode", SCOPE_SELECTED) == SCOPE_FULL
        and mode in (MODE_ALL, MODE_SINCE_LAST)
        and getattr(plan, "source_ids", None)
        and not getattr(plan, "filter_summary", "")
        and target_row.get("confirmed")
        and (not getattr(plan, "target_uid", "") or target_row.get("uid") == plan.target_uid)
        and not result["canceled"]
        and result["failed"] == 0
        and result["unexecuted"] == 0
        and result["pending"] == 0
        and result["partial"] == 0
        and not result["scan_warning"]
        and len(plan.entries) > 0
    ):
        return False
    ord_all = archive_status.ordinary_source_ids(catalog)
    plan_sids = set(plan.source_ids)
    if not plan_sids <= ord_all:
        return False
    cutoff = int(getattr(plan, "cutoff_seq", 0) or 0)
    if cutoff <= 0:
        return False
    planned_keys = {archive_status.item_key(e.item) for e in plan.entries}
    planned_fids = {f.id for e in plan.entries for f in e.item.files if f.source in plan_sids}
    expected_keys = set(getattr(plan, "expected_keys", []) or [])
    if expected_keys and planned_keys != expected_keys:
        return False
    # Ensure no eligible item with import_seq <= cutoff was omitted by a filtered/shrunk list.
    # Match by stable key OR covered in-scope file_id because copying populates previously empty SHA digests.
    all_scope = archive_status.scope_items(catalog, source_id=(next(iter(plan_sids)) if len(plan_sids) == 1 else 0))
    if mode == MODE_ALL:
        required_items = [
            it for it in all_scope
            if archive_status.item_import_seq(it, plan_sids) <= cutoff
        ]
    else:
        ok, per_src, _, _ = archive_status.scope_cursors_map(catalog, target_row["id"], plan_sids)
        if not ok:
            return False
        saved_per_src = (getattr(plan, "options", {}) or {}).get("per_source_cursors")
        if saved_per_src:
            expected_map = {int(k): int(v) for k, v in saved_per_src.items()}
            if per_src != expected_map:
                return False
        else:
            base_seq = int(getattr(plan, "cursor_seq_at_preview", 0) or 0)
            if min(per_src.values()) != base_seq:
                return False
        required_items = [
            it for it in all_scope
            if archive_status.item_is_new_for_cursors(it, per_src)
            and archive_status.item_import_seq(it, plan_sids) <= cutoff
        ]
    for it in required_items:
        it_fids = {f.id for f in it.files if f.source in plan_sids}
        if archive_status.item_key(it) not in planned_keys and not (it_fids & planned_fids):
            return False
    # Final check on persisted item outcomes (must all be copied or existing, no missing rows).
    final_items = archive_history.list_batch_items(catalog, result["batch_id"])
    if len(final_items) != len(plan.entries):
        return False
    if any(it["result"] not in ("copied", "existing") for it in final_items):
        return False
    return True


def _finalize_cursor_if_eligible(catalog, plan, target_row, result, mode, volume_fn):
    if _can_advance_cursor(catalog, plan, target_row, result, mode) and not _changed_groups(catalog, plan):
        result["cursor_advanced"] = archive_status.advance_cursors(
            catalog, target_row["id"], plan.source_ids, plan.cutoff_seq, result["batch_id"],
            target=target_row, volume_fn=volume_fn,
        )
