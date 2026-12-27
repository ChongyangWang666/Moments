"""SQLite index. A scan only updates catalog metadata, never the original files."""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import threading
import time
from uuid import uuid4
from collections import defaultdict
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import media


def normalized(path):
    return os.path.normcase(os.path.abspath(path))


def within(path, root):
    return Path(normalized(path)).is_relative_to(normalized(root))


def identity(st):
    if not st.st_ino:
        return ""
    return f"{st.st_dev}:{st.st_ino}:{getattr(st,'st_birthtime_ns',0)}"


def verified_digest(path, check=lambda: None, *, size=None, modified=None, ident=""):
    """Hash an ordinary local file, rejecting changes before or during the read."""
    before = media.local_stat(path)
    if (not stat.S_ISREG(before.st_mode) or
            (size is not None and before.st_size != size) or
            (modified is not None and before.st_mtime_ns != modified) or
            (ident and identity(before) != ident) or
            getattr(before, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise OSError(f"文件已改变或不是普通本地文件：{path}")
    sha = media.digest(path, check)
    after = media.local_stat(path)
    if (before.st_size, before.st_mtime_ns, identity(before)) != (
            after.st_size, after.st_mtime_ns, identity(after)):
        raise OSError(f"校验期间文件已变化：{path}")
    return sha


class Stopped(Exception):
    pass


class Control:
    def __init__(self, callback=lambda *args: None):
        self.cancel = threading.Event()
        self.paused = threading.Event()
        self.callback = callback
        self.last = 0

    def check(self):
        while self.paused.is_set() and not self.cancel.wait(0.15):
            pass
        if self.cancel.is_set():
            raise Stopped

    def progress(self, message, done=0, total=0, force=False):
        now = time.monotonic()
        if force or now-self.last > .18:
            self.last = now
            self.callback(message, done, total)


@dataclass(slots=True)
class File:
    id: int
    source: int
    path: str
    kind: str
    size: int
    modified: int
    imported: str
    taken: str
    zone: str
    evidence: str
    cid: str
    model: str
    gps: str
    width: int
    height: int
    duration: float
    error: str
    sha: str
    available: int
    corrected: str
    favorite: int
    partner: int
    missing: int = 0
    ident: str = ""
    camera: str = ""
    import_seq: int = 0
    labels: set = field(default_factory=set)

    @property
    def stem(self):
        return os.path.normcase(os.path.splitext(self.path)[0])

    @property
    def timestamp(self):
        return self.corrected or self.taken

    @property
    def key(self):
        return self.id, self.size, self.modified

    def verify(self):
        st = media.local_stat(self.path)
        if (not stat.S_ISREG(st.st_mode) or (st.st_size, st.st_mtime_ns) != (self.size, self.modified)
                or (self.ident and identity(st) != self.ident)):
            raise OSError("文件已变化，请刷新来源")
        return st

    @property
    def state(self):
        return "可用" if self.available else "缺失" if self.missing else "离线"

    @property
    def health(self):
        if self.missing:
            return "缺失"
        if not self.available:
            return "未连接"
        if self.error:
            return "读取异常"
        return "可用"


@dataclass(slots=True)
class LocationGroup:
    source_id: int
    parent: str
    parent_key: str
    files: list[File]
    extras: list[File]
    missing_roles: list[str]
    status: str
    scoped_out: bool = False
    source_name: str = ""
    source_root: str = ""
    is_archive: bool = False
    pair_files: list[File] = field(default_factory=list)


@dataclass(slots=True)
class Item:
    parts: list[File]
    copies: list[File] = field(default_factory=list)
    extras: list[File] = field(default_factory=list)
    warning: str = ""
    candidate: int = 0
    scope: int = 0
    ref_extras: list[File] = field(default_factory=list)

    @property
    def main(self):
        return self.parts[0]

    @property
    def id(self):
        return self.main.id

    @property
    def files(self):
        return self.parts + self.copies

    @property
    def kind(self):
        return "live" if len(self.parts) == 2 else self.main.kind

    def at_source(self, sid, missing=False):
        """Choose components from just one source, keeping other copies for safety counts."""
        if not sid:
            return self
        local = [f for f in self.files if f.source == sid and (missing or not f.missing)]
        if not local:
            return None
        parts = []
        warning = self.warning
        for part in self.parts:
            matches = [f for f in local if f.kind == part.kind]
            if matches:
                parts.append(max(matches, key=lambda f: f.available))
            else:
                warning = "缺静图" if part.kind == "photo" else "缺动态片段"
        chosen = {p.id for p in parts}
        return Item(parts, [f for f in self.files if f.id not in chosen],
                    [f for f in self.extras if f.source == sid], warning, self.candidate, sid,
                    list(self.extras + self.ref_extras))

    @property
    def component_status(self):
        if self.missing:
            return "文件缺失"
        if self.warning in ("配对待确认", "实况标识冲突", "疑似实况"):
            return self.warning
        if self.kind == "live" and any(p.available for p in self.parts) and not self.available:
            return "缺动态片段" if self.main.available else "缺静图"
        if self.partial_view:
            return self.warning or ("缺动态片段" if self.kind == "photo" else "缺静图")
        if self.warning in ("缺静图", "缺动态片段"):
            return self.warning
        if not self.available:
            return "未连接"
        if any(e.missing for e in self.extras):
            return "缺关联附件"
        if any(f.error for f in self.parts + self.extras):
            return "读取异常"
        return "组件齐全"

    def location_groups(self, source_map=None):
        """Group all known files and extras by (source_id, actual parent directory)."""
        source_map = source_map or {}
        all_extras = list({f.id: f for f in (self.extras + self.ref_extras) if f.kind == "extra"}.values())
        expected_extra_exts = {Path(e.path).suffix.lower() for e in all_extras}
        required_roles = set()
        if self.kind == "live" or self.partial_view or self.warning in ("缺静图", "缺动态片段"):
            required_roles = {"photo", "video"}
        elif self.kind in ("photo", "video"):
            required_roles = {self.kind}

        buckets = defaultdict(list)
        parents = {}
        for f in self.files + all_extras:
            parent_path = str(Path(f.path).parent)
            pkey = normalized(parent_path)
            key = (f.source, pkey)
            buckets[key].append(f)
            parents.setdefault(key, parent_path)

        groups = []
        for (sid, pkey), entries in buckets.items():
            g_media = [f for f in entries if f.kind != "extra"]
            g_extras = [f for f in entries if f.kind == "extra"]
            present_kinds = {f.kind for f in g_media if f.available and not f.missing}
            offline_kinds = {f.kind for f in g_media if not f.available and not f.missing}
            missing_roles = []
            if "photo" in required_roles and "photo" not in present_kinds and "photo" not in offline_kinds:
                missing_roles.append("缺静图")
            if "video" in required_roles and "video" not in present_kinds and "video" not in offline_kinds:
                missing_roles.append("缺动态片段")
            if expected_extra_exts and g_media:
                present_exts = {Path(e.path).suffix.lower() for e in g_extras if not e.missing}
                if not expected_extra_exts <= present_exts:
                    missing_roles.append("缺关联附件")
            has_error = any(f.available and f.error for f in entries)
            if self.warning in ("配对待确认", "实况标识冲突"):
                status = self.warning
            elif missing_roles:
                status = "、".join(missing_roles) + (" · 读取异常" if has_error else "")
            elif any(f.missing for f in entries):
                status = "部分缺失"
            elif any(not f.available for f in entries):
                status = "未连接" if not any(f.available for f in entries) else "部分未连接"
            elif has_error:
                status = "读取异常"
            else:
                status = "组件齐全"

            src = source_map.get(sid) or {}
            src_root = src.get("root", "")
            src_name = (Path(src_root).name or src_root) if src_root else f"来源 #{sid}"
            is_archive = bool(src.get("archive"))
            scoped_out = bool(self.scope and sid != self.scope)
            pair_files = []
            if not scoped_out and self.kind == "live":
                avail_media = [f for f in g_media if f.available]
                if len(avail_media) == 2 and {f.kind for f in avail_media} == {"photo", "video"}:
                    pair_files = sorted(avail_media, key=lambda x: (x.kind != "photo", x.id))
            groups.append(LocationGroup(
                source_id=sid,
                parent=parents[(sid, pkey)],
                parent_key=pkey,
                files=sorted(g_media, key=lambda x: (x.kind != "photo", x.id)),
                extras=sorted(g_extras, key=lambda x: x.path.casefold()),
                missing_roles=missing_roles,
                status=status,
                scoped_out=scoped_out,
                source_name=src_name,
                source_root=src_root,
                is_archive=is_archive,
                pair_files=pair_files,
            ))
        groups.sort(key=lambda g: (g.scoped_out, g.is_archive, g.source_id, g.parent_key))
        return groups

    @property
    def stamp(self):
        return self.main.timestamp or (self.parts[1].timestamp if len(self.parts) == 2 else "")

    @property
    def evidence(self):
        src = self.main if self.main.timestamp else self.parts[-1]
        return "手动修正" if src.corrected else (src.evidence or "无可靠拍摄时间")

    @property
    def favorite(self):
        return any(f.favorite for f in self.files)

    @property
    def available(self):
        if len(self.parts) == 1:
            return bool(self.main.available)
        return all(f.available for f in self.parts)

    @property
    def missing(self):
        return bool(self.main.missing) and all(f.missing for f in self.files)

    @property
    def duplicates(self):
        if not self.copies:
            return 0
        return sum(1 for f in self.copies if not f.missing and any(f.kind==p.kind for p in self.parts))

    @property
    def partial_view(self):
        return bool(self.scope and self.kind!="live" and any(f.kind!=self.kind for f in self.copies))

    @property
    def copy_badge(self):
        if not self.duplicates:
            return ""
        return "/".join(str(sum(1 for f in self.files if f.kind==part.kind and not f.missing))
                        for part in self.parts)

    @property
    def issue(self):
        if self.missing:
            return "文件缺失"
        if self.kind=="live" and any(p.available for p in self.parts) and not self.available:
            return "缺动态片段" if self.main.available else "缺静图"
        if not self.available:
            return "来源离线"
        if self.warning:
            return self.warning
        if not self.stamp:
            return "日期待确认"
        if any(f.error for f in self.parts):
            return "读取异常"
        return ""

    @property
    def issue_category(self):
        """Issue bucket for 待整理. Pure offline items stay out and use the online/offline filter."""
        if self.missing:
            return ""
        if self.kind=="live" and any(p.available for p in self.parts) and not self.available:
            return "live"
        if not self.available:
            return ""
        if self.warning=="附件待关联":
            return "extra"
        if self.warning:
            return "live"
        if not self.stamp:
            return "date"
        if self.main.error or (len(self.parts) > 1 and self.parts[1].error):
            return "error"
        return ""

    @property
    def labels(self):
        return set().union(*(f.labels for f in self.files))


def group_files(files, aliases=None):
    """Only verified byte-identical copies and unambiguous Apple IDs auto-group."""
    primary, by_id, stems, cids = {}, {}, defaultdict(list), defaultdict(list)
    sidecars = []
    for f in files:
        if f.kind == "extra":
            sidecars.append(f)
            continue
        key = (f.kind, f.sha or f.id)
        item = primary.get(key)
        if item is None:
            item = primary[key] = Item([f])
        elif (f.available,-f.missing) > (item.main.available,-item.main.missing):
            item.copies.append(item.main)
            item.parts[0] = f
        else:
            item.copies.append(f)
        by_id[f.id] = item
    if aliases:
        for old,new in aliases.items():
            if old not in by_id and new in by_id:
                by_id[old]=by_id[new]
    # Only shared stems need the second lookup for possible Live Photo pairs.
    shared = set()
    for item in primary.values():
        if item.copies:
            for stem in {f.stem for f in item.files}:
                stems[stem].append(item)
        else:
            stems[item.main.stem].append(item)
        if item.main.cid:
            cids[item.main.cid].append(item)
    for neighbors in stems.values():
        if len(neighbors) > 1:
            shared.update(it.id for it in neighbors)
    paired, blocked = set(), set()
    def pair(a, b):
        if a.id in paired or b.id in paired or a.kind == b.kind:
            return
        photo, movie = (a, b) if a.kind == "photo" else (b, a)
        if photo.kind != "photo" or movie.kind != "video":
            return
        paired.update([photo.id, movie.id])
        photo.parts.append(movie.main)
        photo.copies.extend(movie.copies)
        for f in movie.files:
            by_id[f.id] = photo

    for item in primary.values():
        if not item.main.partner and not item.copies:
            continue
        decisions = {f.partner for f in item.files if f.partner}
        if decisions:
            blocked.add(item.id)
            partners = {by_id[i].id:by_id[i] for i in decisions if i in by_id}
            if len(partners)==1 and -1 not in decisions:
                other = next(iter(partners.values()))
                if any(by_id.get(f.partner) is item for f in other.files):
                    pair(item, other)
            elif -1 not in decisions:
                item.warning = "缺动态片段" if item.kind=="photo" else "缺静图"
    for matches in cids.values():
        if any(m.id in blocked for m in matches):
            continue
        if len(matches) == 2:
            pair(*matches)
            continue
        # Offline unhashed copies can temporarily split the same ContentIdentifier into >2 items.
        # Pair uniquely matching (availability, missing, stem) groups when online items do not conflict.
        online_photos = [m for m in matches if m.available and m.kind == "photo"]
        online_videos = [m for m in matches if m.available and m.kind == "video"]
        if len(online_photos) > 1 or len(online_videos) > 1:
            continue
        by_local = defaultdict(list)
        for m in matches:
            for fl in m.files:
                by_local[(bool(m.available), bool(m.missing), fl.stem)].append(m)
        for group in by_local.values():
            uniq = list({m.id: m for m in group}.values())
            if len(uniq) == 2 and {m.kind for m in uniq} == {"photo", "video"}:
                if len({(bool(m.available), bool(m.missing)) for m in uniq}) == 1:
                    pair(*uniq)
        if (len(online_photos) == 1 and len(online_videos) == 1
                and online_photos[0].id not in paired and online_videos[0].id not in paired):
            pair(online_photos[0], online_videos[0])
    out = []
    for item in primary.values():
        if item.kind != "live" and item.id in paired:
            continue
        if item.id not in paired and item.id not in blocked:
            f = item.main
            if f.cid:
                item.warning = ("缺动态片段" if f.kind == "photo" else "缺静图") if len(cids[f.cid]) == 1 else "配对待确认"
            if item.id not in shared:
                out.append(item)
                continue
            candidates = [o for o in stems[f.stem] if o.id not in paired and o.id not in blocked
                          and o.kind != f.kind and (o.main.duration or f.duration) <= 10]
            if len(candidates) == 1:
                other = candidates[0]
                if f.cid and other.main.cid:
                    item.warning = "实况标识冲突" if f.cid != other.main.cid else "配对待确认"
                else:
                    item.candidate = other.id
                    item.warning = "疑似实况"
        out.append(item)
    for sc in sidecars:
        stem = sc.stem
        matches = stems.get(stem) or stems.get(os.path.splitext(stem)[0], [])
        items = {by_id[m.id].id: by_id[m.id] for m in matches}
        if len(items)>1 and {it.kind for it in items.values()}=={"photo","video"}:
            items={i:it for i,it in items.items() if it.kind=="photo"}
        if len(items) == 1:
            next(iter(items.values())).extras.append(sc)
        elif not sc.missing:
            out.append(Item([sc], warning="附件待关联"))
    return out


SCHEMA = """
CREATE TABLE IF NOT EXISTS sources(
 id INTEGER PRIMARY KEY, root TEXT NOT NULL, key TEXT UNIQUE, enabled INTEGER DEFAULT 1,
 checked TEXT DEFAULT '', status TEXT DEFAULT '未扫描', excluded TEXT DEFAULT '[]');
CREATE TABLE IF NOT EXISTS files(
 id INTEGER PRIMARY KEY, source INTEGER NOT NULL, path TEXT NOT NULL, kind TEXT NOT NULL,
 size INTEGER, modified INTEGER, imported TEXT, taken TEXT, zone TEXT, evidence TEXT,
 cid TEXT, model TEXT, gps TEXT, width INTEGER, height INTEGER, duration REAL,
 error TEXT, sha TEXT DEFAULT '', available INTEGER DEFAULT 1,
 corrected TEXT DEFAULT '', favorite INTEGER DEFAULT 0, partner INTEGER DEFAULT 0,
 key TEXT UNIQUE, seen INTEGER);
CREATE INDEX IF NOT EXISTS file_source ON files(source);
CREATE INDEX IF NOT EXISTS file_length ON files(size);
CREATE TABLE IF NOT EXISTS labels(id INTEGER PRIMARY KEY, kind TEXT, name TEXT, UNIQUE(kind,name));
CREATE TABLE IF NOT EXISTS memberships(file INTEGER,label INTEGER,PRIMARY KEY(file,label));
CREATE TABLE IF NOT EXISTS adjustments(id INTEGER PRIMARY KEY, changes TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS receipts(file INTEGER, modified INTEGER, dest TEXT, sha TEXT,
 stamp TEXT, PRIMARY KEY(file,modified,dest));
CREATE TABLE IF NOT EXISTS icloud_roots(
 id INTEGER PRIMARY KEY, root TEXT NOT NULL, key TEXT UNIQUE,
 mode TEXT NOT NULL DEFAULT 'sync', enabled INTEGER DEFAULT 1,
 checked TEXT DEFAULT '', status TEXT DEFAULT '未盘点',
 total INTEGER DEFAULT 0, cloud_only INTEGER DEFAULT 0,
 downloading INTEGER DEFAULT 0, downloaded INTEGER DEFAULT 0,
 pinned INTEGER DEFAULT 0, unknown INTEGER DEFAULT 0,
 note TEXT DEFAULT '', compared_target TEXT);
CREATE TABLE IF NOT EXISTS icloud_entries(
 id INTEGER PRIMARY KEY, root_id INTEGER NOT NULL, path TEXT NOT NULL, key TEXT UNIQUE,
 rel TEXT DEFAULT '', name TEXT DEFAULT '', stem TEXT DEFAULT '', kind TEXT NOT NULL,
 size INTEGER, modified INTEGER, month TEXT DEFAULT '',
 date_taken TEXT DEFAULT '', date_source TEXT DEFAULT '',
 cloud_state TEXT DEFAULT 'unknown', attrs INTEGER DEFAULT 0, reparse_tag INTEGER DEFAULT 0,
 on_disk INTEGER DEFAULT -1, pin_state INTEGER DEFAULT 0,
 sha TEXT DEFAULT '', cid TEXT DEFAULT '',
 local_status TEXT DEFAULT 'insufficient', local_detail TEXT DEFAULT '', local_file_id INTEGER DEFAULT 0,
 archive_status TEXT DEFAULT 'unset', archive_detail TEXT DEFAULT '',
 error TEXT DEFAULT '', seen INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS icloud_entry_root ON icloud_entries(root_id);
CREATE INDEX IF NOT EXISTS icloud_entry_month ON icloud_entries(month);
CREATE TABLE IF NOT EXISTS icloud_batches(
 id INTEGER PRIMARY KEY, created TEXT NOT NULL, updated TEXT NOT NULL,
 name TEXT NOT NULL, root_id INTEGER NOT NULL,
 filter_desc TEXT DEFAULT '', method TEXT DEFAULT 'hydrate',
 target_archive TEXT DEFAULT '', status TEXT DEFAULT 'ready',
 total_count INTEGER DEFAULT 0, total_bytes INTEGER DEFAULT 0,
 unknown_size INTEGER DEFAULT 0, note TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS icloud_batch_items(
 batch_id INTEGER NOT NULL, entry_id INTEGER NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending', error TEXT DEFAULT '',
 updated TEXT DEFAULT '', PRIMARY KEY(batch_id, entry_id));
"""


def apply_schema(db, script):
    # executescript commits the pending transaction even when a later migration fails.
    for statement in script.split(";"):
        if statement.strip():
            db.execute(statement)


class Catalog:
    def __init__(self, directory):
        self.folder = Path(directory)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / "library.sqlite3"
        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            apply_schema(db, SCHEMA)
            # Additive migration preserves 0.1 catalogs and their user edits.
            for table,fields in {
                "icloud_roots":{"compared_target":"TEXT"},
                "sources":{"forgotten":"INTEGER NOT NULL DEFAULT 0","archive":"INTEGER DEFAULT 0","volume":"TEXT DEFAULT ''"},
                "files":{"missing":"INTEGER DEFAULT 0","trashed":"INTEGER DEFAULT 0",
                         "ident":"TEXT DEFAULT ''","camera":"TEXT DEFAULT ''"}
            }.items():
                names={r[1] for r in db.execute(f"PRAGMA table_info({table})")}
                for name,spec in fields.items():
                    if name not in names:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {spec}")
            db.execute("CREATE INDEX IF NOT EXISTS file_digest ON files(sha) WHERE sha<>''")
            db.execute("CREATE INDEX IF NOT EXISTS file_identity ON files(ident) WHERE ident<>''")
            from . import archive_status, archive_history
            archive_status.ensure_schema(db)
            archive_history.ensure_schema(db)
            archive_history.recover_interrupted_batches(db)

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=20)) as db:
            db.row_factory = sqlite3.Row
            with db:
                yield db

    def sources(self, active=True):
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT s.*,(SELECT count(*) FROM files WHERE source=s.id AND trashed=0 AND missing=0) AS n FROM sources s WHERE forgotten=0" +
                                               (" AND enabled=1" if active else ""))]

    def forget_sources(self, records, control=None):
        """Forget confirmed source identities atomically. Keep file IDs for annotations and history."""
        from . import archive_status
        expected = {r["id"]: r["root"] for r in records}
        if not expected:
            raise ValueError("请先选择来源")
        ctl = control or Control()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            ids = []
            for sid, root in expected.items():
                ctl.check()
                changed = db.execute(
                    "UPDATE sources SET enabled=0,forgotten=1 WHERE id=? AND root=? AND forgotten=0",
                    (sid, root))
                if changed.rowcount != 1:
                    raise ValueError("来源已发生变化，请刷新后重新选择")
                ids.extend(r[0] for r in db.execute("SELECT id FROM files WHERE source=?", (sid,)))
                db.execute("DELETE FROM archive_cursors WHERE source_id=?", (sid,))
                db.execute("DELETE FROM archive_target_status WHERE source_scope=?", (archive_status.scope_key(sid),))
            if ids:
                archive_status.mark_stale(db, file_ids=ids, reason="来源已删除，请重新核对")
            ctl.check()

    def add_source(self, path):
        root = Path(path).resolve()
        if not root.is_dir() or within(root, self.folder):
            raise ValueError("请选择有效的照片文件夹")
        for s in self.sources():
            if within(root, s["root"]):
                return s["id"]
        with self.db() as db:
            db.execute("INSERT INTO sources(root,key) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET enabled=1,forgotten=0",
                       (str(root), normalized(root)))
            return db.execute("SELECT id FROM sources WHERE key=?", (normalized(root),)).fetchone()[0]

    def edit_source(self, sid, *, enabled=None, exclude=None, relocate=None, control=None):
        with self.db() as db:
            saved = db.execute("SELECT * FROM sources WHERE id=?", (sid,)).fetchone()
            if not saved or saved["forgotten"]:
                raise ValueError("来源已删除，请重新添加")
            if enabled is not None:
                db.execute("UPDATE sources SET enabled=? WHERE id=?", (enabled, sid))
            if exclude is not None:
                db.execute("UPDATE sources SET excluded=? WHERE id=?", (json.dumps(exclude), sid))
            if relocate:
                root = Path(relocate).resolve()
                if not root.is_dir() or within(root, self.folder):
                    raise ValueError("目录不可用")
                old = Path(saved["root"])
                if old == root:
                    return
                if any(within(root, s["root"]) or within(s["root"], root) for s in self.sources() if s["id"] != sid):
                    raise ValueError("目标与其他来源重叠")
                control = control or Control()
                rows = db.execute("SELECT id,path,ident,size,modified,sha,trashed,missing FROM files WHERE source=?", (sid,)).fetchall()
                changes = []
                for index, row in enumerate(rows):
                    control.check()
                    control.progress(f"核对新位置  ·  {index+1:,} / {len(rows):,}", index, len(rows))
                    path = root/Path(row["path"]).relative_to(old)
                    ident, sha = row["ident"], row["sha"]
                    if not row["trashed"] and (not row["missing"] or path.is_file()):
                        try:
                            if path.resolve(strict=True) != path:
                                raise OSError("路径包含链接")
                            st = media.local_stat(path)
                            if not stat.S_ISREG(st.st_mode):
                                raise OSError("不是普通文件")
                            new_id = identity(st)
                            if (not ident or new_id != ident or
                                    (st.st_size, st.st_mtime_ns) != (row["size"], row["modified"])):
                                expected = sha or verified_digest(
                                    row["path"], control.check, size=row["size"],
                                    modified=row["modified"], ident=ident)
                                sha = verified_digest(path, control.check, size=row["size"], ident=new_id)
                                if sha != expected:
                                    raise OSError("文件内容不同")
                            ident = new_id
                        except OSError as exc:
                            raise ValueError(f"无法确认同一文件，已保留原位置和整理记录。请连接原盘后重试。\n{path}\n{exc}") from exc
                    changes.append((normalized(path), str(path), ident, sha, row["id"]))
                control.check()
                db.executemany("UPDATE files SET key=?,path=?,ident=?,sha=?,available=0 WHERE id=?", changes)
                db.execute("UPDATE sources SET root=?,key=?,volume='',status='待刷新' WHERE id=?", (str(root), normalized(root), sid))
                from . import archive_status
                archive_status.mark_stale(db, file_ids=[r["id"] for r in rows], reason="来源已重新定位，请重新核对")

    def all_items(self):
        with self.db() as db:
            tags = defaultdict(set)
            for r in db.execute("SELECT * FROM memberships"):
                tags[r[0]].add(r[1])
            roots = {s["id"]:s for s in self.sources()}
            excluded = {i:[normalized(Path(s["root"])/p)+os.sep for p in json.loads(s["excluded"])] for i,s in roots.items()}
            offline = {i for i,s in roots.items() if not os.path.isdir(s["root"]) or s["status"]=="离线"}
            cols = ",".join(k for k in File.__dataclass_fields__ if k != "labels")
            files = []
            aliases={r[0]:r[1] for r in db.execute("""SELECT old.partner,min(b.id) FROM files old
                JOIN files a ON a.id=old.partner JOIN files b ON a.sha=b.sha AND a.kind=b.kind
                WHERE old.partner>0 AND a.sha<>'' AND b.trashed=0 AND b.source IN
                (SELECT id FROM sources WHERE enabled=1) GROUP BY old.partner""")}
            db.row_factory = None
            for row in db.execute(f"SELECT {cols} FROM files WHERE trashed=0 AND source IN (SELECT id FROM sources WHERE enabled=1) ORDER BY id"):
                f = File(*row)
                if f.id in tags:
                    f.labels = tags[f.id]
                if f.source in offline:
                    f.available=0
                if f.source in roots and (not excluded[f.source] or not normalized(f.path).startswith(tuple(excluded[f.source]))):
                    files.append(f)
        return group_files(files,aliases)

    def labels(self):
        with self.db() as db:
            return [tuple(r) for r in db.execute("SELECT id,kind,name FROM labels ORDER BY name")]

    def new_label(self, category, name):
        name = name.strip()
        if not name or len(name) > 60:
            raise ValueError("名称长度应在 1 至 60 个字符之间")
        with self.db() as db:
            db.execute("INSERT OR IGNORE INTO labels(kind,name) VALUES(?,?)", (category, name))
            return db.execute("SELECT id FROM labels WHERE kind=? AND name=?", (category, name)).fetchone()[0]

    def change_label(self, lid, name=None):
        with self.db() as db:
            if name is None:
                db.execute("DELETE FROM memberships WHERE label=?", (lid,))
                db.execute("DELETE FROM labels WHERE id=?", (lid,))
            elif name.strip():
                db.execute("UPDATE labels SET name=? WHERE id=?", (name.strip(), lid))

    def annotate(self, items, label=None, on=True):
        with self.db() as db:
            for item in items:
                for f in item.files:
                    if label is None:
                        db.execute("UPDATE files SET favorite=? WHERE id=?", (on, f.id))
                        f.favorite = int(on)
                    else:
                        db.execute("INSERT OR IGNORE INTO memberships VALUES(?,?)" if on else
                                   "DELETE FROM memberships WHERE file=? AND label=?", (f.id, label))
                        (f.labels.add if on else f.labels.discard)(label)

    def adjust(self, changes):
        undo = []
        with self.db() as db:
            for item, stamp in changes:
                if stamp:
                    datetime.fromisoformat(stamp)
                for f in item.files:
                    undo.append([f.corrected, f.id, f.modified])
                    db.execute("UPDATE files SET corrected=? WHERE id=?", (stamp, f.id))
                    f.corrected = stamp
            db.execute("INSERT INTO adjustments(changes) VALUES(?)", (json.dumps(undo),))
            from . import archive_status
            archive_status.mark_stale(db, file_ids=[f.id for item, _ in changes for f in item.files],
                                      reason="拍摄时间已调整，请重新核对")

    def undo(self):
        with self.db() as db:
            row = db.execute("SELECT * FROM adjustments ORDER BY id DESC LIMIT 1").fetchone()
            if row is None:
                return False
            db.executemany("UPDATE files SET corrected=? WHERE id=? AND modified=?", json.loads(row["changes"]))
            db.execute("DELETE FROM adjustments WHERE id=?", (row["id"],))
            from . import archive_status
            archive_status.mark_stale(db, file_ids=[c[1] for c in json.loads(row["changes"])],
                                      reason="已撤销校时，请重新核对")
            return True

    def pair(self, a, b=None, reset=False):
        if b and {a.kind, b.kind} != {"photo", "video"}:
            raise ValueError("请选择一张照片和一个独立视频")
        with self.db() as db:
            for it, partner in [(a,b), (b,a)]:
                if it:
                    for f in it.files:
                        db.execute("UPDATE files SET partner=? WHERE id=?", (partner.id if partner else (0 if reset else -1), f.id))
            from . import archive_status
            ids = [f.id for it in (a, b) if it for f in it.files]
            archive_status.mark_stale(db, file_ids=ids, reason="实况配对已调整，请重新核对")

    def backup(self, target):
        with self.db() as db, closing(sqlite3.connect(target)) as dest:
            db.backup(dest)

    def register_archive(self, root):
        key=normalized(root)
        with self.db() as db:
            db.execute("""INSERT INTO sources(root,key,archive) VALUES(?,?,1)
                ON CONFLICT(key) DO UPDATE SET enabled=1,forgotten=0,archive=1""",(str(root),key))
            return db.execute("SELECT id FROM sources WHERE key=?",(key,)).fetchone()[0]

    @staticmethod
    def inherit(db, old, new):
        db.execute("""UPDATE files SET (favorite,corrected,partner)=
                   (SELECT favorite,corrected,partner FROM files WHERE id=?) WHERE id=?""",(old,new))
        db.execute("""UPDATE files SET import_seq=CASE
                   WHEN COALESCE(import_seq,0)>0 AND COALESCE((SELECT import_seq FROM files WHERE id=?),0)>0
                   THEN MIN(import_seq,(SELECT import_seq FROM files WHERE id=?))
                   WHEN COALESCE((SELECT import_seq FROM files WHERE id=?),0)>0
                   THEN (SELECT import_seq FROM files WHERE id=?)
                   ELSE import_seq END WHERE id=?""",(old,old,old,old,new))
        db.execute("INSERT OR IGNORE INTO memberships SELECT ?,label FROM memberships WHERE file=?",(new,old))

    @staticmethod
    def reconcile(db):
        affected = set()
        # NTFS ID, creation time and size/time together identify a moved file on the same volume.
        moved=db.execute("""SELECT a.id,b.id FROM files a JOIN files b ON a.ident=b.ident
            AND a.size=b.size AND a.modified=b.modified AND a.kind=b.kind
            WHERE a.ident<>'' AND a.missing=1 AND a.trashed=0 AND b.available=1
            AND b.trashed=0 AND b.source IN (SELECT id FROM sources WHERE enabled=1)
            GROUP BY a.id HAVING count(*)=1""").fetchall()
        for old,new in moved:
            Catalog.inherit(db,old,new)
            db.execute("UPDATE files SET partner=? WHERE partner=?",(new,old))
            db.execute("UPDATE files SET trashed=1 WHERE id=?",(old,))
            affected.update((old, new))
        # Copy annotations to newly discovered identical files. Never infer identity from a filename.
        db.execute("""INSERT OR IGNORE INTO memberships
            SELECT b.id,m.label FROM memberships m JOIN files a ON m.file=a.id
            JOIN files b ON a.sha=b.sha AND a.kind=b.kind
            WHERE a.sha<>'' AND a.trashed=0 AND b.trashed=0 AND a.id<>b.id""")
        db.execute("""UPDATE files AS b SET favorite=1 WHERE b.favorite=0 AND b.sha<>'' AND
            EXISTS(SELECT 1 FROM files a WHERE a.sha=b.sha AND a.sha<>'' AND a.kind=b.kind AND a.favorite=1 AND a.trashed=0)""")
        for field_name,default in (("corrected","''"),("partner","0")):
            db.execute(f"""UPDATE files AS b SET {field_name}=COALESCE(
                 (SELECT a.{field_name} FROM files a WHERE a.sha=b.sha AND a.sha<>'' AND a.kind=b.kind
                  AND a.trashed=0 AND a.{field_name}<>{default} ORDER BY a.id LIMIT 1),{default})
                 WHERE b.sha<>'' AND b.{field_name}={default} AND b.trashed=0""")
        return affected

    def scan(self, control, ids=None, *, revalidate=True):
        from . import archive_status
        roots = self.sources()
        batch = datetime.now().isoformat(" ", timespec="seconds")
        token = uuid4().int >> 65
        count = updated = skipped = duplicates = 0
        changed_fids = set()
        changed_keys = set()
        with self.db() as db:
            # Only re-hash unchanged metadata for originals backing trusted snapshots.
            verified = {}
            snapshots = db.execute(
                "SELECT evidence_json FROM archive_target_status WHERE status IN ('verified','partial')"
            ) if revalidate else ()
            for row in snapshots:
                control.check()
                try:
                    for part in json.loads(row[0]).get("components", []):
                        if part.get("sha"):
                            verified[part["file_id"]] = part["sha"]
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
            for src in roots:
                if ids is not None and src["id"] not in ids:
                    continue
                base, sid = src["root"], src["id"]
                control.check()
                try:
                    base_stat=media.local_stat(base)
                    if not stat.S_ISDIR(base_stat.st_mode) or (src["volume"] and str(base_stat.st_dev)!=src["volume"]):
                        raise OSError("盘符对应的磁盘发生变化")
                except OSError as e:
                    missing=False
                    if isinstance(e,FileNotFoundError) and src["volume"]:
                        try:
                            missing=str(os.stat(Path(base).anchor).st_dev)==src["volume"]
                        except OSError:
                            pass
                    offline_rows = db.execute("SELECT id FROM files WHERE source=? AND trashed=0", (sid,)).fetchall()
                    changed_fids.update(r[0] for r in offline_rows)
                    db.execute("UPDATE files SET available=0,missing=? WHERE source=? AND trashed=0", (int(missing),sid))
                    db.execute("UPDATE sources SET status=?,checked=? WHERE id=?", ("目录缺失" if missing else "离线",batch, sid))
                    db.commit()
                    continue
                blocked = {normalized(s["root"]) for s in roots if s["id"] != sid}
                blocked.update(normalized(Path(base)/rel) for rel in json.loads(src["excluded"]))
                blocked.add(normalized(self.folder))
                previous = {r["key"]:r for r in db.execute("SELECT key,id,size,modified,error,ident,trashed FROM files WHERE source=?", (sid,))}
                errors = []
                todo = [base]
                touched = []
                def flush():
                    db.executemany("UPDATE files SET available=1,missing=0,seen=? WHERE id=?", touched)
                    touched.clear()
                    db.commit()
                last_commit = time.monotonic()
                while todo:
                    folder = todo.pop()
                    control.check()
                    try:
                        media.local_stat(folder)
                        with os.scandir(folder) as entries:
                            for ent in entries:
                                control.check()
                                path = ent.path
                                try:
                                    if ent.is_symlink() or ent.is_junction():
                                        continue
                                    if ent.is_dir(follow_symlinks=False):
                                        if normalized(path) not in blocked and ent.name.lower() not in ("$recycle.bin","system volume information"):
                                            todo.append(path)
                                        continue
                                    if os.path.splitext(path)[1].lower() not in media.SUPPORTED:
                                        continue
                                    st = os.stat(path,follow_symlinks=False)
                                    if getattr(st, "st_file_attributes", 0) & media.REMOTE:
                                        skipped += 1
                                        continue
                                    if not stat.S_ISREG(st.st_mode):
                                        continue
                                except OSError as exc:
                                    errors.append(str(exc))
                                    continue
                                count += 1
                                key = normalized(path)
                                old = previous.get(key)
                                ident=identity(st)
                                unchanged = (old and old["ident"] == ident and not old["trashed"]
                                             and old["size"] == st.st_size and old["modified"] == st.st_mtime_ns and not old["error"])
                                if unchanged and old["id"] in verified:
                                    try:
                                        unchanged = verified_digest(path, control.check, size=st.st_size,
                                            modified=st.st_mtime_ns, ident=ident) == verified[old["id"]]
                                    except OSError:
                                        changed_fids.add(old["id"])
                                        errors.append(str(path))
                                        continue
                                if unchanged:
                                    touched.append((token,old["id"]))
                                else:
                                    info = media.metadata(path)
                                    info["ident"]=ident
                                    if old and old["ident"] and old["ident"]!=ident:
                                        db.execute("DELETE FROM memberships WHERE file=?",(old["id"],))
                                        db.execute("UPDATE files SET partner=0 WHERE partner=?",(old["id"],))
                                        db.execute("UPDATE files SET corrected='',favorite=0,partner=0 WHERE id=?",(old["id"],))
                                    assign_seq = archive_status.next_import_seq(db) if (not old or (old["ident"] and old["ident"]!=ident)) else 0
                                    cols = list(info)
                                    names = ",".join(cols)
                                    updates = ",".join(k+"=excluded."+k for k in cols)
                                    db.execute(f"""INSERT INTO files(source,path,kind,size,modified,imported,key,seen,import_seq,{names})
                                        VALUES(?,?,?,?,?,?,?,?,?,{','.join('?' for _ in cols)})
                                        ON CONFLICT(key) DO UPDATE SET source=excluded.source, path=excluded.path,
                                        size=excluded.size,modified=excluded.modified,kind=excluded.kind,
                                        available=1,missing=0,trashed=0,seen=excluded.seen,sha='',
                                        import_seq=CASE WHEN excluded.import_seq>0 THEN excluded.import_seq
                                                        WHEN COALESCE(files.import_seq,0)>0 THEN files.import_seq
                                                        ELSE 0 END,
                                        {updates}""",
                                               (sid,path,media.kind(path),st.st_size,st.st_mtime_ns,batch,key,token,assign_seq,*info.values()))
                                    if old:
                                        changed_fids.add(old["id"])
                                    else:
                                        changed_keys.add(key)
                                    updated += 1
                                if count % 300 == 0 or time.monotonic()-last_commit > .55 or count == 12:
                                    flush()
                                    last_commit = time.monotonic()
                                control.progress(f"正在扫描 {Path(base).name or base}  ·  已检查 {count:,} 个文件")
                    except OSError as exc:
                        errors.append(str(exc))
                control.check()
                flush()
                absent=db.execute("SELECT id,path FROM files WHERE source=? AND seen<>? AND trashed=0",(sid,token)).fetchall()
                for row in absent:
                    control.check()
                    missing=0
                    try:
                        os.lstat(row["path"])
                    except FileNotFoundError:
                        missing=int(not errors and os.path.isdir(base))
                    except OSError:
                        pass
                    db.execute("UPDATE files SET available=0,missing=? WHERE id=?", (missing,row["id"]))
                    changed_fids.add(row["id"])
                status = f"有 {len(errors)} 处无法访问" if errors else "在线"
                db.execute("UPDATE sources SET checked=?,status=?,volume=? WHERE id=?", (batch,status,str(base_stat.st_dev),sid))
                db.commit()
            candidates = db.execute("""SELECT id,path,size,modified,sha FROM files WHERE available=1 AND trashed=0
                AND source IN (SELECT id FROM sources WHERE enabled=1) AND size IN
                (SELECT size FROM files WHERE trashed=0 AND source IN (SELECT id FROM sources WHERE enabled=1)
                GROUP BY size HAVING count(*)>1)""").fetchall()
            hashes = set()
            for i,r in enumerate(candidates):
                control.check()
                control.progress(f"比对重复文件  ·  {i+1:,} / {len(candidates):,}", i,len(candidates))
                sha = r["sha"]
                if not sha:
                    try:
                        media.local_stat(r["path"])
                        sha = media.digest(r["path"],control.check)
                        st = media.local_stat(r["path"])
                        if (st.st_size,st.st_mtime_ns) != (r["size"],r["modified"]):
                            raise OSError("文件在扫描期间变化")
                        db.execute("UPDATE files SET sha=? WHERE id=?", (sha,r["id"]))
                    except OSError:
                        db.execute("UPDATE files SET available=0 WHERE id=?", (r["id"],))
                        continue
                if sha in hashes:
                    duplicates += 1
                hashes.add(sha)
                if i % 80 == 0 or (i+1<len(candidates) and candidates[i+1]["size"]>16*1024*1024):
                    db.commit()
            moved_ids = self.reconcile(db)
            if moved_ids:
                changed_fids.update(moved_ids)
            if changed_keys:
                ph = ",".join("?" for _ in changed_keys)
                for r in db.execute(f"SELECT id FROM files WHERE key IN ({ph})", tuple(changed_keys)):
                    changed_fids.add(r[0])
            if changed_fids:
                # Expand to sibling files sharing (source, dir, stem), cid, sha, or partner so
                # adding/replacing/removing AAE/XMP/MOV or duplicate copies immediately invalidates affected snapshots.
                affected = set(changed_fids)
                ph = ",".join("?" for _ in changed_fids)
                rows_info = db.execute(
                    f"SELECT id, source, path, cid, sha, partner FROM files WHERE id IN ({ph})",
                    tuple(changed_fids),
                ).fetchall()
                stems_by_src_dir: dict[tuple[int, str], set[str]] = {}
                cids = set()
                shas = set()
                partners = set()
                for ri in rows_info:
                    p = Path(ri["path"])
                    parent = normalized(p.parent)
                    stem = p.stem.casefold()
                    stems_by_src_dir.setdefault((ri["source"], parent), set()).add(stem)
                    if "." in stem:
                        stems_by_src_dir[(ri["source"], parent)].add(Path(stem).stem)
                    if ri["cid"]:
                        cids.add(ri["cid"])
                    if ri["sha"]:
                        shas.add(ri["sha"])
                    if ri["partner"] and ri["partner"] > 0:
                        partners.add(ri["partner"])
                affected.update(partners)
                if cids:
                    cph = ",".join("?" for _ in cids)
                    for r in db.execute(f"SELECT id FROM files WHERE cid IN ({cph})", tuple(cids)):
                        affected.add(r[0])
                if shas:
                    sph = ",".join("?" for _ in shas)
                    for r in db.execute(f"SELECT id FROM files WHERE sha IN ({sph})", tuple(shas)):
                        affected.add(r[0])
                pph = ",".join("?" for _ in changed_fids)
                for r in db.execute(f"SELECT id FROM files WHERE partner IN ({pph})", tuple(changed_fids)):
                    affected.add(r[0])
                if stems_by_src_dir:
                    by_src: dict[int, dict[str, set[str]]] = {}
                    for (src_id, parent_norm), stem_set in stems_by_src_dir.items():
                        by_src.setdefault(src_id, {})[parent_norm] = stem_set
                    for src_id, dir_map in by_src.items():
                        for r in db.execute("SELECT id, path FROM files WHERE source=? AND trashed=0", (src_id,)):
                            rp = Path(r["path"])
                            stem_set = dir_map.get(normalized(rp.parent))
                            if not stem_set:
                                continue
                            rstem = rp.stem.casefold()
                            if rstem in stem_set or ("." in rstem and Path(rstem).stem in stem_set):
                                affected.add(r[0])
                archive_status.mark_stale(db, file_ids=sorted(affected), reason="组件或源文件已变化，请重新核对")
        summary=[f"已检查 {count:,} 个文件"]
        if updated:
            summary.append(f"新增或更新 {updated:,}")
        if duplicates:
            summary.append(f"重复副本 {duplicates:,}")
        if skipped:
            summary.append(f"跳过云端占位 {skipped:,}")
        return "  ·  ".join(summary)
