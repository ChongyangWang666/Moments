from pathlib import Path
from time import monotonic

from PySide6.QtCore import Qt,QTimer,QUrl,Signal,QEvent
from PySide6.QtGui import QPainter,QPixmap,QColor,QImage
from PySide6.QtMultimedia import QMediaPlayer,QAudioOutput
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QDialog,QStackedWidget,QGraphicsView,QGraphicsScene,QSlider,
                               QApplication,QPushButton,QSizePolicy,QMessageBox,QGraphicsPixmapItem)

from . import media
from .style import layout,panel,button,label,icon
from .inspector import Inspector,RecycleDialog
from .recycle import inspect_removal,execute_removal
from .previews import PhotoLoader
from .timeline import cache_name


class ZoomView(QGraphicsView):
    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.SmoothPixmapTransform)
        self.pan=None
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.NoFocus)
        self.setBackgroundBrush(QColor("#101a2d"))
        self.level=0

    def load(self,pixmap,refine=False):
        old=self.sceneRect()
        level=self.level if refine else 0
        if level:
            center=self.mapToScene(self.viewport().rect().center())
        items=self.scene().items()
        if items:
            items[0].setPixmap(pixmap)
        else:
            obj=self.scene().addPixmap(pixmap)
            obj.setShapeMode(QGraphicsPixmapItem.BoundingRectShape)
        self.setSceneRect(0,0,pixmap.width(),pixmap.height())
        pan=self.pan
        self.fit()
        if level and not old.isEmpty():
            self.zoom(level)
            self.centerOn(center.x()*pixmap.width()/old.width(),center.y()*pixmap.height()/old.height())
            self.pan=pan
            if self.pan is not None:
                self.viewport().setCursor(Qt.ClosedHandCursor)

    def fit(self):
        self.level=0
        self.pan=None
        self.viewport().unsetCursor()
        self.resetTransform()
        self.fitInView(self.sceneRect(),Qt.KeepAspectRatio)

    def zoom(self,step):
        if self.level+step<=0:
            self.fit()
        elif self.level+step<=12:
            self.level+=step
            self.scale(1.3**step,1.3**step)
            self.viewport().setCursor(Qt.OpenHandCursor)

    def mousePressEvent(self,event):
        if self.level and event.button()==Qt.LeftButton:
            self.pan=event.position().toPoint()
            self.viewport().setCursor(Qt.ClosedHandCursor)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self,event):
        if self.pan is not None and event.buttons() & Qt.LeftButton:
            here=event.position().toPoint()
            delta=here-self.pan
            self.pan=here
            for bar,amount in ((self.horizontalScrollBar(),delta.x()),(self.verticalScrollBar(),delta.y())):
                bar.setValue(bar.value()-amount)
        else:
            super().mouseMoveEvent(event)

    def end_pan(self):
        if self.pan is not None:
            self.pan=None
            self.viewport().setCursor(Qt.OpenHandCursor)

    def mouseReleaseEvent(self,event):
        self.end_pan()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self,e):
        self.fit() if self.level else self.zoom(3)

    def resizeEvent(self,e):
        super().resizeEvent(e)
        if not self.level:
            self.fit()


