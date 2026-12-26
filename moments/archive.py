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


@dataclass(slots=True)
class Copy:
    source: File
    dest: Path
    sha: str = ""
    skip: bool = False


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
    target_volume: str = ""
    target_volume_serial: str = ""
    free_bytes: int = -1
    options: dict = field(default_factory=dict)
    has_baseline: bool = True
    empty_message: str = ""
    incomplete_count: int = 0

    @property
    def pending(self):
        return [c for e in self.entries for c in e.copies if not c.skip]

    @property
    def size(self):
        return sum(c.source.size for c in self.pending)

    @property
    def will_advance_cursor(self):
        return (
            self.full_scope
            and self.mode in (MODE_ALL, MODE_SINCE_LAST)
            and bool(self.source_ids)
            and self.has_baseline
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
        full_scope=bool(full_scope),
        parent_batch_id=parent_batch_id or "",
        target_id=target_row["id"],
        target_uid=target_row["uid"],
        target_volume=target_row["volume"],
        target_volume_serial=target_row["volume_serial"],
        free_bytes=free_bytes,
        options=dict(
            unknown=bool(unknown),
            partial=bool(partial),
            prefix=bool(prefix),
            allow_group_rename=bool(allow_group_rename),
        ),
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
    return plan


def _resolve_batch_items(catalog: Catalog, batch_id: str, wanted_result: str) -> tuple[dict, list[Item]]:
    batch = archive_history.get_batch(catalog, batch_id)
    if not batch:
        raise ValueError("未找到指定的归档批次")
    saved_items = archive_history.list_batch_items(catalog, batch_id, result=wanted_result)
    all_now = catalog.all_items()
    by_key = {}
    by_fid = {}
    by_path = {}
    for it in all_now:
        by_key[archive_status.item_key(it)] = it
        for f in it.files:
            by_fid[f.id] = it
            by_path[normalized(f.path)] = it
    resolved = []
    seen = set()
    for si in saved_items:
        found = by_key.get(si["item_key"])
        if not found:
            for cs in si.get("components_snapshot", []):
                found = by_fid.get(cs.get("file_id")) or by_path.get(normalized(cs.get("source_path", "")))
                if found:
                    break
        if not found and si.get("item_ref", "").isdigit():
            found = by_fid.get(int(si["item_ref"]))
        if found:
            scope = int(si.get("source_scope") or 0)
            view = found.at_source(scope) if scope else found
            if view is not None and view.id not in seen:
                seen.add(view.id)
                resolved.append(view)
    return batch, resolved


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
) -> Plan:
    """Unified preview builder for all 6 archive workflows."""
    ord_ids = sorted([source_id] if source_id else archive_status.ordinary_source_ids(catalog))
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

    if mode in (MODE_RETRY_FAILED, MODE_RESUME_INCOMPLETE):
        if not parent_batch_id:
            raise ValueError("缺少原批次编号")
        wanted = "failed" if mode == MODE_RETRY_FAILED else "unexecuted"
        batch, items = _resolve_batch_items(catalog, parent_batch_id, wanted)
        opts = batch.get("options") or {}
        plan = prepare(
            catalog, items, batch["target_root"], control,
            prefix=prefix or bool(opts.get("prefix")),
            unknown=unknown or bool(opts.get("unknown")),
            partial=partial or bool(opts.get("partial")),
            allow_group_rename=allow_group_rename,
            mode=mode,
            entry_point=("retry" if mode == MODE_RETRY_FAILED else "resume"),
            source_ids=ord_ids,
            cutoff_seq=cutoff_seq,
            full_scope=False,
            parent_batch_id=parent_batch_id,
            volume_fn=volume_fn,
        )
        if not items:
            plan.empty_message = "该批次没有可重试的失败项" if mode == MODE_RETRY_FAILED else "该批次没有未完成的项目"
        return plan

    if selected_items is not None:
        if source_id:
            scoped = [v for it in selected_items if (v := it.at_source(source_id, missing=False)) is not None]
        else:
            scoped = list(selected_items)
    else:
        scoped = archive_status.scope_items(catalog, source_id=source_id)
    is_full = bool(full_scope) if full_scope is not None else (selected_items is None and mode in (MODE_ALL, MODE_SINCE_LAST))

    if mode == MODE_SINCE_LAST:
        has_base, cursor_seq = archive_status.scope_cursor(catalog, target_row["id"], ord_ids)
        if not has_base:
            plan = Plan(
                safe_folder(catalog, target), [],
                mode=MODE_SINCE_LAST, entry_point=entry_point,
                source_ids=ord_ids, cutoff_seq=cutoff_seq, full_scope=False,
                target_id=target_row["id"], target_uid=target_row["uid"],
                target_volume=target_row["volume"], target_volume_serial=target_row["volume_serial"],
                has_baseline=False, empty_message="尚未完成首次全范围归档",
            )
            return plan
        ord_set = set(ord_ids)
        new_items = [it for it in scoped if archive_status.item_import_seq(it, ord_set) > cursor_seq]
        incomplete = sum(
            b["failed_count"] + b["unexecuted_count"] + b["pending_count"]
            for b in archive_history.list_batches(catalog, target_id=target_row["id"])
        )
        plan = prepare(
            catalog, new_items, target, control,
            prefix=prefix, unknown=unknown, partial=partial, allow_group_rename=allow_group_rename,
            mode=MODE_SINCE_LAST, entry_point=entry_point, source_ids=ord_ids,
            cutoff_seq=cutoff_seq, full_scope=is_full, volume_fn=volume_fn,
        )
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
        )

    return prepare(
        catalog, scoped, target, control,
        prefix=prefix, unknown=unknown, partial=partial, allow_group_rename=allow_group_rename,
        mode=mode, entry_point=entry_point, source_ids=ord_ids,
        cutoff_seq=cutoff_seq, full_scope=is_full and selected_items is None, volume_fn=volume_fn,
    )


