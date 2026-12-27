"""Temporary LAN wireless import dialog with offline QR code and live transfer log."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QAbstractTableModel, QModelIndex, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QFrame, QHeaderView, QLabel, QLineEdit,
    QProgressBar, QSizePolicy, QTableView, QAbstractItemView, QWidget,
)

from . import archive, media, smb, style, transfer
from .dialogs import ArchiveDialog, Task, confirm, reveal, warn
from .library import normalized
from .settings import ToggleCheck
from .style import FilterBox, button, icon, label, layout, panel


class _ChoiceCard(QFrame):
    clicked = Signal(str)

    def __init__(self, key: str, glyph: str, title: str, tags: str, desc: str):
        super().__init__()
        self.key = key
        self.hovered = False
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumSize(296, 186)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.MinimumExpanding)
        self.glyph = glyph

        col = layout(self, True, 8, (18, 16, 18, 16))
        self.icon_lbl = style.glyph_tile(glyph, 44)
        col.addWidget(self.icon_lbl)
        col.addSpacing(6)
        col.addWidget(label(title, "heading"))
        desc_lbl = label(desc, "muted", True)
        desc_lbl.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        desc_lbl.setMinimumHeight(68)
        col.addWidget(desc_lbl, 1)
        action = button("开始扫码   ›" if key == "lan" else "设置共享   ›",
                        lambda: self.clicked.emit(key), role="flat", tip=tags)
        col.addWidget(action, 0, Qt.AlignLeft)
        self.refresh_theme()

    def refresh_theme(self):
        t = style.palette()
        border = t["accent"] if self.hovered or self.key == "lan" else t["border"]
        bg = t["hover"] if self.hovered else t["surface"]
        self.setStyleSheet(
            f"_ChoiceCard {{background:{bg}; border:{'1.5' if self.hovered else '1'}px solid {border}; border-radius:12px}}"
        )
        bg = t["accent" if self.key == "lan" else "hover"]
        self.icon_lbl.setStyleSheet(f"background:{bg};border-radius:10px")
        fg = "#ffffff" if self.key == "lan" else t["accent_text"]
        self.icon_lbl.setPixmap(icon(self.glyph, fg).pixmap(24, 24))

    def enterEvent(self, event):
        self.hovered = True
        self.refresh_theme()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.hovered = False
        self.refresh_theme()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self.key)
        super().mouseReleaseEvent(event)


class TransferChoiceDialog(QDialog):
    def __init__(self, parent, catalog):
        super().__init__(parent)
        self.catalog = catalog
        self.choice = ""
        leftover = smb.load_session(catalog.folder)
        self.setWindowTitle("选择手机传图方式")
        self.resize(800, 524 if leftover is not None else 460)
        self.setMinimumSize(640, 390 if leftover is not None else 320)

        col = layout(self, True, 13, (22, 20, 22, 18))
        col.addWidget(label("选择手机传图方式", "title"))
        col.addWidget(label("手机和电脑需连接同一可信局域网。", "muted", True))

        if leftover is not None:
            bar, brow = panel("", False, 8)
            brow.addWidget(label(f"检测到上次未关闭的临时 SMB 共享（{leftover.share_name}），建议立即清理。", "note", True), 1)
            brow.addWidget(button("立即清理", lambda: self._pick("smb"), "check", "primary"))
            col.addWidget(bar)

        row = layout(space=14)
        self.lan_card = _ChoiceCard(
            "lan", "qr", "扫码传图",
            "免管理员 · 关窗即停 · 免装 App",
            "手机相机扫码打开上传页，或搭配「快捷指令」直传。普通照片/视频最快；关窗或闲置 15 分钟自动断开。",
        )
        self.smb_card = _ChoiceCard(
            "smb", "folder", "SMB 共享传图",
            "需 UAC · 一步导原片 · 结束清理",
            "临时共享接收目录，iPhone「文件 → 连接服务器」一步导出未修改的原片（完整实况 .HEIC + .MOV），结束时一键撤销。",
        )
        for card in (self.lan_card, self.smb_card):
            card.clicked.connect(self._pick)
            row.addWidget(card)
        col.addLayout(row, 1)
        col.addWidget(label("接收完成后可将文件加入图库，或继续按年月归档。", "hint", True))
        col.addWidget(style.line())

        foot = layout()
        foot.addStretch()
        foot.addWidget(button("取消", self.reject))
        col.addLayout(foot)

    def _pick(self, key: str):
        self.choice = key
        self.accept()

    def refresh_theme(self):
        self.lan_card.refresh_theme()
        self.smb_card.refresh_theme()
        style.refresh_icons(self)


def render_qr_pixmap(url: str, size: int = 184, dpr: float = 1.0) -> QPixmap:
    png = transfer.qr_png_bytes(url, dark="#142e51", light="#ffffff", scale=8)
    img = QImage.fromData(png, "PNG")
    px = max(1, round(size * dpr))
    pix = QPixmap.fromImage(img.scaled(px, px, Qt.KeepAspectRatio, Qt.FastTransformation))
    pix.setDevicePixelRatio(dpr)
    return pix


class TransferModel(QAbstractTableModel):
    HEADERS = ("文件名", "大小", "状态", "说明")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = list(reversed(rows))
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
            return "\n".join(filter(None, (
                f"原文件名：{r.filename}",
                f"保存路径：{r.path}" if r.path else "",
                f"大小：{media.human_size(r.size)}",
                f"状态：{r.detail}",
                f"时间：{r.timestamp}",
            )))
        if role == Qt.ForegroundRole and col == 2:
            t = style.palette()
            if r.status == "received":
                return QColor(t["accent_text"])
            if r.status == "duplicate":
                return QColor(t["note_fg"])
            return QColor("#c04848" if not t["dark"] else "#ff9a9a")
        if role != Qt.DisplayRole:
            return None
        if col == 0:
            return r.saved_name or r.filename
        if col == 1:
            return media.human_size(r.size)
        if col == 2:
            return {"received": "已接收", "duplicate": "已跳过", "failed": "失败"}.get(r.status, r.status)
        return r.detail


class TransferDialog(QDialog):
    libraryChanged = Signal()
    openBatchRequested = Signal(str)
    _refreshSignal = Signal()
    _timeoutSignal = Signal()

    def __init__(self, parent, catalog, *, auto_start: bool = False):
        super().__init__(parent)
        self.catalog = catalog
        self.session: transfer.TransferSession | None = None
        self.job: Task | None = None
        self.pref_file = catalog.folder / "last-receive.txt"
        last_dir = self.pref_file.read_text(encoding="utf8").strip() if self.pref_file.exists() else ""
        if last_dir and not Path(last_dir).is_dir():
            last_dir = ""
        self.receive_dir = last_dir
        self._last_received_paths: list[str] = []
        self._last_receive_dir = last_dir

        self.setWindowTitle("手机传图（局域网无线导入）")
        self.resize(940, 672)
        self.setMinimumSize(780, 520)

        self._refreshSignal.connect(self._update_stats)
        self._timeoutSignal.connect(self._on_idle_timeout)

        root = layout(self, True, 11, (22, 18, 22, 16))

        # Header
        head = layout()
        head.addWidget(label("手机传图", "title"))
        self.state_lbl = label("未启动 · 关闭窗口即停止", "muted")
        head.addStretch()
        head.addWidget(self.state_lbl)
        self.next_mode = None
        self.toggle_btn = button("开始接收", self.toggle_session, "phone", "primary")
        root.addLayout(head)
        root.addLayout(style.transfer_tabs(self, "lan"))

        # Folder card
        fcard, fbox = panel("settingsCard", True, 6, (14, 10, 14, 10))
        frow = layout(space=8)
        frow.addWidget(label("接收目录：", "muted"))
        self.dir_edit = QLineEdit(self.receive_dir)
        self.dir_edit.setReadOnly(True)
        self.dir_edit.setPlaceholderText("请选择用于保存手机照片的独立本地文件夹")
        frow.addWidget(self.dir_edit, 1)
        self.pick_btn = button("选择目录", self.pick_dir, "folder")
        self.open_dir_btn = button("打开目录", lambda: reveal(self.dir_edit.text()), "", "flat")
        self.open_dir_btn.setEnabled(bool(self.receive_dir))
        frow.addWidget(self.pick_btn)
        frow.addWidget(self.open_dir_btn)
        fbox.addLayout(frow)
        fbox.addWidget(label(
            "无需开启 Windows 共享或输入电脑密码。首次启动若防火墙弹窗，请仅勾选“专用网络”。关窗、点击结束或闲置 15 分钟后自动关闭服务并作废链接。",
            "tiny", True,
        ))


        # Body split
        body = layout(space=14)
        # Left QR panel
        qr_card, qbox = panel("settingsCard", True, 9, (16, 14, 16, 14))
        qr_card.setFixedWidth(296)
        self.qr_label = QLabel("选择接收目录并点击\n“开始接收”生成二维码")
        self.qr_label.setAlignment(Qt.AlignCenter)
        self.qr_label.setFixedSize(196, 196)
        self.qr_label.setWordWrap(True)
        self.qr_label.setObjectName("muted")
        self._style_qr_frame()
        qbox.addWidget(self.qr_label, 0, Qt.AlignCenter)
        qbox.addWidget(label("用手机相机扫码", "heading"), 0, Qt.AlignCenter)
        qbox.addSpacing(8)

        ip_row = layout(space=6)
        ip_row.addWidget(label("网卡：", "tiny"))
        self.ip_box = FilterBox()
        for ip in transfer.list_lan_ips() or ["127.0.0.1"]:
            self.ip_box.addItem(ip, ip)
        self.ip_box.activated.connect(lambda *_: self._refresh_qr())
        ip_row.addWidget(self.ip_box, 1)
        qbox.addLayout(ip_row)

        url_row = layout(space=6)
        self.url_edit = QLineEdit()
        self.url_edit.setReadOnly(True)
        self.url_edit.setPlaceholderText("启动后生成一次性局域网地址")
        self.copy_url_btn = button("复制", lambda: self._copy_text(self.url_edit.text(), "已复制扫码地址"), "", "flat")
        self.copy_url_btn.setEnabled(False)
        url_row.addWidget(self.url_edit, 1)
        url_row.addWidget(self.copy_url_btn)
        qbox.addLayout(url_row)

        self.pair_check = ToggleCheck("启用 6 位配对码（防同 Wi-Fi 误传）")
        self.pair_check.toggled.connect(self._on_pair_toggled)
        qbox.addWidget(self.pair_check)
        self.pair_code_lbl = label("", "heading")
        self.pair_code_lbl.setAlignment(Qt.AlignCenter)
        self.pair_code_lbl.hide()
        qbox.addWidget(self.pair_code_lbl)

        self.copy_api_btn = button("复制快捷指令上传地址", self._copy_api_url, "link")
        self.copy_api_btn.setEnabled(False)
        self.copy_api_btn.setToolTip("在 iPhone「快捷指令」中用 PUT/POST 发送原文件到该接口（无需先存「文件」）")
        qbox.addWidget(self.copy_api_btn)
        qbox.addStretch()
        body.addWidget(qr_card)

        # Right live records panel
        right = layout(vertical=True, space=9)
        right.addWidget(fcard)
        right.addWidget(label("最近接收", "heading"))
        scard, srow = panel("toolbar", False, 14, (14, 9, 14, 9))
        self.stat_recv = label("已接收 0", "accent")
        self.stat_dup = label("跳过重复 0", "muted")
        self.stat_fail = label("失败 0", "muted")
        self.stat_bytes = label("0 B", "tiny")
        srow.addWidget(self.stat_recv)
        srow.addWidget(self.stat_dup)
        srow.addWidget(self.stat_fail)
        srow.addStretch()
        srow.addWidget(self.stat_bytes)
        right.addWidget(scard)

        self.model = TransferModel(self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(29)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setTextElideMode(Qt.ElideMiddle)
        style.table_style(self.table, 44)
        self.table.doubleClicked.connect(self._reveal_row)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.setColumnWidth(1, 86)
        self.table.setColumnWidth(2, 90)
        self.table.setItemDelegateForColumn(2, style.StatusBadge(self.table, {
            "已接收": "ok", "已跳过": "warn", "失败": "danger"
        }))
        right.addWidget(self.table, 1)

        right.addWidget(label(
            "保留完整实况请先在 iPhone「照片」中导出未修改的原片到「文件」，再从网页选择文件上传。直接从照片图库上传可能丢失短片。",
            "tiny", True,
        ))
        body.addLayout(right, 1)
        root.addLayout(body, 1)
        root.addWidget(label("手机和电脑需连接同一可信局域网。完成传图后，请停止接收。", "hint", True))

        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.hide()
        root.addWidget(self.progress)

        # Footer
        foot = layout(space=8)
        self.status_lbl = label("等待启动接收服务", "tiny")
        self.status_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.status_lbl.setWordWrap(True)
        foot.addWidget(button("返回", lambda: self.switch_mode("choose"), "back", "flat"))
        foot.addWidget(self.status_lbl, 1)
        self.import_btn = button("加入图库", self.import_received, "plus", "primary")
        self.archive_btn = button("按年月归档", self.archive_received, "archive")
        self.import_btn.setEnabled(False)
        self.archive_btn.setEnabled(False)
        foot.addWidget(self.toggle_btn)
        foot.addWidget(self.archive_btn)
        foot.addWidget(self.import_btn)
        root.addLayout(foot)

        if auto_start and self.receive_dir:
            QTimer.singleShot(0, self.start_session)

    def _style_qr_frame(self):
        t = style.palette()
        self.qr_label.setStyleSheet(
            f"background:#ffffff; border:1px solid {t['border']}; border-radius:10px; color:#506989;"
        )

    def refresh_theme(self):
        self._style_qr_frame()
        style.refresh_icons(self)
        self.model.layoutChanged.emit()
        self._refresh_qr()

    def _copy_text(self, text: str, ok_msg: str):
        if not text:
            return
        QApplication.clipboard().setText(text)
        self.status_lbl.setText(ok_msg)

    def _copy_api_url(self):
        if self.session and not self.session.stopped:
            self._copy_text(self.session.upload_url, "已复制快捷指令上传接口（PUT/POST）")

    def _reveal_row(self, idx):
        if 0 <= idx.row() < len(self.model.rows):
            p = self.model.rows[idx.row()].path
            if p and Path(p).exists():
                reveal(Path(p).parent)

    def _on_pair_toggled(self):
        if self.session and not self.session.stopped:
            self.stop_session("已切换配对码选项，请重新开始接收")

    def pick_dir(self):
        if self.session and not self.session.stopped:
            return warn(self, "请先结束当前接收，再更换接收目录")
        folder = QFileDialog.getExistingDirectory(self, "选择手机照片接收文件夹", self.receive_dir)
        if not folder:
            return
        try:
            dest = transfer.safe_receive_dir(self.catalog, folder)
        except Exception as exc:
            return warn(self, exc)
        self.receive_dir = str(dest)
        self._last_receive_dir = self.receive_dir
        self.dir_edit.setText(self.receive_dir)
        self.open_dir_btn.setEnabled(True)
        try:
            self.pref_file.write_text(self.receive_dir, encoding="utf8")
        except OSError:
            pass
        self.start_session()

    def toggle_session(self):
        if self.session and not self.session.stopped:
            self.stop_session("已结束接收，链接已失效")
        else:
            self.start_session()

    def start_session(self):
        if self.session and not self.session.stopped:
            return
        if not self.receive_dir:
            self.pick_dir()
            return
        try:
            ip = self.ip_box.currentData() or None
            sess = transfer.TransferSession(
                self.catalog,
                self.receive_dir,
                display_ip=ip,
                require_pairing=self.pair_check.isChecked(),
                on_event=self._refreshSignal.emit,
                on_timeout=self._timeoutSignal.emit,
            )
            sess.start()
        except Exception as exc:
            return warn(self, f"无法启动临时接收服务：{exc}")
        self.session = sess
        self._last_received_paths = []
        self._last_receive_dir = str(sess.receive_dir)
        self.model.set_rows([])
        self.state_lbl.setText("●  正在接收")
        self.state_lbl.setObjectName("success")
        self.state_lbl.style().polish(self.state_lbl)
        self.toggle_btn.setText("结束接收")
        self.toggle_btn.setProperty("role", "")
        self.toggle_btn.setObjectName("")
        self.toggle_btn.style().unpolish(self.toggle_btn)
        self.toggle_btn.style().polish(self.toggle_btn)
        style.refresh_icons(self)
        self.pick_btn.setEnabled(False)
        self.copy_url_btn.setEnabled(True)
        self.copy_api_btn.setEnabled(True)
        if sess.require_pairing:
            spaced = " ".join(sess.pairing_code)
            self.pair_code_lbl.setText(f"配对码：{spaced}")
            self.pair_code_lbl.show()
        else:
            self.pair_code_lbl.hide()
        self._refresh_qr()
        self._update_stats()
        if not sess.lan_ips:
            self.status_lbl.setText("未检测到局域网 IPv4，请确认电脑已连接 Wi-Fi 或网线")
        else:
            self.status_lbl.setText("服务已启动，请用手机相机扫描左侧二维码")

    def stop_session(self, message: str = "接收服务已停止"):
        sess, self.session = self.session, None
        if sess is not None:
            self._last_received_paths = sess.received_paths
            sess.stop()
        self.state_lbl.setText("已停止 · 无后台监听")
        self.state_lbl.setObjectName("muted")
        self.state_lbl.style().polish(self.state_lbl)
        self.toggle_btn.setText("开始接收")
        self.toggle_btn.setProperty("role", "primary")
        self.toggle_btn.setObjectName("primary")
        self.toggle_btn.style().unpolish(self.toggle_btn)
        self.toggle_btn.style().polish(self.toggle_btn)
        style.refresh_icons(self)
        self.pick_btn.setEnabled(True)
        self.copy_url_btn.setEnabled(False)
        self.copy_api_btn.setEnabled(False)
        self.url_edit.clear()
        self.pair_code_lbl.hide()
        self.qr_label.setPixmap(QPixmap())
        self.qr_label.setText("已停止接收\n点击“开始接收”重新生成")
        self.status_lbl.setText(message)
        self._update_action_buttons()

    def _on_idle_timeout(self):
        self.stop_session("闲置超过 15 分钟，已自动关闭接收服务并作废链接")

    def _refresh_qr(self):
        if not self.session or self.session.stopped:
            return
        ip = self.ip_box.currentData()
        if ip:
            self.session.set_display_ip(ip)
        url = self.session.base_url
        self.url_edit.setText(url)
        self.url_edit.setCursorPosition(0)
        self.url_edit.setToolTip(url)
        dpr = self.devicePixelRatioF() or 1.0
        self.qr_label.setPixmap(render_qr_pixmap(url, 188, dpr))

    def _update_stats(self):
        if not self.session:
            return
        st = self.session.snapshot()
        self._last_received_paths = self.session.received_paths
        self.stat_recv.setText(f"已接收 {st.received:,}")
        self.stat_dup.setText(f"跳过重复 {st.duplicate:,}")
        self.stat_fail.setText(f"失败 {st.failed:,}")
        self.stat_bytes.setText(media.human_size(st.bytes_received))
        self.model.set_rows(st.records)
        if st.active:
            self.status_lbl.setText(f"正在接收 {st.active} 个文件…")
        elif st.received or st.duplicate or st.failed:
            self.status_lbl.setText(f"已接收 {st.received} · 跳过重复 {st.duplicate} · 失败 {st.failed}")
        self._update_action_buttons()

    def _update_action_buttons(self):
        has_new = bool(self._last_received_paths) and self.job is None
        self.import_btn.setEnabled(has_new)
        self.archive_btn.setEnabled(has_new)

    def _ensure_source_and_scan(self, then_archive: bool):
        if self.job or not self._last_receive_dir:
            return
        try:
            sid = self.catalog.add_source(self._last_receive_dir)
        except Exception as exc:
            return warn(self, exc)
        self._pending_archive = then_archive
        self.progress.setRange(0, 0)
        self.progress.show()
        self.import_btn.setEnabled(False)
        self.archive_btn.setEnabled(False)
        self.status_lbl.setText("正在扫描接收目录并识别实况配对…")
        self.job = Task(self, lambda ctl: self.catalog.scan(ctl, {sid}))
        self.job.finished.connect(self._scan_done)
        self.job.start()

    def _scan_done(self):
        job, self.job = self.job, None
        self.progress.hide()
        err = job.error
        summary = job.result
        job.deleteLater()
        self._update_action_buttons()
        if err:
            return warn(self, err)
        self.libraryChanged.emit()
        self.status_lbl.setText(summary or "已完成扫描")
        if self._pending_archive:
            self._pending_archive = False
            keys = {normalized(p) for p in self._last_received_paths}
            items = [it for it in self.catalog.all_items() if any(normalized(f.path) in keys for f in it.files)]
            if not items:
                return warn(self, "未在图库中找到本次接收的文件")
            pref = self.catalog.folder / "last-target.txt"
            last_target = pref.read_text(encoding="utf8").strip() if pref.exists() else ""
            dlg = ArchiveDialog(
                self, self.catalog, items, "本次手机传图", last_target,
                mode=archive.MODE_MANUAL, entry_point="transfer_lan", full_scope=False,
            )
            dlg.exec()
            jump_bid = dlg.open_batch_requested
            if dlg.result_info:
                pref.write_text(dlg.result_info["target"], encoding="utf8")
                self.libraryChanged.emit()
                self.status_lbl.setText(archive.result_summary(dlg.result_info))
            dlg.deleteLater()
            if jump_bid:
                self.openBatchRequested.emit(jump_bid)
                self.accept()

    def import_received(self):
        self._ensure_source_and_scan(False)

    def archive_received(self):
        self._ensure_source_and_scan(True)

    def _confirm_close(self) -> bool:
        if self.job:
            self.job.control.cancel.set()
            self.status_lbl.setText("正在安全结束扫描…")
            return False
        if self.session and self.session.snapshot().active:
            if not confirm(self, "仍有文件在传输中", "关闭窗口会立刻停止接收服务并中断当前上传，确认关闭吗？", "停止并关闭"):
                return False
        self.stop_session()
        return True

    def switch_mode(self, mode):
        if self.job:
            self.status_lbl.setText("请等待当前操作完成后再切换。")
            return
        if self._confirm_close():
            self.next_mode = mode
            super().reject()

    def reject(self):
        if self._confirm_close():
            super().reject()

    def closeEvent(self, event):
        if self._confirm_close():
            event.accept()
        else:
            event.ignore()
