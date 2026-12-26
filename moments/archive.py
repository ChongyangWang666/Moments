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

    @property
    def action(self):
        if self.reason:
            return self.reason
        if self.copies and all(c.skip for c in self.copies):
            return "已存在" if not self.partial else "已有部分文件"
        return "仅存已有部分" if self.partial else ("重名另存" if self.renamed else "复制")


@dataclass
class Plan:
    root: Path
    entries: list[Entry]

    @property
    def pending(self):
        return [c for e in self.entries for c in e.copies if not c.skip]

    @property
    def size(self):
        return sum(c.source.size for c in self.pending)


def safe_folder(catalog: Catalog, path, base=None):
    p = Path(path)
    actual = p.resolve()
    if base and (not within(actual,base) or normalized(actual) != normalized(p)):
        raise ValueError("目标子目录包含链接或已改变")
    if any(part.casefold().replace(" ", "") in ("icloudphotos","icloud照片","icloud相片","icloud相簿")
           for part in actual.parts):
        raise ValueError("不能将 iCloud 照片同步目录作为归档目标")
    if within(actual,catalog.folder):
        raise ValueError("不能使用图库数据库所在目录")
    if base:
        return actual
    with catalog.db() as db:
        sources = db.execute("SELECT root,archive FROM sources").fetchall()
        sync_roots = db.execute("SELECT root FROM icloud_roots WHERE mode='sync' AND enabled=1").fetchall()
    for sr in sync_roots:
        sroot = Path(sr["root"]).resolve()
        if within(actual, sroot) or within(sroot, actual):
            raise ValueError("不能将 iCloud 照片同步目录作为归档目标")
    for source in sources:
        root = Path(source["root"]).resolve()
        if source["archive"] and root==actual:
            continue
        if within(actual,root) or within(root,actual):
            raise ValueError("归档目标与照片来源重叠，请另选独立目录")
    return actual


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


def _existing_group(item, files, folder, reserved, control):
    """A different source copy may now be primary. Reuse verified destinations by content."""
    available={}
    for f in item.files+item.extras:
        p=Path(f.path)
        if f.available and f.sha and p.parent==folder and normalized(p) not in reserved:
            available.setdefault((f.kind,f.sha),[]).append(p)
    if not all((f.kind,f.sha) in available for f in files):
        return []
    for first in available[(files[0].kind,files[0].sha)]:
        group=[]
        for f in files:
            matches=available[(f.kind,f.sha)]
            dest=next((p for p in matches if p.stem.casefold()==first.stem.casefold()),None)
            if not dest or dest.is_symlink() or not dest.is_file():
                break
            f.verify()
            if media.local_stat(dest).st_size!=f.size or media.digest(dest,control.check)!=f.sha:
                break
            group.append(Copy(f,dest,f.sha,True))
        if len(group)==len(files):
            return group
    return []


def prepare(catalog: Catalog, items, target, control: Control, *, unknown=False, partial=False, prefix=False):
    root = safe_folder(catalog,target)
    if not root.is_dir():
        raise ValueError("归档目标未连接或不存在")
    plan = Plan(root, [])
    reserved = set()
    checked = set()
    for i, item in enumerate(items):
        control.check()
        control.progress(f"正在核对目标  ·  {i+1:,} / {len(items):,}",i,len(items))
        entry = Entry(item)
        plan.entries.append(entry)
        files, entry.reason = _files(item,partial)
        if entry.reason:
            continue
        if all(within(f.path,root) for f in files):
            entry.reason="已位于归档目录"
            continue
        stamp = item.stamp
        if not stamp and not unknown:
            entry.reason = "日期待确认"
            continue
        entry.partial = bool(item.warning or not item.available or any(not f.available for f in item.extras))
        folder = root/stamp[:4]/stamp[5:7] if stamp else root/"日期未知"
        if folder not in checked:
            safe_folder(catalog,folder,root)
            checked.add(folder)
        base = Path(item.main.path).stem
        if prefix and stamp:
            marker=datetime.fromisoformat(stamp).strftime("%Y%m%d_%H%M%S_")
            if not base.startswith(marker):
                base = marker+base
        counts = {}
        endings = []
        for f in files:
            ext = Path(f.path).suffix
            n = counts.get(ext.lower(),0)+1
            counts[ext.lower()] = n
            endings.append((f"_{n}" if n > 1 else "")+ext)
        try:
            existing=_existing_group(item,files,folder,reserved,control)
            if existing:
                entry.copies=existing
                reserved.update(normalized(c.dest) for c in existing)
                continue
            for f in files:
                f.verify()
            checksums = {}
            for num in range(1,100001):
                control.check()
                suffix = "" if num == 1 else f"_{num}"
                batch = []
                for f,ext in zip(files,endings):
                    dest = folder/(base+suffix+ext)
                    if normalized(dest) in reserved:
                        break
                    same = False
                    if os.path.lexists(dest):
                        if dest.is_symlink() or not dest.is_file() or media.local_stat(dest).st_size != f.size:
                            break
                        if f.id not in checksums:
                            checksums[f.id] = media.digest(f.path,control.check)
                        if checksums[f.id] != media.digest(dest,control.check):
                            break
                        same = True
                    batch.append(Copy(f,dest,checksums.get(f.id,""),same))
                if len(batch) == len(files):
                    entry.copies = batch
                    entry.renamed = num > 1
                    reserved.update(normalized(c.dest) for c in batch)
                    break
            else:
                entry.reason = "重名过多"
        except OSError as exc:
            entry.reason = f"暂缓 · {exc}"
    return plan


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
    entry: str = "library",
    mode: str = "manual",
    parent_batch_id: str = "",
    source_scope: str = "all",
    options: dict | None = None,
):
    root = safe_folder(catalog, plan.root)
    if root != plan.root or not root.is_dir():
        raise ValueError("目标路径已改变，请重新预览")
    total, done = plan.size, 0
    if shutil.disk_usage(root).free < total:
        raise OSError("目标磁盘可用空间不足")
    target_row = archive_status.ensure_target(catalog, root)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    logdir = catalog.folder / "归档记录"
    logdir.mkdir(exist_ok=True)
    batch_id = archive_history.new_batch_id()
    manifest = logdir / f"{stamp}-{batch_id[-8:]}.csv"
    result = dict(
        copied=0, existing=0, partial=0, pending=0, failed=0, unexecuted=0,
        canceled=False, manifest=str(manifest), target=str(root), first_error="",
        batch_id=batch_id, written_files=0, written_bytes=0, scan_warning="",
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
    return result
