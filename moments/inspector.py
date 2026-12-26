"""Scrollable inspector and explicit, per-path confirmation."""
import json
from pathlib import Path
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QScrollArea,QWidget,QSizePolicy,QDialog,QLabel,
                               QFrame,QPushButton,QTextEdit)
from PySide6.QtGui import QTextOption

from . import geocoder,media,style
from .style import label,layout,panel,button,icon
from .dialogs import reveal
from .recycle import local_pairs


class Elided(QLabel):
    def __init__(self,text,role=""):
        super().__init__()
        self.setTextFormat(Qt.PlainText)
        self.setObjectName(role)
        self.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        self.setMinimumWidth(15)
        self.original=text
        self.setToolTip(text)
        self.setText(text)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.setText(self.fontMetrics().elidedText(self.original,Qt.ElideMiddle,self.width()-2))


def tiny_icon(name):
    x=label()
    x.setPixmap(icon(name,style.palette()["inspector_icon"]).pixmap(16,16))
    return x


class Inspector(QScrollArea):
    def __init__(self,catalog,remove):
        super().__init__()
        self.labels=catalog.labels()
        with catalog.db() as db:
            self.archives={row[0] for row in db.execute("SELECT id FROM sources WHERE archive=1")}
        self.remove=remove
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.NoFocus)
        self.setObjectName("inspector")
        t=style.palette()
        self.setStyleSheet(f"""
          QScrollArea#inspector,QWidget#sheet {{background:{t['inspector_bg']};border:none}}
          QScrollBar:vertical {{background:{t['inspector_bg']};width:8px}}
          QScrollBar::handle:vertical {{background:{t['inspector_mini_hover']}}}
          QLabel {{font-size:13px;color:{t['inspector_text']}}}
          QLabel#hero {{font-size:19px;font-weight:bold;color:{t['inspector_text']}}}
          QLabel#sub {{color:{t['inspector_sub']};font-size:12px}}
          QLabel#datum {{color:{t['inspector_datum']};font-size:12px}}
          QLabel#section {{color:{t['inspector_section']};font-size:14px;font-weight:bold}}
          QLabel#state {{color:{t['inspector_state']};font-size:12px}}
          QLabel#attention {{color:{t['inspector_alert']};font-size:12px}}
          QFrame#rule {{background:{t['inspector_rule']}}}
          QFrame#place {{background:{t['inspector_card']};border-radius:8px}}
          QPushButton#mini,QPushButton#trash {{padding:4px;border:0;background:transparent;border-radius:5px}}
          QPushButton#mini:hover {{background:{t['inspector_mini_hover']}}}
          QPushButton#trash:hover {{background:#633942}}
          QPushButton#groupTrash {{background:transparent;color:#efb3ad;border:none;font-size:12px;padding:3px 7px}}
          QPushButton#groupTrash:hover {{background:#59383d}}
        """)

    def section(self,name,glyph,value="",alert=False):
        line=QFrame()
        line.setObjectName("rule")
        line.setFixedHeight(1)
        self.col.addSpacing(7)
        self.col.addWidget(line)
        self.col.addSpacing(7)
        row=layout()
        row.addWidget(tiny_icon(glyph))
        row.addWidget(label(name,"section"),1)
        if value:
            row.addWidget(label(value,"attention" if alert else "state"))
        self.col.addLayout(row)

    def value(self,name,val,tip=""):
        if not val:
            return
        row=layout(space=7)
        key=label(name,"datum")
        key.setFixedWidth(63)
        row.addWidget(key)
        v=Elided(str(val))
        v.setAlignment(Qt.AlignRight|Qt.AlignVCenter)
        if tip:
            v.setToolTip(tip)
        row.addWidget(v,1)
        self.col.addLayout(row)

    def location(self,f,scoped_out=False):
        card,box=panel("place",True,3,(10,7,6,8))
        row=layout(space=2)
        row.addWidget(Elided(Path(f.path).name),1)
        if scoped_out:
            row.addWidget(label("其他来源","sub"))
        if f.source in self.archives:
            row.addWidget(label("归档","state"))
        if f.available:
            open_btn=button("",lambda:reveal(Path(f.path).parent),role="mini",tip="打开所在目录\n"+f.path)
            open_btn.setIcon(icon("folder",style.palette()["inspector_folder"]))
            row.addWidget(open_btn)
            if f.kind!="extra" and not scoped_out:
                delete=button("",lambda:self.remove([f]),role="trash",tip="移入回收站\n"+f.path)
                delete.setIcon(icon("trash","#e5a9a5"))
                delete.setAccessibleName("删除 "+f.path)
                row.addWidget(delete)
        else:
            row.addWidget(label(f.state,"attention"))
        box.addLayout(row)
        row=layout(space=6)
        path=Elided(str(Path(f.path).parent),"sub")
        path.setToolTip(f.path)
        row.addWidget(path,1)
        row.addWidget(label(media.human_size(f.size),"sub"))
        box.addLayout(row)
        self.col.addWidget(card)

    def display(self,item):
        sheet=QWidget()
        sheet.setObjectName("sheet")
        self.col=layout(sheet,True,9,(17,20,17,18))
        f=item.main
        stamp=datetime.fromisoformat(item.stamp) if item.stamp else None
        self.col.addWidget(label(stamp.strftime("%Y 年 %m 月 %d 日") if stamp else "日期待确认","hero"))
        if stamp:
            row=layout()
            clock=label(stamp.strftime("%H:%M:%S")+("   "+f.zone if f.zone and not f.corrected else ""),"sub")
            clock.setToolTip(item.stamp)
            row.addWidget(clock)
            row.addStretch()
            row.addWidget(label(item.evidence,"sub"))
            self.col.addLayout(row)
        if f.corrected and f.taken:
            self.value("原时间",f.taken[:19])
        if item.issue:
            self.col.addWidget(label(item.issue,"attention"))
        assigned=item.labels
        names=[name for lid,_,name in self.labels if lid in assigned]
        if names:
            self.value("分类"," · ".join(names))
        if f.model or f.camera:
            self.section("拍摄信息","camera")
            self.value("设备",f.model)
            for k,v in json.loads(f.camera or "{}").items():
                self.value(k,v)
        self.section("文件信息","info")
        self.value("格式"," + ".join(Path(p.path).suffix.lstrip(".").upper() for p in item.parts))
        if f.width and f.height:
            self.value("分辨率",f"{f.width:,} × {f.height:,}")
        if item.parts[-1].duration:
            self.value("时长",media.elapsed(item.parts[-1].duration))
        self.value("大小",media.human_size(sum(p.size for p in item.parts)),"每个组件只计算一份")
        gps=f.gps or item.parts[-1].gps
        if gps:
            self.section("拍摄地点","pin")
            place=geocoder.lookup(gps)
            coords=geocoder.format_coords(gps)
            if place:
                self.value("地点",place,f"{place}\n坐标：{coords}")
                self.value("坐标",coords)
            else:
                self.value("GPS",coords)
        if f.error:
            err=label("文件信息读取不完整","attention")
            err.setToolTip(f.error)
            self.col.addWidget(err)
        if item.kind=="live":
            self.section("实况照片","live","完整" if item.available else item.issue,not item.available)
            for part in item.parts:
                self.value("静态照片" if part.kind=="photo" else "动态片段",
                           f"{sum(x.available for x in item.files if x.kind==part.kind)} 份可用")
        self.section("存储位置","source",f"{sum(x.available for x in item.files)} 个可用")
        for kind,title in (("photo","静态照片"),("video","动态片段"),("extra","关联附件")):
            parts=[p for p in item.files+item.extras if p.kind==kind]
            if not parts:
                continue
            if item.kind=="live" or kind=="extra":
                self.col.addWidget(label(title,"datum"))
            for part in parts:
                self.location(part,item.scope and part.source!=item.scope)
        for pair in local_pairs(item).values():
            if item.scope and any(f.source!=item.scope for f in pair):
                continue
            row=layout()
            row.addWidget(Elided(str(Path(pair[0].path).parent),"sub"),1)
            b=button("删除此组",lambda pair=pair:self.remove(pair),role="groupTrash",
                     tip="仅回收这两个文件\n"+"\n".join(f.path for f in pair))
            row.addWidget(b)
            self.col.addLayout(row)
        self.col.addStretch()
        for b in sheet.findChildren(QPushButton):
            b.setFocusPolicy(Qt.NoFocus)
        old=self.takeWidget()
        if old:
            old.deleteLater()
        self.setWidget(sheet)
        self.verticalScrollBar().setValue(0)


