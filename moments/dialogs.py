"""Task progress, source management, correction and two-step archive dialogs."""
from datetime import datetime, timedelta
from pathlib import Path
import json
import shutil
import traceback

from PySide6.QtCore import (Qt,QThread,Signal,QDateTime,QAbstractTableModel,QModelIndex,QUrl,QSize)
from PySide6.QtGui import QDesktopServices,QColor
from PySide6.QtWidgets import (QDialog,QProgressBar,QFileDialog,QLineEdit,QPushButton,QComboBox,
    QTableView,QTreeWidget,QTreeWidgetItem,QAbstractItemView,QHeaderView,QCheckBox,QMessageBox,QListWidget,QListWidgetItem,
    QDateTimeEdit,QSpinBox,QFormLayout,QLabel,QSizePolicy,QProgressDialog)

from . import media,archive,style
from .library import Control,Stopped
from .style import label,button,panel,layout,line


def reveal(folder):
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


def warn(parent,text):
    QMessageBox.warning(parent,"我的图库",str(text))


def confirm(parent,title,text,yes="确定"):
    msg=QMessageBox(parent)
    msg.setWindowTitle(title)
    msg.setTextFormat(Qt.PlainText)
    msg.setText(text)
    msg.setIcon(QMessageBox.Question)
    ok=msg.addButton(yes,QMessageBox.AcceptRole)
    cancel=msg.addButton("取消",QMessageBox.RejectRole)
    msg.setDefaultButton(cancel)
    msg.exec()
    return msg.clickedButton()==ok


class Task(QThread):
    progress=Signal(str,object,object)

    def __init__(self,parent,func):
        super().__init__(parent)
        self.control=Control(self.progress.emit)
        self.func=func
        self.result=None
        self.error=""
        self.stopped=False

    def run(self):
        try:
            self.result=self.func(self.control)
        except Stopped:
            self.stopped=True
        except Exception as exc:
            self.error=str(exc) or type(exc).__name__
            traceback.print_exc()


def progress(bar,done,total):
    bar.setRange(0,1000 if total else 0)
    if total:
        bar.setValue(min(1000,round(done/total*1000)))


def run_check(parent,title,func):
    """Run a cancellable file check without blocking Qt's event loop."""
    check=QProgressDialog("正在核对文件…","取消",0,0,parent)
    check.setWindowTitle(title)
    check.setMinimumDuration(0)
    check.setAutoClose(False)
    job=Task(parent,func)
    job.progress.connect(lambda message,done,total:check.setLabelText(message))
    check.canceled.connect(job.control.cancel.set)
    job.finished.connect(check.accept)
    job.start()
    check.exec()
    if job.isRunning():
        job.control.cancel.set()
        job.wait()
    job.deleteLater()
    check.deleteLater()
    if job.error:
        warn(parent,job.error)
    return not job.error and not job.stopped,job.result


