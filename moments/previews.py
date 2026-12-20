"""Decode viewer images off the UI thread and keep a small, bounded working set."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image,ImageOps
from PySide6.QtCore import QObject,Qt,Signal,Slot
from PySide6.QtGui import QImage,QImageReader

from . import media


MAX_EDGE=5600
POSTER_EDGE=2560


def _to_qimage(image):
    rgb=image if image.mode=="RGB" else image.convert("RGB")
    raw=rgb.tobytes()
    # convertToFormat owns its buffer after the Python bytes go out of scope.
    pixels=QImage(raw,rgb.width,rgb.height,rgb.width*3,QImage.Format_RGB888)
    return pixels.convertToFormat(QImage.Format_RGB32)


def decode_photo(f):
    f.verify()
    if f.kind=="video":
        with media.open_video(f.path) as clip:
            stream=clip.streams.video[0]
            stream.codec_context.thread_count=2
            frame=next(clip.decode(stream))
            ratio=min(1,POSTER_EDGE/max(frame.width,frame.height))
            image=frame.to_image(width=max(1,int(frame.width*ratio)),height=max(1,int(frame.height*ratio)))
            rotation=getattr(frame,"rotation",0)
            if rotation:
                image=image.rotate(rotation,expand=True)
            return _to_qimage(image)
    # Return display-ready pixels. A JPEG round trip would both lose detail and
    # require the GUI thread to decode the resulting multi-megapixel JPEG.
    if Path(f.path).suffix.lower() in (".jpg",".jpeg"):
        reader=QImageReader(f.path,b"jpeg")
        reader.setAutoTransform(True)
        size=reader.size()
        if max(size.width(),size.height())>MAX_EDGE:
            reader.setScaledSize(size.scaled(MAX_EDGE,MAX_EDGE,Qt.KeepAspectRatio))
        image=reader.read()
        if not image.isNull():
            return image.convertToFormat(QImage.Format_RGB32)
    with Image.open(f.path) as source:
        source.thumbnail((MAX_EDGE,MAX_EDGE),Image.Resampling.LANCZOS)
        ImageOps.exif_transpose(source,in_place=True)
        return _to_qimage(source)


def photo_key(f):
    return (f.path,f.ident,f.key)


class PhotoLoader(QObject):
    finished=Signal(object,object)
    ready=Signal(object,str)

    def __init__(self,parent,limit=160*1024**2):
        super().__init__(parent)
        self.limit=limit
        self.cache=OrderedDict()
        self.used=0
        self.current=None
        self.pool=ThreadPoolExecutor(2,thread_name_prefix="viewer")
        self.jobs={}
        self.closed=False
        self.finished.connect(self.complete,Qt.QueuedConnection)

    def select(self,f):
        self.current=photo_key(f) if f else None
        for key,job in list(self.jobs.items()):
            if key!=self.current and job.cancel():
                del self.jobs[key]
        if self.current in self.cache:
            self.cache.move_to_end(self.current)
            return self.cache[self.current]
        return None

    def request(self,f):
        key=photo_key(f)
        if self.closed or key in self.jobs or key in self.cache:
            return
        job=self.pool.submit(decode_photo,f)
        self.jobs[key]=job
        job.add_done_callback(lambda done:self.notify(key,done))

    def notify(self,key,job):
        if not self.closed and not job.cancelled():
            self.finished.emit(key,job)

    @Slot(object,object)
    def complete(self,key,job):
        if self.closed or self.jobs.get(key) is not job:
            return
        del self.jobs[key]
        try:
            image=job.result()
            if image.isNull():
                raise ValueError("图像无法解码")
        except Exception as exc:
            if key==self.current:
                self.ready.emit(None,str(exc))
            return
        size=image.sizeInBytes()
        if size<=self.limit:
            self.cache[key]=image
            self.used+=size
            if self.current in self.cache:
                self.cache.move_to_end(self.current)
            while self.used>self.limit or len(self.cache)>8:
                self.used-=self.cache.popitem(last=False)[1].sizeInBytes()
        # A completed prefetch or an older in-flight request must never replace
        # the selected photo or interrupt playback.
        if key==self.current:
            self.ready.emit(image,"")

    def close(self):
        self.closed=True
        self.pool.shutdown(wait=False,cancel_futures=True)
        self.cache.clear()
        self.used=0
        self.jobs.clear()
