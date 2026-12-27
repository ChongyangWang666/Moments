"""Temporary Windows SMB share dialog for one-step iPhone original & Live Photo export."""
from __future__ import annotations

from pathlib import Path
import time

from PySide6.QtCore import Qt, QAbstractTableModel, QModelIndex, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QFileDialog, QHeaderView,
    QWidget, QLineEdit, QMessageBox, QProgressBar, QRadioButton, QSizePolicy, QTableView,
)

from . import archive, media, smb, style, transfer
from .dialogs import ArchiveDialog, Task, reveal, warn
from .library import normalized
from .style import FilterBox, button, label, layout, panel


class SmbIncomingModel(QAbstractTableModel):
    HEADERS = ("文件名", "大小", "状态")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[smb.IncomingFile] = []

    def set_rows(self, rows: list[smb.IncomingFile]):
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
            return r.path
        if role == Qt.ForegroundRole and col == 2:
            t = style.palette()
            return QColor(t["accent_text"] if r.status == "ready" else t["note_fg"])
        if role != Qt.DisplayRole:
            return None
        if col == 0:
            return r.name
        if col == 1:
            return media.human_size(r.size)
        return "已就绪" if r.status == "ready" else "写入中…"


class SmbTransferDialog(QDialog):
    libraryChanged = Signal()
    openBatchRequested = Signal(str)

    def __init__(self, parent, catalog, *, network_fn=None, runner=None):
        super().__init__(parent)
        self.catalog = catalog
        self._network_fn = network_fn
        self._runner = runner
        self.job: Task | None = None
        self.job_kind = ""
        self.state: smb.SmbState | None = smb.load_session(catalog.folder)
        self.temp_password = ""
        self.watcher: smb.DirectoryWatcher | None = None
        self.ready_paths: list[str] = []
        self._reminded = False
        self._close_after_stop = False
        self._pending_archive = False

        self.pref_file = catalog.folder / "last-receive.txt"
        last_dir = self.pref_file.read_text(encoding="utf8").strip() if self.pref_file.exists() else ""
        if self.state and self.state.path and Path(self.state.path).is_dir():
            last_dir = self.state.path
        elif last_dir and not Path(last_dir).is_dir():
            last_dir = ""
        self.receive_dir = last_dir
        self._net_cat = "Unknown"
        self._net_label = "检测中…"

        self.setWindowTitle("SMB 共享传图")
        self.resize(980, 724)
        self.setMinimumSize(880, 650)

        root = layout(self, True, 10, (22, 18, 22, 16))

        # Header
        head = layout()
        head.addWidget(label("手机传图", "title"))
        self.state_lbl = label("", "muted")
        head.addStretch()
        head.addWidget(self.state_lbl)
        self.next_mode = None
        self.toggle_btn = button("开启临时共享", self.toggle_share, "source", "primary")
        root.addLayout(head)
        root.addLayout(style.transfer_tabs(self, "smb"))

        # Leftover warning bar
        self.leftover_bar, lrow = panel("", False, 8)
        self.leftover_lbl = label("", "note", True)
        self.leftover_clean_btn = button("一键关闭并清理", self.stop_share, "check", "primary")
        lrow.addWidget(self.leftover_lbl, 1)
        lrow.addWidget(self.leftover_clean_btn)
        self.leftover_bar.hide()
        root.addWidget(self.leftover_bar)

        # Folder & network card
        fcard, fbox = panel("settingsCard", True, 7, (14, 10, 14, 10))
        frow = layout(space=8)
        fbox.addWidget(label("共享设置", "heading"))
        fbox.addSpacing(10)
        fbox.addWidget(label("共享文件夹", "muted"))
        self.dir_edit = QLineEdit(self.receive_dir)
        self.dir_edit.setReadOnly(True)
        self.dir_edit.setPlaceholderText("请选择用于接收 iPhone 原片的独立本地文件夹")
        frow.addWidget(self.dir_edit, 1)
        self.pick_btn = button("选择目录", self.pick_dir, "folder")
        self.open_dir_btn = button("打开目录", lambda: reveal(self.dir_edit.text()), "", "flat")
        self.open_dir_btn.setEnabled(bool(self.receive_dir))
        frow.addWidget(self.pick_btn)
        frow.addWidget(self.open_dir_btn)
        fbox.addLayout(frow)

        erow = layout(space=12)
        self.net_lbl = label("", "tiny")
        erow.addWidget(self.net_lbl)
        self.recheck_net_btn = button("重新检测", self.refresh_network, "refresh", "flat")
        erow.addWidget(self.recheck_net_btn)
        erow.addStretch()
        self.temp_user_radio = QRadioButton("创建本次临时账号（推荐）")
        self.cur_user_radio = QRadioButton("使用当前 Windows 账号")
        self.temp_user_radio.setChecked(True)
        fbox.addSpacing(14)
        fbox.addWidget(label("连接身份", "heading"))
        fbox.addWidget(self.temp_user_radio)
        fbox.addWidget(self.cur_user_radio)
        fbox.addSpacing(14)
        fbox.addWidget(style.line())
        fbox.addLayout(erow)
        fbox.addWidget(label("仅用于本次传输", "heading"))
        fbox.addWidget(label("开始共享会请求 Windows 管理员权限。传输结束后，请关闭共享并清理临时账号。", "muted", True))
        fbox.addStretch()
        body = layout(space=14)
        self.config = fcard
        body.addWidget(fcard, 1)

        # Left guide card
        guide_card, gbox = panel("settingsCard", True, 5, (15, 10, 15, 10))
        guide_card.setFixedWidth(374)
        gbox.addWidget(label("手机连接信息", "heading"))

        ip_row = layout(space=6)
        ip_row.addWidget(label("网卡：", "tiny"))
        self.ip_box = FilterBox()
        for ip in transfer.list_lan_ips() or ["127.0.0.1"]:
            self.ip_box.addItem(ip, ip)
        if self.state and self.state.ip:
            idx = self.ip_box.findData(self.state.ip)
            if idx >= 0:
                self.ip_box.setCurrentIndex(idx)
        self.ip_box.activated.connect(lambda *_: self._refresh_conn_fields())
        ip_row.addWidget(self.ip_box, 1)
        gbox.addLayout(ip_row)

        gbox.addWidget(label("服务器地址（不带共享名，防 iOS 报错）：", "tiny"))
        self.addr_edit, self.copy_addr_btn = self._copy_row(gbox, "已复制服务器地址")
        self.share_dir_lbl = label("进入共享目录：开启后显示", "accent")
        gbox.addWidget(self.share_dir_lbl)
        gbox.addWidget(label("用户名：", "tiny"))
        self.user_edit, self.copy_user_btn = self._copy_row(gbox, "已复制用户名")
        gbox.addWidget(label("密码：", "tiny"))
        prow = layout(space=5)
        self.pass_edit = QLineEdit()
        self.pass_edit.setReadOnly(True)
        self.pass_edit.setEchoMode(QLineEdit.Password)
        self.pass_edit.setPlaceholderText("开启后显示")
        self.reveal_pass_btn = button("显示", self._toggle_pass, "", "flat")
        self.copy_pass_btn = button("复制", lambda: self._copy(self.pass_edit.text(), "已复制密码"), "", "flat")
        prow.addWidget(self.pass_edit, 1)
        prow.addWidget(self.reveal_pass_btn)
        prow.addWidget(self.copy_pass_btn)
        gbox.addLayout(prow)

        steps = label(
            "连接步骤：\n"
            "1. 打开 iPhone「文件」→ 右上角“…”→“连接服务器”。\n"
            "2. 仅填 smb://IP，选“注册用户”并填账号密码。\n"
            "3. 连上后打开上方共享目录，再导出照片原片。\n"
            "4. 传完后回到此处点击“关闭并清理共享”。",
            "tiny", True,
        )
        steps.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        steps.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        steps.setMinimumHeight(94)
        gbox.addSpacing(2)
        gbox.addWidget(steps)
        gbox.addStretch()
        self.connection = guide_card
        body.addWidget(guide_card)
        self.instructions, guide = panel("card", True, 14, (20, 18, 20, 18))
        guide.addWidget(label("如何传图", "heading"))
        for number, (title, text) in enumerate((
            ("开始临时共享", "检查接收文件夹和账号，确认后允许系统授权。"),
            ("在 iPhone 上连接", "打开「文件」→ 浏览 → … → 连接服务器，按提示输入共享地址和账号。"),
            ("复制原片，结束共享", "将原片保存到共享目录。传输完成后，在电脑上关闭共享。"),
        ), 1):
            step = layout(space=12)
            step.addWidget(label(f"  {number}  ", "accent"), 0, Qt.AlignTop)
            info = layout(vertical=True)
            info.addWidget(label(title, "heading"))
            info.addWidget(label(text, "muted", True))
            step.addLayout(info, 1)
            guide.addLayout(step)
            if number < 3:
                guide.addWidget(style.line())
        guide.addStretch()
        body.addWidget(self.instructions, 1)

        # Right incoming monitor
        right = layout(vertical=True, space=9)
        scard, srow = panel("toolbar", False, 14, (14, 9, 14, 9))
        self.stat_ready = label("已就绪 0", "accent")
        self.stat_live = label("实况 0 组", "muted")
        self.stat_writing = label("写入中 0", "muted")
        self.stat_bytes = label("0 B", "tiny")
        srow.addWidget(self.stat_ready)
        srow.addWidget(self.stat_live)
        srow.addWidget(self.stat_writing)
        srow.addStretch()
        srow.addWidget(self.stat_bytes)
        right.addWidget(scard)

        self.model = SmbIncomingModel(self)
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
        self.table.setColumnWidth(1, 90)
        self.table.setColumnWidth(2, 82)
        right.addWidget(self.table, 1)

        right.addWidget(label(
            "安全提示：主程序保持普通权限，仅开启与关闭共享时各弹出一次 UAC。临时账号仅对该接收目录有写入权限，关闭时自动删除；若当前网络为“公用网络”，会阻止自动开放防火墙。",
            "tiny", True,
        ))
        self.monitor = QWidget()
        self.monitor.setLayout(right)
        body.addWidget(self.monitor, 1)
        root.addLayout(body, 1)
        root.addWidget(label("仅建议在可信的专用网络共享。关闭共享后，已接收的文件保留在电脑上。", "hint", True))

        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.hide()
        root.addWidget(self.progress)

        # Footer
        foot = layout(space=8)
        self.status_lbl = label("", "tiny")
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

        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(2500)
        self.poll_timer.timeout.connect(self._poll_dir)

        self.refresh_network()
        self._style_radios()
        self._apply_state(is_leftover=(self.state is not None))
        if self.state and self.state.path and Path(self.state.path).is_dir():
            self.watcher = smb.DirectoryWatcher(self.state.path)
            self.poll_timer.start()

    def _copy_row(self, parent_layout, ok_msg):
        row = layout(space=5)
        edit = QLineEdit()
        edit.setReadOnly(True)
        edit.setPlaceholderText("开启后显示")
        btn = button("复制", lambda: self._copy(edit.text(), ok_msg), "", "flat")
        row.addWidget(edit, 1)
        row.addWidget(btn)
        parent_layout.addLayout(row)
        return edit, btn

    def _copy(self, text: str, ok_msg: str):
        if not text:
            return
        QApplication.clipboard().setText(text)
        self.status_lbl.setText(ok_msg)

    def _toggle_pass(self):
        hidden = self.pass_edit.echoMode() == QLineEdit.Password
        self.pass_edit.setEchoMode(QLineEdit.Normal if hidden else QLineEdit.Password)
        self.reveal_pass_btn.setText("隐藏" if hidden else "显示")

    def _reveal_row(self, idx):
        if 0 <= idx.row() < len(self.model.rows):
            p = Path(self.model.rows[idx.row()].path)
            if p.parent.exists():
                reveal(p.parent)

    def _style_radios(self):
        t = style.palette()
        css = (
            f"QRadioButton::indicator {{width:13px; height:13px; border-radius:8px; "
            f"border:1.5px solid {t['border_strong']}; background:{t['surface']}}}"
            f"QRadioButton::indicator:checked {{width:8px; height:8px; border-radius:8px; "
            f"border:4px solid {t['accent']}; background:#ffffff}}"
        )
        self.temp_user_radio.setStyleSheet(css)
        self.cur_user_radio.setStyleSheet(css)

    def refresh_theme(self):
        self._style_radios()
        style.refresh_icons(self)
        self.model.layoutChanged.emit()
        self._refresh_net_label()

    def _refresh_net_label(self):
        t = style.palette()
        if self._net_cat in ("Private", "DomainAuthenticated"):
            color = t["accent_text"]
        elif self._net_cat == "Public":
            color = "#c04848" if not t["dark"] else "#ff9a9a"
        else:
            color = t["note_fg"]
        self.net_lbl.setText(f"当前网络：{self._net_label}")
        self.net_lbl.setStyleSheet(f"color:{color}; font-size:13px;")

    def refresh_network(self):
        self._net_cat, self._net_label = smb.detect_network_profile(runner=self._network_fn)
        self._refresh_net_label()
        if self._net_cat == "Public" and self.state is None:
            self.status_lbl.setText("当前为公用网络，请先在 Windows 设置中切为“专用网络”后再开启 SMB 共享")

    def _refresh_conn_fields(self):
        if not self.state:
            self.addr_edit.clear()
            self.share_dir_lbl.setText("进入共享目录：开启后显示")
            self.user_edit.clear()
            self.pass_edit.clear()
            for b in (self.copy_addr_btn, self.copy_user_btn, self.copy_pass_btn, self.reveal_pass_btn):
                b.setEnabled(False)
            return
        ip = self.ip_box.currentData() or self.state.ip or "127.0.0.1"
        addr = f"smb://{ip}"
        self.addr_edit.setText(addr)
        self.addr_edit.setCursorPosition(0)
        self.addr_edit.setToolTip(f"{addr}/{self.state.share_name}")
        self.share_dir_lbl.setText(f"连上后打开目录：{self.state.share_name}")
        self.user_edit.setText(self.state.username)
        self.user_edit.setCursorPosition(0)
        if self.state.created_user:
            self.pass_edit.setText(self.temp_password)
            self.pass_edit.setPlaceholderText("上次残留会话无法找回密码，建议清理后重开" if not self.temp_password else "")
            self.copy_pass_btn.setEnabled(bool(self.temp_password))
            self.reveal_pass_btn.setEnabled(bool(self.temp_password))
        else:
            self.pass_edit.clear()
            self.pass_edit.setPlaceholderText("使用你的 Windows 登录密码（微软账号非 PIN）")
            self.copy_pass_btn.setEnabled(False)
            self.reveal_pass_btn.setEnabled(False)
        self.copy_addr_btn.setEnabled(True)
        self.copy_user_btn.setEnabled(True)

    def _apply_state(self, *, is_leftover: bool = False):
        active = self.state is not None
        busy = self.job is not None
        monitor = active or bool(self.ready_paths)
        self.config.setVisible(not active)
        self.connection.setVisible(active)
        self.monitor.setVisible(monitor)
        self.instructions.setVisible(not monitor)
        self.import_btn.setVisible(monitor)
        self.archive_btn.setVisible(monitor)
        self.toggle_btn.setText("关闭并清理共享" if active else "开启临时共享")
        role = "" if active else "primary"
        self.toggle_btn.setProperty("role", role)
        self.toggle_btn.setObjectName(role)
        self.toggle_btn.style().unpolish(self.toggle_btn)
        self.toggle_btn.style().polish(self.toggle_btn)
        style.refresh_icons(self)

        self.toggle_btn.setEnabled(not busy)
        self.pick_btn.setEnabled(not active and not busy)
        self.temp_user_radio.setEnabled(not active and not busy)
        self.cur_user_radio.setEnabled(not active and not busy)
        self.recheck_net_btn.setEnabled(not busy)
        self.leftover_clean_btn.setEnabled(not busy)

        if active:
            if is_leftover:
                self.state_lbl.setText("检测到上次未关闭的共享")
                self.leftover_lbl.setText(
                    f"发现上次未清理的临时共享 {self.state.share_name}（{self.state.path}），建议立即关闭并清理。"
                )
                self.leftover_bar.show()
            else:
                self.state_lbl.setText("共享中 · 结束请手动关闭")
                self.leftover_bar.hide()
        else:
            self.state_lbl.setText("未开启 · 无临时共享")
            self.leftover_bar.hide()

        self._refresh_conn_fields()
        self._update_action_buttons()

    def _update_action_buttons(self):
        has_ready = bool(self.ready_paths) and self.job is None
        self.import_btn.setEnabled(has_ready)
        self.archive_btn.setEnabled(has_ready)

    def pick_dir(self):
        if self.state or self.job:
            return
        folder = QFileDialog.getExistingDirectory(self, "选择 SMB 共享接收文件夹", self.receive_dir)
        if not folder:
            return
        try:
            dest = transfer.safe_receive_dir(self.catalog, folder)
        except Exception as exc:
            return warn(self, exc)
        self.receive_dir = str(dest)
        self.dir_edit.setText(self.receive_dir)
        self.open_dir_btn.setEnabled(True)
        try:
            self.pref_file.write_text(self.receive_dir, encoding="utf8")
        except OSError:
            pass

    def toggle_share(self):
        if self.state:
            self.stop_share()
        else:
            self.start_share()

    def start_share(self):
        if self.job or self.state:
            return
        if not self.receive_dir:
            self.pick_dir()
            if not self.receive_dir:
                return
        self.refresh_network()
        if self._net_cat == "Public":
            return warn(
                self,
                "检测到当前网络为“公用网络”。\n为防止在陌生 Wi-Fi 暴露 445 端口，请先在 Windows 设置 → 网络和 Internet 中将该网络改为“专用网络”，再点击“重新检测”。",
            )
        create_temp = self.temp_user_radio.isChecked()
        dest = self.receive_dir
        ip = self.ip_box.currentData() or None
        self.job_kind = "start"
        self.progress.setRange(0, 0)
        self.progress.show()
        self.status_lbl.setText("等待 Windows UAC 授权并创建临时共享…")
        self.job = Task(
            self,
            lambda ctl: smb.start_share(
                self.catalog, dest, create_temp_user=create_temp, display_ip=ip, runner=self._runner
            ),
        )
        self.job.finished.connect(self._on_job_done)
        self._apply_state()
        self.job.start()

    def stop_share(self, *, close_after: bool = False):
        if self.job or not self.state:
            return
        self._close_after_stop = close_after
        target = self.state
        self.job_kind = "stop"
        self.progress.setRange(0, 0)
        self.progress.show()
        self.status_lbl.setText("等待 Windows UAC 授权并清理临时共享…")
        self.job = Task(self, lambda ctl: smb.stop_share(self.catalog, target, runner=self._runner))
        self.job.finished.connect(self._on_job_done)
        self._apply_state()
        self.job.start()

    def _poll_dir(self):
        if not self.watcher:
            return
        files, ready_bytes, live_pairs = self.watcher.poll()
        self.model.set_rows(files)
        self.ready_paths = [f.path for f in files if f.status == "ready"]
        writing_n = sum(1 for f in files if f.status == "writing")
        self.stat_ready.setText(f"已就绪 {len(self.ready_paths):,}")
        self.stat_live.setText(f"实况 {live_pairs:,} 组")
        self.stat_writing.setText(f"写入中 {writing_n:,}")
        self.stat_bytes.setText(media.human_size(ready_bytes))
        self._update_action_buttons()
        if self.state and not self._reminded and writing_n == 0:
            if time.monotonic() - self.watcher.last_change >= smb.IDLE_REMIND_SECONDS:
                self._reminded = True
                if self._ask_cleanup_idle():
                    self.stop_share()

    def _ask_cleanup_idle(self) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle("SMB 共享闲置提醒")
        box.setText("已超过 30 分钟未检测到新文件传入，是否立即关闭并清理临时 SMB 共享？")
        yes = box.addButton("关闭并清理共享", QMessageBox.AcceptRole)
        later = box.addButton("稍后继续", QMessageBox.RejectRole)
        box.setDefaultButton(yes)
        box.exec()
        return box.clickedButton() == yes

    def _on_job_done(self):
        job, self.job = self.job, None
        kind = self.job_kind
        self.job_kind = ""
        self.progress.hide()
        err = job.error
        res = job.result
        job.deleteLater()

        if kind == "scan":
            self._update_action_buttons()
            if err:
                return warn(self, err)
            self.libraryChanged.emit()
            self.status_lbl.setText(res or "已完成扫描")
            if self._pending_archive:
                self._pending_archive = False
                keys = {normalized(p) for p in self.ready_paths}
                items = [it for it in self.catalog.all_items() if any(normalized(f.path) in keys for f in it.files)]
                if not items:
                    return warn(self, "未在图库中找到本次接收的文件")
                pref = self.catalog.folder / "last-target.txt"
                last_target = pref.read_text(encoding="utf8").strip() if pref.exists() else ""
                dlg = ArchiveDialog(
                    self, self.catalog, items, "本次 SMB 接收", last_target,
                    mode=archive.MODE_MANUAL, entry_point="transfer_smb", full_scope=False,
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
            return

        if err:
            warn(self, err)
            self.status_lbl.setText(err)
            self._close_after_stop = False
            self._apply_state(is_leftover=bool(self.state and not self.temp_password))
            return

        if kind == "start":
            self.state, self.temp_password = res
            self._reminded = False
            self.watcher = smb.DirectoryWatcher(self.state.path)
            self.ready_paths = []
            self.model.set_rows([])
            self.poll_timer.start()
            self._apply_state(is_leftover=False)
            self.status_lbl.setText("临时 SMB 共享已开启，请按左侧步骤在 iPhone「文件」中连接")
        elif kind == "stop":
            warnings = res or []
            self.poll_timer.stop()
            if warnings:
                msg = "部分清理未完成：\n" + "\n".join(warnings)
                warn(self, msg)
                self.status_lbl.setText("部分清理未完成，已保留残留提醒")
                self._close_after_stop = False
                self._apply_state(is_leftover=True)
            else:
                self.state = None
                self.temp_password = ""
                self._apply_state(is_leftover=False)
                self.status_lbl.setText("已关闭并清理临时 SMB 共享、权限与临时账号")
                if self._close_after_stop:
                    self._close_after_stop = False
                    super().accept()

    def _ensure_source_and_scan(self, then_archive: bool):
        if self.job or not self.receive_dir:
            return
        try:
            sid = self.catalog.add_source(self.receive_dir)
        except Exception as exc:
            return warn(self, exc)
        self._pending_archive = then_archive
        self.job_kind = "scan"
        self.progress.setRange(0, 0)
        self.progress.show()
        self.import_btn.setEnabled(False)
        self.archive_btn.setEnabled(False)
        self.status_lbl.setText("正在扫描接收目录并识别实况配对…")
        self.job = Task(self, lambda ctl: self.catalog.scan(ctl, {sid}))
        self.job.finished.connect(self._on_job_done)
        self.job.start()

    def import_received(self):
        self._ensure_source_and_scan(False)

    def archive_received(self):
        self._ensure_source_and_scan(True)

    def _confirm_close(self) -> bool:
        if self.job:
            self.status_lbl.setText("正在等待当前操作完成…")
            return False
        if self.state is None:
            self.poll_timer.stop()
            return True
        box = QMessageBox(self)
        box.setWindowTitle("临时 SMB 共享仍在运行")
        box.setText("关闭窗口不会自动取消系统 SMB 共享。为安全起见，建议立即关闭并清理。")
        clean_btn = box.addButton("关闭并清理共享（推荐）", QMessageBox.AcceptRole)
        keep_btn = box.addButton("保持开启并退出", QMessageBox.DestructiveRole)
        cancel_btn = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(clean_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked == clean_btn:
            self.stop_share(close_after=True)
            return False
        if clicked == keep_btn:
            self.poll_timer.stop()
            return True
        return False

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
