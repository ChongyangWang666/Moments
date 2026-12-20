"""Keep the catalog beside Moments.exe and adopt an existing 0.2.0 catalog once."""
from contextlib import closing
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from PySide6.QtCore import QLockFile


def installation(entry):
    parent=Path(entry).resolve().parent
    return parent.parent if parent.name=="_internal" else parent


def check_catalog(folder):
    """Read only the database, without opening any of the indexed media."""
    database=folder/"library.sqlite3"
    with closing(sqlite3.connect(database.as_uri()+"?mode=ro",uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall()!=[("ok",)]:
            raise ValueError("图库数据库完整性检查未通过")
        return tuple(db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                     for name in ("sources","files","labels","memberships","adjustments","receipts"))


def _copy_to_other_disk(old,target,counts):
    # Publish a complete copy in one rename. Keep the original on the other disk.
    with TemporaryDirectory(dir=target.parent,prefix=".moments-") as temp:
        stage=Path(temp)/"data"
        def skip(folder,names):
            return {"application.lock"} if Path(folder)==old else set()
        shutil.copytree(old,stage,ignore=skip)
        if check_catalog(stage)!=counts:
            raise ValueError("迁移后的图库记录数量不一致")
        stage.rename(target)


def prepare_folder(install,legacy=None):
    install=Path(install).resolve(strict=True)
    target=install/"data"
    if os.path.lexists(target):
        if not target.is_dir() or target.is_symlink() or target.is_junction():
            raise ValueError(f"请检查程序目录中的 data 文件夹\n{target}")
        if (target/"library.sqlite3").is_file():
            return target
    if not legacy or not (Path(legacy)/"library.sqlite3").is_file():
        target.mkdir(exist_ok=True)
        return target
    old=Path(legacy).absolute()
    if target.exists():
        raise ValueError(f"data 目录已存在，未覆盖其中的文件。请先将此目录改名后重试。\n{target}")
    if (old.name!="MomentsPhoto" or old.is_symlink() or old.is_junction()
            or install.is_relative_to(old.resolve())):
        raise ValueError("旧图库与程序目录重叠或指向链接，已停止迁移")
    lock=QLockFile(str(old/"application.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        raise ValueError("无法锁定旧版图库。请退出旧版并检查目录权限后重试。")
    try:
        for entry in old.rglob("*"):
            if entry.is_symlink() or entry.is_junction():
                raise ValueError("旧图库包含目录链接或符号链接，已停止迁移")
        counts=check_catalog(old)
        if old.stat().st_dev!=install.stat().st_dev:
            _copy_to_other_disk(old,target,counts)
            return target
    finally:
        lock.unlock()
    # Windows prevents a directory rename while the old application's lock
    # handle is open. Same-volume rename also refuses an existing destination.
    if target.exists() or (old/"application.lock").exists():
        raise ValueError("图库正在使用或目标已改变，已停止迁移")
    old.rename(target)
    try:
        if check_catalog(target)!=counts:
            raise ValueError("迁移后的图库记录数量不一致")
    except (OSError,sqlite3.Error,ValueError):
        if not old.exists():
            target.rename(old)
        raise
    return target


def application_data(entry):
    install=installation(entry)
    local=os.getenv("LOCALAPPDATA")
    # Running a source checkout must not take ownership of the installed library.
    legacy=Path(local)/"MomentsPhoto" if local and Path(entry).resolve().parent.name=="_internal" else None
    return prepare_folder(install,legacy)
