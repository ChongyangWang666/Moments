"""Archive Center view: four-state target status + three-layer batch history."""
from __future__ import annotations

from collections import deque
from pathlib import Path
import threading

from PySide6.QtCore import Qt, QAbstractTableModel, QModelIndex, QSize, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QFileDialog, QHeaderView, QLineEdit, QMenu, QMessageBox,
    QProgressBar, QSizePolicy, QSplitter, QStyledItemDelegate, QTabWidget, QTableView, QWidget,
)

from . import archive, archive_history as ahist, archive_status as astat, media, style
from .dialogs import ArchiveDialog, Task, progress, reveal, warn
from .style import FilterBox, button, icon, label, layout, panel
from .timeline import cache_name


def format_elided_path(path: str, metrics, max_width: int) -> str:
    """Middle-elide a path while preserving drive/root anchor and trailing filename."""
    text = str(path or "")
    if not text or text == "—" or max_width <= 0:
        return text
    if metrics.horizontalAdvance(text) <= max_width:
        return text
    # Split anchor + tail filename so we never reduce the display to just "C:…".
    sep = "\\" if "\\" in text else "/"
    idx = max(text.rfind("\\"), text.rfind("/"))
    if idx <= 0:
        return metrics.elidedText(text, Qt.ElideMiddle, max_width)
    name = text[idx + 1:]
    head = text[:3] if len(text) >= 3 and text[1] == ":" and text[2] in ("\\", "/") else (text[:2] if len(text) >= 2 and text[1] == ":" else sep)
    suffix = f"…{sep}{name}"
    candidate = f"{head}{suffix}"
    if metrics.horizontalAdvance(candidate) <= max_width:
        # Fit as much parent directory context as space allows before inserting ellipsis.
        prefix_pool = text[len(head):idx]
        if prefix_pool:
            best = candidate
            parts = [p for p in prefix_pool.replace("/", "\\").split("\\") if p]
            tail_parts = []
            for p in reversed(parts):
                trial_tail = sep.join([p, *tail_parts]) if tail_parts else p
                trial = f"{head}…{sep}{trial_tail}{sep}{name}"
                if metrics.horizontalAdvance(trial) <= max_width:
                    best = trial
                    tail_parts.insert(0, p)
                else:
                    break
            return best
        return candidate
    # Even anchor + filename overflows: preserve anchor prefix and as much of filename as fits.
    lead = f"{head}…{sep}"
    rem = max_width - metrics.horizontalAdvance(lead)
    if rem >= metrics.horizontalAdvance("A…Z"):
        return lead + metrics.elidedText(name, Qt.ElideMiddle, rem)
    return metrics.elidedText(name, Qt.ElideMiddle, max_width)


class PathElideDelegate(QStyledItemDelegate):
    """Paints raw full-path model strings with drive + filename middle elision."""

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        raw = str(index.data(Qt.DisplayRole) or "")
        if raw and (":\\" in raw or ":/" in raw or raw.startswith("\\\\") or raw.startswith("/")):
            avail = max(40, option.rect.width() - 12)
            option.text = format_elided_path(raw, option.fontMetrics, avail)
            option.textElideMode = Qt.ElideNone


def _status_icon(status: str) -> QIcon:
    t = style.palette()
    if status == astat.STATUS_VERIFIED:
        return icon("check", t["accent_text"])
    if status == astat.STATUS_PARTIAL:
        return icon("issue", t["note_fg"])
    if status == astat.STATUS_UNARCHIVED:
        return icon("clock", t["muted"])
    return icon("missing", "#c04848" if not t["dark"] else "#ff9a9a")


def _status_color(status: str) -> QColor:
    t = style.palette()
    if status == astat.STATUS_VERIFIED:
        return QColor(t["accent_text"])
    if status == astat.STATUS_PARTIAL:
        return QColor(t["note_fg"])
    if status == astat.STATUS_REVIEW:
        return QColor("#c04848" if not t["dark"] else "#ff9a9a")
    return QColor(t["muted"])


def _row_action_label(row: dict) -> str:
    st = row["status"]
    if st == astat.STATUS_VERIFIED:
        return "查看位置"
    if st == astat.STATUS_PARTIAL:
        return "预览补齐"
    if st == astat.STATUS_UNARCHIVED:
        return "预览归档"
    return "查看差异"


class _ThumbLoader(QThread):
    """Decodes thumbnails to QImage off the UI thread; QPixmap conversion stays on main thread."""
    decoded = Signal(object, QImage)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._queue: deque[tuple[object, Path]] = deque()
        self._queued_keys: set[object] = set()
        self._stop = False

    def request(self, key: object, path: Path):
        with self._cond:
            if self._stop or key in self._queued_keys:
                return
            if len(self._queue) >= 120:
                old_key, _ = self._queue.popleft()
                self._queued_keys.discard(old_key)
            self._queue.append((key, path))
            self._queued_keys.add(key)
            self._cond.notify()

    def clear_pending(self):
        with self._cond:
            self._queue.clear()
            self._queued_keys.clear()

    def stop(self):
        with self._cond:
            self._stop = True
            self._queue.clear()
            self._queued_keys.clear()
            self._cond.notify_all()
        if self.isRunning():
            self.wait()

    def run(self):
        while True:
            with self._cond:
                while not self._queue and not self._stop:
                    self._cond.wait(timeout=0.5)
                if self._stop:
                    return
                key, path = self._queue.popleft()
                self._queued_keys.discard(key)
            try:
                if path.is_file():
                    img = QImage(str(path))
                    if not img.isNull():
                        img = img.scaled(38, 30, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                        self.decoded.emit(key, img)
            except OSError:
                continue


def _attach_search_blobs(rows: list[dict]) -> list[dict]:
    for r in rows:
        if "_blob" not in r:
            tp = r.get("target_paths") or []
            r["_blob"] = (r["item"].main.path + "\n" + r["reason"] + ("\n" + "\n".join(tp) if tp else "")).casefold()
    return rows


class StatusTableModel(QAbstractTableModel):
    checkedChanged = Signal()
    HEADERS = ("项目 / 拍摄时间", "目标状态", "原因或位置", "操作")

    def __init__(self, thumb_dir: Path, parent=None):
        super().__init__(parent)
        self.thumb_dir = thumb_dir
        self.rows: list[dict] = []
        self.checked: set[str] = set()
        self.exec_map: dict[str, dict] = {}
        self._thumb_cache: dict[tuple, QIcon] = {}
        self._pending_row: dict[tuple, int] = {}
        self._thumb_loader = _ThumbLoader(self)
        self._thumb_loader.decoded.connect(self._on_thumb_decoded)

    def _ensure_thumb_loader(self):
        if not self._thumb_loader.isRunning():
            self._thumb_loader.start()

    def shutdown(self):
        self._thumb_loader.stop()

    def refresh_theme(self):
        self._thumb_cache.clear()
        self._pending_row.clear()
        self._thumb_loader.clear_pending()
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, 3))

    def set_rows(self, rows: list[dict], exec_map: dict[str, dict] | None = None, *, clear_checked: bool = False):
        self._pending_row.clear()
        self._thumb_loader.clear_pending()
        self.beginResetModel()
        self.rows = list(rows)
        if exec_map is not None:
            self.exec_map = exec_map
        if clear_checked:
            self.checked.clear()
        elif self.checked:
            valid = {r["item_key"] for r in self.rows}
            self.checked.intersection_update(valid)
        self.endResetModel()
        self.checkedChanged.emit()

    def _on_thumb_decoded(self, key: tuple, img: QImage):
        if img.isNull() or key[3] != style.CURRENT_THEME:
            return
        if len(self._thumb_cache) > 500:
            self._thumb_cache.clear()
        self._thumb_cache[key] = QIcon(QPixmap.fromImage(img))
        row_idx = self._pending_row.pop(key, None)
        if row_idx is not None and 0 <= row_idx < len(self.rows):
            idx = self.index(row_idx, 0)
            self.dataChanged.emit(idx, idx, [Qt.DecorationRole])

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.HEADERS[section]

    def flags(self, index):
        if not index.isValid():
            return Qt.NoItemFlags
        base = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if index.column() == 0:
            base |= Qt.ItemIsUserCheckable
        return base

    def setData(self, index, value, role=Qt.EditRole):
        if not index.isValid() or index.column() != 0 or role != Qt.CheckStateRole:
            return False
        ik = self.rows[index.row()]["item_key"]
        if value == Qt.Checked or value == Qt.CheckState.Checked.value:
            self.checked.add(ik)
        else:
            self.checked.discard(ik)
        self.dataChanged.emit(index, index, [Qt.CheckStateRole])
        self.checkedChanged.emit()
        return True

    def _thumb_for(self, item, row_idx: int) -> QIcon:
        f = item.main
        key = (f.id, f.size, f.modified, style.CURRENT_THEME)
        cached = self._thumb_cache.get(key)
        if cached is not None:
            return cached
        self._pending_row[key] = row_idx
        self._ensure_thumb_loader()
        self._thumb_loader.request(key, self.thumb_dir / cache_name(f))
        return icon("live" if item.kind == "live" else "video" if item.kind == "video" else "photo", style.palette()["muted"])

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        r = self.rows[index.row()]
        it = r["item"]
        col = index.column()
        if role == Qt.CheckStateRole and col == 0:
            return Qt.Checked if r["item_key"] in self.checked else Qt.Unchecked
        if role == Qt.DecorationRole:
            if col == 0:
                return self._thumb_for(it, index.row())
            if col == 1:
                return _status_icon(r["status"])
        if role == Qt.ForegroundRole:
            if col == 1:
                return _status_color(r["status"])
            if col == 3:
                return QColor(style.palette()["accent_text"])
        if role == Qt.TextAlignmentRole and col == 3:
            return Qt.AlignCenter
        if role == Qt.ToolTipRole:
            ex = self.exec_map.get(r["item_key"])
            lines = [
                f"文件：{it.main.path}",
                f"状态：{astat.STATUS_LABELS.get(r['status'], r['status'])}",
                f"说明：{r['reason']}",
            ]
            if r.get("target_paths"):
                lines.append("目标位置：\n" + "\n".join(r["target_paths"][:4]))
            if r.get("checked_at"):
                lines.append(f"上次核对：{r['checked_at']}" + ("（历史快照）" if r.get("is_snapshot") else ""))
            if ex:
                lines.append(f"最近执行：{ahist.ITEM_RESULT_LABELS.get(ex['result'], ex['result'])} · {ex['reason'] or ex['started_at']}")
            return "\n".join(lines)
        if role != Qt.DisplayRole:
            return None
        if col == 0:
            name = Path(it.main.path).name
            stamp = it.stamp[:16] if it.stamp else "日期未知"
            return f"{name}\n{stamp}"
        if col == 1:
            return astat.STATUS_LABELS.get(r["status"], r["status"])
        if col == 2:
            ex = self.exec_map.get(r["item_key"])
            detail = r["reason"] or (" · ".join(Path(p).name for p in r.get("target_paths", [])[:2]) or "—")
            if r["status"] == astat.STATUS_VERIFIED and r.get("target_paths"):
                detail = r["target_paths"][0]
            if ex and ex["result"] in ("failed", "pending", "unexecuted"):
                detail += f"  [最近：{ahist.ITEM_RESULT_LABELS.get(ex['result'], ex['result'])}]"
            return detail
        return _row_action_label(r)


