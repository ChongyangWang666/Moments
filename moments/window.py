from collections import Counter
from pathlib import Path
import gc
import json
import os
from PySide6.QtCore import Qt,QEvent,QTimer,QSize,QUrl
from PySide6.QtGui import QAction,QActionGroup,QColor,QKeySequence,QShortcut
from PySide6.QtWidgets import (QMainWindow,QWidget,QFrame,QGraphicsDropShadowEffect,QScrollArea,QStackedWidget,QApplication,
    QLineEdit,QSlider,QMenu,QFileDialog,QInputDialog,QMessageBox,QProgressBar,QSizePolicy,QDialog,QButtonGroup)

from . import VERSION,archive,geocoder,icloud,smb,style
from .archive_center import ArchiveCenter
from .style import layout,panel,button,label,line,nav_separator,NavRow,BrandMark,icon,WelcomeArt,FilterBox
from .timeline import Timeline
from .dialogs import (Task,SourceDialog,TimeDialog,ArchiveDialog,progress,confirm,warn,reveal,run_check)
from .icloud_dialog import ICloudDialog
from .inspector import BatchRecycleDialog,RecycleDialog
from . import recycle
from .smb_dialog import SmbTransferDialog
from .transfer_dialog import TransferChoiceDialog,TransferDialog
from .settings import SettingsDialog,load_settings
from .viewer import Viewer


class ImportRow(QFrame):
    """Single clickable card row inside the floating Import popup."""

    def __init__(self, glyph, title, subtitle, callback, parent=None):
        super().__init__(parent)
        self._glyph = glyph
        self._callback = callback
        self._active = False
        self._badge_text = ""
        self.setFixedHeight(62)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self.setObjectName("importRow")
        row = layout(self, False, 12, (12, 0, 12, 0))
        self.icon_lbl = label("")
        self.icon_lbl.setFixedSize(21, 21)
        self.icon_lbl.setAlignment(Qt.AlignCenter)
        self.icon_lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        row.addWidget(self.icon_lbl)
        tcol = layout(None, True, 1, (0, 0, 0, 0))
        tcol.addStretch(1)
        title_line = layout(None, False, 6, (0, 0, 0, 0))
        self.title_lbl = label(title)
        self.title_lbl.setFont(style.font(15, bold=True))
        self.title_lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        title_line.addWidget(self.title_lbl)
        self.badge_lbl = label("")
        self.badge_lbl.setFont(style.font(11, bold=True))
        self.badge_lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.badge_lbl.hide()
        title_line.addWidget(self.badge_lbl)
        title_line.addStretch(1)
        tcol.addLayout(title_line)
        self.sub_lbl = label(subtitle)
        self.sub_lbl.setFont(style.font(13))
        self.sub_lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        tcol.addWidget(self.sub_lbl)
        tcol.addStretch(1)
        row.addLayout(tcol, 1)
        self.refresh_style()

    def set_active(self, active: bool):
        if self._active != active:
            self._active = active
            self.refresh_style()

    def set_badge(self, text: str):
        self._badge_text = text
        self.badge_lbl.setText(text)
        self.badge_lbl.setVisible(bool(text))
        self.refresh_style()

    def refresh_style(self):
        t = style.palette()
        bg = (t["menu_selected"] if t["dark"] else t.get("import_hover", t["hover"])) if self._active else "transparent"
        ic_color = t["accent_text"]
        title_color = t["ink"]
        sub_color = t["muted"]
        self.setStyleSheet(f"QFrame#importRow{{background:{bg};border-radius:8px;border:none;}}")
        self.icon_lbl.setPixmap(icon(self._glyph, ic_color).pixmap(21, 21))
        self.title_lbl.setStyleSheet(f"color:{title_color};background:transparent;")
        self.sub_lbl.setStyleSheet(f"color:{sub_color};background:transparent;")
        if self._badge_text:
            self.badge_lbl.setStyleSheet(
                f"color:{t['note_fg']};background:{t['note_bg']};border-radius:5px;padding:1px 6px;"
            )

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.pos()):
            self._callback()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class ImportPopup(QFrame):
    """Floating 282×207 rounded card anchored below the top-right Import button."""

    def __init__(self, parent, on_folder, on_transfer, on_icloud, on_closed):
        super().__init__(parent)
        self._on_closed = on_closed
        self._active_idx = -1
        self.setObjectName("importPopup")
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFixedSize(282, 207)
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 6)
        self._shadow = shadow
        self.setGraphicsEffect(shadow)
        col = layout(self, True, 2, (7, 7, 7, 7))
        self.rows = [
            ImportRow("folder", "添加文件夹", "建立索引，原片保留在原处", lambda: self._trigger(on_folder), self),
            ImportRow("phone", "手机传图", "扫码上传或通过 SMB 共享传入", lambda: self._trigger(on_transfer), self),
            ImportRow("cloud", "iCloud 照片", "盘点、分批下载与复查", lambda: self._trigger(on_icloud), self),
        ]
        for i, r in enumerate(self.rows):
            r.installEventFilter(self)
            r.setProperty("rowIndex", i)
            col.addWidget(r)
        self.hide()
        self.refresh_theme()

    def _trigger(self, fn):
        self.close_popup(restore_focus=False)
        fn()

    def set_alerts(self, *, smb_pending: bool = False, icloud_pending: bool = False):
        self.rows[1].set_badge("待清理" if smb_pending else "")
        self.rows[2].set_badge("待复查" if icloud_pending else "")

    def set_active_row(self, idx: int):
        self._active_idx = idx
        for i, r in enumerate(self.rows):
            r.set_active(i == idx)

    def refresh_theme(self):
        t = style.palette()
        self.setStyleSheet(
            f"QFrame#importPopup{{background:{t['surface']};border:1px solid {t['border']};border-radius:13px;}}"
        )
        self._shadow.setColor(QColor(0, 0, 0, 120) if t["dark"] else QColor(20, 46, 81, 42))
        for r in self.rows:
            r.refresh_style()

    def open_at(self, anchor_btn: QWidget, host: QWidget):
        bot_right = anchor_btn.mapTo(host, anchor_btn.rect().bottomRight())
        x = max(8, min(host.width() - 20 - self.width(), host.width() - 20 - self.width()))
        y = bot_right.y() + 8
        if y + self.height() > host.height() - 8:
            y = max(8, host.height() - self.height() - 8)
        self.move(x, y)
        self.set_active_row(-1)
        self.refresh_theme()
        self.show()
        self.raise_()
        self.setFocus()

    def close_popup(self, restore_focus: bool = True):
        if self.isVisible():
            self.hide()
            self.set_active_row(-1)
            self._on_closed(restore_focus)

    def eventFilter(self, obj, event):
        if obj in self.rows:
            if event.type() == QEvent.Enter:
                self.set_active_row(int(obj.property("rowIndex")))
            elif event.type() == QEvent.Leave:
                self.set_active_row(-1)
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key_Escape:
            self.close_popup(restore_focus=True)
            return
        if key == Qt.Key_Down:
            self.set_active_row(0 if self._active_idx < 0 else (self._active_idx + 1) % len(self.rows))
            return
        if key == Qt.Key_Up:
            self.set_active_row(len(self.rows) - 1 if self._active_idx < 0 else (self._active_idx - 1) % len(self.rows))
            return
        if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            idx = self._active_idx if 0 <= self._active_idx < len(self.rows) else 0
            self.rows[idx]._callback()
            return
        super().keyPressEvent(event)


