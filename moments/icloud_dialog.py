"""iCloud inventory, local comparison, monthly summary, and batch download dialog."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

from PySide6.QtCore import Qt, QAbstractTableModel, QModelIndex, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog, QWidget, QTabWidget, QTableView, QAbstractItemView, QHeaderView,
    QFileDialog, QLineEdit, QTableWidget, QTableWidgetItem, QProgressBar,
    QSpinBox, QSplitter, QSizePolicy, QInputDialog,
)

from . import archive, icloud, media, style
from .dialogs import Task, ArchiveDialog, progress, confirm, warn, reveal
from .library import normalized
from .style import layout, panel, button, label, line, FilterBox


def reveal_file(path):
    p = Path(path)
    if os.name == "nt" and p.exists():
        try:
            subprocess.Popen(["explorer", f"/select,{p}"])
            return
        except OSError:
            pass
    reveal(p.parent if p.parent.exists() else p)


def _state_color(code):
    t = style.palette()
    if code in ("verified", "downloaded", "pinned", "skipped_local"):
        return QColor(t["accent_text"])
    if code in ("cloud_only", "downloading", "requested", "suspected", "offline", "partial", "review", "manual"):
        return QColor(t["note_fg"])
    if code in ("missing", "not_copied", "failed", "unknown"):
        return QColor("#c04848" if not t["dark"] else "#ff9a9a")
    return QColor(t["muted"])


def _size_text(val):
    if val is None or int(val) <= 0:
        return "未知"
    return media.human_size(int(val))


class InventoryModel(QAbstractTableModel):
    checkedChanged = Signal()

    HEADERS = ("文件名", "月份 / 拍摄日期", "类型", "大小", "iCloud 状态", "本地副本", "归档状态", "实况 / 说明")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []
        self.checked = set()

    def set_rows(self, rows, preserve_checked=True):
        self.beginResetModel()
        self.rows = list(rows)
        if preserve_checked:
            valid = {r["id"] for r in self.rows}
            self.checked.intersection_update(valid)
        else:
            self.checked.clear()
        self.endResetModel()
        self.checkedChanged.emit()

    def set_checked(self, ids):
        self.checked = {r["id"] for r in self.rows if r["id"] in ids}
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, 0), [Qt.CheckStateRole])
        self.checkedChanged.emit()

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
        eid = self.rows[index.row()]["id"]
        if value == Qt.Checked or value == Qt.CheckState.Checked.value:
            self.checked.add(eid)
        else:
            self.checked.discard(eid)
        self.dataChanged.emit(index, index, [Qt.CheckStateRole])
        self.checkedChanged.emit()
        return True

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        r = self.rows[index.row()]
        col = index.column()
        if role == Qt.CheckStateRole and col == 0:
            return Qt.Checked if r["id"] in self.checked else Qt.Unchecked
        if role == Qt.ToolTipRole:
            lines = [
                f"路径：{r['path']}",
                f"大小：{_size_text(r['size'])}",
                f"时间依据：{r['date_source'] or '未知'}",
                f"iCloud：{icloud.CLOUD_LABELS.get(r['cloud_state'], r['cloud_state'])}",
                f"本地副本：{icloud.LOCAL_LABELS.get(r['local_status'], r['local_status'])}  {r['local_detail']}",
                f"归档状态：{icloud.ARCHIVE_LABELS.get(r['archive_status'], r['archive_status'])}  {r['archive_detail']}",
            ]
            if r["error"]:
                lines.append(f"异常：{r['error']}")
            return "\n".join(lines)
        if role == Qt.ForegroundRole:
            if col == 4:
                return _state_color(r["cloud_state"])
            if col == 5:
                return _state_color(r["local_status"])
            if col == 6:
                return _state_color(r["archive_status"])
            return None
        if role != Qt.DisplayRole:
            return None
        if col == 0:
            return r["name"]
        if col == 1:
            return r["date_taken"][:19] if r["date_taken"] else "日期未知"
        if col == 2:
            return icloud.KIND_LABELS.get(r["kind"], r["kind"])
        if col == 3:
            return _size_text(r["size"])
        if col == 4:
            return icloud.CLOUD_LABELS.get(r["cloud_state"], r["cloud_state"])
        if col == 5:
            return icloud.LOCAL_LABELS.get(r["local_status"], r["local_status"])
        if col == 6:
            return icloud.ARCHIVE_LABELS.get(r["archive_status"], r["archive_status"])
        parts = [p for p in (r.get("live_note", ""), r["error"]) if p]
        if not parts and r["local_status"] == "suspected":
            parts.append("待下载核对")
        return " · ".join(parts)


class MonthModel(QAbstractTableModel):
    HEADERS = ("月份", "总项数", "仅云端 / 下载中", "待下载体积", "已下载 / 固定", "本地未找到", "已校验相同", "可能已有", "来源离线", "未归档")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []

    def set_rows(self, rows):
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
        if role == Qt.TextAlignmentRole and col >= 1:
            return Qt.AlignRight | Qt.AlignVCenter
        if role == Qt.ForegroundRole:
            if col == 5 and r["local_missing"]:
                return _state_color("missing")
            if col == 2 and (r["cloud_only"] or r["downloading"]):
                return _state_color("cloud_only")
            if col == 6 and r["local_verified"]:
                return _state_color("verified")
            return None
        if role != Qt.DisplayRole:
            return None
        if col == 0:
            return r["label"]
        if col == 1:
            return f"{r['total']:,}"
        if col == 2:
            return f"{r['cloud_only'] + r['downloading']:,}"
        if col == 3:
            txt = media.human_size(r["cloud_only_bytes"]) if r["cloud_only_bytes"] else "—"
            if r["unknown_size"]:
                txt += f"（另 {r['unknown_size']} 未知）"
            return txt
        if col == 4:
            return f"{r['hydrated']:,}"
        if col == 5:
            return f"{r['local_missing']:,}"
        if col == 6:
            return f"{r['local_verified']:,}"
        if col == 7:
            return f"{r['local_suspected']:,}"
        if col == 8:
            return f"{r['local_offline']:,}"
        return f"{r['archive_pending']:,}"


class BatchItemModel(QAbstractTableModel):
    HEADERS = ("文件名", "月份", "类型", "大小", "批次状态", "iCloud", "本地副本", "归档", "说明 / 错误")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []

    def set_rows(self, rows):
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
            return "\n".join([
                f"路径：{r['path']}",
                f"批次状态：{icloud.BATCH_STATE_LABELS.get(r['state'], r['state'])}",
                f"本地副本：{icloud.LOCAL_LABELS.get(r['local_status'], r['local_status'])}  {r['local_detail']}",
                f"归档状态：{icloud.ARCHIVE_LABELS.get(r['archive_status'], r['archive_status'])}  {r['archive_detail']}",
                f"说明：{r['batch_error']}" if r["batch_error"] else "",
            ]).strip()
        if role == Qt.ForegroundRole:
            if col == 4:
                return _state_color(r["state"])
            if col == 5:
                return _state_color(r["cloud_state"])
            if col == 6:
                return _state_color(r["local_status"])
            if col == 7:
                return _state_color(r["archive_status"])
            return None
        if role != Qt.DisplayRole:
            return None
        if col == 0:
            return r["name"]
        if col == 1:
            return r["month"] or "日期未知"
        if col == 2:
            return icloud.KIND_LABELS.get(r["kind"], r["kind"])
        if col == 3:
            return _size_text(r["size"])
        if col == 4:
            return icloud.BATCH_STATE_LABELS.get(r["state"], r["state"])
        if col == 5:
            return icloud.CLOUD_LABELS.get(r["cloud_state"], r["cloud_state"])
        if col == 6:
            return icloud.LOCAL_LABELS.get(r["local_status"], r["local_status"])
        if col == 7:
            return icloud.ARCHIVE_LABELS.get(r["archive_status"], r["archive_status"])
        return r["batch_error"] or ("本地已就绪" if icloud.is_hydrated(r["cloud_state"]) else "")


class ICloudDialog(QDialog):
    libraryChanged = Signal()
    openBatchRequested = Signal(str)

    def __init__(self, parent, catalog):
        super().__init__(parent)
        self.catalog = catalog
        self.job = None
        self.job_kind = ""
        self.roots = []
        self.candidates = []
        self.current_root_id = None
        self.current_batch_id = None
        self.pref_file = catalog.folder / "last-target.txt"
        self.archive_target = self.pref_file.read_text(encoding="utf8").strip() if self.pref_file.exists() else ""

        icloud.reset_archive_scope(catalog, self.archive_target)
        self.setWindowTitle("iCloud 盘点与分批下载")
        self.resize(1100, 720)
        self.setMinimumSize(920, 620)

        root_col = layout(self, True, 11, (20, 18, 20, 16))

        # Header
        head = layout()
        head.addWidget(label("iCloud 照片", "title"))
        self.mode_badge = label("", "muted")
        head.addWidget(self.mode_badge, 1)
        self.add_sync_btn = button("添加同步目录", lambda: self.pick_root("sync"), "cloud", tip="接入 Windows 版 iCloud 照片同步目录（不自动下载正文）")
        self.add_manual_btn = button("添加手动批次", lambda: self.pick_root("manual"), "folder", tip="导入从 iCloud.com 下载并解压的目录（无云端全量清单）")
        self.remove_root_btn = button("移除记录", self.remove_current_root, "", "flat", "仅移除盘点记录，不删除磁盘文件")
        head.addWidget(self.add_sync_btn)
        head.addWidget(self.add_manual_btn)
        head.addWidget(self.remove_root_btn)
        root_col.addLayout(head)

        # Scope & detected folder banner
        self.top_card, top_box = panel("settingsCard", True, 7, (14, 10, 14, 10))
        row_src = layout(space=8)
        row_src.addWidget(label("来源：", "muted"))
        self.root_combo = FilterBox()
        self.root_combo.setMinimumWidth(260)
        self.root_combo.activated.connect(self.on_root_changed)
        row_src.addWidget(self.root_combo, 1)
        row_src.addWidget(label("归档对比：", "muted"))
        self.target_edit = QLineEdit(self.archive_target)
        self.target_edit.setReadOnly(True)
        self.target_edit.setPlaceholderText("未选择归档目录")
        self.target_edit.setMaximumWidth(220)
        row_src.addWidget(self.target_edit)
        self.pick_target_btn = button("选择", self.pick_archive_target)
        self.pick_target_btn.setMinimumWidth(64)
        self.clear_target_btn = button("", self.clear_archive_target, "close", "flat", "清除归档对比目录")
        row_src.addWidget(self.pick_target_btn)
        row_src.addWidget(self.clear_target_btn)
        top_box.addLayout(row_src)

        self.scope_label = label("", "tiny", True)
        top_box.addWidget(self.scope_label)

        self.detect_bar = layout(space=8)
        self.detect_label = label("", "note", True)
        self.detect_accept_btn = button("接入同步目录", self.accept_detected, "check", "primary")
        self.detect_bar.addWidget(self.detect_label, 1)
        self.detect_bar.addWidget(self.detect_accept_btn)
        self.detect_host = QWidget()
        self.detect_host.setLayout(self.detect_bar)
        self.detect_host.hide()
        top_box.addWidget(self.detect_host)
        root_col.addWidget(self.top_card)

        cards, self.metrics = style.metrics([
            ("可见项目", "ink"), ("本机可用", "success"), ("仅在云端", "note_fg"), ("待复查批次", "accent_text")
        ])
        root_col.addWidget(cards)
        self.stat_cards = {}
        stats = layout(space=12)
        for key, title in (("cloud", "目录"), ("local", "其他来源"),
                           ("archive", "归档"), ("hint", "日期与实况")):
            caption = label(title, "tiny")
            stats.addWidget(caption)
            val = label("", "tiny")
            stats.addWidget(val, 1)
            self.stat_cards[key] = (val, caption)
        self.extra_stats = QWidget()
        self.extra_stats.setLayout(stats)
        root_col.addWidget(self.extra_stats)

        # Tabs
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_inventory_tab(), "盘点与比对")
        self.tabs.addTab(self._build_months_tab(), "按月汇总")
        self.tabs.addTab(self._build_batches_tab(), "分批下载与复查")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        root_col.addWidget(self.tabs, 1)

        # Progress & bottom footer
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.hide()
        root_col.addWidget(self.progress)

        footer = layout(space=8)
        self.status_lbl = label("仅读取本地目录状态，无需提供 Apple 账户密码。", "tiny")
        self.status_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        footer.addWidget(self.status_lbl, 1)
        self.pause_btn = button("暂停", self.toggle_pause)
        self.stop_btn = button("停止", self.stop_job)
        self.pause_btn.hide()
        self.stop_btn.hide()
        footer.addWidget(self.pause_btn)
        footer.addWidget(self.stop_btn)
        self.scan_btn = button("盘点 / 复查", self.run_inventory, "refresh", "primary", "仅读取属性与占位状态，不会下载仅云端正文")
        head.addWidget(self.scan_btn)
        self.new_batch_btn = button("新建下载批次", lambda: self.tabs.setCurrentIndex(0),
                                    "plus", "primary", "切换到盘点与比对，勾选文件后创建批次")
        self.new_batch_btn.hide()
        self.close_btn = button("关闭", self.reject)
        footer.addWidget(self.close_btn)
        footer.addWidget(self.new_batch_btn)
        root_col.addLayout(footer)

        self.candidates = icloud.detect_icloud_dirs()
        self.reload_state()

    def _on_tab_changed(self, idx):
        self.new_batch_btn.setVisible(idx == 2)
        self.new_batch_btn.setEnabled(not self.job)
        self.extra_stats.setVisible(idx != 2)
        role = "primary" if idx != 2 else ""
        self.scan_btn.setProperty("role", role)
        self.scan_btn.setObjectName(role)
        self.scan_btn.style().unpolish(self.scan_btn)
        self.scan_btn.style().polish(self.scan_btn)
        style.refresh_icons(self)

    def refresh_theme(self):
        style.refresh_icons(self)
        self.inv_model.layoutChanged.emit()
        self.month_model.layoutChanged.emit()
        self.batch_item_model.layoutChanged.emit()

    def _build_inventory_tab(self):
        page = QWidget()
        col = layout(page, True, 9, (12, 12, 12, 10))

        # Filters
        frow = layout(space=7)
        self.month_box = FilterBox()
        self.month_box.setMinimumWidth(116)
        self.kind_box = FilterBox()
        self.kind_box.addItem("全部类型", "")
        for k, v in icloud.KIND_LABELS.items():
            self.kind_box.addItem(v, k)
        self.cloud_box = FilterBox()
        self.cloud_box.addItem("全部 iCloud 状态", "")
        for k, v in icloud.CLOUD_LABELS.items():
            self.cloud_box.addItem(v, k)
        self.local_box = FilterBox()
        self.local_box.addItem("全部本地状态", "")
        self.local_box.addItem("需关注（非已校验）", "need_local")
        for k, v in icloud.LOCAL_LABELS.items():
            self.local_box.addItem(v, k)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("筛选文件名、日期或说明")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.refresh_inventory_view)
        for box in (self.month_box, self.kind_box, self.cloud_box, self.local_box):
            frow.addWidget(box)
            box.activated.connect(lambda *_: self.refresh_inventory_view())
        frow.addWidget(self.search_edit, 1)
        col.addLayout(frow)

        # Capacity selection toolbar
        bar, brow = panel("toolbar", False, 7, (10, 5, 10, 5))
        brow.addWidget(button("全选当前", self.select_all_visible, "check", "flat"))
        brow.addWidget(button("清空", lambda: self.inv_model.set_checked(set()), "close", "flat"))
        brow.addWidget(line())
        brow.addWidget(label("容量上限：", "tiny"))
        self.cap_box = FilterBox()
        for text, mb in (("不限容量", 0), ("500 MB", 500), ("1 GB", 1024), ("2 GB", 2048), ("5 GB", 5120), ("自定义 MB", -1)):
            self.cap_box.addItem(text, mb)
        self.cap_box.setCurrentIndex(2)
        self.cap_box.currentIndexChanged.connect(self.on_cap_mode)
        brow.addWidget(self.cap_box)
        self.cap_spin = QSpinBox()
        self.cap_spin.setRange(10, 500000)
        self.cap_spin.setValue(1024)
        self.cap_spin.setSuffix(" MB")
        self.cap_spin.hide()
        brow.addWidget(self.cap_spin)
        brow.addWidget(button("按容量勾选", self.select_by_cap, "", tip="仅从当前筛选的未下载项目中按容量上限勾选，未知体积单独提示"))
        brow.addStretch()
        self.sel_summary = label("已勾选 0 项", "accent")
        brow.addWidget(self.sel_summary)
        self.reveal_btn = button("打开位置", self.open_selected_entry, "folder", "flat", "在资源管理器中定位选中文件")
        brow.addWidget(self.reveal_btn)
        self.create_batch_btn = button("创建下载批次", self.create_batch, "archive", "primary")
        brow.addWidget(self.create_batch_btn)
        col.addWidget(bar)

        self.inv_model = InventoryModel(self)
        self.inv_model.checkedChanged.connect(self.update_selection_summary)
        self.inv_table = QTableView()
        self.inv_table.setModel(self.inv_model)
        self.inv_table.setAlternatingRowColors(True)
        self.inv_table.setShowGrid(False)
        self.inv_table.verticalHeader().hide()
        style.table_style(self.inv_table, 38)
        self.inv_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.inv_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.inv_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.inv_table.setTextElideMode(Qt.ElideMiddle)
        self.inv_table.doubleClicked.connect(lambda idx: self.open_entry_row(idx.row()))
        hdr = self.inv_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        for c, w in ((1, 168), (2, 56), (3, 86), (4, 86), (5, 94), (6, 84), (7, 132)):
            self.inv_table.setColumnWidth(c, w)
        col.addWidget(self.inv_table, 1)

        tip = label(
            "说明：仅云端占位不会在盘点时自动下载。若实况照片在 Windows 版 iCloud 中仅显示单文件，可从 iCloud.com 勾选“未修改的原片”（每次最多 1,000 项）下载解压后作为手动批次复查。",
            "tiny", True,
        )
        col.addWidget(tip)
        return page

    def _build_months_tab(self):
        page = QWidget()
        col = layout(page, True, 9, (12, 12, 12, 10))
        self.month_model = MonthModel(self)
        self.month_table = QTableView()
        self.month_table.setModel(self.month_model)
        self.month_table.setAlternatingRowColors(True)
        self.month_table.setShowGrid(False)
        self.month_table.verticalHeader().hide()
        style.table_style(self.month_table, 38)
        self.month_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.month_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.month_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.month_table.doubleClicked.connect(self.jump_to_month)
        hdr = self.month_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        for c, w in ((1, 76), (2, 126), (3, 136), (4, 110), (5, 94), (6, 94), (7, 84), (8, 84), (9, 76)):
            self.month_table.setColumnWidth(c, w)
        col.addWidget(self.month_table, 1)
        bar = layout()
        bar.addWidget(label("双击月份可直接跳转到明细并筛选该月。日期未知的项目有独立入口。", "tiny"), 1)
        bar.addWidget(button("查看选中月份", self.jump_to_month, "search"))
        col.addLayout(bar)
        return page

    def _build_batches_tab(self):
        page = QWidget()
        col = layout(page, True, 9, (12, 12, 12, 10))
        splitter = QSplitter(Qt.Vertical)
        self.batch_list = QTableWidget(0, 5)
        self.batch_list.setHorizontalHeaderLabels(["下载批次", "项目数", "已在本机", "状态", "更新于"])
        self.batch_list.setMinimumHeight(125)
        self.batch_list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.batch_list.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.batch_list.setSelectionMode(QAbstractItemView.SingleSelection)
        style.table_style(self.batch_list, 42)
        self.batch_list.setItemDelegateForColumn(3, style.StatusBadge(self.batch_list, {
            "已完成": "ok", "待复查": "warn"
        }))
        self.batch_list.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.batch_list.setColumnWidth(4, 195)
        self.batch_list.currentCellChanged.connect(lambda row, *_: self.on_batch_selected(row))
        splitter.addWidget(self.batch_list)

        detail_wrap = QWidget()
        dcol = layout(detail_wrap, True, 7)
        self.batch_notice = label("尚未选择批次", "tiny", True)
        dcol.addWidget(self.batch_notice)
        self.batch_item_model = BatchItemModel(self)
        self.batch_table = QTableView()
        self.batch_table.setModel(self.batch_item_model)
        self.batch_table.setAlternatingRowColors(True)
        self.batch_table.setShowGrid(False)
        self.batch_table.verticalHeader().hide()
        style.table_style(self.batch_table, 38)
        self.batch_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.batch_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.batch_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.batch_table.doubleClicked.connect(self.open_batch_entry)
        hdr = self.batch_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(8, QHeaderView.Stretch)
        for c, w in ((1, 80), (2, 52), (3, 82), (4, 96), (5, 72), (6, 86), (7, 74)):
            self.batch_table.setColumnWidth(c, w)
        dcol.addWidget(self.batch_table, 1)
        splitter.addWidget(detail_wrap)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)
        col.addWidget(splitter, 1)

        bar = layout(space=7)
        self.batch_open_btn = button("打开目录手动下载", self.open_batch_folder, "folder")
        self.batch_archive_btn = button("归档已就绪文件", self.archive_batch_ready, "archive")
        self.batch_del_btn = button("删除批次记录", self.delete_current_batch, "trash", "flat", "仅删除批次追踪记录，不影响磁盘文件")
        bar.addWidget(self.batch_open_btn)
        bar.addWidget(self.batch_archive_btn)
        bar.addWidget(self.batch_del_btn)
        bar.addStretch()
        self.batch_recheck_btn = button("复查本批", self.recheck_current_batch, "refresh")
        self.batch_run_btn = button("开始 / 继续下载", self.run_current_batch, "cloud", "primary")
        bar.addWidget(self.batch_recheck_btn)
        bar.addWidget(self.batch_run_btn)
        col.addLayout(bar)
        return page

    # ---------- State loading ----------

    def reload_state(self):
        self.roots = icloud.list_roots(self.catalog, active=True)
        prev = self.current_root_id
        self.root_combo.blockSignals(True)
        self.root_combo.clear()
        if not self.roots:
            self.root_combo.addItem("未接入 iCloud 目录", 0)
            self.current_root_id = None
        else:
            for r in self.roots:
                tag = icloud.MODE_LABELS.get(r["mode"], r["mode"])
                p = Path(r["root"])
                self.root_combo.addItem(f"[{tag}] {p.name or r['root']}  ·  {r['status']}", r["id"])
                self.root_combo.setItemData(self.root_combo.count() - 1, r["root"], Qt.ToolTipRole)
            idx = self.root_combo.findData(prev)
            if idx < 0:
                idx = 0
            self.root_combo.setCurrentIndex(idx)
            self.current_root_id = self.root_combo.itemData(idx)
        self.root_combo.blockSignals(False)

        self.remove_root_btn.setEnabled(bool(self.current_root_id))
        self.scan_btn.setEnabled(bool(self.current_root_id) and not self.job)

        # Show detected candidate banner if not yet registered
        existing_keys = {normalized(r["root"]) for r in self.roots}
        unregistered = [c for c in self.candidates if normalized(c["path"]) not in existing_keys]
        if unregistered:
            first = unregistered[0]
            self.detect_label.setText(f"检测到本地 iCloud 同步目录（{first['origin']}）：{first['path']}")
            self.detect_accept_btn.setProperty("path", first["path"])
            self.detect_host.show()
        else:
            self.detect_host.hide()

        self.refresh_scope_and_cards()
        for value, caption in self.stat_cards.values():
            caption.setToolTip(value.toolTip())
        self.reload_months_filter()
        self.refresh_inventory_view()
        self.month_model.set_rows(icloud.month_summary(self.catalog, self.current_root_id) if self.current_root_id else [])
        self.reload_batches()

    def refresh_scope_and_cards(self):
        local_sources = self.catalog.sources(active=True)
        offline_n = sum(1 for s in local_sources if s["status"] == "离线" or not os.path.isdir(s["root"]))
        for value in self.metrics:
            value.setText("—")
        if not self.current_root_id:
            self.mode_badge.setText("未接入")
            self.scope_label.setText(
                f"尚未接入 iCloud 同步目录或手动批次。已登记本地来源 {len(local_sources)} 个（离线 {offline_n} 个）。"
                "未接入时不显示“云端缺失 0 项”。"
            )
            self.stat_cards["cloud"][0].setText("未接入")
            self.stat_cards["cloud"][0].setToolTip("请选择同步目录或手动批次")
            self.stat_cards["local"][0].setText(f"{len(local_sources)} 个本地来源")
            self.stat_cards["local"][0].setToolTip(f"离线 {offline_n} 个 · 等待接入后比对")
            self.stat_cards["archive"][0].setText("未选目录" if not self.archive_target else "等待比对")
            self.stat_cards["archive"][0].setToolTip("已下载 / 已固定不能代替独立归档")
            self.stat_cards["hint"][0].setText("—")
            self.stat_cards["hint"][0].setToolTip("仅云端占位不会自动下载正文")
            return

        root = next((r for r in self.roots if r["id"] == self.current_root_id), None)
        mode_text = icloud.MODE_LABELS.get(root["mode"], root["mode"])
        self.mode_badge.setText(f"{mode_text}  ·  {root['status']}")
        scope_note = "仅覆盖此手动下载批次，无云端全量清单" if root["mode"] == "manual" else "仅盘点 Windows 可见条目，不代表完整云端清单"
        self.scope_label.setText(
            f"路径：{root['root']}   ·   上次盘点：{root['checked'] or '尚未盘点'}   ·   "
            f"已检查本地来源 {len(local_sources)} 个（离线 {offline_n} 个）   ·   {scope_note}"
        )

        st = icloud.summary_stats(self.catalog, self.current_root_id)
        c, l, a = st["cloud"], st["local"], st["archive"]
        for field, count in zip(self.metrics, (st["total"], c["downloaded"] + c["pinned"], c["cloud_only"])):
            field.setText(f"{count:,}")
        self.stat_cards["cloud"][0].setText(f"可见 {st['total']:,} 项")
        self.stat_cards["cloud"][0].setToolTip(
            f"仅云端 {c['cloud_only']:,} · 下载中 {c['downloading']:,}\n"
            f"已下载 {c['downloaded']:,} · 已固定 {c['pinned']:,}"
            + (f" · 未知 {c['unknown']:,}" if c["unknown"] else "")
        )
        self.stat_cards["local"][0].setText(f"未找到 {l['missing']:,} 项")
        self.stat_cards["local"][0].setToolTip(
            f"已校验 {l['verified']:,} · 可能已有 {l['suspected']:,}\n"
            f"离线待定 {l['offline']:,} · 信息不足 {l['insufficient']:,}"
        )
        if not self.archive_target:
            self.stat_cards["archive"][0].setText("未选目录")
            self.stat_cards["archive"][0].setToolTip("已下载 / 已固定不能代替独立归档")
        else:
            self.stat_cards["archive"][0].setText(f"已校验 {a['verified']:,} 项")
            self.stat_cards["archive"][0].setToolTip(
                f"未复制 {a['not_copied']:,} · 缺件 {a['partial']:,} · 待复核 {a['review']:,}"
            )
        self.stat_cards["hint"][0].setText(f"日期未知 {st['unknown_date']:,} 项")
        self.stat_cards["hint"][0].setToolTip(
            f"待下载约 {media.human_size(st['cloud_only_bytes'])}"
            + (f"（另有 {st['unknown_size']} 项体积未知）" if st["unknown_size"] else "")
        )

    def reload_months_filter(self):
        prev = self.month_box.currentData()
        self.month_box.blockSignals(True)
        self.month_box.clear()
        self.month_box.addItem("全部月份", None)
        if self.current_root_id:
            for m in icloud.available_months(self.catalog, self.current_root_id):
                self.month_box.addItem(m if m else "日期未知", m)
        idx = self.month_box.findData(prev)
        self.month_box.setCurrentIndex(max(0, idx))
        self.month_box.blockSignals(False)

    def refresh_inventory_view(self):
        if not self.current_root_id:
            self.inv_model.set_rows([], preserve_checked=False)
            return
        rows = icloud.list_entries(
            self.catalog,
            root_id=self.current_root_id,
            month=self.month_box.currentData(),
            kind=self.kind_box.currentData() or None,
            cloud_state=self.cloud_box.currentData() or None,
            local_status=self.local_box.currentData() or None,
            term=self.search_edit.text(),
        )
        self.inv_model.set_rows(rows, preserve_checked=True)

    def reload_batches(self):
        prev = self.current_batch_id
        self.batches = icloud.list_batches(self.catalog)
        self.batch_list.blockSignals(True)
        self.batch_list.setRowCount(len(self.batches))
        pending = 0
        selected_row = 0
        for i, b in enumerate(self.batches):
            if b["id"] == prev:
                selected_row = i
            cs = b["counts"]
            parts = [f"{b['name']}  ·  {b['total_count']} 项  ·  {media.human_size(b['total_bytes'])}"]
            if b["unknown_size"]:
                parts.append(f"另 {b['unknown_size']} 项体积未知")
            st_bits = [
                f"{icloud.BATCH_STATE_LABELS.get(k, k)} {v}"
                for k, v in cs.items() if v
            ]
            if st_bits:
                parts.append(" / ".join(st_bits))
            downloaded = cs.get("downloaded", 0) + cs.get("pinned", 0)
            complete = downloaded + cs.get("skipped_local", 0) == b["total_count"]
            pending += int(not complete)
            state = "已完成" if complete else "待复查"
            for column, val in enumerate((b["name"], b["total_count"], downloaded, state, b["updated"])):
                item = QTableWidgetItem(str(val))
                item.setToolTip(f"{b['root_path']}\n筛选：{b['filter_desc'] or '自定义勾选'}\n" + "  ·  ".join(parts))
                if column == 3:
                    item.setForeground(QColor(style.palette()["success" if complete else "note_fg"]))
                self.batch_list.setItem(i, column, item)
        self.metrics[3].setText(f"{pending:,}")
        self.metrics[3].setToolTip("所有 iCloud 目录中仍有待处理项目的批次")
        if self.batches:
            self.batch_list.setCurrentCell(selected_row, 0)
        self.batch_list.blockSignals(False)
        if self.batches:
            self.on_batch_selected(selected_row)
        else:
            self.current_batch_id = None
            self.batch_item_model.set_rows([])
            self.batch_notice.setText("暂无下载批次。请在“盘点与比对”中勾选项目后点击“创建下载批次”。")
            self.update_batch_buttons()

    def on_batch_selected(self, row):
        if not 0 <= row < len(self.batches):
            self.current_batch_id = None
            self.batch_item_model.set_rows([])
            self.update_batch_buttons()
            return
        b = self.batches[row]
        self.current_batch_id = b["id"]
        items = icloud.get_batch_items(self.catalog, b["id"])
        self.batch_item_model.set_rows(items)
        rem_bytes = sum(
            int(it["size"]) for it in items
            if it["size"] and int(it["size"]) > 0 and not icloud.is_hydrated(it["cloud_state"])
        )
        unk = sum(1 for it in items if not it["size"] or int(it["size"]) <= 0)
        free_txt = ""
        if b["root_path"] and os.path.isdir(b["root_path"]):
            try:
                free = shutil.disk_usage(b["root_path"]).free
                free_txt = f"  ·  目录所在盘剩余 {media.human_size(free)}"
                if rem_bytes > free:
                    free_txt += "（空间不足！）"
            except OSError:
                pass
        dup_n = sum(1 for it in items if it["local_status"] in ("verified", "suspected") and not icloud.is_hydrated(it["cloud_state"]))
        msg = f"{b['filter_desc'] or '手动勾选'}  ·  待取回约 {media.human_size(rem_bytes)}"
        if unk:
            msg += f"（另 {unk} 项体积未知）"
        msg += free_txt
        if dup_n:
            msg += f"  ·  含 {dup_n} 项本地可能已有副本"
        if b["root_mode"] == "manual":
            msg += "  ·  手动批次：请在 iCloud.com 下载解压后点“复查本批”"
        self.batch_notice.setText(msg)
        self.update_batch_buttons()

    def update_batch_buttons(self):
        has = self.current_batch_id is not None
        busy = self.job is not None
        for w in (self.batch_run_btn, self.batch_recheck_btn, self.batch_open_btn, self.batch_archive_btn, self.batch_del_btn):
            w.setEnabled(has and not busy)

    # ---------- Root & target actions ----------

    def on_root_changed(self):
        val = self.root_combo.currentData()
        self.current_root_id = val if val else None
        self.inv_model.set_checked(set())
        self.refresh_scope_and_cards()
        self.reload_months_filter()
        self.refresh_inventory_view()
        self.month_model.set_rows(icloud.month_summary(self.catalog, self.current_root_id) if self.current_root_id else [])

    def accept_detected(self):
        path = self.detect_accept_btn.property("path")
        if path and not self.job:
            try:
                self.current_root_id = icloud.add_root(self.catalog, path, mode="sync")
                self.reload_state()
                self.run_inventory()
            except Exception as exc:
                warn(self, exc)

    def pick_root(self, mode):
        if self.job:
            return
        title = "选择 Windows 版 iCloud 照片同步目录" if mode == "sync" else "选择从 iCloud.com 下载并解压的目录"
        folder = QFileDialog.getExistingDirectory(self, title)
        if not folder:
            return
        try:
            self.current_root_id = icloud.add_root(self.catalog, folder, mode=mode)
            self.reload_state()
            self.run_inventory()
        except Exception as exc:
            warn(self, exc)

    def remove_current_root(self):
        if not self.current_root_id or self.job:
            return
        if not confirm(self, "移除盘点记录", "仅从 iCloud 盘点列表中移除此目录，不会删除磁盘上的任何文件。", "移除"):
            return
        icloud.remove_root(self.catalog, self.current_root_id)
        self.current_root_id = None
        self.reload_state()

    def pick_archive_target(self):
        if self.job:
            return
        folder = QFileDialog.getExistingDirectory(self, "选择用于比对的归档目录", self.archive_target)
        if not folder:
            return
        self._set_archive_target(folder)

    def clear_archive_target(self):
        if not self.job:
            self._set_archive_target("")

    def _set_archive_target(self, target):
        self.archive_target = target
        self.target_edit.setText(target)
        if not target:
            icloud.reset_archive_scope(self.catalog, "")
            self.reload_state()
        elif self.roots:
            self.status_lbl.setText("正在核对归档目录…")
            self.start_task("compare", lambda ctl: icloud.compare_entries(self.catalog, None, target, control=ctl))
        else:
            self.refresh_scope_and_cards()

    # ---------- Inventory & selection ----------

    def on_cap_mode(self):
        self.cap_spin.setVisible(self.cap_box.currentData() == -1)

    def select_all_visible(self):
        self.inv_model.set_checked({r["id"] for r in self.inv_model.rows})

    def select_by_cap(self):
        mb = self.cap_box.currentData()
        if mb == -1:
            mb = self.cap_spin.value()
        max_bytes = mb * 1024 * 1024 if mb and mb > 0 else None
        res = icloud.select_by_capacity(self.inv_model.rows, max_bytes, eligible_only=True)
        self.inv_model.set_checked(set(res["chosen"]))
        msg = f"按容量勾选 {len(res['chosen']):,} 项（约 {media.human_size(res['bytes'])}）"
        if res["unknown_ids"]:
            msg += f" · 另有 {len(res['unknown_ids'])} 项体积未知未自动计入"
        if res["skipped_over"]:
            msg += f" · 跳过超限 {res['skipped_over']} 项"
        self.status_lbl.setText(msg)

    def update_selection_summary(self):
        chosen = [r for r in self.inv_model.rows if r["id"] in self.inv_model.checked]
        known_bytes = sum(int(r["size"]) for r in chosen if r["size"] and int(r["size"]) > 0)
        unk = sum(1 for r in chosen if not r["size"] or int(r["size"]) <= 0)
        txt = f"已勾选 {len(chosen):,} 项"
        if chosen:
            txt += f" · {media.human_size(known_bytes)}"
            if unk:
                txt += f"（{unk} 未知）"
        self.sel_summary.setText(txt)
        self.create_batch_btn.setEnabled(bool(chosen) and not self.job)

    def open_selected_entry(self):
        idx = self.inv_table.currentIndex()
        if idx.isValid():
            self.open_entry_row(idx.row())

    def open_entry_row(self, row):
        if 0 <= row < len(self.inv_model.rows):
            reveal_file(self.inv_model.rows[row]["path"])

    def jump_to_month(self, *_):
        idx = self.month_table.currentIndex()
        if not idx.isValid() or idx.row() >= len(self.month_model.rows):
            return
        m = self.month_model.rows[idx.row()]["month"]
        pos = self.month_box.findData(m)
        if pos >= 0:
            self.month_box.setCurrentIndex(pos)
            self.refresh_inventory_view()
            self.tabs.setCurrentIndex(0)

    def create_batch(self):
        if self.job or not self.current_root_id:
            return
        chosen = [r for r in self.inv_model.rows if r["id"] in self.inv_model.checked]
        if not chosen:
            return warn(self, "请先勾选要加入批次的项目")
        known_bytes = sum(int(r["size"]) for r in chosen if r["size"] and int(r["size"]) > 0)
        unk = sum(1 for r in chosen if not r["size"] or int(r["size"]) <= 0)
        photos = sum(1 for r in chosen if r["kind"] == "photo")
        videos = sum(1 for r in chosen if r["kind"] == "video")
        verified_n = sum(1 for r in chosen if r["local_status"] == "verified")
        suspected_n = sum(1 for r in chosen if r["local_status"] == "suspected")
        root = next((r for r in self.roots if r["id"] == self.current_root_id), None)
        free_line = ""
        if root and os.path.isdir(root["root"]):
            try:
                free = shutil.disk_usage(root["root"]).free
                free_line = f"\niCloud 目录所在盘剩余空间：{media.human_size(free)}"
                if known_bytes > free:
                    free_line += "（⚠️ 空间可能不足）"
            except OSError:
                pass
        prompt_lines = [
            f"将创建下载批次：{len(chosen):,} 项（照片 {photos:,}，视频 {videos:,}）",
            f"预计大小：{media.human_size(known_bytes)}" + (f"（另有 {unk} 项体积未知）" if unk else ""),
        ]
        if verified_n or suspected_n:
            prompt_lines.append(f"提示：其中 {verified_n} 项本地已校验相同（将自动跳过），{suspected_n} 项可能已有副本。")
        if free_line:
            prompt_lines.append(free_line.strip())
        if not confirm(self, "确认创建下载批次", "\n".join(prompt_lines), "创建批次"):
            return

        month_txt = self.month_box.currentText()
        kind_txt = self.kind_box.currentText()
        local_txt = self.local_box.currentText()
        fdesc = " · ".join((month_txt, kind_txt, local_txt))
        default_name = f"{month_txt} · {len(chosen)} 项"
        name, ok = QInputDialog.getText(self, "批次名称", "请输入批次名称：", text=default_name)
        if not ok:
            return
        try:
            bid = icloud.create_batch(
                self.catalog,
                self.current_root_id,
                [r["id"] for r in chosen],
                name=name.strip() or default_name,
                filter_desc=fdesc,
                target_archive=self.archive_target,
            )
        except Exception as exc:
            return warn(self, exc)
        self.current_batch_id = bid
        self.inv_model.set_checked(set())
        self.reload_batches()
        self.tabs.setCurrentIndex(2)
        self.status_lbl.setText("已创建下载批次，可随时开始下载或中断后继续")

    # ---------- Batch actions ----------

    def open_batch_entry(self, idx):
        if 0 <= idx.row() < len(self.batch_item_model.rows):
            reveal_file(self.batch_item_model.rows[idx.row()]["path"])

    def open_batch_folder(self):
        b = next((x for x in self.batches if x["id"] == self.current_batch_id), None)
        if not b:
            return
        idx = self.batch_table.currentIndex()
        if idx.isValid() and idx.row() < len(self.batch_item_model.rows):
            reveal_file(self.batch_item_model.rows[idx.row()]["path"])
        elif b["root_path"]:
            reveal(b["root_path"])

    def delete_current_batch(self):
        if not self.current_batch_id or self.job:
            return
        if not confirm(self, "删除批次记录", "仅移除此下载批次记录，不删除磁盘或云端上的任何文件。", "删除"):
            return
        icloud.delete_batch(self.catalog, self.current_batch_id)
        self.current_batch_id = None
        self.reload_batches()

    def archive_batch_ready(self):
        b = next((x for x in self.batches if x["id"] == self.current_batch_id), None)
        if not b or self.job:
            return
        ready_paths = icloud.ready_local_paths(self.catalog, batch_id=b["id"])
        if not ready_paths:
            return warn(self, "本批暂无已下载的本地文件。请先下载并复查。")
        if not confirm(
            self,
            "归档本批已就绪文件",
            f"本批有 {len(ready_paths):,} 个文件已确认在本地就绪。\n\n"
            "接下来会把该目录作为来源加入图库（仅索引已下载文件，自动跳过云端占位），"
            "并打开按年月复制归档的预览窗口。继续吗？",
            "继续预览",
        ):
            return
        try:
            sid = self.catalog.add_source(b["root_path"])
        except Exception as exc:
            return warn(self, exc)
        self.start_task(
            "archive_prep",
            lambda ctl: (self.catalog.scan(ctl, {sid}), sid, ready_paths),
        )

    def _open_archive_for_paths(self, ready_paths):
        ready_keys = {normalized(p) for p in ready_paths}
        items = [it for it in self.catalog.all_items() if any(normalized(f.path) in ready_keys for f in it.files)]
        if not items:
            return warn(self, "未在本地图库中找到对应已下载文件，请先刷新来源")
        dlg = ArchiveDialog(
            self, self.catalog, items, "iCloud 本批已就绪", self.archive_target,
            mode=archive.MODE_MANUAL, entry_point="icloud", full_scope=False,
        )
        dlg.exec()
        jump_bid = dlg.open_batch_requested
        if dlg.result_info:
            self.archive_target = dlg.result_info["target"]
            self.target_edit.setText(self.archive_target)
            self.pref_file.write_text(self.archive_target, encoding="utf8")
            self.libraryChanged.emit()
            self.status_lbl.setText(archive.result_summary(dlg.result_info))
            target = self.archive_target
            dlg.deleteLater()
            if jump_bid:
                self.openBatchRequested.emit(jump_bid)
                self.accept()
                return
            self.start_task("compare", lambda ctl: icloud.compare_entries(self.catalog, None, target, control=ctl))
            return
        dlg.deleteLater()

    # ---------- Background task orchestration ----------

    def set_busy(self, busy):
        for w in (
            self.new_batch_btn, self.scan_btn, self.add_sync_btn, self.add_manual_btn, self.remove_root_btn,
            self.pick_target_btn, self.clear_target_btn, self.create_batch_btn,
            self.root_combo, self.detect_accept_btn,
        ):
            w.setEnabled(not busy)
        if not busy:
            self.remove_root_btn.setEnabled(bool(self.current_root_id))
            self.scan_btn.setEnabled(bool(self.current_root_id))
            self.update_selection_summary()
        self.update_batch_buttons()
        self.pause_btn.setVisible(busy)
        self.stop_btn.setVisible(busy)
        self.progress.setVisible(busy)
        if busy:
            self.pause_btn.setText("暂停")
            self.progress.setRange(0, 0)

    def start_task(self, kind, fn):
        if self.job:
            return
        self.job_kind = kind
        self.job = Task(self, fn)
        self.job.progress.connect(self.on_progress)
        self.job.finished.connect(self.on_finished)
        self.set_busy(True)
        self.job.start()

    def run_inventory(self):
        if not self.current_root_id or self.job:
            return
        rid = self.current_root_id
        target = self.archive_target
        self.status_lbl.setText("正在盘点云端可见条目（不会下载正文）…")
        self.start_task("inventory", lambda ctl: icloud.inventory(self.catalog, ctl, {rid}, archive_target=target))

    def run_current_batch(self):
        if not self.current_batch_id or self.job:
            return
        bid = self.current_batch_id
        target = self.archive_target
        self.status_lbl.setText("正在执行下载批次…")
        self.start_task("run_batch", lambda ctl: icloud.run_batch(self.catalog, bid, ctl, archive_target=target))

    def recheck_current_batch(self):
        if not self.current_batch_id or self.job:
            return
        bid = self.current_batch_id
        target = self.archive_target
        self.status_lbl.setText("正在复查批次状态…")
        self.start_task("recheck", lambda ctl: icloud.recheck_batch(self.catalog, bid, ctl, archive_target=target))

    def on_progress(self, msg, done, total):
        self.status_lbl.setText(msg)
        progress(self.progress, done, total)

    def toggle_pause(self):
        if self.job:
            evt = self.job.control.paused
            if evt.is_set():
                evt.clear()
                self.pause_btn.setText("暂停")
            else:
                evt.set()
                self.pause_btn.setText("继续")

    def stop_job(self):
        if self.job:
            self.job.control.cancel.set()
            self.status_lbl.setText("正在安全停止…")

    def on_finished(self):
        job, self.job = self.job, None
        kind = self.job_kind
        self.job_kind = ""
        self.set_busy(False)
        error = job.error
        stopped = job.stopped
        result = job.result
        job.deleteLater()
        if error:
            warn(self, error)
            self.status_lbl.setText(f"未完成：{error}")
        elif stopped:
            self.status_lbl.setText("已停止，已完成的记录已保留")
        elif kind == "inventory":
            self.status_lbl.setText(str(result))
        elif kind == "run_batch":
            msg = (
                f"批次结果 · 已下载 {result['downloaded'] + result['pinned']}  ·  "
                f"已提交客户端 {result['requested']}  ·  待手动 {result['manual']}  ·  "
                f"跳过已完成 {result['skipped']}  ·  失败 {result['failed']}"
            )
            if result["canceled"]:
                msg = "已中断 · " + msg
            if result["first_error"]:
                msg += f"  ·  {result['first_error']}"
            self.status_lbl.setText(msg)
        elif kind == "recheck":
            self.status_lbl.setText(
                f"复查完成 · 本地已就绪 {result['ready']}（本次新增 {result['newly_hydrated']}）  ·  "
                f"仅云端 {result['cloud_only']}  ·  下载中 {result['downloading']}  ·  可归档 {result['archivable']}"
            )
        elif kind == "compare":
            self.status_lbl.setText(
                f"比对完成 · 已校验 {result['verified']}  ·  可能已有 {result['suspected']}  ·  "
                f"未找到 {result['missing']}  ·  离线待定 {result['offline']}"
            )
        elif kind == "archive_prep":
            _, _, ready_paths = result
            self.libraryChanged.emit()
            self._open_archive_for_paths(ready_paths)
            return
        self.reload_state()

    def reject(self):
        if self.job:
            self.stop_job()
            return
        super().reject()

    def closeEvent(self, event):
        if self.job:
            self.stop_job()
            event.ignore()
        else:
            super().closeEvent(event)