class SourceDialog(QDialog):
    def __init__(self,parent,catalog):
        super().__init__(parent)
        self.setWindowTitle("管理来源")
        self.catalog=catalog
        self.dirty=False
        self.resize(760,490)
        col=layout(self,True,13,(24,22,24,20))
        title=layout()
        title.addWidget(label("照片来源","title"))
        title.addStretch()
        title.addWidget(button("添加文件夹",self.add,"plus","primary","添加本地、外接盘或已下载的 iCloud 文件夹"))
        col.addLayout(title)
        self.sources=QListWidget()
        self.sources.currentRowChanged.connect(self.status)
        col.addWidget(self.sources,1)
        self.desc=label("","muted",True)
        col.addWidget(self.desc)
        row=layout()
        self.edit=button("重新定位",self.relocate)
        self.exclude=button("排除子目录",self.ignore)
        self.reset=button("取消排除",self.clear)
        self.hide_btn=button("移出图库",self.toggle,tip="更改图库显示状态，保留原文件")
        for b in (self.edit,self.exclude,self.reset,self.hide_btn):
            row.addWidget(b)
        row.addStretch()
        col.addLayout(row)
        col.addWidget(line())
        bottom=layout()
        bottom.addStretch()
        bottom.addWidget(button("完成并刷新",self.accept,"refresh","primary"))
        col.addLayout(bottom)
        self.populate()

    def populate(self,chosen=None):
        self.rows=self.catalog.sources(False)
        self.sources.clear()
        index=0
        for i,s in enumerate(self.rows):
            if s["id"]==chosen:
                index=i
            state=s["status"] if s["enabled"] else "已移出"
            if s["archive"]:
                state="归档  ·  "+state
            text=f"  {state}    ·    {s['n']:,} 个文件    ·    {s['root']}"
            row=QListWidgetItem(text)
            row.setToolTip(s["root"])
            row.setSizeHint(QSize(460,42))
            self.sources.addItem(row)
        self.sources.setCurrentRow(index)
        self.status()

    def current(self):
        i=self.sources.currentRow()
        return self.rows[i] if 0<=i<len(self.rows) else None

    def status(self):
        s=self.current()
        for b in (self.edit,self.exclude,self.reset,self.hide_btn):
            b.setEnabled(s is not None)
        if not s:
            self.desc.setText("尚未选择文件夹")
            return
        exclusions=json.loads(s["excluded"])
        self.hide_btn.setText("移出图库" if s["enabled"] else "恢复显示")
        self.reset.setEnabled(bool(exclusions))
        self.desc.setText("上次检查  "+(s["checked"] or "尚未扫描")+"    ·    排除  "+("、".join(exclusions) or "无"))

    def add(self):
        path=QFileDialog.getExistingDirectory(self,"选择照片或视频目录")
        if path:
            try:
                self.populate(self.catalog.add_source(path))
                self.dirty=True
            except Exception as exc:
                warn(self,exc)

    def change(self,**kw):
        sid=self.current()["id"]
        try:
            self.catalog.edit_source(sid,**kw)
            self.dirty=True
            self.populate(sid)
        except Exception as exc:
            warn(self,exc)

    def toggle(self):
        self.change(enabled=not self.current()["enabled"])

    def relocate(self):
        path=QFileDialog.getExistingDirectory(self,"选择同一来源的新位置")
        if path and confirm(self,"重新定位","仅用于移动硬盘换盘符或目录整体搬迁。确认是相同内容的新位置吗？"):
            sid=self.current()["id"]
            ok,_=run_check(self,"核对新位置",lambda ctl:self.catalog.edit_source(sid,relocate=path,control=ctl))
            if ok:
                self.dirty=True
                self.populate(sid)

    def ignore(self):
        src=self.current()
        root=Path(src["root"])
        name=QFileDialog.getExistingDirectory(self,"选择要排除的子目录",str(root))
        if name:
            p=Path(name).resolve()
            if p==root or not p.is_relative_to(root):
                return warn(self,"请选择当前来源内的子目录")
            self.change(exclude=sorted(set(json.loads(src["excluded"]))|{str(p.relative_to(root))}))

    def clear(self):
        self.change(exclude=[])