class Viewer(QDialog):
    changed=Signal()

    def __init__(self,parent,items,index,catalog):
        super().__init__(parent)
        self.items,self.index,self.catalog=list(items),index,catalog
        self.modified=False
        self.setWindowTitle("查看照片和视频")
        self.resize(max(850,parent.width()-32),max(560,parent.height()-32))
        self.setMinimumSize(760,500)
        self.setStyleSheet("""
            QDialog,QStackedWidget,QGraphicsView,QVideoWidget{background:#101a2d;border:none}
            QLabel{color:#edf3f5}
            QPushButton{background:transparent;color:#f5fbff;border:none;border-radius:7px;padding:8px}
            QPushButton:hover{background:#314967}
            QPushButton:checked{background:#2d568c}
            QLabel#quiet{color:#adc0df;font-size:12px}
            QLabel#name{font-weight:bold}
            QMessageBox{background:#1d2b45}
            QSlider::handle:horizontal{background:#e7f8f6}
            QSlider::groove:horizontal{background:#455f83}
            QSlider::sub-page:horizontal{background:#88b9ff}
        """)
        self.photos=PhotoLoader(self)
        self.photos.ready.connect(self.loaded)
        self.direction=1
        self.last_move=0
        self.full_quality=False
        self.decode_timer=QTimer(self)
        self.decode_timer.setSingleShot(True)
        self.decode_timer.timeout.connect(self.decode_current)
        self.ahead=QTimer(self)
        self.ahead.setSingleShot(True)
        self.ahead.timeout.connect(self.prefetch)
        self.holding=None
        self.wheel_delta=0
        self.wheel_mode=None
        self.wheel_time=0
        self.press_timer=QTimer(self)
        self.press_timer.setSingleShot(True)
        self.press_timer.timeout.connect(self.long_press)
        self.closing=False
        self.player=QMediaPlayer(self)
        self.audio=QAudioOutput(self)
        self.audio.setVolume(.55)
        self.player.setAudioOutput(self.audio)
        self.player.errorOccurred.connect(self.failed)
        self.player.mediaStatusChanged.connect(self.status)
        self.player.playbackStateChanged.connect(self.play_state)
        self.player.positionChanged.connect(self.position)
        self.player.durationChanged.connect(self.duration)
        split=layout(self,space=0)
        outer=layout(vertical=True,space=8,margins=(12,10,12,10))
        split.addLayout(outer,1)
        top=layout(space=5)
        top.addWidget(button("",self.reject,"back","dark","返回图库 · Esc"))
        self.title=label("","name")
        self.title.setMinimumWidth(40)
        self.title.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        top.addWidget(self.title,1)
        self.counter=label("","quiet")
        top.addWidget(self.counter)
        self.favorite=button("",self.toggle_fav,tip="收藏或取消收藏 · F")
        top.addWidget(self.favorite)
        self.live=button("实况",self.toggle_live,"live","dark","长按照片或按住空格播放，松开返回静图")
        top.addWidget(self.live)
        self.info_button=button("",self.show_info,"info","dark","隐藏详情")
        self.info_button.setCheckable(True)
        self.info_button.setChecked(True)
        top.addWidget(self.info_button)
        top.addWidget(button("",self.full,"full","dark","切换全屏 · F11"))
        outer.addLayout(top)
        body=layout(space=2)
        self.previous=button("",lambda:self.move_by(-1),"left","dark","上一项 · ← 或向上滚动")
        body.addWidget(self.previous)
        self.stack=QStackedWidget()
        self.picture=ZoomView()
        self.video=QVideoWidget()
        self.video.setMinimumSize(1,1)
        self.video.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Ignored)
        self.player.setVideoOutput(self.video)
        self.message=label(wrap=True)
        self.message.setAlignment(Qt.AlignCenter)
        for w in (self.picture,self.video,self.message):
            self.stack.addWidget(w)
        body.addWidget(self.stack,1)
        self.next=button("",lambda:self.move_by(1),"right","dark","下一项 · → 或向下滚动")
        body.addWidget(self.next)
        self.info=Inspector(catalog,self.remove_files)
        split.addWidget(self.info)
        outer.addLayout(body,1)
        self.photo_controls,bar=panel()
        self.caption=label("","quiet")
        self.caption.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        bar.addWidget(self.caption,1)
        for text,glyph,action in [("缩小","minus",lambda:self.picture.zoom(-1)),("适合窗口","fit",self.picture.fit),("放大","plus",lambda:self.picture.zoom(1))]:
            bar.addWidget(button("",action,glyph,"dark",text+(" · Ctrl + 滚轮" if glyph!="fit" else "")))
        outer.addWidget(self.photo_controls)
        self.video_controls,bar=panel()
        self.play=button("",self.toggle_video,"play","dark","播放或暂停")
        bar.addWidget(self.play)
        self.time=label("00:00 / 00:00")
        self.scrub=QSlider(Qt.Horizontal)
        self.scrub.sliderMoved.connect(self.player.setPosition)
        self.scrub.sliderReleased.connect(lambda:self.player.setPosition(self.scrub.value()))
        bar.addWidget(self.scrub,1)
        bar.addWidget(self.time)
        bar.addWidget(label("音量"))
        volume=QSlider(Qt.Horizontal)
        volume.setRange(0,100)
        volume.setValue(55)
        volume.valueChanged.connect(lambda n:self.audio.setVolume(n/100))
        volume.setFixedWidth(88)
        bar.addWidget(volume)
        outer.addWidget(self.video_controls)
        for w in self.findChildren(QPushButton):
            w.setFocusPolicy(Qt.NoFocus)
        for w in self.findChildren(QSlider):
            w.setFocusPolicy(Qt.NoFocus)
        self.load()
        for obj in (self,self.stack,self.picture.viewport(),self.video,self.message):
            obj.installEventFilter(self)

    @property
    def current(self):
        return self.items[self.index]

    def show_info(self):
        show=self.info.isHidden()
        if show:
            self.info.display(self.current)
        self.info.setVisible(show)
        self.info_button.setChecked(show)
        self.info_button.setToolTip("隐藏详情" if show else "显示详情")

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.info.setFixedWidth(min(410,max(282,round(self.width()*.265))))

    def toggle_fav(self):
        self.catalog.annotate([self.current],on=not self.current.favorite)
        self.changed.emit()
        self.show_fav()

    def show_fav(self):
        value=self.current.favorite
        self.favorite.setIcon(icon("heart","#ff829f" if value else "white",value))

    def full(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    def remove_files(self,targets):
        if self.parent().job or self.parent().loading:
            QMessageBox.information(self,"暂时无法删除","图库正在刷新，请稍后重试。")
            return
        try:
            request=inspect_removal(self.catalog,self.current,targets)
            self.player.pause()
            confirm=RecycleDialog(self,request)
            accepted=confirm.exec()
            confirm.deleteLater()
            if not accepted:
                return
            self.player.stop()
            self.player.setSource(QUrl())
            replacement,failure=execute_removal(self.catalog,request)
        except (ValueError,OSError) as exc:
            QMessageBox.warning(self,"未能回收文件",str(exc))
            self.load()
            return
        self.modified=True
        if failure:
            QMessageBox.warning(self,"仅回收了部分文件",failure)
        if replacement:
            self.items[self.index]=replacement
        else:
            self.items.pop(self.index)
            if not self.items:
                self.reject()
                return
            self.index=min(self.index,len(self.items)-1)
        self.load()

    def move_by(self,step):
        if len(self.items)>1:
            now=monotonic()
            rapid=now-self.last_move<.18
            self.last_move=now
            self.direction=1 if step>0 else -1
            self.index=(self.index+step)%len(self.items)
            self.load(rapid)

    def thumbnail(self,f):
        grid=getattr(self.parent(),"grid",None)
        image=grid.cache.get(f.key) if grid else None
        if image is None or image.isNull():
            image=QImage(str(self.catalog.folder/"thumbnails"/cache_name(f)))
        return image if not image.isNull() else None

    def decode_current(self):
        self.photos.request(self.current.main)

    def prefetch(self):
        if self.closing or len(self.items)<2 or self.photos.jobs:
            return
        f=self.items[(self.index+self.direction)%len(self.items)].main
        if f.available and f.kind=="photo" and 0<f.width*f.height<=16_000_000 and f.size<=32*1024**2:
            self.photos.request(f)

    def load(self,rapid=False):
        self.end_hold()
        self.decode_timer.stop()
        self.ahead.stop()
        if not self.player.source().isEmpty():
            self.player.stop()
            self.player.setSource(QUrl())
        item=self.current
        f=item.main
        photo=f.kind=="photo" and f.available
        image=self.photos.select(f if photo else None)
        self.full_quality=image is not None
        if photo and not self.full_quality:
            image=self.thumbnail(f)
            if rapid:
                self.decode_timer.start(75)
            else:
                self.decode_current()
        if image is not None:
            self.picture.load(QPixmap.fromImage(image))
        else:
            self.picture.scene().clear()
        self.show_photo()
        if self.full_quality:
            self.ahead.start(100)
        self.title.setText(Path(f.path).name)
        self.title.setToolTip(f.path)
        self.counter.setText(f"{self.index+1} / {len(self.items)}    ")
        for w in (self.counter,self.previous,self.next):
            w.setVisible(len(self.items)>1)
        self.live.setVisible(item.kind=="live")
        self.live.setEnabled(item.parts[-1].available)
        self.show_fav()
        if not self.info.isHidden():
            self.info.display(item)
        self.caption.setText((item.stamp or "日期待确认")[:19])
        if not f.available:
            self.show_message("文件缺失" if f.missing else "来源离线")
        elif item.kind=="video":
            self.start_movie()
        elif not photo:
            self.show_message("关联附件")

    def show_message(self,text):
        self.message.setText(text)
        self.stack.setCurrentWidget(self.message)

    def show_photo(self):
        self.video_controls.hide()
        self.photo_controls.setVisible(True)
        self.live.setText(" 实况")
        if self.picture.scene().items():
            self.stack.setCurrentWidget(self.picture)
        else:
            self.show_message("正在载入…" if self.current.main.available else "静图暂不可用")

    def loaded(self,image,error):
        self.decode_timer.stop()
        if image is None:
            self.picture.scene().clear()
            if self.stack.currentWidget()!=self.video:
                self.show_message(f"无法预览此照片\n{error}")
            return
        self.full_quality=True
        self.picture.load(QPixmap.fromImage(image),refine=bool(self.picture.scene().items()))
        if self.stack.currentWidget()!=self.video:
            self.stack.setCurrentWidget(self.picture)
        self.ahead.start(100)

    def start_movie(self):
        f=self.current.parts[-1]
        try:
            f.verify()
        except OSError as exc:
            self.show_message(f"视频不可用，请重新扫描来源\n{exc}")
            return
        self.live.setText(" 返回静图")
        self.stack.setCurrentWidget(self.video)
        self.photo_controls.hide()
        self.video_controls.show()
        url=QUrl.fromLocalFile(f.path)
        if self.player.source()!=url:
            self.player.setSource(url)
        else:
            self.player.setPosition(0)
        self.player.play()

    def toggle_live(self):
        if self.stack.currentWidget()==self.video:
            self.player.stop()
            self.show_photo()
        else:
            self.start_movie()

    def toggle_video(self):
        if self.player.isPlaying():
            self.player.pause()
        else:
            self.player.play()

    def failed(self,_code,reason):
        if not self.closing and self.player.source().isValid():
            self.show_message("无法播放这段视频\n"+reason)

    def play_state(self,*args):
        self.play.setIcon(icon("pause" if self.player.isPlaying() else "play","white"))

    def status(self,status):
        if status==QMediaPlayer.MediaStatus.EndOfMedia and self.items and self.current.kind=="live":
            self.show_photo()

    def duration(self,d):
        self.scrub.setRange(0,max(0,d))
        self.position(self.player.position())

    def position(self,t):
        if not self.scrub.isSliderDown():
            self.scrub.setValue(t)
        self.time.setText(media.elapsed(t//1000)+" / "+media.elapsed(self.player.duration()//1000))

    def wheel_media(self,event):
        # Windows sends 120 units per notch. Accumulate smaller high-resolution
        # deltas, keeping Ctrl zoom independent of item navigation.
        zoom=bool(event.modifiers() & Qt.ControlModifier)
        if (self.holding or self.press_timer.isActive() or self.picture.pan is not None
                or event.buttons() or (zoom and self.stack.currentWidget()!=self.picture)):
            return
        delta=event.angleDelta().y()
        pixels=not delta
        if pixels:
            delta=event.pixelDelta().y()
        if not delta:
            return
        now=monotonic()
        mode=(zoom,pixels)
        if self.wheel_mode!=mode or now-self.wheel_time>.35 or self.wheel_delta*delta<0:
            self.wheel_delta=0
        self.wheel_time=now
        self.wheel_mode=mode
        self.wheel_delta+=delta
        amount,remainder=divmod(abs(self.wheel_delta),80 if pixels else 120)
        direction=1 if self.wheel_delta>0 else -1
        self.wheel_delta=direction*remainder
        if amount:
            if zoom:
                self.picture.zoom(direction*min(amount,3))
            else:
                self.move_by(-direction*amount)

    def eventFilter(self,obj,event):
        t=event.type()
        if t==QEvent.Wheel and obj in (self.stack,self.picture.viewport(),self.video,self.message):
            self.wheel_media(event)
            event.accept()
            return True
        if t==QEvent.MouseButtonRelease and event.button()==Qt.LeftButton:
            if self.press_timer.isActive():
                QApplication.instance().removeEventFilter(self)
            self.press_timer.stop()
            if self.holding=="mouse":
                self.end_hold()
                return True
        elif t==QEvent.WindowDeactivate and obj is self:
            self.wheel_delta=0
            self.end_hold()
        elif t==QEvent.MouseMove and self.press_timer.isActive():
            if (event.globalPosition()-self.press_at).manhattanLength()>=QApplication.startDragDistance():
                self.press_timer.stop()
                QApplication.instance().removeEventFilter(self)
        elif (t==QEvent.MouseButtonPress and obj is self.picture.viewport() and
              event.button()==Qt.LeftButton and self.current.kind=="live" and
              self.current.available and self.picture.itemAt(event.position().toPoint())):
            self.press_at=event.globalPosition()
            self.press_timer.start(300)
            # Capture release outside the picture only for the pending gesture.
            QApplication.instance().installEventFilter(self)
        return False

    def long_press(self):
        QApplication.instance().removeEventFilter(self)
        if not self.holding and self.stack.currentWidget()==self.picture:
            self.picture.end_pan()
            self.holding="mouse"
            if QApplication.platformName()!="offscreen":
                self.grabMouse()
            self.start_movie()

    def end_hold(self):
        if self.press_timer.isActive():
            QApplication.instance().removeEventFilter(self)
        self.press_timer.stop()
        self.picture.end_pan()
        if self.holding:
            self.holding=None
            if self.mouseGrabber() is self:
                self.releaseMouse()
            self.player.stop()
            self.show_photo()

    def keyPressEvent(self,e):
        if e.key()==Qt.Key_Space:
            if e.isAutoRepeat():
                return
            if self.current.kind=="live" and self.live.isEnabled() and not self.holding:
                self.end_hold()
                self.holding="key"
                self.start_movie()
            elif self.current.kind=="video":
                self.toggle_video()
        elif e.key() in (Qt.Key_Left,Qt.Key_Right):
            self.move_by(1 if e.key()==Qt.Key_Right else -1)
        elif e.key()==Qt.Key_F11:
            self.full()
        elif e.key()==Qt.Key_F:
            self.toggle_fav()
        elif e.key()==Qt.Key_Escape and self.isFullScreen():
            self.showNormal()
        else:
            super().keyPressEvent(e)

    def keyReleaseEvent(self,e):
        if e.key()==Qt.Key_Space and self.holding=="key" and not e.isAutoRepeat():
            self.end_hold()

    def done(self,result):
        self.closing=True
        self.end_hold()
        self.decode_timer.stop()
        self.ahead.stop()
        self.photos.close()
        self.player.stop()
        self.player.setSource(QUrl())
        super().done(result)