class BatchListModel(QAbstractTableModel):
    HEADERS = ("开始时间", "入口", "目标", "状态", "六类统计", "新写入")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[dict] = []

    def set_rows(self, rows: list[dict]):
        self.beginResetModel()
        self.rows = list(rows)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.HEADERS[section]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        b = self.rows[index.row()]
        col = index.column()
        if role == Qt.ForegroundRole and col == 3:
            t = style.palette()
            if b["status"] == "completed":
                return QColor(t["accent_text"])
            if b["status"] in ("failed", "interrupted"):
                return QColor("#c04848" if not t["dark"] else "#ff9a9a")
            return QColor(t["note_fg"])
        if role == Qt.ToolTipRole:
            return f"批次：{b['batch_id']}\n目标：{b['target_root']}\n入口：{ahist.ENTRY_LABELS.get(b['entry'], b['entry'])}"
        if role != Qt.DisplayRole:
            return None
        if col == 0:
            return b["started_at"]
        if col == 1:
            return ahist.ENTRY_LABELS.get(b["entry"], b["entry"])
        if col == 2:
            return Path(b["target_root"]).name or b["target_root"]
        if col == 3:
            return ahist.BATCH_STATUS_LABELS.get(b["status"], b["status"])
        if col == 4:
            parts = []
            for key, lbl in (
                ("copied", "已复制"), ("existing", "已存在"), ("partial", "部分"),
                ("pending", "暂缓"), ("failed", "失败"), ("unexecuted", "未执行"),
            ):
                val = b[f"{key}_count"]
                if val:
                    parts.append(f"{lbl}{val}")
            return " · ".join(parts) or "0 项"
        return f"{b['written_files']:,} 文件 / {media.human_size(b['written_bytes'])}"


class BatchDetailModel(QAbstractTableModel):
    HEADERS = ("角色", "源路径", "目标路径", "大小", "结果 / 摘要", "说明 / 错误")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[dict] = []

    def set_rows(self, rows: list[dict]):
        self.beginResetModel()
        self.rows = list(rows)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.HEADERS[section]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        r = self.rows[index.row()]
        col = index.column()
        if role == Qt.ToolTipRole:
            return f"源：{r['source_path']}\n目标：{r['dest_path']}\nSHA：{r['dest_sha'] or '未核验'}\n{r['error']}"
        if role == Qt.ForegroundRole and col == 4:
            t = style.palette()
            if r["status"] in ("copied", "skipped", "detected_existing"):
                return QColor(t["accent_text"])
            if r["status"] == "failed":
                return QColor("#c04848" if not t["dark"] else "#ff9a9a")
            return QColor(t["note_fg"])
        if role != Qt.DisplayRole:
            return None
        if col == 0:
            return {"photo": "静图", "video": "短片", "extra": "附件", "item": "项目"}.get(r["role"], r["role"])
        if col == 1:
            return r["source_path"]
        if col == 2:
            return r["dest_path"] or "—"
        if col == 3:
            return media.human_size(r["size"]) if r["size"] else "—"
        if col == 4:
            txt = r.get("status_label", "")
            sha = r.get("dest_sha", "")
            return f"{txt} ({sha[:8]})" if sha else txt
        return r["error"] or r.get("verified_at", "")