class TimeDialog(QDialog):
    def __init__(self,parent,items):
        super().__init__(parent)
        self.items=items
        self.setWindowTitle("修正拍摄时间")
        self.resize(590,425)
        box=layout(self,True,14,(24,24,24,24))
        title=label(f"修正拍摄时间  ·  {len(items):,} 项","title")
        title.setToolTip("只改变图库排序与下次归档使用的时间，保留原文件")
        box.addWidget(title)
        self.mode=QComboBox()
        self.mode.addItems(["设置日期和时间","整体平移时间 / 校正时差","仅替换日期，保留时分秒","采用文件名或目录日期建议","恢复原始时间"])
        box.addWidget(self.mode)
        initial=items[0].stamp or media.date_hint(items[0].main.path) or datetime.now().strftime("%Y-%m-%d 00:00:00")
        self.stamp=QDateTimeEdit(QDateTime.fromString(initial[:19],"yyyy-MM-dd HH:mm:ss"))
        self.stamp.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.stamp.setCalendarPopup(True)
        self.offset=QSpinBox()
        self.offset.setRange(-10000000,10000000)
        self.offset.setSuffix(" 分钟")
        self.offset.setSingleStep(60)
        box.addWidget(self.stamp)
        box.addWidget(self.offset)
        self.examples=label("","muted",True)
        box.addWidget(self.examples,1)
        self.note=label("","note",True)
        box.addWidget(self.note)
        buttons=layout()
        buttons.addStretch()
        buttons.addWidget(button("取消",self.reject))
        self.apply_btn=button("确认修正",self.accept,"check","primary")
        buttons.addWidget(self.apply_btn)
        box.addLayout(buttons)
        self.mode.currentIndexChanged.connect(self.update_preview)
        self.offset.valueChanged.connect(self.update_preview)
        self.stamp.dateTimeChanged.connect(self.update_preview)
        if len(items)>1 and items[0].stamp:
            self.mode.setCurrentIndex(1)
        self.update_preview()

    def update_preview(self):
        mode=self.mode.currentIndex()
        self.stamp.setVisible(mode in (0,2))
        self.stamp.setDisplayFormat("yyyy-MM-dd" if mode==2 else "yyyy-MM-dd HH:mm:ss")
        self.offset.setVisible(mode==1)
        fixed=self.stamp.dateTime().toString("yyyy-MM-dd HH:mm:ss")
        self.changes=[]
        examples=[]
        cross=0
        for item in self.items:
            old=item.stamp
            if mode==0:
                new=fixed
            elif mode==1:
                if not old or not self.offset.value():
                    continue
                try:
                    new=(datetime.fromisoformat(old)+timedelta(minutes=self.offset.value())).isoformat(" ")
                except OverflowError:
                    continue
            elif mode==2:
                new=fixed[:10]+(old[10:] if old else " 00:00:00")
            elif mode==3:
                new=media.date_hint(item.main.path)
                if not new:
                    continue
            else:
                new=""
            self.changes.append((item,new))
            after=new or item.main.taken
            if old and after and old[:7]!=after[:7]:
                cross+=1
            if len(examples)<4:
                examples.append(f"{Path(item.main.path).name[:20]}    {(old or '未知')[:19]}   →   {(after or '未知')[:19]}")
        self.examples.setText("\n\n".join(examples) or "暂无可应用的变更")
        self.note.setText(f"将更新 {len(self.changes):,} 项，跨月 {cross:,} 项，跳过 {len(self.items)-len(self.changes):,} 项。可撤销。")
        self.apply_btn.setEnabled(bool(self.changes))


class ArchiveRows(QAbstractTableModel):
    def __init__(self,plan,parent):
        super().__init__(parent)
        self.plan=plan

    def rowCount(self,parent=QModelIndex()):
        return len(self.plan.entries) if self.plan else 0

    def columnCount(self,parent=QModelIndex()):
        return 4

    def headerData(self,section,orientation,role=Qt.DisplayRole):
        if role==Qt.DisplayRole and orientation==Qt.Horizontal:
            return ["操作","源文件","目标相对路径","新增大小"][section]

    def data(self,index,role=Qt.DisplayRole):
        if not index.isValid():
            return None
        entry=self.plan.entries[index.row()]
        if role==Qt.ToolTipRole:
            return "\n".join(str(c.source.path)+" → "+str(c.dest) for c in entry.copies) or entry.item.main.path+"\n"+entry.reason
        if role==Qt.ForegroundRole and index.column()==0:
            return QColor(style.palette()["note_fg"] if entry.reason or entry.partial else style.palette()["accent_text"])
        if role!=Qt.DisplayRole:
            return None
        c=index.column()
        if c==0:
            return entry.action
        if c==1:
            return " + ".join(Path(f.path).name for f in entry.item.parts+entry.item.extras)
        if c==2:
            return "  ·  ".join(str(c.dest.relative_to(self.plan.root)) for c in entry.copies) or "—"
        return media.human_size(sum(c.source.size for c in entry.copies if not c.skip))


