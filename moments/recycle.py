"""Per-location recycling. There is deliberately no permanent deletion fallback."""
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QFile

from .library import group_files, identity, normalized, within


def local_pairs(item):
    """Only offer a group action for an unambiguous, co-located Live Photo."""
    if item.kind!="live":
        return {}
    folders={}
    for f in item.files:
        if f.available:
            folders.setdefault(normalized(Path(f.path).parent),[]).append(f)
    return {folder:parts for folder,parts in folders.items()
            if len(parts)==2 and {f.kind for f in parts}=={"photo","video"}}


def safe_file(f):
    if not f.available:
        raise ValueError("文件不可用，请刷新图库")
    path=Path(f.path)
    if not path.is_absolute() or normalized(path.resolve(strict=True))!=normalized(path):
        raise ValueError("路径已变化或包含链接，请刷新图库")
    st=f.verify()
    if getattr(st,"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("此位置由同步服务或链接管理，无法安全回收")
    if any(p.lower().replace(" ","") in {"icloudphotos","icloud照片","icloud相片","icloud相簿"} for p in path.parts):
        raise ValueError("请在 iCloud 中管理同步目录里的文件")
    if os.name=="nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) not in (2,3):
            raise ValueError("仅支持可使用回收站的本地磁盘")
    return identity(st)


def recycle_file(path):
    if not QFile.supportsMoveToTrash():
        raise OSError("当前系统不支持回收站")
    file=QFile(str(path))
    if not file.moveToTrash():
        raise OSError(f"无法移入系统回收站。请检查磁盘、文件占用和权限。\n{path}")
    if os.path.lexists(path):
        raise OSError("原路径仍有文件，请刷新图库")


@dataclass(frozen=True)
class Removal:
    item: object
    targets: tuple
    snapshot: tuple
    remaining: tuple
    last: tuple

    @property
    def prompt(self):
        names={"photo":"静图" if self.item.kind=="live" else "照片",
               "video":"动态片段" if self.item.kind=="live" else "视频"}
        lines=[]
        for k,n in self.remaining:
            if n:
                lines.append(f"{names[k]}还剩 {n} 份可用副本")
            else:
                lines.append(f"这是{names[k]}的最后一份可用文件")
        return "。".join(lines)+"。"


def inspect_removal(catalog,item,targets):
    targets=tuple(targets)
    ids={f.id for f in targets}
    if not targets or len(ids)!=len(targets) or any(not any(f is x for x in item.files) for f in targets):
        raise ValueError("所选文件不属于此项目")
    if len(ids)>1 and not any(ids=={x.id for x in pair} for pair in local_pairs(item).values()):
        raise ValueError("只能同时回收同一位置的一组实况文件")
    snapshot=[]
    with catalog.db() as db:
        for f in item.files:
            row=db.execute("""SELECT f.*,s.root,s.enabled FROM files f JOIN sources s ON s.id=f.source
                WHERE f.id=?""",(f.id,)).fetchone()
            if (not row or not row["enabled"] or row["trashed"] or row["path"]!=f.path
                or row["modified"]!=f.modified or row["available"]!=f.available
                or row["ident"]!=f.ident or not within(f.path,row["root"])):
                raise ValueError("图库记录已变化，请刷新后重试")
            if f.id in ids:
                key=safe_file(f)
            elif f.available:
                key=identity(f.verify())
            else:
                key=None
            snapshot.append((f.id,key))
    kinds=sorted({f.kind for f in targets})
    counts=tuple((kind,sum(1 for f in item.files if f.kind==kind and f.available and f.id not in ids))
                 for kind in kinds)
    return Removal(item,targets,tuple(snapshot),counts,tuple(k for k,n in counts if not n))


def execute_removal(catalog,request,move=recycle_file):
    item=request.item
    check=inspect_removal(catalog,item,request.targets)
    if check.snapshot!=request.snapshot or check.remaining!=request.remaining:
        raise ValueError("文件或副本已变化，请重新确认")
    removed=set()
    failure=""
    with catalog.db() as db:
        for f in request.targets:
            try:
                if safe_file(f)!=dict(request.snapshot)[f.id]:
                    raise ValueError("文件发生变化，请刷新图库")
                move(f.path)
            except (OSError, ValueError) as e:
                failure=str(e)
                break
            removed.add(f.id)
            db.execute("UPDATE files SET trashed=1,missing=0,available=0 WHERE id=?",(f.id,))
            # Manual pairing can be tied to the first path, which may have just gone away.
            alt=next((x for x in item.files if x.available and x.kind==f.kind and x.id not in removed),None)
            if alt:
                db.execute("UPDATE files SET partner=? WHERE partner=?",(alt.id,f.id))
                for x in item.files:
                    if x.partner==f.id:
                        x.partner=alt.id
            if not any(x.available and x.id not in removed for x in item.files):
                db.executemany("UPDATE files SET trashed=1 WHERE id=? AND missing=1",[(x.id,) for x in item.files])
            db.commit()
    if not removed:
        raise OSError(failure)
    remaining=[x for x in item.files if x.id not in removed]
    if not any(not x.missing for x in remaining):
        return None,failure
    updated=group_files(remaining+item.extras)
    return next((it for it in updated if it.kind!="extra" and not it.missing),None),failure