def _recycle_dialog_css():
    t=style.palette()
    return f"""
        QDialog{{background:{t['dialog_bg']}}}
        QLabel{{color:{t['inspector_text']};font-size:14px}}
        QLabel#danger{{color:#ffb5ac;font-size:17px;font-weight:bold}}
        QLabel#caption{{color:{t['inspector_text']};font-size:17px;font-weight:bold}}
        QLabel#skipnote{{color:{t['inspector_alert']};font-size:13px}}
        QTextEdit#path{{font-size:13px;background:{t['dialog_path_bg']};color:{t['dialog_path_fg']};border:none;border-radius:7px;padding:7px}}
        QPushButton#cancel {{background:{t['inspector_card']};color:{t['inspector_text']};border:1px solid {t['inspector_rule']};padding:8px 15px;border-radius:8px}}
        QPushButton#cancel:hover {{background:{t['inspector_mini_hover']}}}
        QPushButton#remove {{background:#a73f40;color:white;padding:8px 15px;border:1px solid #c3696a;border-radius:8px}}
        QPushButton#remove:hover {{background:#bd4c4e}}
        QPushButton#remove:focus {{border:2px solid #ffd1cc}}
    """


def _removal_title(requests,default):
    roots={r.scope_root for r in requests}
    if len(roots)!=1 or not next(iter(roots)):
        return label(default,"caption")
    root=Path(roots.pop())
    title=label(f"从「{root.name or root}」移入回收站？","caption",True)
    title.setToolTip(str(root))
    return title