class ArchiveDialog(QDialog):
    def __init__(
        self, parent, catalog, items, scope, last_path="",
        *, mode=archive.MODE_MANUAL, entry_point="library",
        parent_batch_id="", source_id=0, full_scope=False,
        allow_group_rename=False, volume_fn=None,
        selection_mode="", filter_summary="",
    ):
        super().__init__(parent)
        self.setWindowTitle("按年月复制归档")
        self.resize(940, 670)
        self.setMinimumSize(740, 560)
        self.catalog, self.items = catalog, list(items)
        self.mode = mode
        self.entry_point = entry_point
        self.parent_batch_id = parent_batch_id
        self.source_id = source_id
        self.full_scope = full_scope
        self.selection_mode = selection_mode or (
            archive.SCOPE_FULL if (full_scope and mode in (archive.MODE_ALL, archive.MODE_SINCE_LAST)) else archive.SCOPE_SELECTED
        )
        self.filter_summary = filter_summary
        self.volume_fn = volume_fn
        self.locked_target = bool(parent_batch_id)
        self.scope_label = scope
        self.plan = None
        self.job = None
        self.result_info = None
        self.open_batch_requested = ""
        col = layout(self, True, 12, (22, 20, 22, 18))
        title = layout()
        title.addWidget(label("按年月归档", "title"))
        title.addStretch()
        self.scope_lbl = label(self._format_scope_title(len(self.items)), "accent")
        title.addWidget(self.scope_lbl)
        col.addLayout(title)
        target = layout()
        self.dest = QLineEdit(last_path)
        self.dest.setReadOnly(True)
        self.dest.setPlaceholderText("归档目录")
        self.dest.setToolTip(
            "已锁定原批次目标；如需写往其他目录，请新建普通归档预览"
            if self.locked_target else "选择独立目录，完成后自动加入图库来源"
        )
        target.addWidget(self.dest, 1)
        self.pick = button("选择位置", self.choose, "folder")
        self.pick.setEnabled(not self.locked_target)
        if self.locked_target:
            self.pick.setToolTip("重试、续做和暂缓重试已锁定原目标；如需写往其他目录，请新建普通归档预览")
        target.addWidget(self.pick)
        col.addLayout(target)
        options = layout()
        self.prefix = QCheckBox("文件名加拍摄时间")
        self.unknown = QCheckBox("另存到“日期未知”")
        self.partial = QCheckBox("允许部分归档")
        self.partial.setToolTip("实况缺件或配对存疑时，只复制现有部分")
        self.group_rename = QCheckBox("确认整组另存")
        self.group_rename.setChecked(bool(allow_group_rename))
        self.group_rename.setToolTip("目标已有匹配静图但所需短片被占用时，按新后缀整组另存，不覆盖旧文件")
        self.opts = [self.prefix, self.unknown, self.partial, self.group_rename]
        for opt in self.opts:
            options.addWidget(opt)
            opt.toggled.connect(self.invalidate)
        options.addStretch()
        col.addLayout(options)
        self.dest.textChanged.connect(self.invalidate)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(5)
        self.tree.setHeaderLabels(["分组 / 操作", "源文件", "目标相对路径", "新增大小", "说明 / 冲突策略"])
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setTextElideMode(Qt.ElideMiddle)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        hdr = self.tree.header()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.Stretch)
        col.addWidget(self.tree, 1)
        self.summary = label("", "heading", True)
        col.addWidget(self.summary)
        self.details = label("", "muted", True)
        col.addWidget(self.details)
        self.cursor_note = label("", "tiny", True)
        col.addWidget(self.cursor_note)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.hide()
        col.addWidget(self.progress)
        bar = layout()
        self.show_log = button("查看清单", self.open_log)
        self.show_target = button("打开目标目录", lambda: reveal(self.dest.text()), "folder")
        self.rescan_btn = button("重新扫描", self.rescan_target, "refresh")
        self.open_batch_btn = button("在归档中心查看", self.request_open_batch, "archive")
        for w in (self.show_log, self.show_target, self.rescan_btn, self.open_batch_btn):
            w.hide()
            bar.addWidget(w)
        bar.addStretch()
        self.pause = button("暂停", self.toggle_pause)
        self.pause.hide()
        bar.addWidget(self.pause)
        self.back = button("关闭", self.reject)
        bar.addWidget(self.back)
        self.check = button("预览计划", self.prepare, "search", tip="核对文件与可用空间，暂不写入归档目录")
        self.start = button("确认复制", self.copy, "archive", "primary", "按年月复制并校验，保留原件。实况按组归档，同名不同内容自动加序号")
        bar.addWidget(self.check)
        bar.addWidget(self.start)
        col.addLayout(bar)
        self.invalidate()

    def _format_scope_title(self, count: int) -> str:
        mode_tag = archive.MODE_LABELS.get(self.mode, "")
        parts = [self.scope_label] if self.scope_label else []
        if mode_tag and self.mode != archive.MODE_MANUAL and mode_tag not in self.scope_label:
            parts.append(mode_tag)
        parts.append(f"{count:,} 项")
        return " · ".join(parts)

    def choose(self):
        if self.locked_target:
            return
        folder = QFileDialog.getExistingDirectory(self, "选择独立的归档目录", self.dest.text())
        if folder:
            self.dest.setText(folder)
            self.prepare()

    def invalidate(self, *_):
        self.tree.clear()
        self.plan = None
        self.start.setEnabled(False)
        self.check.setEnabled(bool(self.dest.text()))
        self.start.setText("确认复制")
        self.summary.setText("等待预览" if self.dest.text() else "尚未选择目录")
        self.details.clear()
        self.cursor_note.setText(
            "说明：完整无异常执行后将更新该目标与来源的增量起点。"
            if (self.full_scope and self.selection_mode == archive.SCOPE_FULL
                and self.mode in (archive.MODE_ALL, archive.MODE_SINCE_LAST) and not self.filter_summary)
            else "说明：本次不更新增量起点（选定范围/筛选/重试/续做）。"
        )
        for w in (self.show_target, self.show_log, self.rescan_btn, self.open_batch_btn):
            w.hide()

    def prepare(self):
        self.invalidate()
        target = self.dest.text()
        kw = dict(
            prefix=self.prefix.isChecked(),
            unknown=self.unknown.isChecked(),
            partial=self.partial.isChecked(),
            allow_group_rename=self.group_rename.isChecked(),
            mode=self.mode,
            entry_point=self.entry_point,
            parent_batch_id=self.parent_batch_id,
            full_scope=self.full_scope,
            volume_fn=self.volume_fn,
            selection_mode=self.selection_mode,
            filter_summary=self.filter_summary,
        )
        if self.mode in (archive.MODE_RETRY_FAILED, archive.MODE_RESUME_INCOMPLETE) and self.parent_batch_id:
            self.run("正在准备预览", lambda ctl: archive.prepare_for_mode(
                self.catalog, target, ctl, source_id=self.source_id, **kw), False)
        elif self.selection_mode == archive.SCOPE_FULL and self.mode in (archive.MODE_ALL, archive.MODE_SINCE_LAST):
            self.run("正在准备预览", lambda ctl: archive.prepare_for_mode(
                self.catalog, target, ctl, source_id=self.source_id, selected_items=None, **kw), False)
        else:
            self.run("正在准备预览", lambda ctl: archive.prepare_for_mode(
                self.catalog, target, ctl, source_id=self.source_id, selected_items=self.items, **kw), False)

    def copy(self):
        if not self.plan:
            return
        from .library import normalized
        shown = self.dest.text().strip()
        if not shown or normalized(shown) != normalized(str(self.plan.root)):
            warn(self, "显示的目标路径与计划目录不一致，已阻止写入，请重新预览")
            self.invalidate()
            return
        self.run("正在复制并校验", lambda ctl: archive.execute(
            self.catalog, self.plan, ctl,
            entry=self.entry_point, mode=self.mode,
            parent_batch_id=self.parent_batch_id,
            source_scope=(f"src:{self.source_id}" if self.source_id else "all"),
            volume_fn=self.volume_fn,
            expected_dest=shown,
        ), True)

    def rescan_target(self):
        if not self.result_info or not self.result_info.get("source"):
            return
        sid = self.result_info["source"]
        self.run("正在重新扫描归档目录", lambda ctl: self.catalog.scan(ctl, {sid}), "rescan")

    def request_open_batch(self):
        if self.result_info and self.result_info.get("batch_id"):
            self.open_batch_requested = self.result_info["batch_id"]
            self.accept()

    def run(self, title, func, copy):
        if self.job:
            return
        self.copying = copy
        self.summary.setText(title)
        self.details.clear()
        for w in (self.show_target, self.show_log, self.rescan_btn, self.open_batch_btn):
            w.hide()
        for b in [self.check, self.start, self.pick, *self.opts]:
            b.setEnabled(False)
        self.back.setText("停止")
        self.pause.setText("暂停")
        self.pause.show()
        self.progress.setRange(0, 0)
        self.progress.show()
        self.job = Task(self, func)
        self.job.progress.connect(self.update_progress)
        self.job.finished.connect(self.complete)
        self.job.start()

    def update_progress(self, text, done, total):
        self.summary.setText(text)
        progress(self.progress, done, total)

    def toggle_pause(self):
        if self.job:
            flag = self.job.control.paused
            if flag.is_set():
                flag.clear()
                self.pause.setText("暂停")
            else:
                flag.set()
                self.pause.setText("继续")

    def _populate_tree(self):
        self.tree.clear()
        pal = style.palette()
        groups = self.plan.month_groups()
        for g in groups:
            top = QTreeWidgetItem([
                g["key"],
                f"{g['items']:,} 项",
                f"新增 {g['new_files']:,} 个文件",
                media.human_size(g["new_bytes"]),
                "",
            ])
            fnt = top.font(0)
            fnt.setBold(True)
            for c in range(5):
                top.setFont(c, fnt)
            self.tree.addTopLevelItem(top)
            for e in g["entries"]:
                src_names = " + ".join(Path(f.path).name for f in e.item.parts + e.item.extras)
                dest_rel = " · ".join(str(c.dest.relative_to(self.plan.root)) for c in e.copies) or "—"
                add_bytes = sum(c.source.size for c in e.copies if not c.skip)
                notes = [x for x in (e.note, e.reason if e.copies or e.needs_group_rename else "") if x]
                row = QTreeWidgetItem([
                    e.action,
                    src_names,
                    dest_rel,
                    media.human_size(add_bytes),
                    " · ".join(notes),
                ])
                if e.needs_group_rename or e.reason or e.partial:
                    row.setForeground(0, QColor(pal["note_fg"]))
                else:
                    row.setForeground(0, QColor(pal["accent_text"]))
                tip = "\n".join(str(c.source.path) + " → " + str(c.dest) for c in e.copies) or (e.item.main.path + "\n" + e.reason)
                if e.note:
                    tip += "\n" + e.note
                for c in range(5):
                    row.setToolTip(c, tip)
                top.addChild(row)
                for c in e.copies:
                    detail_txt = "已有校验一致，跳过" if c.skip else "将复制并校验"
                    child = QTreeWidgetItem([
                        "跳过" if c.skip else "写入",
                        c.source.path,
                        str(c.dest),
                        media.human_size(0 if c.skip else c.source.size),
                        detail_txt,
                    ])
                    row.addChild(child)
            top.setExpanded(len(groups) <= 6)

    def complete(self):
        job, self.job = self.job, None
        self.back.setText("关闭")
        for b in [self.check, *self.opts]:
            b.setEnabled(True)
        self.pick.setEnabled(not self.locked_target)
        self.progress.hide()
        self.pause.hide()
        job.deleteLater()
        if job.error or job.stopped:
            self.summary.setText("任务已停止" if job.stopped else "无法完成")
            self.details.setText(job.error or "可以重新生成计划继续。")
            return
        if self.copying == "rescan":
            self.summary.setText("归档目录已重新扫描")
            self.details.setText(str(job.result or ""))
            self.show_log.show()
            self.show_target.show()
            self.open_batch_btn.show()
            return
        if self.copying:
            res = self.result_info = job.result
            self.summary.setText(archive.result_summary(res))
            extra = f"新写入 {res.get('written_files', 0):,} 个文件 · {media.human_size(res.get('written_bytes', 0))}"
            if res.get("cursor_advanced"):
                extra += " · 已更新增量起点"
            if res.get("scan_warning"):
                self.details.setText(res["scan_warning"] + " · " + extra)
                self.rescan_btn.show()
            else:
                self.details.setText(res["first_error"] or (
                    ("归档目录已关联 · " + extra) if res.get("source") and not res["canceled"] else ("已保存校验清单 · " + extra)
                ))
            self.show_log.show()
            self.show_target.show()
            if res.get("batch_id"):
                self.open_batch_btn.show()
            self.check.setText("重新预览")
            return
        self.plan = job.result
        self.scope_lbl.setText(self._format_scope_title(len(self.plan.entries)))
        self._populate_tree()
        pending = self.plan.pending
        n = sum(any(not c.skip for c in e.copies) for e in self.plan.entries)
        skipped = sum(bool(e.reason) for e in self.plan.entries)
        rename_need = sum(1 for e in self.plan.entries if e.needs_group_rename)
        size = self.plan.size
        try:
            free = shutil.disk_usage(self.plan.root).free
        except OSError:
            free = -1
        if self.plan.empty_message:
            self.summary.setText(self.plan.empty_message)
            self.details.setText(
                f"另有 {self.plan.incomplete_count:,} 条历史未完成/暂缓/失败记录可在归档中心查看。"
                if self.plan.incomplete_count else "请返回归档中心查看其他范围。"
            )
            self.start.setEnabled(False)
            return
        self.summary.setText(f"将复制 {n:,} 项  ·  {len(pending):,} 个文件  ·  {media.human_size(size)}")
        existing = len(self.plan.entries) - n - skipped
        msg = f"已存在 {existing:,} 项   ·   暂缓 {skipped:,} 项   ·   "
        if rename_need:
            msg += f"需整组另存 {rename_need:,} 项（勾选“确认整组另存”后写入）   ·   "
        if free < size:
            msg += "目标不可用或空间不足。"
        else:
            msg += f"剩余空间 {media.human_size(free)}"
        if any(Path(e.item.main.path).drive.lower() == self.plan.root.drive.lower() for e in self.plan.entries):
            msg += "   ·   同一磁盘"
        self.details.setText(msg)
        self.cursor_note.setText(
            "说明：完整无异常执行后将更新该目标与来源的增量起点。"
            if self.plan.will_advance_cursor
            else "说明：本次不更新增量起点。"
        )
        self.start.setText("关联目录" if existing and not pending else "确认复制")
        self.start.setEnabled(bool(pending or existing) and free >= size)

    def open_log(self):
        if self.result_info:
            reveal(Path(self.result_info["manifest"]).parent)

    def reject(self):
        if self.job:
            self.job.control.cancel.set()
            self.details.setText("正在安全停止…")
            return
        super().reject()

    def closeEvent(self, event):
        if self.job:
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)