class ArchiveCenter(QWidget):
    backRequested = Signal()
    libraryChanged = Signal()

    def __init__(self, catalog, parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self.current_target_id = 0
        self.current_target_root = ""
        self.snapshot: dict = {}
        self.exec_map: dict[str, dict] = {}
        self.status_filter = ""
        self.since_last_active = False
        self.check_job: Task | None = None
        self.load_job: Task | None = None
        self.filter_job: Task | None = None
        self.load_gen = 0
        self.snapshot_loading = False
        self._load_note = ""
        self._cursor_cache: tuple[int, tuple[int, ...], tuple] | None = None
        self.rescan_job: Task | None = None
        self._retiring_jobs: set[Task] = set()
        self._active_valid_evt: threading.Event | None = None
        self._closing = False
        self.check_gen = 0
        self.active_job_gen = 0
        self.copying = False
        self.current_batch_id = ""
        self._build_ui()

    def _build_ui(self):
        root = layout(self, True, 10, (24, 21, 20, 12))

        # Shared header
        head = layout(space=8)
        self.back_btn = button("返回", self.backRequested.emit, "back", "flat", "返回照片墙并恢复筛选与滚动位置")
        head.addWidget(self.back_btn)
        head.addWidget(label("归档中心", "title"), 1)
        self.target_box = FilterBox()
        self.target_box.setMinimumWidth(180)
        self.target_box.setMaximumWidth(280)
        self.target_box.activated.connect(self._on_target_combo)
        head.addWidget(self.target_box)
        self.pick_target_btn = button("选择目录", self.choose_target, "folder", tip="添加或切换独立归档目标目录")
        head.addWidget(self.pick_target_btn)
        self.recheck_btn = button("重新核对", self.start_recheck, "refresh", "primary", "在后台逐件核对源与目标当前 SHA-256")
        head.addWidget(self.recheck_btn)
        root.addLayout(head)

        # Shared target status line
        tbar, trow = panel("toolbar", False, 10, (12, 6, 12, 6))
        self.target_state_icon = label()
        trow.addWidget(self.target_state_icon)
        self.target_state_lbl = label("请选择归档目录", "muted")
        self.target_state_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        trow.addWidget(self.target_state_lbl, 1)
        self.confirm_id_btn = button("重新确认目标", self.confirm_identity, "check", "primary")
        self.confirm_id_btn.hide()
        trow.addWidget(self.confirm_id_btn)
        self.pause_btn = button("暂停", self.toggle_pause, "", "flat")
        self.stop_btn = button("停止", self.stop_check, "", "flat")
        self.pause_btn.hide()
        self.stop_btn.hide()
        trow.addWidget(self.pause_btn)
        trow.addWidget(self.stop_btn)
        root.addWidget(tbar)

        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.hide()
        root.addWidget(self.progress)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_status_tab(), "当前状态")
        self.tabs.addTab(self._build_history_tab(), "批次记录")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        root.addWidget(self.tabs, 1)

    def _build_status_tab(self) -> QWidget:
        page = QWidget()
        col = layout(page, True, 9, (4, 10, 4, 4))

        # Five mutually exclusive summary filters
        counts_row = layout(space=6)
        self.count_btns: dict[str, object] = {}
        for key, lbl in (
            ("", "全部"),
            (astat.STATUS_UNARCHIVED, "未归档"),
            (astat.STATUS_PARTIAL, "部分保存"),
            (astat.STATUS_VERIFIED, "已校验"),
            (astat.STATUS_REVIEW, "待复核"),
        ):
            b = button(f"{lbl} 0", lambda k=key: self._set_status_filter(k), role="chip")
            b.setCheckable(True)
            b.setChecked(key == "")
            self.count_btns[key] = b
            counts_row.addWidget(b)
        counts_row.addStretch()
        self.open_logs_btn = button("查看归档清单", self.open_logs, "folder", "flat")
        counts_row.addWidget(self.open_logs_btn)
        col.addLayout(counts_row)

        # Filters row
        frow = layout(space=8)
        self.source_box = FilterBox()
        self.source_box.setMinimumWidth(148)
        self.source_box.activated.connect(self._on_source_changed)
        frow.addWidget(self.source_box)

        self.exec_filter = FilterBox()
        self.exec_filter.addItem("全部执行结果", "")
        self.exec_filter.addItem("最近失败", "failed")
        self.exec_filter.addItem("最近暂缓", "pending")
        self.exec_filter.addItem("最近未执行", "unexecuted")
        self.exec_filter.setToolTip("按最近一次归档执行结果辅助筛选，不重复计入四态总数")
        self.exec_filter.activated.connect(lambda *_: self._apply_status_filters(clear_checked=True))
        frow.addWidget(self.exec_filter)

        self.since_btn = button("上次归档后新增", self._toggle_since_last, "clock", "filterToggle",
                                "按持久导入序号筛选自上次完整归档后的新增项目")
        self.since_btn.setCheckable(True)
        frow.addWidget(self.since_btn)

        frow.addStretch()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索文件名")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumWidth(160)
        self.search_edit.setMaximumWidth(280)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(lambda: self._apply_status_filters(clear_checked=False))
        self.search_edit.textChanged.connect(self._queue_search)
        frow.addWidget(self.search_edit)
        col.addLayout(frow)

        # Conditional banner
        self.banner, brow = panel("settingsCard", False, 8, (12, 8, 12, 8))
        self.banner_lbl = label("", "note", True)
        brow.addWidget(self.banner_lbl, 1)
        self.banner_btn = button("", self._on_banner_action, "", "primary")
        brow.addWidget(self.banner_btn)
        self.banner.hide()
        self._banner_action = None
        col.addWidget(self.banner)

        # Status rows table
        self.status_model = StatusTableModel(self.catalog.folder / "thumbnails", self)
        self.status_model.checkedChanged.connect(self._update_bottom_bar)
        self.status_table = QTableView()
        self.status_table.setModel(self.status_model)
        self.status_table.setAlternatingRowColors(True)
        self.status_table.setShowGrid(False)
        self.status_table.verticalHeader().hide()
        self.status_table.verticalHeader().setDefaultSectionSize(46)
        self.status_table.setIconSize(QSize(38, 30))
        self.status_table.setWordWrap(False)
        self.status_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.status_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.status_table.setTextElideMode(Qt.ElideMiddle)
        self.status_table.setItemDelegateForColumn(2, PathElideDelegate(self.status_table))
        self.status_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.status_table.customContextMenuRequested.connect(self._status_context_menu)
        QShortcut(QKeySequence.Copy, self.status_table, activated=self._copy_status_selected_path, context=Qt.WidgetWithChildrenShortcut)
        hdr = self.status_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Interactive)
        self.status_table.setColumnWidth(0, 260)
        self.status_table.setColumnWidth(1, 108)
        hdr.setSectionResizeMode(2, QHeaderView.Stretch)
        self.status_table.setColumnWidth(3, 96)
        self.status_table.clicked.connect(self._on_status_click)
        self.status_table.doubleClicked.connect(lambda idx: self._open_row_action(idx.row()))
        col.addWidget(self.status_table, 1)

        # Bottom preview bar
        bottom, botrow = panel("toolbar", False, 10, (12, 8, 12, 8))
        self.bottom_summary = label("请选择归档目录", "muted")
        botrow.addWidget(self.bottom_summary, 1)
        self.clear_sel_btn = button("清空选择", self._clear_checked, role="flat")
        self.clear_sel_btn.hide()
        botrow.addWidget(self.clear_sel_btn)
        self.preview_btn = button("预览归档", self.open_preview, "archive", "primary")
        botrow.addWidget(self.preview_btn)
        col.addWidget(bottom)
        return page

    def _build_history_tab(self) -> QWidget:
        page = QWidget()
        col = layout(page, True, 9, (4, 10, 4, 4))

        frow = layout(space=8)
        self.hist_target_box = FilterBox()
        self.hist_target_box.setMinimumWidth(160)
        self.hist_target_box.activated.connect(lambda *_: self.reload_batches())
        frow.addWidget(self.hist_target_box)

        self.hist_entry_box = FilterBox()
        self.hist_entry_box.addItem("全部入口", "")
        for k, lbl in ahist.ENTRY_LABELS.items():
            self.hist_entry_box.addItem(lbl, k)
        self.hist_entry_box.activated.connect(lambda *_: self.reload_batches())
        frow.addWidget(self.hist_entry_box)

        self.hist_status_box = FilterBox()
        self.hist_status_box.addItem("全部状态", "")
        for k, lbl in ahist.BATCH_STATUS_LABELS.items():
            self.hist_status_box.addItem(lbl, k)
        self.hist_status_box.activated.connect(lambda *_: self.reload_batches())
        frow.addWidget(self.hist_status_box)

        frow.addStretch()
        self.legacy_btn = button("打开历史清单目录", self.open_logs, "folder", "flat")
        frow.addWidget(self.legacy_btn)
        col.addLayout(frow)

        splitter = QSplitter(Qt.Vertical)
        self.batch_model = BatchListModel(self)
        self.batch_table = QTableView()
        self.batch_table.setModel(self.batch_model)
        self.batch_table.setAlternatingRowColors(True)
        self.batch_table.setShowGrid(False)
        self.batch_table.verticalHeader().hide()
        self.batch_table.verticalHeader().setDefaultSectionSize(32)
        self.batch_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.batch_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.batch_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        bhdr = self.batch_table.horizontalHeader()
        self.batch_table.setColumnWidth(0, 152)
        self.batch_table.setColumnWidth(1, 96)
        self.batch_table.setColumnWidth(2, 130)
        self.batch_table.setColumnWidth(3, 84)
        bhdr.setSectionResizeMode(4, QHeaderView.Stretch)
        self.batch_table.setColumnWidth(5, 150)
        self.batch_table.selectionModel().currentRowChanged.connect(self._on_batch_selected)
        splitter.addWidget(self.batch_table)

        detail_wrap = QWidget()
        dcol = layout(detail_wrap, True, 7, (0, 8, 0, 0))
        self.detail_summary = label("请选择一条批次查看详情", "heading", True)
        dcol.addWidget(self.detail_summary)
        self.scan_warn_bar, swrow = panel("settingsCard", False, 8, (10, 6, 10, 6))
        self.scan_warn_lbl = label("", "note", True)
        swrow.addWidget(self.scan_warn_lbl, 1)
        self.rescan_batch_btn = button("重新扫描", self._rescan_selected_batch, "refresh", "primary")
        swrow.addWidget(self.rescan_batch_btn)
        self.scan_warn_bar.hide()
        dcol.addWidget(self.scan_warn_bar)

        act_row = layout(space=7)
        self.btn_open_target = button("查看目标", self._open_batch_target, "folder")
        self.btn_open_manifest = button("打开清单", self._open_batch_manifest, "source")
        self.btn_retry_failed = button("仅重试失败项", lambda: self._open_batch_retry(archive.MODE_RETRY_FAILED), "refresh")
        self.btn_resume = button("继续未完成", lambda: self._open_batch_retry(archive.MODE_RESUME_INCOMPLETE), "play")
        self.btn_pending = button("解决暂缓项并预览", self._open_batch_pending, "clock")
        for b in (self.btn_open_target, self.btn_open_manifest, self.btn_retry_failed, self.btn_resume, self.btn_pending):
            act_row.addWidget(b)
        act_row.addStretch()
        dcol.addLayout(act_row)
        self.detail_hint = label("", "tiny", True)
        dcol.addWidget(self.detail_hint)

        self.detail_model = BatchDetailModel(self)
        self.detail_table = QTableView()
        self.detail_table.setModel(self.detail_model)
        self.detail_table.setAlternatingRowColors(True)
        self.detail_table.setShowGrid(False)
        self.detail_table.verticalHeader().hide()
        self.detail_table.verticalHeader().setDefaultSectionSize(28)
        self.detail_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.detail_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.detail_table.setMinimumHeight(76)
        self.detail_table.doubleClicked.connect(self._show_full_paths)
        self.detail_table.setTextElideMode(Qt.ElideMiddle)
        self.detail_table.setItemDelegateForColumn(1, PathElideDelegate(self.detail_table))
        self.detail_table.setItemDelegateForColumn(2, PathElideDelegate(self.detail_table))
        self.detail_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.detail_table.customContextMenuRequested.connect(self._detail_context_menu)
        QShortcut(QKeySequence.Copy, self.detail_table, activated=self._copy_detail_selected_path, context=Qt.WidgetWithChildrenShortcut)
        dhdr = self.detail_table.horizontalHeader()
        dhdr.setMinimumSectionSize(52)
        self.detail_table.setColumnWidth(0, 56)
        dhdr.setSectionResizeMode(1, QHeaderView.Stretch)
        dhdr.setSectionResizeMode(2, QHeaderView.Stretch)
        self.detail_table.setColumnWidth(3, 74)
        self.detail_table.setColumnWidth(4, 136)
        dhdr.setSectionResizeMode(5, QHeaderView.Stretch)
        self.detail_table.selectionModel().currentRowChanged.connect(self._on_detail_selected)
        dcol.addWidget(self.detail_table, 1)

        path_bar, pcol = panel("settingsCard", True, 3, (8, 5, 8, 5))
        src_p_row = layout(space=6)
        self.detail_src_full = QLineEdit()
        self.detail_src_full.setReadOnly(True)
        self.detail_src_full.setFixedHeight(26)
        self.detail_src_full.setStyleSheet("border:none;background:transparent;padding:0;font-size:13px;")
        self.btn_copy_src_path = button("复制源路径", lambda: self._copy_detail_row_path("source_path"), role="flat")
        self.btn_copy_src_path.setEnabled(False)
        src_p_row.addWidget(self.detail_src_full, 1)
        src_p_row.addWidget(self.btn_copy_src_path)
        pcol.addLayout(src_p_row)
        dst_p_row = layout(space=6)
        self.detail_dst_full = QLineEdit()
        self.detail_dst_full.setReadOnly(True)
        self.detail_dst_full.setFixedHeight(26)
        self.detail_dst_full.setStyleSheet("border:none;background:transparent;padding:0;font-size:13px;")
        self.btn_copy_dst_path = button("复制目标路径", lambda: self._copy_detail_row_path("dest_path"), role="flat")
        self.btn_copy_dst_path.setEnabled(False)
        dst_p_row.addWidget(self.detail_dst_full, 1)
        dst_p_row.addWidget(self.btn_copy_dst_path)
        pcol.addLayout(dst_p_row)
        dcol.addWidget(path_bar)
        splitter.addWidget(detail_wrap)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        col.addWidget(splitter, 1)
        return page

    # ---------- Activation & target management ----------

    def is_busy(self) -> bool:
        return bool(self.check_job or self.load_job or self.filter_job or self.copying or self.rescan_job
                    or (self._closing and any(job.isRunning() for job in self._retiring_jobs)))

    def refresh_theme(self):
        self.status_model.refresh_theme()
        style.refresh_icons(self)
        self._update_target_header()

    def activate(self, target_path: str = "", open_batch_id: str = ""):
        self._reload_targets(select_path=target_path)
        self._reload_sources()
        if open_batch_id:
            self.tabs.setCurrentIndex(1)
            self.reload_batches(select_batch_id=open_batch_id)
        else:
            self._load_current_snapshot_async()
            self.reload_batches()

    def refresh_if_idle(self):
        if self.current_target_id and not self.check_job and not self.copying:
            self._load_current_snapshot_async()

    def open_batch(self, batch_id: str):
        self.tabs.setCurrentIndex(1)
        self.reload_batches(select_batch_id=batch_id)

    def _reload_targets(self, select_path: str = ""):
        targets = astat.list_targets(self.catalog)
        pref_file = self.catalog.folder / "last-target.txt"
        preferred = select_path or (pref_file.read_text(encoding="utf8").strip() if pref_file.exists() else "")
        prev_id = self.current_target_id
        self.target_box.blockSignals(True)
        self.target_box.clear()
        self.target_box.addItem("请选择归档目录…", 0)
        chosen_idx = 0
        for t in targets:
            state = " · 需确认" if not t["confirmed"] else (" · 离线" if t["last_status"] == "offline" else "")
            display = f"{t['label'] or Path(t['root']).name}{state}"
            self.target_box.addItem(display, t["id"])
            self.target_box.setItemData(self.target_box.count() - 1, t["root"], Qt.ToolTipRole)
            if select_path and Path(t["root"]).resolve() == Path(select_path).resolve():
                chosen_idx = self.target_box.count() - 1
            elif not chosen_idx and prev_id and t["id"] == prev_id:
                chosen_idx = self.target_box.count() - 1
            elif not chosen_idx and preferred and t["root"].casefold() == preferred.casefold():
                chosen_idx = self.target_box.count() - 1
        self.target_box.setCurrentIndex(chosen_idx)
        self.target_box.blockSignals(False)
        tid = int(self.target_box.currentData() or 0)
        if tid != self.current_target_id:
            self._switch_target(tid)
        self._reload_hist_targets(targets)

    def _reload_hist_targets(self, targets: list[dict]):
        prev = self.hist_target_box.currentData()
        self.hist_target_box.blockSignals(True)
        self.hist_target_box.clear()
        self.hist_target_box.addItem("全部目标", "")
        seen = set()
        for t in targets:
            seen.add(t["root"].casefold())
            self.hist_target_box.addItem(f"{t['label'] or Path(t['root']).name} ({t['root']})", t["root"])
        for b in ahist.list_batches(self.catalog):
            if b["target_root"] and b["target_root"].casefold() not in seen:
                seen.add(b["target_root"].casefold())
                self.hist_target_box.addItem(f"{Path(b['target_root']).name} · 历史", b["target_root"])
        idx = self.hist_target_box.findData(prev)
        self.hist_target_box.setCurrentIndex(max(0, idx))
        self.hist_target_box.blockSignals(False)

    def _reload_sources(self):
        prev = self.source_box.currentData()
        self.source_box.blockSignals(True)
        self.source_box.clear()
        self.source_box.addItem("全部普通来源", 0)
        for s in self.catalog.sources():
            if s.get("archive"):
                continue
            tag = " · 离线" if s["status"] == "离线" else ""
            self.source_box.addItem((Path(s["root"]).name or s["root"]) + tag, s["id"])
        idx = self.source_box.findData(prev)
        self.source_box.setCurrentIndex(max(0, idx))
        self.source_box.blockSignals(False)

    def choose_target(self):
        if self.copying:
            return
        folder = QFileDialog.getExistingDirectory(self, "选择独立的归档目录", self.current_target_root)
        if not folder:
            return
        safety = astat.check_target_safety(self.catalog, folder)
        if not safety["safe"]:
            warn(self, safety["reason"])
            return
        row = astat.ensure_target(self.catalog, folder)
        (self.catalog.folder / "last-target.txt").write_text(row["root"], encoding="utf8")
        self._reload_targets(select_path=row["root"])
        self.start_recheck()

    def _reset_check_ui(self):
        self.progress.hide()
        self.pause_btn.setText("暂停")
        self.pause_btn.hide()
        self.stop_btn.hide()
        self.recheck_btn.setEnabled(bool(self.current_target_id) and not self.copying and self.check_job is None)

    def _cancel_current_check(self):
        self.check_gen += 1
        if self._active_valid_evt is not None:
            self._active_valid_evt.clear()
            self._active_valid_evt = None
        if self.check_job is not None:
            old = self.check_job
            self.check_job = None
            self._retiring_jobs.add(old)
            old.control.paused.clear()
            old.control.cancel.set()
        self._reset_check_ui()

    def _cancel_filter(self):
        if self.filter_job:
            job, self.filter_job = self.filter_job, None
            self._retiring_jobs.add(job)
            job.control.cancel.set()

    def _cancel_snapshot_load(self):
        self._cancel_filter()
        self.load_gen += 1
        if self.load_job is not None:
            old = self.load_job
            self.load_job = None
            self._retiring_jobs.add(old)
            old.control.paused.clear()
            old.control.cancel.set()
        self.snapshot_loading = False

    def _on_source_changed(self):
        if self.copying:
            return
        self._cancel_current_check()
        self._cancel_snapshot_load()
        self.snapshot = {}
        self._cursor_cache = None
        self.status_model.set_rows([], {}, clear_checked=True)
        self._set_count_labels(calculating=False, counts=None)
        self._update_bottom_bar()
        self._load_current_snapshot_async()

    def _on_target_combo(self):
        if self.copying:
            return
        tid = int(self.target_box.currentData() or 0)
        self._switch_target(tid)
        self._load_current_snapshot_async()

    def _switch_target(self, target_id: int):
        # Increment generation token and detach any running job so UI recovers immediately.
        self._cancel_current_check()
        self._cancel_snapshot_load()
        self.current_target_id = target_id
        trow = astat.get_target(self.catalog, target_id) if target_id else None
        self.current_target_root = trow["root"] if trow else ""
        self.snapshot = {}
        self.exec_map = {}
        self._cursor_cache = None
        self.status_model.set_rows([], {}, clear_checked=True)
        self.since_last_active = False
        self.since_btn.setChecked(False)
        self._set_count_labels(calculating=False, counts=None)
        self._update_target_header()
        self._update_bottom_bar()

    def confirm_identity(self):
        if not self.current_target_id or self.copying:
            return
        self._cancel_current_check()
        self._cancel_snapshot_load()
        try:
            new_row = astat.confirm_target(self.catalog, self.current_target_id)
        except Exception as exc:
            warn(self, exc)
            return
        self.current_target_id = new_row["id"]
        self._reload_targets(select_path=new_row["root"])
        self.start_recheck()

    def _load_current_snapshot_async(self, note=""):
        self._load_note = note
        self.banner.hide()
        self._banner_action = None
        self._cancel_snapshot_load()
        if not self.current_target_id:
            self.snapshot = {}
            self.exec_map = {}
            self._cursor_cache = None
            self.status_model.set_rows([], {}, clear_checked=True)
            self._update_target_header()
            self._update_banner()
            self._update_bottom_bar()
            return
        if self._closing:
            return
        tid = self.current_target_id
        sid = int(self.source_box.currentData() or 0)
        lgen = self.load_gen
        self.snapshot_loading = True
        self.banner_btn.setEnabled(False)
        self.snapshot = {}
        self.exec_map = {}
        self._cursor_cache = None
        self.status_model.set_rows([], {}, clear_checked=True)
        self._set_count_labels(calculating=True, counts=None)
        self.target_state_lbl.setText("正在载入上次快照…")
        self.bottom_summary.setText("正在载入上次快照…")
        self.preview_btn.setEnabled(False)
        self.recheck_btn.setEnabled(False)

        def _worker(ctl):
            ctl.check()
            snap = astat.load_snapshot(self.catalog, tid, source_id=sid, include_evidence=False)
            ctl.check()
            ex = astat.latest_execution_map(self.catalog, tid, sid)
            ctl.check()
            ord_ids = tuple(sorted([sid] if sid else astat.ordinary_source_ids(self.catalog)))
            cur_info = astat.scope_cursors_map(self.catalog, tid, ord_ids)
            _attach_search_blobs(snap.get("rows", []))
            return snap, ex, (tid, ord_ids, cur_info)

        job = Task(self, _worker)
        self.load_job = job
        job.finished.connect(lambda g=lgen, t=tid, s=sid, j=job: self._on_snapshot_loaded(g, t, s, j))
        job.start()

    def _on_snapshot_loaded(self, lgen: int, tid: int, sid: int, job: Task):
        self._retiring_jobs.discard(job)
        if self.load_job is job:
            self.load_job = None
        err = job.error
        stopped = job.stopped
        res = job.result
        job.deleteLater()
        if (
            self._closing
            or lgen != self.load_gen
            or tid != self.current_target_id
            or sid != int(self.source_box.currentData() or 0)
        ):
            return
        self.snapshot_loading = False
        if err or stopped or not res:
            self.snapshot = {}
            self.exec_map = {}
            self._cursor_cache = None
            self._update_target_header()
            if err:
                self.target_state_lbl.setText(f"载入快照失败：{err}")
            self._update_bottom_bar()
            return
        snap, ex, cur_cache = res
        self.snapshot = snap
        self.exec_map = ex
        self._cursor_cache = cur_cache
        self._update_target_header()
        self._apply_status_filters(clear_checked=True)
        if self._load_note:
            self.target_state_lbl.setText(self._load_note)

    def _load_current_snapshot(self):
        self._cancel_snapshot_load()
        if not self.current_target_id:
            self.snapshot = {}
            self._cursor_cache = None
            self.status_model.set_rows([], {}, clear_checked=True)
            self._update_target_header()
            self._update_banner()
            self._update_bottom_bar()
            return
        sid = int(self.source_box.currentData() or 0)
        self.snapshot = astat.load_snapshot(self.catalog, self.current_target_id, source_id=sid)
        _attach_search_blobs(self.snapshot.get("rows", []))
        self.exec_map = astat.latest_execution_map(self.catalog, self.current_target_id, int(self.source_box.currentData() or 0))
        ord_ids = tuple(sorted([sid] if sid else astat.ordinary_source_ids(self.catalog)))
        self._cursor_cache = (self.current_target_id, ord_ids, astat.scope_cursors_map(self.catalog, self.current_target_id, ord_ids))
        self._update_target_header()
        self._apply_status_filters(clear_checked=True)

    def start_recheck(self):
        if not self.current_target_id or self.copying or self._closing:
            return
        if self.check_job is not None:
            self._cancel_current_check()
        self._cancel_snapshot_load()
        self._banner_action = None
        self.banner.hide()
        tid = self.current_target_id
        trow = astat.get_target(self.catalog, tid)
        if not trow:
            return
        tuid = trow["uid"]
        sid = int(self.source_box.currentData() or 0)
        scope = astat.scope_key(sid)
        vseq = astat.claim_verify_seq(self.catalog, tid, scope)
        valid_evt = threading.Event()
        valid_evt.set()
        self._active_valid_evt = valid_evt
        self.check_gen += 1
        gen = self.check_gen
        self.active_job_gen = gen
        self.progress.setRange(0, 0)
        self.progress.show()
        self.pause_btn.setText("暂停")
        self.pause_btn.show()
        self.stop_btn.show()
        self.recheck_btn.setEnabled(False)
        self._set_count_labels(calculating=True, counts=None)
        self.target_state_lbl.setText("正在后台核对当前 SHA-256…")
        self.bottom_summary.setText("计算中…")
        self.preview_btn.setEnabled(False)
        job = Task(
            self,
            lambda ctl, t=tid, s=sid, u=tuid, seq=vseq, ev=valid_evt: astat.verify_target(
                self.catalog, t, ctl, source_id=s,
                commit_guard=ev.is_set, verify_seq=seq, expected_uid=u,
            ),
        )
        self.check_job = job
        job.progress.connect(
            lambda msg, done, total, g=gen, t=tid, u=tuid, s=sid: self._on_check_progress(g, t, u, s, msg, done, total)
        )
        job.finished.connect(
            lambda g=gen, j=job, t=tid, u=tuid, s=sid: self._on_check_finished(g, j, t, u, s)
        )
        job.start()

    def _on_check_progress(self, gen: int, target_id: int, target_uid: str, source_id: int, msg: str, done, total):
        if (
            self._closing
            or gen != self.check_gen
            or target_id != self.current_target_id
            or source_id != int(self.source_box.currentData() or 0)
        ):
            return
        self.target_state_lbl.setText(msg)
        progress(self.progress, done, total)

    def toggle_pause(self):
        if self.check_job:
            evt = self.check_job.control.paused
            if evt.is_set():
                evt.clear()
                self.pause_btn.setText("暂停")
            else:
                evt.set()
                self.pause_btn.setText("继续")

    def stop_check(self):
        if self.check_job:
            self.check_job.control.paused.clear()
            self.check_job.control.cancel.set()
            self.target_state_lbl.setText("正在停止核对…")

    def _on_check_finished(
        self, gen: int, job: Task,
        target_id: int | None = None, target_uid: str = "", source_id: int | None = None,
    ):
        self._retiring_jobs.discard(job)
        if self.check_job is job:
            self.check_job = None
        err = job.error
        stopped = job.stopped
        res = job.result
        job.deleteLater()
        cur_sid = int(self.source_box.currentData() or 0)
        # Drop late completion from a previously selected target/source without disturbing the active UI.
        if (
            self._closing
            or gen != self.check_gen
            or (target_id is not None and target_id != self.current_target_id)
            or (source_id is not None and source_id != cur_sid)
        ):
            return
        self._active_valid_evt = None
        eff_tid = self.current_target_id if target_id is None else target_id
        cur_t = astat.get_target(self.catalog, eff_tid) if eff_tid else None
        if cur_t and target_uid and cur_t["uid"] != target_uid:
            self._reset_check_ui()
            self._update_bottom_bar()
            return
        self._reset_check_ui()
        if err:
            warn(self, err)
            self._load_current_snapshot_async(f"核对失败：{err}")
            return
        if isinstance(res, dict) and res.get("stale"):
            self._update_bottom_bar()
            return
        if stopped:
            self._load_current_snapshot_async("核对已停止，未核对项保持待复核")
            return
        self.snapshot = res
        self._cursor_cache = None
        self.exec_map = astat.latest_execution_map(self.catalog, self.current_target_id, int(self.source_box.currentData() or 0))
        self._set_count_labels(calculating=False, counts=res.get("counts"))
        self._update_target_header()
        self._apply_status_filters(clear_checked=True)

    # ---------- Status tab filtering & actions ----------

    def _set_count_labels(self, *, calculating: bool, counts: dict | None):
        names = {
            "": "全部",
            astat.STATUS_UNARCHIVED: "未归档",
            astat.STATUS_PARTIAL: "部分保存",
            astat.STATUS_VERIFIED: "已校验",
            astat.STATUS_REVIEW: "待复核",
        }
        for key, btn in self.count_btns.items():
            if calculating:
                btn.setText(f"{names[key]} …")
            elif counts:
                val = counts["total"] if key == "" else counts.get(key, 0)
                btn.setText(f"{names[key]} {val:,}")
            else:
                btn.setText(f"{names[key]} 0")

    def _queue_search(self):
        self._cancel_filter()
        self._search_timer.start(180)
        self.preview_btn.setEnabled(False)
        self.banner.hide()
        self._banner_action = None

    def _set_status_filter(self, key: str):
        self.status_filter = key
        for k, b in self.count_btns.items():
            b.setChecked(k == key)
        self._apply_status_filters(clear_checked=True)

    def _toggle_since_last(self):
        self.since_last_active = self.since_btn.isChecked()
        self._apply_status_filters(clear_checked=True)

    def _apply_status_filters(self, *, clear_checked: bool):
        self._search_timer.stop()
        self._cancel_filter()
        if self._closing or self.snapshot_loading or self.check_job:
            return
        # Capture plain data on the GUI thread. Never read a widget from a worker.
        rows = self.snapshot.get("rows", [])
        exec_map = self.exec_map
        ex_want = self.exec_filter.currentData()
        term = self.search_edit.text().casefold().strip()
        state = self.status_filter
        has_baseline = True
        per_src = None
        if self.since_last_active and self.current_target_id:
            sid = int(self.source_box.currentData() or 0)
            ord_ids = tuple(sorted([sid] if sid else astat.ordinary_source_ids(self.catalog)))
            if not self._cursor_cache or self._cursor_cache[:2] != (self.current_target_id, ord_ids):
                cur_info = astat.scope_cursors_map(self.catalog, self.current_target_id, ord_ids)
                self._cursor_cache = (self.current_target_id, ord_ids, cur_info)
            has_baseline, per_src, _, _ = self._cursor_cache[2]

        def compute(control=None):
            scoped = rows if has_baseline else []
            if per_src is not None and has_baseline:
                scoped = [r for r in scoped if astat.item_is_new_for_cursors(r["item"], per_src)]
            if control:
                control.check()
            if ex_want:
                scoped = [r for r in scoped if exec_map.get(r["item_key"], {}).get("result") == ex_want]
            if term:
                scoped = [r for r in scoped if term in (r["_blob"] if "_blob" in r else (
                    r["item"].main.path + "\n" + r["reason"] + "\n" + "\n".join(r.get("target_paths", []))
                ).casefold())]
            if control:
                control.check()
            counts = astat._counts_from_rows(scoped)
            visible = [r for r in scoped if r["status"] == state] if state else scoped
            return counts, visible

        def publish(result):
            counts, visible = result
            self._set_count_labels(calculating=False, counts=counts)
            self.status_model.set_rows(visible, exec_map, clear_checked=clear_checked)
            self._update_banner(has_baseline=has_baseline, visible_count=len(visible))
            self._update_bottom_bar(has_baseline=has_baseline)

        if len(rows) < 5000:
            publish(compute())
            return
        self.banner.hide()
        self._banner_action = None
        self.preview_btn.setEnabled(False)
        self._set_count_labels(calculating=True, counts=None)
        self.bottom_summary.setText("正在筛选…")
        job = Task(self, compute)
        self.filter_job = job

        def finished():
            self._retiring_jobs.discard(job)
            job.deleteLater()
            if self.filter_job is not job or self._closing:
                return
            self.filter_job = None
            if job.error or job.stopped:
                self.status_model.set_rows([], {}, clear_checked=True)
                self._set_count_labels(calculating=False, counts=None)
                self.bottom_summary.setText(job.error or "筛选已停止")
                self.preview_btn.setEnabled(False)
                return
            publish(job.result)

        job.finished.connect(finished)
        job.start()

    def _update_target_header(self):
        t = style.palette()
        self.confirm_id_btn.hide()
        self.recheck_btn.setEnabled(
            bool(self.current_target_id) and not self.copying and not self.check_job and not self.snapshot_loading
        )
        self.target_box.setEnabled(not self.copying)
        self.pick_target_btn.setEnabled(not self.copying)
        if not self.current_target_id:
            self.target_state_icon.setPixmap(icon("folder", t["muted"]).pixmap(16, 16))
            self.target_state_lbl.setText("请选择归档目录")
            return
        snap = self.snapshot
        checked_at = snap.get("checked_at") or "尚未核对"
        if snap.get("unsafe"):
            self.target_state_icon.setPixmap(icon("missing", "#c04848" if not t["dark"] else "#ff9a9a").pixmap(16, 16))
            self.target_state_lbl.setText(f"目录不安全：{snap.get('reason', '')}")
        elif not snap.get("online", True):
            self.target_state_icon.setPixmap(icon("missing", t["note_fg"]).pixmap(16, 16))
            self.target_state_lbl.setText(f"目标未连接  ·  上次核对 {checked_at}（仅保留历史快照，禁止写入）")
        elif not snap.get("confirmed", True):
            self.target_state_icon.setPixmap(icon("issue", t["note_fg"]).pixmap(16, 16))
            self.target_state_lbl.setText("目标卷或目录身份已变化，已暂停写入")
            self.confirm_id_btn.show()
        elif snap.get("interrupted"):
            self.target_state_icon.setPixmap(icon("issue", t["note_fg"]).pixmap(16, 16))
            self.target_state_lbl.setText(f"上次核对已中断  ·  {checked_at}（请重新核对）")
        else:
            tag = "历史快照" if snap.get("is_snapshot") and snap.get("checked_at") else "在线"
            self.target_state_icon.setPixmap(icon("check", t["accent_text"]).pixmap(16, 16))
            self.target_state_lbl.setText(f"{tag}  ·  上次核对 {checked_at}")

    def _update_banner(self, *, has_baseline: bool = True, visible_count: int = 0):
        self._banner_action = None
        if not self.current_target_id:
            self._show_banner("尚未选择归档目标。请选择一个独立文件夹以核对当前状态。", "选择目录", self.choose_target)
        elif self.snapshot.get("unsafe"):
            self._show_banner(f"目标目录不安全，已禁止写入：{self.snapshot.get('reason', '')}", "另选目录", self.choose_target)
        elif not self.snapshot.get("online", True):
            self._show_banner("目标未连接。接回原硬盘后点击“重新核对”，离线期间禁止写入。", "重新核对", self.start_recheck)
        elif not self.snapshot.get("confirmed", True):
            self._show_banner("检测到同盘符换盘或目录替换，请核实硬盘无误后重新确认并复查。", "重新确认目标", self.confirm_identity)
        elif self.since_last_active and not has_baseline:
            sid = int(self.source_box.currentData() or 0)
            ord_ids = sorted([sid] if sid else astat.ordinary_source_ids(self.catalog))
            _, _, missing_sids, unreliable_sids = astat.scope_cursors_map(self.catalog, self.current_target_id, ord_ids)
            snames = {s["id"]: (Path(s["root"]).name or s["root"]) for s in self.catalog.sources(False)}
            extra = []
            if missing_sids:
                extra.append("待建起点：" + "、".join(snames.get(i, f"#{i}") for i in missing_sids))
            if unreliable_sids:
                extra.append("起点不可靠需重建：" + "、".join(snames.get(i, f"#{i}") for i in unreliable_sids))
            suffix = f"（{'；'.join(extra)}）" if extra else ""
            self._show_banner(f"尚未完成首次全范围归档{suffix}。请先执行一次无筛选的“预览全部”。", "预览全部", self._preview_all_direct)
        elif self.since_last_active and visible_count == 0:
            if self.status_filter or self.exec_filter.currentData() or self.search_edit.text().strip():
                self._show_banner("当前条件下没有匹配的新增项目。", "清除筛选", self._clear_subfilters)
                return
            self._show_banner("没有新导入的项目。", "查看历史未完成项", lambda: self.tabs.setCurrentIndex(1))
        elif self.snapshot.get("orphans"):
            n = len(self.snapshot["orphans"])
            self._show_banner(f"提示：另有 {n:,} 项仅存在于目标目录，不计入总数且不能自证存在独立副本。", "查看目标", lambda: reveal(self.current_target_root))
        elif self.snapshot.get("interrupted"):
            self._show_banner("上次核对中断，未完成核验的项目暂标为待复核。", "重新核对", self.start_recheck)
        else:
            self.banner.hide()

    def _show_banner(self, text: str, btn_text: str, action):
        self.banner_lbl.setText(text)
        self.banner_btn.setEnabled(not self.snapshot_loading)
        self.banner_btn.setText(btn_text)
        self._banner_action = action
        self.banner.show()

    def _on_banner_action(self):
        if callable(self._banner_action):
            self._banner_action()

    def _update_bottom_bar(self, *, has_baseline: bool = True):
        if self.filter_job:
            self.preview_btn.setEnabled(False)
            return
        if self.snapshot_loading:
            self.bottom_summary.setText("正在载入上次快照…")
            self.preview_btn.setEnabled(False)
            return
        if self.check_job:
            self.bottom_summary.setText("计算中…")
            self.preview_btn.setEnabled(False)
            return
        writable = (
            bool(self.current_target_id)
            and bool(self.snapshot.get("online", True))
            and bool(self.snapshot.get("confirmed", True))
            and not bool(self.snapshot.get("unsafe"))
            and not self.copying
        )
        checked_rows = ([r for r in self.status_model.rows if r["item_key"] in self.status_model.checked]
                        if self.status_model.checked else [])
        has_extra_filter = bool(self.search_edit.text().strip() or self.exec_filter.currentData())
        self.clear_sel_btn.setVisible(bool(checked_rows))

        if checked_rows:
            self.preview_btn.setText(f"预览归档（{len(checked_rows):,}）")
            self.bottom_summary.setText(f"已选 {len(checked_rows):,} 项 · 点击预览后核对实际新写文件数与字节")
        elif self.since_last_active and not self.status_filter and not has_extra_filter:
            self.preview_btn.setText("预览新增")
            self.bottom_summary.setText(
                "尚未完成首次全范围归档" if not has_baseline else f"自上次归档后新增 {len(self.status_model.rows):,} 项"
            )
        elif not self.status_filter and not has_extra_filter:
            self.preview_btn.setText("预览全部")
            self.bottom_summary.setText(f"全部范围 {len(self.status_model.rows):,} 项")
        elif self.status_filter == astat.STATUS_UNARCHIVED and not has_extra_filter:
            self.preview_btn.setText("预览未归档")
            self.bottom_summary.setText(f"未归档 {len(self.status_model.rows):,} 项")
        else:
            self.preview_btn.setText("预览当前结果")
            self.bottom_summary.setText(f"当前筛选 {len(self.status_model.rows):,} 项（不会更新增量起点）")

        can_preview = writable and not self._search_timer.isActive() and bool(checked_rows or self.status_model.rows or (self.since_last_active and not has_baseline))
        self.preview_btn.setEnabled(can_preview)
        if not can_preview:
            if not self.current_target_id:
                self.preview_btn.setToolTip("请先选择归档目录")
            elif self.snapshot.get("unsafe"):
                self.preview_btn.setToolTip(self.snapshot.get("reason", "目标目录不安全"))
            elif not self.snapshot.get("online", True):
                self.preview_btn.setToolTip("目标未连接，禁止写入")
            elif not self.snapshot.get("confirmed", True):
                self.preview_btn.setToolTip("目标卷身份变化，请先重新确认")
            elif self.copying:
                self.preview_btn.setToolTip("正在执行归档任务")
            else:
                self.preview_btn.setToolTip("当前范围没有可预览的项目")
        else:
            self.preview_btn.setToolTip("")

    def _clear_checked(self):
        self.status_model.checked.clear()
        self.status_model.layoutChanged.emit()
        self._update_bottom_bar()

    def _on_status_click(self, index: QModelIndex):
        if index.isValid() and index.column() == 3:
            self._open_row_action(index.row())

    def _open_row_action(self, row_idx: int):
        if self.is_busy() or self._search_timer.isActive() or not (0 <= row_idx < len(self.status_model.rows)):
            return
        r = self.status_model.rows[row_idx]
        st = r["status"]
        if st == astat.STATUS_VERIFIED and r.get("target_paths"):
            reveal(Path(r["target_paths"][0]).parent)
            return
        if st == astat.STATUS_PARTIAL:
            self._launch_dialog([r["item"]], mode=archive.MODE_COMPLETE_MISSING, scope_label="补齐缺件")
            return
        if st == astat.STATUS_UNARCHIVED:
            self._launch_dialog([r["item"]], mode=archive.MODE_UNARCHIVED, scope_label="预览归档")
            return
        # Review: show exact reason and offer target dir / re-check.
        warn(self, f"{Path(r['item'].main.path).name}\n\n状态：待复核\n原因：{r['reason']}\n上次核对：{r.get('checked_at') or '尚未核对'}")

    def _clear_subfilters(self):
        self.search_edit.clear()
        self.exec_filter.setCurrentIndex(0)
        self._set_status_filter("")

    def _preview_all_direct(self):
        if self.is_busy() or self._search_timer.isActive():
            return
        self.since_last_active = False
        self.since_btn.setChecked(False)
        self._set_status_filter("")
        self.search_edit.clear()
        self.exec_filter.setCurrentIndex(0)
        sid = int(self.source_box.currentData() or 0)
        scope_lbl = "当前来源全部项目" if sid else "全部普通来源"
        self._launch_dialog(
            [r["item"] for r in self.snapshot.get("rows", [])],
            mode=archive.MODE_ALL,
            scope_label=scope_lbl,
            full_scope=True,
            selection_mode=archive.SCOPE_FULL,
        )

    def open_preview(self):
        if not self.current_target_id or self.is_busy() or self._search_timer.isActive() or not self.preview_btn.isEnabled():
            return
        checked_rows = ([r for r in self.status_model.rows if r["item_key"] in self.status_model.checked]
                        if self.status_model.checked else [])
        has_extra = bool(self.search_edit.text().strip() or self.exec_filter.currentData())
        sid = int(self.source_box.currentData() or 0)
        if checked_rows:
            self._launch_dialog(
                [r["item"] for r in checked_rows],
                mode=archive.MODE_MANUAL, scope_label="已选项目",
                full_scope=False, selection_mode=archive.SCOPE_SELECTED,
            )
        elif self.since_last_active and not self.status_filter and not has_extra:
            self._launch_dialog(
                [r["item"] for r in self.status_model.rows],
                mode=archive.MODE_SINCE_LAST,
                scope_label="上次归档后新增",
                full_scope=True,
                selection_mode=archive.SCOPE_FULL,
            )
        elif not self.status_filter and not has_extra:
            self._launch_dialog(
                [r["item"] for r in self.status_model.rows],
                mode=archive.MODE_ALL,
                scope_label="当前来源全部项目" if sid else "全部普通来源",
                full_scope=True,
                selection_mode=archive.SCOPE_FULL,
            )
        elif self.status_filter == astat.STATUS_UNARCHIVED and not has_extra and not self.since_last_active:
            self._launch_dialog(
                [r["item"] for r in self.status_model.rows],
                mode=archive.MODE_UNARCHIVED,
                scope_label="未归档项目",
                full_scope=False,
                selection_mode=archive.SCOPE_FILTERED,
                filter_summary="status=unarchived",
            )
        elif self.status_filter == astat.STATUS_PARTIAL and not has_extra and not self.since_last_active:
            self._launch_dialog(
                [r["item"] for r in self.status_model.rows],
                mode=archive.MODE_COMPLETE_MISSING,
                scope_label="补齐缺件",
                full_scope=False,
                selection_mode=archive.SCOPE_FILTERED,
                filter_summary="status=partial",
            )
        else:
            fparts = []
            if self.since_last_active:
                fparts.append("since_last")
            if self.status_filter:
                fparts.append(f"status={self.status_filter}")
            if self.exec_filter.currentData():
                fparts.append(f"exec={self.exec_filter.currentData()}")
            if self.search_edit.text().strip():
                fparts.append(f"search={self.search_edit.text().strip()}")
            self._launch_dialog(
                [r["item"] for r in self.status_model.rows],
                mode=archive.MODE_MANUAL,
                scope_label="当前筛选结果",
                full_scope=False,
                selection_mode=archive.SCOPE_FILTERED,
                filter_summary=",".join(fparts) or "filtered",
            )

    def _launch_dialog(
        self, items, *, mode: str, scope_label: str, full_scope: bool = False,
        parent_batch_id: str = "", target_path: str = "", source_id_override: int | None = None,
        selection_mode: str = "", filter_summary: str = "",
    ):
        if self.copying:
            return
        self.copying = True
        self._update_target_header()
        self._update_bottom_bar()
        dest = target_path or self.current_target_root
        sid = int(self.source_box.currentData() or 0) if source_id_override is None else int(source_id_override)
        dlg = ArchiveDialog(
            self, self.catalog, items, scope_label, dest,
            mode=mode, entry_point="archive_center",
            parent_batch_id=parent_batch_id, source_id=sid, full_scope=full_scope,
            selection_mode=selection_mode, filter_summary=filter_summary,
        )
        if dest:
            dlg.prepare()
        dlg.exec()
        info = dlg.result_info
        jump_bid = dlg.open_batch_requested
        dlg.deleteLater()
        self.copying = False
        if info:
            (self.catalog.folder / "last-target.txt").write_text(info["target"], encoding="utf8")
            self.libraryChanged.emit()
            self._reload_targets(select_path=info["target"])
            self.reload_batches(select_batch_id=jump_bid or info.get("batch_id", ""))
            if jump_bid:
                self.tabs.setCurrentIndex(1)
            else:
                self.start_recheck()
        else:
            self._update_target_header()
            self._update_bottom_bar()

    # ---------- History tab ----------

    def _on_tab_changed(self, idx: int):
        if idx == 1:
            self.reload_batches(select_batch_id=self.current_batch_id)

    def reload_batches(self, select_batch_id: str = ""):
        t_root = self.hist_target_box.currentData() or ""
        entry = self.hist_entry_box.currentData() or ""
        status = self.hist_status_box.currentData() or ""
        rows = ahist.list_batches(self.catalog, target_root=t_root, entry=entry, status=status)
        self.batch_model.set_rows(rows)
        legacies = ahist.list_legacy_manifests(self.catalog)
        self.legacy_btn.setText(f"打开历史清单目录（旧 CSV {len(legacies)}）" if legacies else "打开历史清单目录")
        target_row = 0
        if select_batch_id:
            for i, b in enumerate(rows):
                if b["batch_id"] == select_batch_id:
                    target_row = i
                    break
        if rows:
            self.batch_table.selectRow(target_row)
            self._show_batch_detail(rows[target_row])
        else:
            self.current_batch_id = ""
            self.detail_summary.setText("暂无匹配的归档批次")
            self.detail_hint.clear()
            self.scan_warn_bar.hide()
            self.detail_model.set_rows([])
            for b in (self.btn_open_target, self.btn_open_manifest, self.btn_retry_failed, self.btn_resume, self.btn_pending):
                b.setEnabled(False)

    def _on_batch_selected(self, current: QModelIndex, _prev: QModelIndex):
        if current.isValid() and 0 <= current.row() < len(self.batch_model.rows):
            self._show_batch_detail(self.batch_model.rows[current.row()])

    def _show_batch_detail(self, batch: dict):
        self.current_batch_id = batch["batch_id"]
        parts = [
            f"{ahist.ENTRY_LABELS.get(batch['entry'], batch['entry'])} · {ahist.BATCH_STATUS_LABELS.get(batch['status'], batch['status'])}",
            f"已复制 {batch['copied_count']}",
            f"已存在 {batch['existing_count']}",
            f"部分保存 {batch['partial_count']}",
            f"暂缓 {batch['pending_count']}",
            f"失败 {batch['failed_count']}",
            f"未执行 {batch['unexecuted_count']}",
            f"新写 {batch['written_files']} 文件 / {media.human_size(batch['written_bytes'])}",
        ]
        self.detail_summary.setText("  ·  ".join(parts))
        if batch.get("scan_warning"):
            self.scan_warn_lbl.setText(batch["scan_warning"])
            self.scan_warn_bar.show()
        else:
            self.scan_warn_bar.hide()

        hints = []
        target_exists = Path(batch["target_root"]).is_dir() if batch.get("target_root") else False
        self.btn_open_target.setEnabled(target_exists)
        if not target_exists:
            hints.append("查看目标禁用：目标未连接")
        self.btn_open_manifest.setEnabled(bool(batch.get("manifest_exists")))
        if not batch.get("manifest_exists"):
            hints.append("打开清单禁用：CSV 清单文件已不在原位（数据库记录仍完整可读）")
        self.btn_retry_failed.setEnabled(batch["failed_count"] > 0 and target_exists and not self.copying)
        if batch["failed_count"] == 0:
            hints.append("仅重试失败项禁用：无失败项")
        self.btn_resume.setEnabled(batch["unexecuted_count"] > 0 and target_exists and not self.copying)
        if batch["unexecuted_count"] == 0:
            hints.append("继续未完成禁用：无未执行项")
        self.btn_pending.setEnabled(batch["pending_count"] > 0 and target_exists and not self.copying)
        if batch["pending_count"] == 0:
            hints.append("暂缓项预览禁用：无暂缓项")
        self.detail_hint.setText("  ·  ".join(hints))

        files = ahist.list_batch_files(self.catalog, batch["batch_id"])
        display_rows = []
        for f in files:
            display_rows.append(dict(
                role=f["role"],
                source_path=f["source_path"],
                dest_path=f["dest_path"],
                size=f["size"],
                dest_sha=f["dest_sha"],
                status=f["status"],
                status_label=ahist.FILE_STATUS_LABELS.get(f["status"], f["status"]),
                verified_at=f["verified_at"],
                error=f["error"],
            ))
        for it in ahist.list_batch_items(self.catalog, batch["batch_id"], result="pending"):
            display_rows.append(dict(
                role="item",
                source_path=it["item_key"],
                dest_path=it["expected_dest"],
                size=0,
                dest_sha="",
                status="pending",
                status_label="暂缓",
                verified_at="",
                error=it["reason"],
            ))
        self.detail_model.set_rows(display_rows)
        if display_rows:
            self.detail_table.selectRow(0)
            self._update_detail_path_bar(display_rows[0])
        else:
            self._update_detail_path_bar(None)

    def _on_detail_selected(self, current: QModelIndex, _prev: QModelIndex):
        if current.isValid() and 0 <= current.row() < len(self.detail_model.rows):
            self._update_detail_path_bar(self.detail_model.rows[current.row()])
        else:
            self._update_detail_path_bar(None)

    def _update_detail_path_bar(self, row: dict | None):
        if not row:
            self.detail_src_full.setText("源路径：选择一条明细可查看或复制完整路径")
            self.detail_dst_full.setText("目标路径：—")
            self.btn_copy_src_path.setEnabled(False)
            self.btn_copy_dst_path.setEnabled(False)
            return
        src = str(row.get("source_path") or "")
        dst = str(row.get("dest_path") or "")
        self.detail_src_full.setText(f"源路径：{src or '—'}")
        self.detail_dst_full.setText(f"目标路径：{dst or '—'}")
        for edit in (self.detail_src_full, self.detail_dst_full):
            edit.setToolTip(edit.text())
            edit.setCursorPosition(len(edit.text()))
        self.btn_copy_src_path.setEnabled(bool(src))
        self.btn_copy_dst_path.setEnabled(bool(dst))

    def _show_full_paths(self, index):
        if index.isValid():
            box = QMessageBox(self)
            box.setWindowTitle("完整路径")
            box.setTextFormat(Qt.PlainText)
            box.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
            box.setText(self.detail_src_full.text() + "\n\n" + self.detail_dst_full.text())
            box.exec()

    def _copy_text(self, text: str):
        if text:
            QGuiApplication.clipboard().setText(text)

    def _copy_detail_row_path(self, field: str):
        idx = self.detail_table.currentIndex()
        if idx.isValid() and 0 <= idx.row() < len(self.detail_model.rows):
            self._copy_text(str(self.detail_model.rows[idx.row()].get(field) or ""))

    def _copy_detail_selected_path(self):
        idx = self.detail_table.currentIndex()
        if not idx.isValid() or not (0 <= idx.row() < len(self.detail_model.rows)):
            return
        row = self.detail_model.rows[idx.row()]
        if idx.column() == 2 and row.get("dest_path"):
            self._copy_text(row["dest_path"])
        elif row.get("source_path"):
            self._copy_text(row["source_path"])

    def _detail_context_menu(self, pos):
        idx = self.detail_table.indexAt(pos)
        if not idx.isValid() or not (0 <= idx.row() < len(self.detail_model.rows)):
            return
        self.detail_table.selectRow(idx.row())
        row = self.detail_model.rows[idx.row()]
        menu = QMenu(self)
        if row.get("source_path"):
            menu.addAction("复制完整源路径", lambda: self._copy_text(row["source_path"]))
        if row.get("dest_path"):
            menu.addAction("复制完整目标路径", lambda: self._copy_text(row["dest_path"]))
        menu.addAction("查看完整路径", lambda: QMessageBox.information(
            self, "完整路径", f"源路径：\n{row.get('source_path') or '—'}\n\n目标路径：\n{row.get('dest_path') or '—'}"
        ))
        menu.exec(self.detail_table.viewport().mapToGlobal(pos))

    def _copy_status_selected_path(self):
        idx = self.status_table.currentIndex()
        if not idx.isValid() or not (0 <= idx.row() < len(self.status_model.rows)):
            return
        row = self.status_model.rows[idx.row()]
        if idx.column() == 2 and row.get("target_paths"):
            self._copy_text(row["target_paths"][0])
        else:
            self._copy_text(row["item"].main.path)

    def _status_context_menu(self, pos):
        idx = self.status_table.indexAt(pos)
        if not idx.isValid() or not (0 <= idx.row() < len(self.status_model.rows)):
            return
        row = self.status_model.rows[idx.row()]
        menu = QMenu(self)
        src = row["item"].main.path
        menu.addAction("复制完整源路径", lambda: self._copy_text(src))
        tpaths = row.get("target_paths") or []
        if tpaths:
            menu.addAction("复制完整目标路径", lambda: self._copy_text(tpaths[0]))
        menu.addAction("查看完整路径", lambda: QMessageBox.information(
            self, "完整路径", f"源路径：\n{src}\n\n目标路径：\n" + ("\n".join(tpaths) if tpaths else "—")
        ))
        menu.exec(self.status_table.viewport().mapToGlobal(pos))

    def _current_batch(self) -> dict | None:
        return ahist.get_batch(self.catalog, self.current_batch_id) if self.current_batch_id else None

    def _open_batch_target(self):
        b = self._current_batch()
        if b and Path(b["target_root"]).is_dir():
            reveal(b["target_root"])

    def _open_batch_manifest(self):
        b = self._current_batch()
        if b and b.get("manifest_exists"):
            reveal(Path(b["manifest_path"]).parent)

    def _batch_source_id(self, batch: dict) -> int:
        scope = str(batch.get("source_scope") or "all")
        return int(scope[4:]) if scope.startswith("src:") and scope[4:].isdigit() else 0

    def _open_batch_retry(self, mode: str):
        b = self._current_batch()
        if not b:
            return
        label_txt = "仅重试失败项" if mode == archive.MODE_RETRY_FAILED else "继续未完成"
        self._launch_dialog(
            [], mode=mode, scope_label=label_txt,
            parent_batch_id=b["batch_id"], target_path=b["target_root"],
            source_id_override=self._batch_source_id(b),
        )

    def _open_batch_pending(self):
        b = self._current_batch()
        if not b:
            return
        self._launch_dialog(
            [], mode=archive.MODE_MANUAL, scope_label="解决暂缓项并预览",
            parent_batch_id=b["batch_id"], target_path=b["target_root"],
            source_id_override=self._batch_source_id(b),
        )

    def _rescan_selected_batch(self):
        b = self._current_batch()
        if not b or not b.get("source_id") or self.rescan_job or self.copying:
            return
        sid = b["source_id"]
        bid = b["batch_id"]
        job = Task(self, lambda ctl: self.catalog.scan(ctl, {sid}))
        self.rescan_job = job

        def done():
            self._retiring_jobs.discard(job)
            if self.rescan_job is job:
                self.rescan_job = None
            err = job.error
            job.deleteLater()
            if self._closing:
                return
            if err:
                warn(self, err)
            else:
                ahist.set_scan_result(self.catalog, bid, source_id=sid, scan_warning="")
                self.libraryChanged.emit()
            self.reload_batches(select_batch_id=bid)

        job.finished.connect(done)
        job.start()

    def open_logs(self):
        p = self.catalog.folder / "归档记录"
        p.mkdir(exist_ok=True)
        reveal(p)

    def shutdown(self, *, wait=True):
        self._closing = True
        self._cancel_current_check()
        self._cancel_snapshot_load()
        self.status_model.shutdown()
        jobs = list(self._retiring_jobs)
        if self.rescan_job is not None:
            jobs.append(self.rescan_job)
            self.rescan_job = None
        for job in jobs:
            job.control.paused.clear()
            job.control.cancel.set()
        for job in jobs:
            if job.isRunning():
                self._retiring_jobs.add(job)
                if wait:
                    job.wait()
            if not job.isRunning():
                self._retiring_jobs.discard(job)
