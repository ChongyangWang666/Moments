from pathlib import Path
from time import monotonic

from PySide6.QtCore import Qt,QTimer,QSize,QUrl,Signal,QEvent
from PySide6.QtGui import QPainter,QIcon,QPixmap,QColor
from PySide6.QtMultimedia import QMediaPlayer,QAudioOutput
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QDialog,QStackedWidget,QGraphicsView,QGraphicsScene,QSlider,
                               QApplication,QPushButton,QSizePolicy,QMessageBox,QGraphicsPixmapItem)

from . import media,style
from .style import layout,panel,button,label,icon
from .inspector import Inspector,RecycleDialog
from .recycle import inspect_removal,execute_removal,default_targets
from .previews import PhotoLoader,ThumbLoader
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
        self.setBackgroundBrush(QColor(style.palette()["viewer_bg"]))
        self.level=0
        self.allow_zoom=True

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
        if not self.allow_zoom:
            return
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
        if not self.allow_zoom:
            return
        self.fit() if self.level else self.zoom(3)

    def resizeEvent(self,e):
        super().resizeEvent(e)
        if not self.level:
            self.fit()


class Viewer(QDialog):
    changed=Signal()

    def __init__(self,parent,items,index,catalog,settings=None):
        super().__init__(parent)
        self.items,self.index,self.catalog=list(items),index,catalog
        self.prefs=settings or {}
        self.modified=False
        self.setWindowTitle("查看照片和视频")
        self.resize(max(850,parent.width()-32),max(560,parent.height()-32))
        self.setMinimumSize(760,500)
        t=style.palette()
        self.setStyleSheet(f"""
            QFrame#viewerTools{{background:{t['surface']}}}
            QFrame#viewerTools QPushButton,QFrame#viewerTools QLabel{{color:{t['ink']}}}
            QFrame#viewerTools QPushButton:hover,QFrame#viewerTools QPushButton:checked{{background:{t['hover']};color:{t['accent_text']}}}
            QDialog,QStackedWidget,QGraphicsView,QVideoWidget{{background:{t['viewer_bg']};border:none}}
            QLabel{{color:{t['viewer_text']}}}
            QPushButton{{background:transparent;color:#f5fbff;border:none;border-radius:7px;padding:8px}}
            QPushButton:hover{{background:{t['viewer_hover']}}}
            QPushButton:checked{{background:{t['viewer_checked']}}}
            QLabel#quiet{{color:{t['viewer_quiet']};font-size:12px}}
            QLabel#name{{font-weight:bold;color:{t['viewer_text']}}}
            QMessageBox{{background:{t['dialog_bg']}}}
            QSlider::handle:horizontal{{background:{t['viewer_handle']}}}
            QSlider::groove:horizontal{{background:{t['viewer_groove']}}}
            QSlider::sub-page:horizontal{{background:{t['viewer_sub']}}}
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
        self.want_video=False
        self.awaiting_frame=False
        self.frame_seq=0
        self.start_frame_seq=0
        self.playback_states={}
        self.cue_timer=QTimer(self)
        self.cue_timer.setSingleShot(True)
        self.cue_timer.timeout.connect(self.cue_live)
        self.reset_timer=QTimer(self)
        self.reset_timer.setSingleShot(True)
        self.reset_timer.timeout.connect(self.reset_player)
        self.player=QMediaPlayer(self)
        self.audio=QAudioOutput(self)
        initial_vol=max(0,min(100,int(self.prefs.get("volume",55))))
        self.audio.setVolume(initial_vol/100)
        self.player.setAudioOutput(self.audio)
        self.player.errorOccurred.connect(self.failed)
        self.player.mediaStatusChanged.connect(self.status)
        self.player.playbackStateChanged.connect(self.play_state)
        self.player.positionChanged.connect(self.position)
        self.player.durationChanged.connect(self.duration)
        container=layout(self,vertical=True,space=0)
        tools,top=panel("viewerTools",False,6,(14,6,14,6))
        container.addWidget(tools)
        split=layout(space=0)
        container.addLayout(split,1)
        outer=layout(vertical=True,space=8,margins=(12,10,12,10))
        split.addLayout(outer,1)
        top.addWidget(button("返回图库",self.reject,"back","flat","返回图库 · Esc"))
        self.title=label("","name")
        self.title.setMinimumWidth(40)
        self.title.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        self.counter=label("","quiet")
        top.addWidget(self.counter)
        top.addSpacing(12)
        top.addWidget(self.title,1)
        self.favorite=button("",self.toggle_fav,tip="收藏或取消收藏 · F")
        top.addWidget(self.favorite)
        self.live=button("实况",self.toggle_live,"live","flat","长按照片或按住空格播放，松开返回静图")
        top.addWidget(self.live)
        show_inspector=bool(self.prefs.get("default_inspector",True))
        self.info_button=button("详情",self.show_info,"info","flat","隐藏详情" if show_inspector else "显示详情")
        self.info_button.setCheckable(True)
        self.info_button.setChecked(show_inspector)
        top.addWidget(button("",self.correct_time,"clock","flat","修正拍摄时间"))
        top.addWidget(button("",self.delete_current,"trash","flat","移入回收站 · Delete"))
        top.addWidget(button("",self.full,"full","flat","切换全屏 · F11"))
        top.addWidget(self.info_button)
        body=layout(space=2)
        self.previous=button("",lambda:self.move_by(-1),"left","dark","上一项 · ← 或向上滚动")
        body.addWidget(self.previous)
        self.stack=QStackedWidget()
        self.picture=ZoomView()
        self.video=QVideoWidget()
        self.video.setMinimumSize(1,1)
        self.video.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Ignored)
        self.player.setVideoOutput(self.video)
        self.video.videoSink().videoFrameChanged.connect(self.on_video_frame)
        self.message=label(wrap=True)
        self.message.setAlignment(Qt.AlignCenter)
        for w in (self.picture,self.video,self.message):
            self.stack.addWidget(w)
        body.addWidget(self.stack,1)
        self.next=button("",lambda:self.move_by(1),"right","dark","下一项 · → 或向下滚动")
        body.addWidget(self.next)
        self.info=Inspector(catalog,self.remove_files)
        self.info.setVisible(show_inspector)
        split.addWidget(self.info)
        outer.addLayout(body,1)
        self.thumbs=ThumbLoader(self)
        self.thumbs.decoded.connect(self.strip_image)
        self.strip_buttons=[]
        self.strip,strip=panel(space=5)
        strip.addStretch()
        for i in range(7):
            btn=button("",lambda slot=i:self.jump(slot))
            btn.setFixedSize(50,50)
            btn.setIconSize(QSize(42,42))
            btn.setFocusPolicy(Qt.NoFocus)
            strip.addWidget(btn)
            self.strip_buttons.append(btn)
        strip.addStretch()
        outer.addWidget(self.strip)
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
        self.scrub.sliderMoved.connect(self.seek_video)
        self.scrub.sliderReleased.connect(lambda:self.seek_video(self.scrub.value()))
        bar.addWidget(self.scrub,1)
        bar.addWidget(self.time)
        bar.addWidget(label("音量"))
        volume=QSlider(Qt.Horizontal)
        volume.setRange(0,100)
        volume.setValue(initial_vol)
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

    def _playback_key(self,item=None):
        it=item or (self.current if self.items else None)
        if not it or not it.parts:
            return None
        return (it.id,it.parts[-1].id)

    def _playback_info(self,item=None):
        key=self._playback_key(item)
        return self.playback_states.get(key,("untested","")) if key else ("untested","")

    def _set_playback(self,state,reason=""):
        key=self._playback_key()
        if not key:
            return
        prev=self.playback_states.get(key)
        self.playback_states[key]=(state,reason)
        if prev!=(state,reason) and not self.info.isHidden():
            self.info.update_playback(state,reason)

    def show_info(self):
        show=self.info.isHidden()
        if show:
            self.info.display(self.current,self._playback_info())
        self.info.setVisible(show)
        self.info_button.setChecked(show)
        self.info_button.setToolTip("隐藏详情" if show else "显示详情")

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.info.setFixedWidth(min(360,max(282,round(self.width()*.23))))

    def toggle_fav(self):
        self.catalog.annotate([self.current],on=not self.current.favorite)
        self.changed.emit()
        self.show_fav()

    def show_fav(self):
        value=self.current.favorite
        self.favorite.setIcon(icon("heart","#ff829f" if value else style.palette()["muted"],value))

    def full(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    def delete_current(self):
        if not self.items:
            return
        item=self.current
        f=item.main
        if not f.available or f.kind=="extra":
            return
        try:
            targets=default_targets(item)
        except ValueError as exc:
            QMessageBox.information(self,"请选择具体位置",str(exc))
            return
        self.remove_files(targets)

    def remove_files(self,targets):
        if self.parent().job or self.parent().loading:
            QMessageBox.information(self,"暂时无法删除","图库正在刷新，请稍后重试。")
            return
        try:
            request=inspect_removal(self.catalog,self.current,targets)
            self.end_hold()
            self.cue_timer.stop()
            self.reset_timer.stop()
            self.player.pause()
            confirm=RecycleDialog(self,request)
            accepted=confirm.exec()
            confirm.deleteLater()
            if not accepted:
                return
            self.want_video=False
            self.awaiting_frame=False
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

    def correct_time(self):
        from .dialogs import TimeDialog
        dlg=TimeDialog(self.parent(),[self.current])
        if dlg.exec():
            self.catalog.adjust(dlg.changes)
            self.modified=True
            self.changed.emit()
            if not self.info.isHidden():
                self.info.display(self.current,self._playback_info())
            self.caption.setText((self.current.stamp or "日期待确认")[:19])
        dlg.deleteLater()

    def jump(self,slot):
        step=self.strip_start+slot-self.index
        if step:
            self.move_by(step)

    def update_strip(self):
        self.thumbs.clear_pending()
        self.strip.setVisible(len(self.items)>1)
        self.strip_start=max(0,min(self.index-3,len(self.items)-7))
        grid=getattr(self.parent(),"grid",None)
        for slot,btn in enumerate(self.strip_buttons):
            pos=self.strip_start+slot
            btn.setVisible(pos<len(self.items))
            if pos>=len(self.items):
                continue
            f=self.items[pos].main
            btn.setToolTip(Path(f.path).name)
            border=style.palette()["viewer_text"] if self.index==pos else "transparent"
            btn.setStyleSheet(f"QPushButton{{padding:2px;border:2px solid {border};border-radius:6px}}")
            btn.setIcon(icon("photo",style.palette()["viewer_quiet"]))
            cached=grid.cache.get(f.key) if grid else None
            if cached is not None and not cached.isNull():
                self.strip_image((pos,f.key),cached)
            else:
                if not self.thumbs.isRunning():
                    self.thumbs.start()
                self.thumbs.request((pos,f.key),self.catalog.folder/"thumbnails"/cache_name(f))

    def strip_image(self,key,image):
        pos,file_key=key
        slot=pos-self.strip_start
        if self.closing or not 0<=slot<7 or pos>=len(self.items) or self.items[pos].main.key!=file_key:
            return
        if (pos==self.index and not self.full_quality and not self.picture.scene().items()
                and self.current.main.available and self.stack.currentWidget() is self.message
                and self.message.text()=="正在载入…"):
            self.picture.load(QPixmap.fromImage(image))
            self._switch_stack(self.picture)
        size=min(image.width(),image.height())
        square=image.copy((image.width()-size)//2,(image.height()-size)//2,size,size)
        self.strip_buttons[slot].setIcon(QIcon(QPixmap.fromImage(square)))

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
        return image if image is not None and not image.isNull() else None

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
        self.cue_timer.stop()
        self.reset_timer.stop()
        self.decode_timer.stop()
        self.ahead.stop()
        self.want_video=False
        self.awaiting_frame=False
        if not self.player.source().isEmpty():
            self.player.stop()
            self.player.setSource(QUrl())
        item=self.current
        f=item.main
        media_preview=f.kind in ("photo","video") and f.available
        self.picture.allow_zoom=(item.kind!="video")
        image=self.photos.select(f if media_preview else None)
        self.full_quality=image is not None
        if media_preview and not self.full_quality:
            image=self.thumbnail(f)
            if rapid:
                self.decode_timer.start(75)
            else:
                self.decode_current()
        if image is not None:
            self.picture.load(QPixmap.fromImage(image))
        else:
            self.picture.scene().clear()
        if item.kind=="video":
            self.show_poster()
        else:
            self.show_photo()
        if self.full_quality and f.kind=="photo":
            self.ahead.start(100)
        self.update_strip()
        self.title.setText(Path(f.path).name)
        self.title.setToolTip(f.path)
        self.counter.setText(f"{self.index+1} / {len(self.items)}    ")
        for w in (self.counter,self.previous,self.next):
            w.setVisible(len(self.items)>1)
        self.live.setVisible(item.kind=="live")
        self.live.setEnabled(item.parts[-1].available)
        self.show_fav()
        if not self.info.isHidden():
            self.info.display(item,self._playback_info(item))
        self.caption.setText((item.stamp or "日期待确认")[:19])
        self.caption.setToolTip(self.caption.text())
        if not f.available:
            self.show_message("文件缺失" if f.missing else "来源离线")
        elif item.kind=="video":
            self.start_movie()
        elif item.kind=="live" and item.parts[-1].available and self.prefs.get("live_preload",True):
            self.cue_timer.start(100)
        elif not media_preview:
            self.show_message("关联附件")

    def _switch_stack(self,widget):
        if self.stack.currentWidget() is not widget:
            self.stack.setCurrentWidget(widget)

    def _reveal_video(self):
        self.awaiting_frame=False
        self.photo_controls.hide()
        self.video_controls.show()
        self._switch_stack(self.video)

    def show_message(self,text):
        self.message.setText(text)
        self._switch_stack(self.message)

    def show_poster(self):
        self.want_video=False
        self.awaiting_frame=False
        self.photo_controls.hide()
        self.video_controls.show()
        if self.picture.scene().items():
            self._switch_stack(self.picture)
        else:
            self.show_message("正在载入…" if self.current.main.available else "视频暂不可用")

    def show_photo(self):
        self.want_video=False
        self.awaiting_frame=False
        self.video_controls.hide()
        self.photo_controls.setVisible(True)
        self.live.setText(" 实况")
        if self.picture.scene().items():
            self._switch_stack(self.picture)
        else:
            self.show_message("正在载入…" if self.current.main.available else "静图暂不可用")

    def loaded(self,image,error):
        self.decode_timer.stop()
        if image is None:
            if self.current.main.kind=="video":
                return
            self.picture.scene().clear()
            if self.stack.currentWidget() is not self.video:
                self.show_message(f"无法预览此照片\n{error}")
            return
        self.full_quality=True
        self.picture.load(QPixmap.fromImage(image),refine=bool(self.picture.scene().items()))
        if (self.stack.currentWidget() is self.picture
                or (self.stack.currentWidget() is self.message and self.message.text()=="正在载入…")):
            self._switch_stack(self.picture)
        if self.current.main.kind=="photo":
            self.ahead.start(100)

    def cue_live(self):
        if self.closing or not self.items or self.current.kind!="live" or self.want_video:
            return
        f=self.current.parts[-1]
        if not f.available:
            return
        try:
            f.verify()
        except OSError:
            return
        url=QUrl.fromLocalFile(f.path)
        if self.player.source()!=url:
            self.player.setSource(url)
            self.player.pause()

    def reset_player(self):
        if self.closing or not self.items or self.want_video or not self.player.source().isValid():
            return
        if self.player.error()==QMediaPlayer.Error.NoError:
            self.player.setPosition(0)
            self.player.pause()

    def start_movie(self):
        self.cue_timer.stop()
        self.reset_timer.stop()
        f=self.current.parts[-1]
        try:
            f.verify()
        except OSError as exc:
            self.want_video=False
            self.awaiting_frame=False
            reason=f"视频不可用，请重新扫描来源 · {exc}"
            self._set_playback("failed",reason)
            if self.picture.scene().items():
                self._switch_stack(self.picture)
                self.live.setText(" 实况")
                self.caption.setText(f"播放失败：{exc}")
                self.caption.setToolTip(reason)
            else:
                self.show_message(f"视频不可用，请重新扫描来源\n{exc}")
            return
        self.live.setText(" 返回静图")
        if self.current.kind=="video":
            self.photo_controls.hide()
            self.video_controls.show()
        # Keep the still/poster frame visible until a valid decoded frame arrives
        # so neither Live Photos nor videos flash black on startup.
        self.want_video=True
        self.awaiting_frame=True
        self.start_frame_seq=self.frame_seq
        url=QUrl.fromLocalFile(f.path)
        if self.player.source()!=url or self.player.error()!=QMediaPlayer.Error.NoError:
            if self.player.source()==url:
                self.player.setSource(QUrl())
            self.player.setSource(url)
        elif self.player.mediaStatus()==QMediaPlayer.MediaStatus.EndOfMedia or self.player.position()>0:
            self.player.setPosition(0)
        self.player.play()

    def seek_video(self,pos):
        if not self.items or self.current.kind!="video" or not self.player.source().isValid():
            return
        self.reset_timer.stop()
        self.player.setPosition(pos)
        if pos>0 and self.stack.currentWidget() is not self.video:
            self.want_video=True
            self.awaiting_frame=True
            self.start_frame_seq=self.frame_seq

    def on_video_frame(self,frame):
        if self.closing or not self.items:
            return
        if frame.isValid():
            self.frame_seq+=1
            if self.want_video or self.player.isPlaying():
                self._set_playback("playable","")
            if (self.want_video and self.stack.currentWidget() is not self.video
                    and ((self.awaiting_frame and self.frame_seq>self.start_frame_seq)
                         or (not self.awaiting_frame and self.player.isPlaying()))):
                self._reveal_video()
        elif self.stack.currentWidget() is self.video:
            # Only treat an invalid frame as end-of-stream when actually near the end
            # or stopped; otherwise a transient decode flush would freeze on the poster
            # while audio continues playing.
            dur=self.player.duration()
            pos=self.player.position()
            stopped=self.player.playbackState()==QMediaPlayer.PlaybackState.StoppedState
            if stopped or (dur>0 and pos>=max(0,dur-500)):
                if self.current.kind=="live":
                    self.show_photo()
                elif self.current.kind=="video":
                    self.show_poster()

    def toggle_live(self):
        if self.want_video or self.stack.currentWidget() is self.video:
            self.show_photo()
            self.reset_timer.start(0)
        else:
            self.start_movie()

    def toggle_video(self):
        if self.player.isPlaying():
            self.player.pause()
            return
        if not self.items or not self.current.parts[-1].available:
            return
        self.reset_timer.stop()
        if not self.player.source().isValid():
            self.start_movie()
            return
        if self.stack.currentWidget() is not self.video:
            self.want_video=True
            self.awaiting_frame=True
            self.start_frame_seq=self.frame_seq
        if self.player.mediaStatus()==QMediaPlayer.MediaStatus.EndOfMedia:
            self.player.setPosition(0)
        self.player.play()

    def failed(self,_code,reason):
        if not self.closing and self.want_video and self.player.source().isValid():
            self.want_video=False
            self.awaiting_frame=False
            msg=reason or "无法解码这段视频"
            self._set_playback("failed",msg)
            self.live.setText(" 实况")
            if self.picture.scene().items():
                # Keep the still image or poster visible; decoding failure is not file loss.
                self._switch_stack(self.picture)
                self.caption.setText(f"播放失败：{msg}")
                self.caption.setToolTip(msg)
            else:
                self.show_message("无法播放这段视频\n"+msg)

    def play_state(self,*args):
        self.play.setIcon(icon("pause" if self.player.isPlaying() else "play","white"))

    def status(self,status):
        if status==QMediaPlayer.MediaStatus.EndOfMedia and self.items and not self.closing:
            if self.current.kind=="live":
                self.show_photo()
                self.reset_timer.start(0)
            elif self.current.kind=="video":
                self.show_poster()
                self.reset_timer.start(0)
                if not self.scrub.isSliderDown():
                    self.scrub.setValue(0)
                self.time.setText("00:00 / "+media.elapsed(self.player.duration()//1000))

    def duration(self,d):
        self.scrub.setRange(0,max(0,d))
        self.position(self.player.position())

    def position(self,t):
        if (self.want_video and self.awaiting_frame and t>0
                and self.video.videoSink().videoFrame().isValid()):
            self._reveal_video()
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
            self.show_photo()
            self.reset_timer.start(0)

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
        elif e.key()==Qt.Key_Delete:
            if e.isAutoRepeat():
                return
            self.delete_current()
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
        self.cue_timer.stop()
        self.reset_timer.stop()
        self.end_hold()
        self.decode_timer.stop()
        self.ahead.stop()
        self.thumbs.stop()
        self.photos.close()
        self.player.stop()
        self.player.setSource(QUrl())
        super().done(result)