def _copy_verified(c, control, report):
    f, dest = c.source, c.dest
    f.verify()
    if c.skip:
        if dest.is_symlink() or media.local_stat(dest).st_size != f.size:
            raise OSError("已存在的文件发生变化")
        if c.sha != media.digest(dest,control.check) or c.sha != media.digest(f.path,control.check):
            raise OSError("已存在的文件或源文件发生变化")
        return "已有相同文件"
    if os.path.lexists(dest):
        raise FileExistsError("预览后出现同名文件，请重新预览")
    handle, temp = tempfile.mkstemp(prefix=".album-", suffix=".part", dir=dest.parent)
    try:
        h = hashlib.sha256()
        with os.fdopen(handle,"wb") as out, open(f.path,"rb") as src:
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
        c.sha = h.hexdigest()
        if (f.sha and c.sha != f.sha) or os.path.getsize(temp) != f.size or c.sha != media.digest(temp,control.check):
            raise OSError("文件校验未通过")
        os.utime(temp, ns=(f.modified, f.modified))
        control.check()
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
            skip=False,
        )
        for f in item.parts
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
                cur_vol = vfn(root)
                if ((target_row["volume_serial"] and cur_vol.get("serial") and cur_vol["serial"] != target_row["volume_serial"])
                        or (target_row["volume"] and cur_vol.get("dev") and cur_vol["dev"] != target_row["volume"])):
                    raise OSError("目标卷身份已变化，已停止后续写入")
                folder = entry_obj.copies[0].dest.parent
                safe_folder(catalog, folder, root)
                folder.mkdir(exist_ok=True, parents=True)
                safe_folder(catalog, folder, root)
                for c, bf_id in zip(entry_obj.copies, bf_ids):
                    control.check()
                    try:
                        msg = _copy_verified(c, control, report)
                    except Stopped:
                        archive_history.update_file(catalog, bf_id, status="unexecuted", error="已停止")
                        raise
                    except (OSError, ValueError) as fexc:
                        archive_history.update_file(catalog, bf_id, status="failed", error=str(fexc))
                        raise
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
    if (
        getattr(plan, "full_scope", False)
        and mode in (MODE_ALL, MODE_SINCE_LAST)
        and getattr(plan, "source_ids", None)
        and not result["canceled"]
        and result["failed"] == 0
        and result["unexecuted"] == 0
        and result["pending"] == 0
        and result["partial"] == 0
        and not result["scan_warning"]
    ):
        archive_status.advance_cursors(
            catalog, target_row["id"], plan.source_ids, getattr(plan, "cutoff_seq", 0), batch_id
        )
        result["cursor_advanced"] = True
    return result