class RecycleDialog(QDialog):
    def __init__(self,parent,request):
        super().__init__(parent)
        self.setWindowTitle("确认删除")
        self.setFixedWidth(510)
        self.setStyleSheet(_recycle_dialog_css())
        col=layout(self,True,14,(22,22,22,22))
        col.addWidget(_removal_title([request],"确认移入回收站？"))
        col.addWidget(label(request.prompt,"danger" if request.last else "",True))
        for f in request.targets:
            name=QTextEdit()
            name.setObjectName("path")
            name.setReadOnly(True)
            name.setFocusPolicy(Qt.NoFocus)
            name.setWordWrapMode(QTextOption.WrapAnywhere)
            name.setPlainText(f.path)
            name.ensurePolished()
            name.document().setTextWidth(self.width()-80)
            name.setFixedHeight(min(145,int(name.document().size().height())+19))
            name.setToolTip(f.path)
            col.addWidget(name)
        row=layout()
        row.addStretch()
        cancel=button("取消",self.reject,role="cancel")
        row.addWidget(cancel)
        confirm=button("仍然移入回收站" if request.last else "移入回收站",self.accept,role="remove")
        confirm.setAutoDefault(True)
        confirm.setDefault(True)
        confirm.setFocus()
        row.addWidget(confirm)
        col.addLayout(row)


class BatchRecycleDialog(QDialog):
    def __init__(self,parent,batch):
        super().__init__(parent)
        self.setWindowTitle("确认批量删除")
        self.setFixedWidth(580)
        self.setStyleSheet(_recycle_dialog_css())
        col=layout(self,True,12,(22,22,22,22))
        col.addWidget(_removal_title(batch.requests,"确认批量移入回收站？"))
        col.addWidget(label(batch.prompt,"danger" if batch.last_count else "",True))
        paths=[f.path for f in batch.files]
        box=QTextEdit()
        box.setObjectName("path")
        box.setReadOnly(True)
        box.setFocusPolicy(Qt.NoFocus)
        box.setWordWrapMode(QTextOption.WrapAnywhere)
        box.setPlainText("\n".join(paths))
        box.ensurePolished()
        box.document().setTextWidth(self.width()-84)
        box.setFixedHeight(max(48,min(240,int(box.document().size().height())+18)))
        col.addWidget(box)
        if batch.skipped:
            counts={}
            for _,reason in batch.skipped:
                counts[reason]=counts.get(reason,0)+1
            summary="、".join(f"{r}（{n} 项）" for r,n in list(counts.items())[:4])
            col.addWidget(label("已跳过："+summary,"skipnote",True))
        row=layout()
        row.addStretch()
        cancel=button("取消",self.reject,role="cancel")
        row.addWidget(cancel)
        confirm=button("仍然移入回收站" if batch.last_count else "移入回收站",self.accept,role="remove")
        confirm.setAutoDefault(True)
        confirm.setDefault(True)
        confirm.setFocus()
        row.addWidget(confirm)
        col.addLayout(row)