class Window(QMainWindow):
    def __init__(self,catalog,settings=None):
        # Bulk loading creates several long-lived objects per photo. Keep cyclic
        # collection enabled, but avoid repeatedly walking large live indexes.
        if gc.isenabled() and gc.get_threshold()[0] < 50000:
            gc.set_threshold(50000, 50, 25)
        super().__init__()
        self.catalog=catalog
        self.settings=settings if settings is not None else load_settings(catalog.folder)
        self.initial_decode=self.settings["decode"]
        self.setWindowTitle("我的图库  ·  本地版  "+VERSION)
        self.resize(1250,795)
        self.setMinimumSize(975,600)
        self.setAcceptDrops(True)
        self.job=None
        self.loading=None
        self.items=[]
        self.places={}
        self.geocoding=None
        self.scope_id=0
        self.scope_base=None
        self.scope_items=[]
        self.sources=[]
        self.labels=[]
        self.tab="all"
        self.media_type=""
        self.nav={}
        self.need_refresh=False
        self.startup_refresh=False
        self._saved_wall=None
        self.root=QWidget()
        self.setCentralWidget(self.root)
        root=layout(self.root,space=0)
        side,left=panel("side",True,0,(13,14,13,10))
        side.setFixedWidth(198)
        root.addWidget(side)
        brand=layout(margins=(8,0,0,12))
        brand.addWidget(BrandMark())
        brand.addWidget(label("我的图库","brand"),1)
        left.addLayout(brand)
        scroll=QScrollArea()
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        menu=QWidget()
        menu.setObjectName("leftMenu")
        scroll.setWidget(menu)
        left.addWidget(scroll,1)
        self.sidebar=layout(menu,True,2)
        self.sidebar.addLayout(self.section_label("图库"))
        self.nav_btn("all","全部项目","all",self.sidebar)
        self.nav_btn("recent","最近导入","clock",self.sidebar)
        self.nav_btn("favorite","个人收藏","heart",self.sidebar)
        self.collections={}
        self.collection_btn=NavRow("相册与标签","album",self.toggle_collections,"展开或收起相册与标签")
        self.collection_btn.set_chevron(False)
        self.sidebar.addWidget(self.collection_btn)
        self.collection_panel,section=panel("",True,1,(14,0,0,3))
        self.sidebar.addWidget(self.collection_panel)
        for k,name in [("album","相册"),("tag","标签")]:
            row=layout(space=0,margins=(6,0,0,0))
            row.addWidget(label(name,"tiny"),1)
            row.addWidget(button("",lambda k=k:self.create_label(k),"plus","flat","新建"+name))
            section.addLayout(row)
            self.collections[k]=layout(vertical=True,space=1)
            section.addLayout(self.collections[k])
        self.collection_panel.hide()
        self.sidebar.addWidget(nav_separator())
        self.sidebar.addLayout(self.section_label("整理"))
        for key,name,glyph in [("issue","待整理","issue"),("dup","重复副本","copy"),("missing","缺失文件","missing")]:
            self.nav_btn(key,name,glyph,self.sidebar)
        self.sidebar.addWidget(nav_separator())
        self.sidebar.addLayout(self.section_label("存储"))
        self.nav_btn("archive_center","归档中心","archive",self.sidebar)
        self.source_btn=NavRow("管理来源","source",self.manage,"管理来源")
        self.sidebar.addWidget(self.source_btn)
        self.sidebar.addStretch()
        left.addSpacing(6)
        left.addWidget(line())
        left.addSpacing(2)
        self.settings_btn=NavRow("设置","settings",self.open_settings,"外观配色、播放与偏好设置 · Ctrl+,")
        left.addWidget(self.settings_btn)
        right=layout(vertical=True,space=0)
        root.addLayout(right,1)
        self.page_stack=QStackedWidget()
        right.addWidget(self.page_stack,1)
        self.wall_page=QWidget()
        body=layout(self.wall_page,vertical=True,space=11,margins=(24,21,20,0))
        self.page_stack.addWidget(self.wall_page)
        self.archive_center=ArchiveCenter(self.catalog,self)
        self.archive_center.backRequested.connect(self.return_to_wall)
        self.archive_center.libraryChanged.connect(self._on_icloud_library_changed)
        self.page_stack.addWidget(self.archive_center)
        top=layout()
        self.heading=label("全部项目","title")
        self.heading.setMinimumWidth(106)
        self.heading.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        top.addWidget(self.heading,1)
        self.search=QLineEdit()
        self.search.setPlaceholderText("搜索文件名、地点、标签或日期")
        self.search_action=self.search.addAction(icon("search"),QLineEdit.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(310)
        self.search.setMinimumWidth(178)
        self.timer=QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.filter)
        self.search.textChanged.connect(lambda:self.timer.start(200))
        top.addWidget(self.search,2)
        self.filter_btn=button("筛选",None,"options","filterToggle","排序、来源、状态和日期跳转")
        self.filter_btn.setCheckable(True)
        top.addWidget(self.filter_btn)
        self.add_btn=button("导入",self.toggle_import_popup,"plus","primary","添加文件夹、手机传图或 iCloud 照片")
        self.import_dot=QFrame(self.add_btn)
        self.import_dot.setFixedSize(9,9)
        self.import_dot.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.import_dot.hide()
        self.import_popup=ImportPopup(self,lambda:self.choose(),lambda:self.open_transfer(),lambda:self.open_icloud(),self._on_import_popup_closed)
        top.addWidget(self.add_btn)
        top.addWidget(button("",self.more,"more","flat","更多操作"))
        body.addLayout(top)
        self.filters,row=panel("toolbar",False,8,(10,7,10,7))
        self.filters.hide()
        self.filter_btn.toggled.connect(self.filters.setVisible)
        self.sort=FilterBox()
        self.sort.addItems(["拍摄时间 ↓","拍摄时间 ↑","导入批次 ↓"])
        self.source_filter=FilterBox()
        self.source_filter.setMaximumWidth(138)
        self.state_filter=FilterBox()
        self.state_filter.addItem("全部状态","")
        self.state_filter.addItem("在线可用","online")
        self.state_filter.addItem("来源离线","offline")
        self.state_filter.setMinimumWidth(118)
        self.state_filter.setMaximumWidth(128)
        self.state_filter.setToolTip("按来源在线或离线状态筛选（实况任一组件离线计为来源离线）")
        self.issue_filter=FilterBox()
        self.issue_filter.addItem("全部问题","")
        self.issue_filter.addItem("实况待处理","live")
        self.issue_filter.addItem("日期待确认","date")
        self.issue_filter.addItem("附件待关联","extra")
        self.issue_filter.addItem("读取异常","error")
        self.issue_filter.setMinimumWidth(122)
        self.issue_filter.setMaximumWidth(134)
        self.issue_filter.setToolTip("按待整理问题类型筛选（纯来源离线项目请回“全部项目”用状态筛选查看）")
        self.issue_filter.hide()
        self.jump=FilterBox()
        self.jump.setMinimumWidth(114)
        self.jump.activated.connect(self.go_to)
        for w in (self.sort,self.source_filter,self.state_filter,self.issue_filter,self.jump):
            row.addWidget(w)
        for w in (self.sort,self.source_filter,self.state_filter,self.issue_filter):
            w.activated.connect(lambda *_:self.filter())
        row.addStretch()
        row.addWidget(button("重置",self.reset_filters,role="flat",tip="重置筛选、搜索和排序"))
        body.addWidget(self.filters)
        self.summary,strip=panel("",False,6,(3,0,0,0))
        self.type_btn=button("全部类型",None,"","typeFilter","按媒体类型筛选当前视图")
        self.type_btn.setFixedHeight(29)
        self.type_btn.setFixedWidth(73)
        self.type_btn.setLayoutDirection(Qt.RightToLeft)
        self.type_btn.setIcon(icon("down",style.palette()["muted"]))
        self.type_btn.setIconSize(QSize(14,14))
        self.type_menu=QMenu(self)
        self.type_group=QActionGroup(self)
        self.type_group.setExclusive(True)
        self.type_actions={}
        for val,txt in (("","全部类型"),("photo","照片"),("live","实况照片"),("video","视频")):
            act=QAction(txt,self)
            act.setCheckable(True)
            act.setData(val)
            act.setChecked(val=="")
            act.triggered.connect(lambda _=False,v=val:self.set_media_type(v))
            self.type_group.addAction(act)
            self.type_menu.addAction(act)
            self.type_actions[val]=act
        self.type_btn.setMenu(self.type_menu)
        strip.addWidget(self.type_btn)
        strip.addSpacing(8)
        self.count=label("","muted")
        strip.addWidget(self.count)
        strip.addSpacing(4)
        self.chips={}
        for selector in (self.source_filter,self.state_filter,self.issue_filter,self.sort):
            chip=button("",lambda w=selector:self.clear_condition(w),role="chip")
            self.chips[selector]=chip
            strip.addWidget(chip)
        strip.addStretch()
        self.group=QButtonGroup(self)
        for index,name in [(2,"年"),(1,"月"),(0,"日")]:
            segment=button(name,role="segment",tip="按"+name+"分组")
            segment.setCheckable(True)
            self.group.addButton(segment,index)
            strip.addWidget(segment)
        self.group.button(1).setChecked(True)
        self.group.idClicked.connect(lambda _:self.filter())
        strip.addSpacing(8)
        zoom=QSlider(Qt.Horizontal)
        zoom.setRange(115,310)
        zoom.setValue(174)
        zoom.setMaximumWidth(102)
        zoom.setMinimumWidth(48)
        zoom.setToolTip("调整缩略图大小")
        zoom.setAccessibleName("缩略图大小")
        strip.addWidget(zoom)
        body.addWidget(self.summary)
        self.actions,bar=panel("toolbar",False,4,(12,6,8,6))
        self.selection=label("","accent")
        bar.addWidget(self.selection,1)
        self.fav_btn=button("收藏",self.favorite,"heart","flat")
        bar.addWidget(self.fav_btn)
        bar.addWidget(button("相册 / 标签",self.tag_menu,"album","flat"))
        self.archive_button=button("归档",self.archive,"archive","flat","按年月复制并校验，保留原件")
        bar.addWidget(self.archive_button)
        self.selection_menu=QMenu(self)
        self.restrict_action=self.selection_menu.addAction("仅保留当前范围",self.restrict_selection)
        self.selection_menu.addAction("校时…",self.correct)
        self.pair_button=self.selection_menu.addAction("配对",self.pair)
        self.selection_menu.addSeparator()
        self.del_btn=self.selection_menu.addAction("删除…\tDelete",self.delete_selected)
        options=button("更多",role="flat")
        options.setMenu(self.selection_menu)
        bar.addWidget(options)
        bar.addStretch(1)
        bar.addWidget(button("清空选择",lambda:self.grid.select(set()),role="flat",tip="清空所有选择 · Esc"))
        self.stack=QStackedWidget()
        body.addWidget(self.stack,1)
        body.addWidget(self.actions)
        self.grid=Timeline(catalog.folder)
        zoom.valueChanged.connect(self.grid.change_zoom)
        self.grid.opened.connect(self.view)
        self.grid.selectionChanged.connect(self.update_actions)
        self.grid.fav.connect(lambda i:self.favorite([self.grid.data[i]]))
        self.grid.context.connect(self.context)
        self.grid.deleteRequested.connect(self.delete_selected)
        self.stack.addWidget(self.grid)
        self.welcome,center=panel("",True,12)
        center.addStretch(2)
        center.addWidget(WelcomeArt(),0,Qt.AlignCenter)
        self.start=button("添加照片文件夹",self.choose,"folder","primary","支持拖入多个本地文件夹 · 仅建立索引")
        self.start.setMinimumSize(196,43)
        center.addWidget(self.start,0,Qt.AlignCenter)
        center.addWidget(label("或拖入文件夹。只建立索引，原片留在原处。\n手机传图或 iCloud 照片请点击右上角“导入”。","muted"),0,Qt.AlignCenter)
        center.addStretch(2)
        self.stack.addWidget(self.welcome)
        self.tip=label("","muted")
        self.tip.setAlignment(Qt.AlignCenter)
        self.stack.addWidget(self.tip)
        self.progress=QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.hide()
        right.addWidget(self.progress)
        status,row=panel("status",False,8,(21,4,16,4))
        self.refresh=button("",self.scan,"refresh","flat","刷新全部来源 · F5")
        row.addWidget(self.refresh)
        self.status=label("","tiny")
        self.status.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        row.addWidget(self.status,1)
        self.pause_btn=button("暂停",self.pause,"","flat")
        self.stop=button("停止",lambda:self.job.control.cancel.set() if self.job else None,"","flat")
        self.pause_btn.hide()
        self.stop.hide()
        row.addWidget(self.pause_btn)
        row.addWidget(self.stop)
        self.all_btn=button("全选当前范围",self.toggle_select_all,"check","flat")
        row.addWidget(self.all_btn)
        row.addWidget(button("",self.show_help,"info","flat","使用帮助"))
        right.addWidget(status)
        self.short=[]
        for seq,fn in [("F5",self.scan),("Ctrl+F",self.search.setFocus),("Ctrl+O",self.choose),
                       ("Ctrl+,",self.open_settings),("Ctrl+Z",self.undo),("Ctrl+A",self.all_btn.click),
                       ("Esc",lambda:self.import_popup.close_popup(True) if self.import_popup.isVisible() else self.grid.select(set()))]:
            key=QShortcut(QKeySequence(seq),self)
            key.activated.connect(fn)
            self.short.append(key)
        self.update_sources()
        self.rebuild_labels()
        self.filter()
        self.mark_tab()
        self.poll=QTimer(self)
        self.poll.setInterval(3800)
        self.poll.timeout.connect(self.interim)
        self.refresh_import_alerts()
        if smb.load_session(self.catalog.folder) is not None:
            self.status.setText("检测到上次未关闭的临时 SMB 共享，请点击“导入 → 手机传图”一键清理。")
        if self.sources:
            self.startup_refresh=True
            self.stack.setCurrentWidget(self.tip)
            self.tip.setText("正在载入本机图库…")
            self.reload()

    def toggle_collections(self):
        self.collection_panel.setVisible(self.collection_panel.isHidden())
        self.update_collection_title()

    def update_collection_title(self):
        self.collection_btn.set_chevron(not self.collection_panel.isHidden())

    def restrict_selection(self):
        self.grid.select(self.grid.selected.intersection(it.id for it in self.grid.data))

    def clear_condition(self,selector):
        selector.setCurrentIndex(0)
        self.filter()

    def set_media_type(self,value):
        val=value if value in self.type_actions else ""
        self.media_type=val
        act=self.type_actions[val]
        act.setChecked(True)
        self.type_btn.setText(act.text()+" ")
        self.type_btn.setIcon(icon("down",style.palette()["muted"]))
        self.filter()

    def _sync_type_btn(self):
        act=self.type_actions.get(self.media_type,self.type_actions[""])
        act.setChecked(True)
        self.type_btn.setText(act.text()+" ")
        self.type_btn.setIcon(icon("down",style.palette()["muted"]))

    def reset_filters(self):
        self.search.clear()
        self.timer.stop()
        self.media_type=""
        self._sync_type_btn()
        for selector in self.chips:
            selector.setCurrentIndex(0)
        self.filter()

    def update_filter_bar(self,empty,by_import):
        self.filter_btn.setVisible(not empty)
        self.filters.setVisible(not empty and self.filter_btn.isChecked())
        self.summary.setVisible(not empty)
        self.state_filter.setVisible(self.tab not in ("missing","issue"))
        self.issue_filter.setVisible(self.tab=="issue")
        self.sort.setVisible(self.tab!="recent")
        for segment in self.group.buttons():
            segment.setVisible(not by_import)
        active=0
        for selector,chip in self.chips.items():
            enabled=not selector.isHidden() and selector.currentIndex()>0
            chip.setVisible(enabled)
            if enabled:
                active+=1
                text=selector.currentText()
                chip.setText(chip.fontMetrics().elidedText(text,Qt.ElideRight,108)+"  ×")
                chip.setToolTip("移除筛选 · "+(selector.currentData(Qt.ToolTipRole) or text))
        self.source_filter.setToolTip(self.source_filter.currentData(Qt.ToolTipRole) or "全部来源")
        self.filter_btn.setText(" 筛选"+(f"  {active}" if active else ""))

    def section_label(self,text):
        row=layout(margins=(12,0,3,0))
        lbl=label(text,"navSection")
        lbl.setFixedHeight(23)
        lbl.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        row.addWidget(lbl,1)
        return row

    def nav_btn(self,key,name,glyph,box):
        b=NavRow(name,glyph,lambda:self.navigate(key),name,checkable=True)
        self.nav[key]=(b,name,glyph)
        box.addWidget(b)
        return b

    def update_nav_counts(self):
        counts=dict(issue=0,dup=0,missing=0)
        for item in self.items:
            if item.missing:
                counts["missing"]+=1
            else:
                if item.issue_category:
                    counts["issue"]+=1
                if item.duplicates:
                    counts["dup"]+=1
        for key,n in counts.items():
            b,_,_=self.nav[key]
            b.set_count(n)

    def update_sources(self):
        self.sources=self.catalog.sources()
        self.source_btn.set_count(len(self.sources))
        prev=self.source_filter.currentData()
        self.source_filter.clear()
        self.source_filter.addItem("全部来源",0)
        names=[(Path(s["root"]).name or s["root"])[:10] for s in self.sources]
        counts=Counter(n.casefold() for n in names)
        for s,name in zip(self.sources,names):
            if counts[name.casefold()]>1:
                name=f'#{s["id"]} {name}'
            name+=(" · 归档" if s["archive"] else "")+(" · 离线" if s["status"]=="离线" else "")
            self.source_filter.addItem(name,s["id"])
            self.source_filter.setItemData(self.source_filter.count()-1,s["root"],Qt.ToolTipRole)
        self.source_filter.setCurrentIndex(max(0,self.source_filter.findData(prev)))
        self.source_filter.view().setMinimumWidth(max(138,min(368,self.source_filter.view().sizeHintForColumn(0)+32)))

    def rebuild_labels(self):
        for key in list(self.nav):
            if isinstance(key,int):
                del self.nav[key]
        for box in self.collections.values():
            while box.count():
                box.takeAt(0).widget().deleteLater()
        self.labels=self.catalog.labels()
        self.update_collection_title()
        for lid,k,name in self.labels:
            b=self.nav_btn(lid,name,k,self.collections[k])
            b.setContextMenuPolicy(Qt.CustomContextMenu)
            b.customContextMenuRequested.connect(lambda p,i=lid:self.label_menu(i))
        if self.tab not in self.nav:
            self.tab="all"
        self.mark_tab()

    def mark_tab(self):
        for k,(b,name,glyph) in self.nav.items():
            b.setChecked(k==self.tab)
            b.refresh_style()
        self.heading.setText(self.nav[self.tab][1])
        self.heading.setToolTip(self.heading.text())

    def open_settings(self):
        dlg=SettingsDialog(self,self.catalog.folder,self.settings,self.initial_decode)
        dlg.changed.connect(self.apply_settings)
        dlg.exec()
        dlg.deleteLater()

    def toggle_import_popup(self):
        if self.busy():
            return
        if self.import_popup.isVisible():
            self.import_popup.close_popup(restore_focus=True)
            return
        self.refresh_import_alerts()
        QApplication.instance().installEventFilter(self)
        self.import_popup.open_at(self.add_btn,self)

    def _on_import_popup_closed(self,restore_focus):
        app=QApplication.instance()
        if app:
            app.removeEventFilter(self)
        if restore_focus:
            self.add_btn.setFocus()

    def eventFilter(self,obj,event):
        if self.import_popup.isVisible() and event.type()==QEvent.MouseButtonPress:
            gp=event.globalPosition().toPoint() if hasattr(event,"globalPosition") else event.globalPos()
            lp_pop=self.import_popup.mapFromGlobal(gp)
            lp_btn=self.add_btn.mapFromGlobal(gp)
            if not self.import_popup.rect().contains(lp_pop) and not self.add_btn.rect().contains(lp_btn):
                self.import_popup.close_popup(restore_focus=True)
                # Consume the dismissal press before the underlying control takes focus.
                return True
        return super().eventFilter(obj,event)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,"import_popup") and self.import_popup.isVisible():
            self.import_popup.open_at(self.add_btn,self)
        if hasattr(self,"import_dot"):
            self._place_import_dot()

    def _place_import_dot(self):
        self.import_dot.move(max(0,self.add_btn.width()-11),3)

    def refresh_import_alerts(self):
        smb_pending=smb.load_session(self.catalog.folder) is not None
        icloud_pending=False
        try:
            icloud_pending=any(b.get("status")!="done" for b in icloud.list_batches(self.catalog))
        except Exception:
            icloud_pending=False
        self.import_popup.set_alerts(smb_pending=smb_pending,icloud_pending=icloud_pending)
        tips=[]
        if smb_pending:
            tips.append("待清理临时 SMB 共享")
        if icloud_pending:
            tips.append("待复查未完成的 iCloud 下载批次")
        if tips:
            t=style.palette()
            self.import_dot.setStyleSheet(
                f"background:{t['note_fg']};border:1.5px solid {t['accent']};border-radius:4px;"
            )
            self._place_import_dot()
            self.import_dot.show()
            msg="导入（"+"；".join(tips)+"）"
            self.add_btn.setToolTip(msg)
            self.add_btn.setAccessibleName(msg)
        else:
            self.import_dot.hide()
            msg="添加文件夹、手机传图或 iCloud 照片"
            self.add_btn.setToolTip(msg)
            self.add_btn.setAccessibleName(msg)

    def open_icloud(self):
        if self.busy():
            return
        dlg=ICloudDialog(self,self.catalog)
        todo=next((b for b in dlg.batches if b["status"]!="done"),None)
        if todo:
            dlg.current_batch_id=todo["id"]
            dlg.reload_batches()
            dlg.tabs.setCurrentIndex(2)
        dlg.libraryChanged.connect(self._on_icloud_library_changed)
        dlg.openBatchRequested.connect(self.open_archive_batch)
        dlg.exec()
        dlg.deleteLater()
        self.refresh_import_alerts()

    def open_transfer(self):
        if self.busy():
            return
        picker=TransferChoiceDialog(self,self.catalog)
        ok=picker.exec()
        choice=picker.choice
        picker.deleteLater()
        if not ok or not choice:
            self.refresh_import_alerts()
            return
        if choice=="smb":
            dlg=SmbTransferDialog(self,self.catalog)
        else:
            dlg=TransferDialog(self,self.catalog)
        dlg.libraryChanged.connect(self._on_icloud_library_changed)
        dlg.openBatchRequested.connect(self.open_archive_batch)
        dlg.exec()
        dlg.deleteLater()
        self.refresh_import_alerts()

    def open_archive_batch(self,batch_id):
        self.navigate("archive_center")
        self.archive_center.open_batch(batch_id)

    def return_to_wall(self):
        saved,self._saved_wall=self._saved_wall,None
        if not saved:
            self.navigate("all")
            return
        tab,media_type,search_txt,src_idx,state_idx,issue_idx,scroll_val,anchor_val,selected_ids=saved
        self.tab=tab
        self.media_type=media_type
        self._sync_type_btn()
        self.page_stack.setCurrentWidget(self.wall_page)
        self.mark_tab()
        self.search.blockSignals(True)
        self.search.setText(search_txt)
        self.search.blockSignals(False)
        self.timer.stop()
        self.source_filter.setCurrentIndex(min(src_idx,self.source_filter.count()-1))
        self.state_filter.setCurrentIndex(min(state_idx,self.state_filter.count()-1))
        self.issue_filter.setCurrentIndex(min(issue_idx,self.issue_filter.count()-1))
        self.filter(False)
        self.grid.select(selected_ids)
        self.grid.anchor=anchor_val
        self.grid.verticalScrollBar().setValue(scroll_val)
        self.grid.setFocus()

    def _on_icloud_library_changed(self):
        self.update_sources()
        self.reload()
        self.refresh_import_alerts()

    def apply_settings(self,new_settings):
        old_theme=self.settings.get("theme")
        self.settings=dict(new_settings)
        if new_settings.get("theme")!=old_theme:
            style.theme(QApplication.instance(),new_settings["theme"])
            self.mark_tab()
            style.refresh_icons(self)
            for row in self.findChildren(NavRow):
                row.refresh_style()
            self._sync_type_btn()
            self.search_action.setIcon(icon("search",style.MUTED))
            self.grid.refresh_theme()
            self.archive_center.refresh_theme()
            self.import_popup.refresh_theme()
            self.refresh_import_alerts()
            for dlg in self.findChildren(SettingsDialog):
                dlg.refresh_theme()
            for dlg in self.findChildren(ICloudDialog):
                dlg.refresh_theme()
            for dlg in self.findChildren(TransferDialog):
                dlg.refresh_theme()
            for dlg in self.findChildren(TransferChoiceDialog):
                dlg.refresh_theme()
            for dlg in self.findChildren(SmbTransferDialog):
                dlg.refresh_theme()

    def navigate(self,tab):
        if tab=="archive_center":
            if self.tab!="archive_center":
                self._saved_wall=(
                    self.tab,
                    self.media_type,
                    self.search.text(),
                    self.source_filter.currentIndex(),
                    self.state_filter.currentIndex(),
                    self.issue_filter.currentIndex(),
                    self.grid.verticalScrollBar().value(),
                    self.grid.anchor,
                    set(self.grid.selected),
                )
            self.tab="archive_center"
            self.mark_tab()
            self.all_btn.setVisible(False)
            self.page_stack.setCurrentWidget(self.archive_center)
            self.archive_center.activate()
            return
        self.page_stack.setCurrentWidget(self.wall_page)
        if "missing" in (tab,self.tab):
            self.grid.select(set())
        self.tab=tab
        self.media_type=""
        self._sync_type_btn()
        self.mark_tab()
        self.search.clear()
        self.timer.stop()
        self.source_filter.setCurrentIndex(0)
        self.state_filter.setCurrentIndex(0)
        self.issue_filter.setCurrentIndex(0)
        self.filter()

    def lookup_places(self,coordinates):
        def resolve(control):
            places={}
            for gps in coordinates:
                control.check()
                places[gps]=geocoder.lookup(gps).casefold()
            return places
        self.geocoding=Task(self,resolve)
        self.geocoding.finished.connect(self.places_ready)
        self.geocoding.start()

    def places_ready(self):
        job,self.geocoding=self.geocoding,None
        job.deleteLater()
        if job.stopped:
            return
        if job.error:
            self.status.setText("地点匹配未完成 · "+job.error)
            return
        self.places.update(job.result)
        if self.search.text().strip():
            self.filter(False)

    def filter(self,reset=True):
        term=self.search.text().casefold().strip()
        tagmatches={i for i,_,n in self.labels if term in n.casefold()}
        sid=self.source_filter.currentData()
        state=self.state_filter.currentData()
        issue_kind=self.issue_filter.currentData()
        changed=self.scope_base is not self.items
        if changed:
            self.update_nav_counts()
        if sid!=self.scope_id:
            self.grid.selected.clear()
        if changed or sid!=self.scope_id:
            self.scope_id=sid
            self.scope_base=self.items
            self.scope_items=([view for it in self.items
                               if (view:=it.at_source(sid,self.tab=="missing")) is not None]
                              if sid else self.items)
        if self.grid.selected:
            self.grid.selected.intersection_update(it.id for it in self.scope_items if it.missing==(self.tab=="missing"))
        unresolved=set()
        def matches(f):
            if term in f.path.casefold() or term in f.model.casefold():
                return True
            if not f.gps:
                return False
            if f.gps not in self.places:
                unresolved.add(f.gps)
                return False
            return term in self.places[f.gps]
        def include(it):
            if (self.tab=="missing")!=it.missing or (it.kind=="extra" and self.tab!="issue"):
                return False
            if self.tab not in ("missing","issue") and state=="online" and not it.available:
                return False
            if self.tab not in ("missing","issue") and state=="offline" and it.available:
                return False
            if self.media_type and it.kind!=self.media_type:
                return False
            if self.tab=="favorite" and not it.favorite:
                return False
            if self.tab=="dup" and not it.duplicates:
                return False
            if self.tab=="issue":
                if not it.issue_category:
                    return False
                if issue_kind and it.issue_category!=issue_kind:
                    return False
            if isinstance(self.tab,int) and self.tab not in it.labels:
                return False
            if term and term not in it.stamp and not (tagmatches and tagmatches.intersection(it.labels)):
                return term in it.issue or any(matches(f) for f in it.files if not sid or f.source==sid)
            return True
        by_import=self.tab=="recent" or self.sort.currentIndex()==2
        rows=[it for it in self.scope_items if include(it)]
        desc=by_import or self.sort.currentIndex()!=1
        def order(it):
            t=it.main.imported if by_import else it.stamp
            return t or ("" if desc else "~"),it.id
        rows.sort(key=order,reverse=desc)
        mode=[10,7,4][self.group.checkedId()]
        if by_import:
            mode=19
        self.grid.set_items(rows,mode,by_import,reset)
        self.jump.clear()
        self.jump.addItem("跳转日期",None)
        for date in self.grid.start_y:
            if not date or len(date)==(4 if mode==4 else 7):
                self.jump.addItem(date or "日期待确认",date)
        if unresolved and not self.geocoding:
            self.lookup_places(unresolved)
        self.count.setText(f"· {len(rows):,} 项"+(" · 匹配地点中" if unresolved else ""))
        empty=not self.sources and not self.items
        self.update_filter_bar(empty,by_import)
        self.search.setVisible(not empty)
        self.refresh.setVisible(not empty)
        self.all_btn.setVisible(bool(rows) and self.tab not in ("missing","archive_center"))
        self.archive_button.setEnabled(bool(rows or self.grid.selected) and self.tab!="missing" and not self.job)
        if empty:
            self.stack.setCurrentWidget(self.welcome)
        elif not rows:
            self.stack.setCurrentWidget(self.tip)
            self.tip.setText("正在扫描…" if self.job else "正在离线匹配地点…" if unresolved else
                             "没有缺失的文件" if self.tab=="missing" and not term else
                             "没有待整理的问题" if self.tab=="issue" and not term and not issue_kind else
                             "没有匹配的项目")
        else:
            self.stack.setCurrentWidget(self.grid)
        self.update_actions()

    def go_to(self,index):
        date=self.jump.itemData(index)
        if date is not None:
            self.grid.verticalScrollBar().setValue(self.grid.start_y.get(date,0))

    def toggle_select_all(self):
        if self.tab=="missing" or not self.grid.data:
            return
        scope={it.id for it in self.grid.data}
        if scope<=self.grid.selected:
            self.grid.select(self.grid.selected-scope)
        else:
            self.grid.select(self.grid.selected|scope)

    def _update_all_btn(self):
        scope={it.id for it in self.grid.data}
        all_selected=bool(scope) and scope<=self.grid.selected
        self.all_btn.setText(" 取消全选当前范围" if all_selected else " 全选当前范围")
        glyph="close" if all_selected else "check"
        self.all_btn.setProperty("glyph",glyph)
        self.all_btn.setIcon(icon(glyph,style.MUTED))

    def update_actions(self):
        self._update_all_btn()
        self.actions.setVisible(bool(self.grid.selected) and self.tab!="missing")
        if not self.grid.selected:
            return
        items=self.chosen()
        outside=len(self.grid.selected.difference(it.id for it in self.grid.data))
        self.restrict_action.setVisible(bool(outside))
        self.selection.setText(f"已选 {len(items):,} 项"+(f"（视图外 {outside}）" if outside else ""))
        self.fav_btn.setText("取消收藏" if all(it.favorite for it in items) else "收藏")
        can_pair=(len(items)==1 and (items[0].kind=="live" or items[0].candidate)) or (
            len(items)==2 and {it.kind for it in items}=={"photo","video"})
        self.pair_button.setVisible(bool(can_pair) and not any(it.partial_view for it in items))
        self.pair_button.setText("拆分实况" if items and items[0].kind=="live" else "配成实况")
        deletable=any(it.main.available and it.kind!="extra" for it in items)
        self.del_btn.setEnabled(deletable)
        self.del_btn.setToolTip("移入系统回收站 · Delete" if deletable else "所选项目均为离线或暂不可回收")

    def chosen(self):
        return [it for it in self.scope_items if it.id in self.grid.selected]

    def busy(self):
        if self.job or self.loading:
            self.status.setText("当前任务还在进行，请稍后操作。")
            return True
        return False

    def choose(self):
        if not self.busy():
            name=QFileDialog.getExistingDirectory(self,"添加照片和视频文件夹")
            if name:
                self.add_dirs([name])

    def dragEnterEvent(self,e):
        if e.mimeData().hasUrls() and any(u.isLocalFile() for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self,e):
        if self.busy():
            return
        paths=[u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile() and Path(u.toLocalFile()).is_dir()]
        if paths:
            self.add_dirs(paths)
            e.acceptProposedAction()
        else:
            warn(self,"请拖入包含照片或视频的文件夹。")

    def add_dirs(self,paths):
        ids=set()
        for path in paths:
            try:
                ids.add(self.catalog.add_source(path))
            except Exception as e:
                warn(self,e)
        if ids:
            self.update_sources()
            self.source_filter.setCurrentIndex(0)
            self.navigate("all")
            self.scan(ids)

    def manage(self):
        if self.busy():
            return
        d=SourceDialog(self,self.catalog)
        ok=d.exec()
        if ok or d.dirty:
            self.update_sources()
            self.grid.select(set())
            self.scan()
        d.deleteLater()

    def pause(self):
        if self.job:
            evt=self.job.control.paused
            if evt.is_set():
                evt.clear()
                self.pause_btn.setText("暂停")
            else:
                evt.set()
                self.pause_btn.setText("继续")
                self.status.setText("扫描已暂停")

    def scan(self,ids=None,*,startup=False):
        if self.busy():
            return
        if not self.sources:
            self.items=[]
            self.filter()
            return
        self.job=Task(self,lambda ctl:self.catalog.scan(ctl,ids,revalidate=not startup))
        self.job.progress.connect(self.on_progress)
        self.job.finished.connect(self.scan_finished)
        self.pause_btn.setText("暂停")
        for w in [self.pause_btn,self.stop,self.progress]:
            w.show()
        self.refresh.setEnabled(False)
        self.add_btn.setEnabled(False)
        self.status.setText("正在检查照片来源…")
        self.progress.setRange(0,0)
        self.poll.start()
        self.filter(False)
        self.job.start()

    def on_progress(self,msg,done,total):
        self.status.setText(msg)
        progress(self.progress,done,total)

    def scan_finished(self):
        job,self.job=self.job,None
        self.poll.stop()
        for w in [self.pause_btn,self.stop,self.progress]:
            w.hide()
        self.refresh.setEnabled(True)
        self.add_btn.setEnabled(True)
        if job.error:
            warn(self,job.error)
        self.status.setText(job.result or "已停止，可刷新继续。已完成的记录保留。")
        job.deleteLater()
        self.update_sources()
        self.grid.cache.clear()
        self.reload()

    def interim(self):
        if not self.loading and len(self.items)<10000:
            self.reload()

    def reload(self):
        if self.loading:
            self.need_refresh=True
            return
        self.loading=Task(self,lambda ctl:self.catalog.all_items())
        self.loading.finished.connect(self.loaded)
        self.loading.start()

    def loaded(self):
        task,self.loading=self.loading,None
        task.deleteLater()
        if task.error:
            warn(self,task.error)
        else:
            self.items=task.result
            self.filter(False)
            if self.tab=="archive_center":
                self.archive_center.refresh_if_idle()
        if self.need_refresh:
            self.need_refresh=False
            self.reload()
        elif self.startup_refresh:
            self.startup_refresh=False
            self.scan(startup=True)

    def create_label(self,k,attach=False):
        name,ok=QInputDialog.getText(self,"新建相册" if k=="album" else "新建标签","请输入名称")
        if not ok or not name.strip():
            return
        try:
            lid=self.catalog.new_label(k,name)
            self.collection_panel.show()
            self.rebuild_labels()
            if attach or (self.grid.selected and confirm(self,"加入所选项目",f"将已选的 {len(self.grid.selected)} 项加入“{name}”吗？","加入")):
                self.apply_label(lid,True)
        except Exception as exc:
            warn(self,exc)

    def label_menu(self,lid):
        menu=QMenu(self)
        rename=menu.addAction("重命名")
        delete=menu.addAction("删除相册或标签")
        action=menu.exec(self.cursor().pos())
        if action==rename:
            name,ok=QInputDialog.getText(self,"重命名","名称",text=self.nav[lid][1])
            if not ok:
                return
        elif action==delete and confirm(self,"移除分类","仅移除分类和关联记录，不删除原始文件。","移除"):
            name=None
        else:
            return
        try:
            self.catalog.change_label(lid,name)
            self.rebuild_labels()
            self.reload()
        except Exception as exc:
            warn(self,exc)

    def tag_menu(self):
        items=self.chosen()
        menu=QMenu(self)
        for k,name in (("album","相册"),("tag","标签")):
            menu.addAction("＋ 新建"+name+"并加入",lambda checked=False,k=k:self.create_label(k,True))
            for lid,t,title in self.labels:
                if k==t:
                    add=not all(lid in it.labels for it in items)
                    menu.addAction(("加入  " if add else "移出  ")+title,lambda checked=False,lid=lid,a=add:self.apply_label(lid,a))
            menu.addSeparator()
        menu.exec(self.cursor().pos())

    def _confirm_hidden(self):
        outside=len(self.grid.selected.difference(it.id for it in self.grid.data))
        return not outside or confirm(self,"核对选择范围",
            f"有 {outside} 项在当前视图之外。要同时修改这些项目吗？","修改全部选中项")

    def apply_label(self,lid,add):
        if not self._confirm_hidden():
            return
        self.catalog.annotate(self.chosen(),lid,add)
        self.status.setText("已更新  ·  "+self.nav[lid][1])
        self.filter(False)

    def favorite(self,items=None):
        if not items and not self._confirm_hidden():
            return
        items=items or self.chosen()
        if not items:
            return
        self.catalog.annotate(items,on=not all(it.favorite for it in items))
        self.filter(False)

    def correct(self):
        if not self._confirm_hidden():
            return
        items=self.chosen()
        if not items:
            return
        dlg=TimeDialog(self,items)
        if dlg.exec():
            self.catalog.adjust(dlg.changes)
            self.update_nav_counts()
            self.status.setText(f"已修正 {len(dlg.changes)} 项  ·  Ctrl+Z 撤销校时")
            self.filter(False)
        dlg.deleteLater()

    def undo(self):
        if self.catalog.undo():
            self.status.setText("已撤销上次校时")
            self.reload()
        else:
            self.status.setText("没有可撤销的校时")

    def pair(self,reset=False,ignore=False):
        if not self._confirm_hidden():
            return
        items=self.chosen()
        if not items or self.busy():
            return
        if any(it.partial_view for it in items):
            return warn(self,"这张实况照片的组件分布在不同来源，请清除来源筛选后管理配对。")
        a=items[0]
        if reset or ignore:
            self.catalog.pair(a,reset=reset)
        elif len(items)==1 and a.kind=="live":
            self.catalog.pair(a)
        else:
            b=items[1] if len(items)>1 else next((it for it in self.scope_items if any(f.id==a.candidate for f in it.files)),None)
            if not b or {a.kind,b.kind}!={"photo","video"}:
                return
            if not confirm(self,"手动配对",f"将以下两个文件作为一张实况照片显示和归档吗？\n\n{a.main.path}\n{b.main.path}","配对"):
                return
            self.catalog.pair(a,b)
        self.grid.select(set())
        self.reload()

    def view(self,index):
        if self.grid.data:
            dlg=Viewer(self,self.grid.data,index,self.catalog,self.settings)
            dlg.changed.connect(self.grid.viewport().update)
            dlg.exec()
            index=dlg.index
            dlg.deleteLater()
            if dlg.modified:
                self.grid.select(set())
                self.update_sources()
                self.reload()
                return
            self.filter(False)
            if self.grid.data:
                self.grid.anchor=min(index,len(self.grid.data)-1)
                self.grid.scroll_to_index(self.grid.anchor)
                self.grid.setFocus()

    def context(self,index,pos):
        menu=QMenu(self)
        menu.addAction("打开查看",lambda:self.view(index))
        if self.tab=="missing":
            menu.addAction("刷新来源",self.scan)
            menu.exec(pos)
            return
        menu.addAction("打开所在文件夹",lambda:reveal(Path(self.grid.data[index].main.path).parent))
        menu.addSeparator()
        for text,fn in [(self.fav_btn.text(),self.favorite),("相册与标签",self.tag_menu),("修正拍摄时间",self.correct)]:
            menu.addAction(text,fn)
        if self.pair_button.isVisible():
            menu.addAction(self.pair_button.text(),self.pair)
        if len(self.grid.selected)==1:
            if self.grid.data[index].warning:
                menu.addAction("作为独立文件",lambda:self.pair(ignore=True))
            if any(f.partner for f in self.grid.data[index].files):
                menu.addAction("恢复自动配对",lambda:self.pair(reset=True))
        menu.addAction("归档",self.archive)
        menu.addSeparator()
        deletable=any(it.main.available and it.kind!="extra" for it in self.chosen())
        act=menu.addAction("移入回收站…",self.delete_selected)
        act.setEnabled(deletable)
        menu.exec(pos)

    def delete_selected(self):
        if self.busy() or self.tab=="missing" or not self.grid.selected:
            return
        items=self.chosen()
        if not items:
            return
        outside=len(self.grid.selected.difference(it.id for it in self.grid.data))
        ok,batch=run_check(self,"核对回收范围",lambda ctl:recycle.inspect_batch_removal(
            self.catalog,items,outside=outside,control=ctl))
        if not ok:
            return
        if len(batch.requests)==1 and not batch.skipped and not batch.outside:
            dlg=RecycleDialog(self,batch.requests[0])
        else:
            dlg=BatchRecycleDialog(self,batch)
        accepted=dlg.exec()
        dlg.deleteLater()
        if not accepted:
            return
        self.job=Task(self,lambda ctl:recycle.execute_batch_removal(self.catalog,batch,control=ctl))
        self.job.progress.connect(self.on_progress)
        self.job.finished.connect(self.delete_finished)
        self.stop.show()
        self.progress.show()
        self.refresh.setEnabled(False)
        self.add_btn.setEnabled(False)
        self.actions.setEnabled(False)
        self.status.setText("正在将所选项目移入回收站…")
        self.progress.setRange(0,max(1,len(batch.requests)))
        self.progress.setValue(0)
        self.job.start()

    def delete_finished(self):
        job,self.job=self.job,None
        self.stop.hide()
        self.progress.hide()
        self.refresh.setEnabled(True)
        self.add_btn.setEnabled(True)
        self.actions.setEnabled(True)
        res=job.result
        err=job.error
        job.deleteLater()
        if err:
            warn(self,err)
            self.update_sources()
            self.reload()
            return
        removed_ids=res["removed_ids"]
        if removed_ids:
            self.grid.selected.difference_update(removed_ids)
        if res["failure"]:
            title="仅回收了部分文件" if res["removed_files"] else "未能回收文件"
            QMessageBox.warning(self,title,res["failure"])
        parts=[f"已将 {res['removed_items']:,} 项（{res['removed_files']:,} 个文件）移入回收站"]
        if res["skipped"]:
            parts.append(f"跳过 {res['skipped']:,} 项")
        if res["stopped"]:
            parts.append("已停止")
        elif res["failure"]:
            parts.append("遇错已停止")
        self.status.setText("  ·  ".join(parts))
        self.grid.cache.clear()
        self.update_sources()
        self.reload()

    def more(self):
        menu=QMenu(self)
        menu.addAction("归档…",self.archive).setEnabled(bool(self.grid.data or self.grid.selected) and self.tab!="missing" and not self.job)
        menu.addAction("设置…\tCtrl+,",self.open_settings)
        menu.addSeparator()
        menu.addAction("管理照片来源",self.manage)
        menu.addAction("撤销上次校时",self.undo)
        menu.addAction("备份图库记录",self.backup)
        menu.addAction("查看归档清单",self.logs)
        menu.addAction("打开本地数据目录",lambda:reveal(self.catalog.folder))
        menu.exec(self.cursor().pos())

    def logs(self):
        p=self.catalog.folder/"归档记录"
        p.mkdir(exist_ok=True)
        reveal(p)

    def backup(self):
        path,_=QFileDialog.getSaveFileName(self,"备份本地图库记录","图库记录.sqlite3","SQLite (*.sqlite3)")
        if path:
            try:
                if Path(path).exists():
                    raise ValueError("请选择新的备份文件名，已有文件不会被覆盖")
                self.catalog.backup(path)
                self.status.setText("已保存图库记录备份，原片需单独归档。")
            except Exception as exc:
                warn(self,exc)

    def archive(self):
        if self.timer.isActive():
            self.timer.stop()
            self.filter()
            return
        if self.busy() or self.tab=="missing":
            return
        items=self.chosen() if self.grid.selected else self.grid.data
        if not items:
            return warn(self,"当前没有可以归档的项目")
        pref=self.catalog.folder/"last-target.txt"
        path=pref.read_text(encoding="utf8") if pref.exists() else ""
        if self.grid.selected:
            outside=len(self.grid.selected.difference(it.id for it in self.grid.data))
            if outside and not confirm(self,"核对选择范围",f"已选项目中有 {outside} 项在当前视图之外。将全部 {len(items)} 项放入预览吗？","继续预览"):
                return
        full_scope=(
            not self.grid.selected
            and self.tab=="all"
            and not self.media_type
            and not self.search.text().strip()
            and not self.source_filter.currentData()
            and not self.state_filter.currentData()
            and not self.issue_filter.currentData()
        )
        fs_parts=[]
        if self.media_type:
            fs_parts.append(f"type={self.media_type}")
        if self.tab!="all":
            fs_parts.append(f"tab={self.tab}")
        if self.search.text().strip():
            fs_parts.append(f"search={self.search.text().strip()}")
        if self.state_filter.currentData():
            fs_parts.append(f"state={self.state_filter.currentData()}")
        if self.issue_filter.currentData():
            fs_parts.append(f"issue={self.issue_filter.currentData()}")
        dlg=ArchiveDialog(
            self,self.catalog,items,
            "已选项目" if self.grid.selected else ("全部项目" if full_scope else "当前筛选范围"),path,
            mode=archive.MODE_ALL if full_scope else archive.MODE_MANUAL,
            entry_point="library",
            source_id=int(self.source_filter.currentData() or 0),
            full_scope=full_scope,
            selection_mode=archive.SCOPE_FULL if full_scope else (archive.SCOPE_SELECTED if self.grid.selected else archive.SCOPE_FILTERED),
            filter_summary=",".join(fs_parts),
        )
        dlg.exec()
        if dlg.result_info:
            pref.write_text(dlg.result_info["target"],encoding="utf8")
            self.status.setText(archive.result_summary(dlg.result_info))
            self.update_sources()
            self.grid.select(set())
            self.reload()
        jump_bid=dlg.open_batch_requested
        dlg.deleteLater()
        if jump_bid:
            self.open_archive_batch(jump_bid)

    def show_help(self):
        QMessageBox.information(self,"使用帮助  ·  "+VERSION,
            "1   点击右上角“导入”可选择“添加文件夹”、“手机传图”或“iCloud 照片”，也可直接拖入本地文件夹。iCloud 网页原片请先下载并解压。外接盘变动后按 F5 刷新。\n\n"
            "2   双击打开。滚轮或左右键翻页，Ctrl + 滚轮缩放，长按照片或按住空格播放实况，F 收藏，Delete 确认删除（Enter 确认，Esc 取消），F11 全屏，Esc 返回。\n\n"
            "3   单击选中，Ctrl 多选，Shift 连选，“全选当前范围”/ Ctrl+A 再次点击可取消全选，Esc 清空。切换左侧视图自动重置筛选（保留排序、分组与缩放）。“全部项目”等视图可通过“筛选 → 全部状态”筛选在线或离线；“待整理”排除纯离线项，支持按问题类型筛选。选中后可在选择栏点击“更多 → 删除”、右键或按 Delete 批量移入回收站。右键看详情、校时、管理实况。选中一张照片和一个视频可手动配对。按 Ctrl+, 打开设置切换配色与解码方式。\n\n"
            "4   按年月归档默认使用已选项目，未选择时使用当前筛选结果。预览后确认才复制。日期未知、实况缺件默认暂缓。\n\n"
            "5   归档目录会自动加入来源。详情中可逐份移入回收站。外部删除全部副本后，刷新可在“缺失文件”中查看。\n\n"
            "图库记录和缓存保存在本机。iCloud 盘点不登录 Apple 账户，仅读取本机可见目录状态。")

    def closeEvent(self,event):
        if hasattr(self,"import_popup") and self.import_popup.isVisible():
            self.import_popup.close_popup(restore_focus=False)
        if self.job or self.loading or self.geocoding or self.archive_center.is_busy() or self.archive_center._retiring_jobs:
            if self.geocoding:
                self.geocoding.control.cancel.set()
            if self.job:
                self.job.control.cancel.set()
            self.archive_center.shutdown(wait=False)
            self.status.setText("正在安全结束任务…")
            event.ignore()
            QTimer.singleShot(400,self.close)
            return
        self.archive_center.shutdown()
        self.grid.close_pool()
        event.accept()
