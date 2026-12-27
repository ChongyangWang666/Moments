"""Windowed thumbnail rendering, independent of the number of indexed items."""
from bisect import bisect_right
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from itertools import groupby
from pathlib import Path

from PySide6.QtCore import Qt,QTimer,Signal,QRect,QPoint,QRectF
from PySide6.QtGui import QImage,QPainter,QPainterPath,QColor,QPen,QLinearGradient
from PySide6.QtWidgets import QAbstractScrollArea,QFrame,QToolTip

from . import media,style
from .style import font,icon


def cache_name(f):
    return f"{f.id}_{f.size}_{f.modified}.jpg"


def cached_preview(folder, f):
    name=folder/cache_name(f)
    try:
        if name.is_file():
            data=name.read_bytes()
            if data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"):
                return data
        if f.available:
            f.verify()
            data=media.preview(f.path,384)
            try:
                name.write_bytes(data)
            except OSError:
                pass
            return data
    except Exception:
        pass
    return b""


class Timeline(QAbstractScrollArea):
    selectionChanged=Signal()
    opened=Signal(int)
    context=Signal(int,object)
    fav=Signal(int)
    deleteRequested=Signal()
    positionChanged=Signal(str)

    def __init__(self, directory):
        super().__init__()
        self.folder=Path(directory)/"thumbnails"
        self.folder.mkdir(exist_ok=True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.verticalScrollBar().setSingleStep(54)
        self.verticalScrollBar().valueChanged.connect(self.scrolled)
        self.data=[]
        self.selected=set()
        self.anchor=-1
        self.rows=[]
        self.offsets=[]
        self.groups=[]
        self.date_mode=10
        self.by_import=False
        self.thumb=210
        self.gap=7
        self.hover=-1
        self.cache=OrderedDict()
        self.jobs={}
        self.pool=ThreadPoolExecutor(max_workers=3,thread_name_prefix="thumb")
        self.timer=QTimer(self)
        self.timer.setInterval(55)
        self.timer.timeout.connect(self.collect)
        self.icons={n:icon(n,"white",n in ("heart","play")) for n in ("heart","play","check","live","copy")}
        self.outline=icon("heart","white")
        self.placeholder=icon("photo",style.palette()["placeholder_icon"])
        self.target=-1

    def refresh_theme(self):
        self.placeholder=icon("photo",style.palette()["placeholder_icon"])
        self.viewport().update()

    def close_pool(self):
        self.pool.shutdown(wait=False,cancel_futures=True)

    def set_items(self,items,mode,by_import,reset=True):
        self.data=items
        self.date_mode=mode
        self.by_import=by_import
        self.anchor=self.hover=-1
        self.groups=[]
        start=0
        for stamp,group in groupby(items,key=self.date_for):
            size=sum(1 for _ in group)
            self.groups.append((stamp,start,size))
            start+=size
        if reset:
            self.verticalScrollBar().setValue(0)
        self.arrange()

    def date_for(self,item):
        value=item.main.imported if self.by_import else item.stamp
        return value[:self.date_mode]

    @staticmethod
    def heading(stamp):
        if not stamp:
            return "日期待确认"
        if len(stamp)>10:
            return stamp
        return " ".join(str(int(v))+unit for v,unit in zip(stamp.split("-"),"年月日"))

    def arrange(self):
        if not hasattr(self,"groups"):
            return
        width=max(1,self.viewport().width()-8)
        target=self.thumb*min(1.15,max(.82,width/880))
        self.cols=max(1,round((width+self.gap)/(target+self.gap)))
        self.w=(width-(self.cols-1)*self.gap)//self.cols
        self.h=max(68,round(self.w*(.63 if width>=850 else .55)))
        self.rows=[]
        self.offsets=[]
        self.start_y={}
        y=0
        for stamp,start,n in self.groups:
            self.start_y.setdefault(stamp[:7],y)
            self.start_y.setdefault(stamp[:4],y)
            self.offsets.append(y)
            self.rows.append((start,n,stamp,True))
            y+=44
            for j in range(start,start+n,self.cols):
                self.offsets.append(y)
                self.rows.append((j,min(self.cols,start+n-j),stamp,False))
                y+=self.h+self.gap
            y+=10
        sb=self.verticalScrollBar()
        sb.setPageStep(self.viewport().height())
        sb.setRange(0,max(0,y-self.viewport().height()))
        self.viewport().update()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.arrange()

    def scrolled(self,*args):
        self.hover=-1
        self.viewport().update()
        if self.rows:
            i=max(0,bisect_right(self.offsets,self.verticalScrollBar().value())-1)
            self.positionChanged.emit(self.rows[i][2][:7])

    def scrollContentsBy(self,dx,dy):
        self.viewport().update()

    def change_zoom(self,value):
        row=bisect_right(self.offsets,self.verticalScrollBar().value())-1
        first=self.rows[row][0] if row>=0 else 0
        self.thumb=value
        self.arrange()
        self.scroll_to_index(first,True)

    def scroll_to_index(self,index,top=False):
        sb=self.verticalScrollBar()
        for y,(start,count,_,head) in zip(self.offsets,self.rows):
            if not head and start<=index<start+count:
                if top or y<sb.value():
                    sb.setValue(max(0,y-44))
                elif y+self.h>sb.value()+self.viewport().height():
                    sb.setValue(y+self.h-self.viewport().height()+4)
                return

    def collect(self):
        for key,job in list(self.jobs.items()):
            if not job.done():
                continue
            self.jobs.pop(key)
            if not job.cancelled():
                image=QImage.fromData(job.result())
                self.cache[key]=image
        while len(self.cache)>300:
            self.cache.popitem(last=False)
        if not self.jobs:
            self.timer.stop()
        self.viewport().update()

    def request(self,f):
        key=f.key
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        if key not in self.jobs and len(self.jobs)<28:
            self.jobs[key]=self.pool.submit(cached_preview,self.folder,f)
            self.timer.start()
        return None

    def paintEvent(self,event):
        p=QPainter(self.viewport())
        p.fillRect(self.viewport().rect(),QColor(style.CANVAS))
        p.setRenderHints(QPainter.Antialiasing|QPainter.SmoothPixmapTransform)
        offset=self.verticalScrollBar().value()
        if not self.rows:
            p.setFont(font(15))
            p.setPen(QColor(style.MUTED))
            p.drawText(self.viewport().rect(),Qt.AlignCenter,"这个范围内没有项目")
        first=max(0,bisect_right(self.offsets,offset)-1)
        for r in range(first,len(self.rows)):
            y=self.offsets[r]-offset
            if y>self.viewport().height():
                break
            start,n,stamp,head=self.rows[r]
            if head:
                p.setPen(QColor(style.INK))
                p.setFont(font(16,True))
                title=self.heading(stamp)
                p.drawText(4,y+27,title)
                x=4+p.fontMetrics().horizontalAdvance(title)+12
                p.setFont(font(12))
                p.setPen(QColor(style.MUTED))
                p.drawText(x,y+27,f"{n:,} 项")
                p.setPen(QColor(style.palette()["accent_text"]))
                p.drawText(self.viewport().width()-61,y+27,"选择本组")
                continue
            for col in range(n):
                rect=QRect(4+col*(self.w+self.gap),y,self.w,self.h)
                if rect.intersects(event.rect()):
                    self.draw_tile(p,rect,start+col)
        p.end()

    def draw_tile(self,p,rect,index):
        item=self.data[index]
        f=item.main
        on=item.id in self.selected
        hover=index==self.hover
        x,y,w,h=rect.getRect()
        p.save()
        path=QPainterPath()
        path.addRoundedRect(QRectF(rect),8,8)
        p.setClipPath(path)
        image=self.request(f) if f.kind!="extra" else QImage()
        if image is None or image.isNull():
            p.fillRect(rect,QColor(style.palette()["placeholder_bg"]))
            self.placeholder.paint(p,QRect(x+w//2-18,y+h//2-22,36,36))
            p.setPen(QColor(style.MUTED))
            p.setFont(font(11))
            txt=Path(f.path).suffix.lstrip(".").upper()
            if image is not None:
                txt+="  ·  无预览"
            p.drawText(QRect(x,y+h//2+14,w,20),Qt.AlignCenter,txt)
        else:
            iw,ih=image.width(),image.height()
            s=max(w/iw,h/ih)
            p.drawImage(QRectF(rect),image,QRectF((iw-w/s)/2,(ih-h/s)/2,w/s,h/s))
        if on:
            tint=QColor(style.ACCENT)
            tint.setAlpha(34)
            p.fillRect(rect,tint)
        copies=item.copy_badge
        grad=QLinearGradient(0,y,0,y+h)
        grad.setColorAt(0,QColor(4,19,28,112 if item.kind=="live" or copies or on or hover else 12))
        grad.setColorAt(.35,QColor(0,0,0,0))
        grad.setColorAt(.62,QColor(0,0,0,0))
        grad.setColorAt(1,QColor(4,16,25,172))
        p.fillRect(rect,grad)
        p.setPen(Qt.white)
        p.setFont(font(12,True))
        # Keep identification and selection independent, even on compact thumbnails.
        badge_x=x+8
        if item.kind=="live":
            self.icons["live"].paint(p,QRect(badge_x,y+8,17,17))
            badge_x+=20
            if not copies or w>=158:
                p.drawText(badge_x,y+21,"实况")
                badge_x+=31
        if copies:
            self.icons["copy"].paint(p,QRect(badge_x,y+8,17,17))
            p.drawText(badge_x+20,y+21,p.fontMetrics().elidedText(copies,Qt.ElideRight,w-(badge_x-x)-54))
        if on or hover or self.selected:
            p.setBrush(QColor(style.ACCENT) if on else QColor(10,20,25,65))
            p.setPen(QPen(QColor("white"),1.4))
            p.drawEllipse(QRect(x+w-28,y+8,19,19))
            if on:
                self.icons["check"].paint(p,QRect(x+w-27,y+9,17,17))
        if item.favorite or hover:
            (self.icons["heart"] if item.favorite else self.outline).paint(p,QRect(x+w-28,y+h-28,19,19))
        p.setFont(font(12))
        stamp=item.stamp[11:16] if item.stamp else Path(f.path).name
        if self.date_mode<10 and item.stamp:
            stamp=item.stamp[5:10] if self.date_mode==4 else item.stamp[8:10]+" 日"
        warning=item.issue
        if item.kind=="video" and not warning:
            self.icons["play"].paint(p,QRect(x+7,y+h-24,15,15))
            p.drawText(x+26,y+h-11,media.elapsed(f.duration))
        elif warning:
            p.drawText(x+9,y+h-11,p.fontMetrics().elidedText(warning,Qt.ElideRight,w-43))
        else:
            p.drawText(x+9,y+h-11,p.fontMetrics().elidedText(stamp,Qt.ElideMiddle,w-43))
        if hover:
            p.setFont(font(11))
            if w>=178 and not warning:
                name=p.fontMetrics().elidedText(Path(f.path).name,Qt.ElideMiddle,w-110)
                p.drawText(x+w-36-p.fontMetrics().horizontalAdvance(name),y+h-11,name)
        p.restore()
        if on:
            p.setPen(QPen(QColor(style.ACCENT),2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(rect.adjusted(-2,-2,2,2),9,9)

    def hit(self,pos):
        y=pos.y()+self.verticalScrollBar().value()
        r=bisect_right(self.offsets,y)-1
        if not 0<=r<len(self.rows):
            return -1,"",0
        idx,n,stamp,head=self.rows[r]
        if head:
            return idx,"group",n
        col=(pos.x()-4)//(self.w+self.gap)
        x=pos.x()-4-col*(self.w+self.gap)
        dy=y-self.offsets[r]
        if not 0<=col<n or dy>=self.h or x>=self.w:
            return -1,"",0
        return idx+col,("favorite" if dy>self.h-34 and x>self.w-34 else "toggle" if dy<34 and x>self.w-34 else "tile"),1

    def mouseMoveEvent(self,e):
        idx,part,_=self.hit(e.position().toPoint())
        hover=idx if part!="group" else -1
        self.viewport().setCursor(Qt.PointingHandCursor if idx>=0 else Qt.ArrowCursor)
        if hover!=self.hover:
            self.hover=hover
            self.viewport().update()
            if hover>=0:
                it=self.data[hover]
                copies=it.copy_badge
                note=f"\n静图 / 动态片段  ·  {copies} 份" if copies and it.kind=="live" else ""
                self.viewport().setToolTip(f"{it.main.path}{note}\n{it.stamp or '日期待确认'}  ·  双击打开，右键查看更多操作")
            else:
                self.viewport().setToolTip("")

    def leaveEvent(self,e):
        self.hover=-1
        self.viewport().update()

    def mousePressEvent(self,e):
        i,part,n=self.hit(e.position().toPoint())
        if i<0:
            return
        item=self.data[i]
        if e.button()==Qt.RightButton:
            if item.id not in self.selected:
                self.select({item.id})
            self.context.emit(i,e.globalPosition().toPoint())
            return
        if e.button()!=Qt.LeftButton:
            return
        if part=="favorite":
            self.fav.emit(i)
            return
        if part=="group":
            ids={d.id for d in self.data[i:i+n]}
            self.select(self.selected-ids if ids<=self.selected else self.selected|ids)
        elif e.modifiers()&Qt.ShiftModifier and self.anchor>=0:
            lo,hi=sorted((i,self.anchor))
            self.select(self.selected|{d.id for d in self.data[lo:hi+1]})
        elif part=="toggle" or e.modifiers()&Qt.ControlModifier:
            self.select(self.selected^{item.id})
        else:
            self.select(set() if self.selected=={item.id} else {item.id})
        self.anchor=i

    def mouseDoubleClickEvent(self,e):
        i,part,_=self.hit(e.position().toPoint())
        if part=="tile" and e.button()==Qt.LeftButton:
            self.opened.emit(i)

    def select(self,ids):
        self.selected=ids
        self.viewport().update()
        self.selectionChanged.emit()

    def keyPressEvent(self,e):
        if e.key()==Qt.Key_Escape:
            self.select(set())
        elif e.key()==Qt.Key_A and e.modifiers()&Qt.ControlModifier:
            scope={it.id for it in self.data}
            self.select(self.selected-scope if scope and scope<=self.selected else self.selected|scope)
        elif e.key()==Qt.Key_Delete and not e.isAutoRepeat() and self.selected:
            self.deleteRequested.emit()
        elif e.key() in (Qt.Key_Return,Qt.Key_Space) and self.data:
            self.opened.emit(max(0,self.anchor))
        elif e.key() in (Qt.Key_Left,Qt.Key_Right,Qt.Key_Up,Qt.Key_Down) and self.data:
            if self.anchor<0:
                self.anchor=0
            elif e.key() in (Qt.Key_Left,Qt.Key_Right):
                step=1 if e.key()==Qt.Key_Right else -1
                self.anchor=max(0,min(len(self.data)-1,self.anchor+step))
            else:
                step=1 if e.key()==Qt.Key_Down else -1
                r=next(i for i,(start,n,_,head) in enumerate(self.rows)
                       if not head and start<=self.anchor<start+n)
                column=self.anchor-self.rows[r][0]
                r+=step
                while 0<=r<len(self.rows):
                    start,n,_,head=self.rows[r]
                    if not head:
                        self.anchor=start+min(column,n-1)
                        break
                    r+=step
            self.select({self.data[self.anchor].id})
            self.scroll_to_index(self.anchor)
        else:
            super().keyPressEvent(e)
