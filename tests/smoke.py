from pathlib import Path
from tempfile import TemporaryDirectory
import time
import traceback

from PySide6.QtGui import QFontDatabase,QWheelEvent
from PySide6.QtCore import Qt,QPoint,QTimer,QPointF,QRect
from PySide6.QtWidgets import QPushButton
from PySide6.QtTest import QTest
from moments.library import Catalog
from moments.window import Window
from moments.dialogs import ArchiveDialog,TimeDialog,SourceDialog
from moments.viewer import Viewer
from moments import viewer as viewer_module
from moments.inspector import RecycleDialog
from moments.recycle import inspect_removal
from tests.sample import fixture


def run(app):
    for name in ["msyh","msyhbd"]:
        QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+name+".ttc")
    def wait(predicate,timeout=12):
        end=time.time()+timeout
        while time.time()<end:
            app.processEvents()
            if predicate():
                return
            time.sleep(.02)
        raise AssertionError("Timeout waiting for "+str(predicate))
    def shot(widget,name):
        if Path(".trial").is_dir():
            app.processEvents()
            widget.grab().save(".trial/"+name+".png")
            if name=="timeline" and widget.devicePixelRatioF()>1:
                widget.grab(QRect(0,0,740,118)).save(".trial/header-hidpi.png")
    def wheel(widget,units,modifiers=Qt.NoModifier):
        center=widget.rect().center()
        event=QWheelEvent(QPointF(center),QPointF(widget.mapToGlobal(center)),
                          QPoint(),QPoint(0,units),Qt.NoButton,modifiers,Qt.NoScrollPhase,False)
        app.sendEvent(widget,event)
    try:
        with TemporaryDirectory() as td:
            root=Path(td)
            catalog=Catalog(root/"db")
            win=Window(catalog)
            win.show()
            shot(win,"empty")
            win.add_dirs([fixture(root/"photos")])
            wait(lambda: not win.job and not win.loading and len(win.grid.cache)>=6)
            assert len(win.items)==15
            shot(win,"timeline")
            assert win.heading.font().family()==win.sort.font().family()==win.group.font().family()
            item=win.grid.data[0]
            assert item.kind=="live"
            opened=[]
            def check_open():
                v=app.activeModalWidget()
                if v:
                    opened.append(isinstance(v,Viewer) and v.info.isVisible())
                    v.reject()
            QTimer.singleShot(100,check_open)
            QTest.mouseDClick(win.grid.viewport(),Qt.LeftButton,pos=QPoint(65,105))
            assert opened==[True]
            win.grid.select({item.id})
            win.favorite()
            album=catalog.new_label("album","测试相册")
            win.rebuild_labels()
            win.apply_label(album,True)
            assert item.favorite and item.labels
            shot(win,"selected")
            d=TimeDialog(win,[item])
            d.show()
            shot(d,"clock")
            d.reject()
            d=SourceDialog(win,catalog)
            d.show()
            shot(d,"sources")
            d.reject()
            viewer=Viewer(win,win.grid.data,0,catalog)
            viewer.show()
            wait(lambda:bool(viewer.picture.scene().items()))
            assert viewer.info.isVisible()
            shot(viewer,"viewer")
            viewer.info_button.click()
            assert viewer.info.isHidden()
            viewer.info_button.click()
            dialog=RecycleDialog(viewer,inspect_removal(catalog,item,[item.main]))
            dialog.show()
            shot(dialog,"confirm")
            dialog.reject()
            v=viewer.picture.viewport()
            wheel(v,120,Qt.ControlModifier)
            assert viewer.index==0 and viewer.picture.level==1
            wheel(v,-120,Qt.ControlModifier)
            assert viewer.picture.level==0
            wheel(viewer.info.viewport(),-120)
            assert viewer.index==0
            viewer.picture.zoom(3)
            before=viewer.picture.horizontalScrollBar().value()
            QTest.mousePress(v,Qt.LeftButton)
            QTest.mouseMove(v,v.rect().center()+QPoint(50,0))
            assert not viewer.press_timer.isActive()
            assert viewer.picture.horizontalScrollBar().value()!=before
            QTest.mouseRelease(v,Qt.LeftButton)
            viewer.picture.fit()
            QTest.mousePress(v,Qt.LeftButton)
            wait(lambda:viewer.holding=="mouse" and viewer.stack.currentWidget()==viewer.video)
            wheel(viewer.video,-120)
            assert viewer.index==0
            QTest.mouseRelease(viewer.video,Qt.LeftButton)
            assert viewer.stack.currentWidget()==viewer.picture
            QTest.keyPress(viewer,Qt.Key_Space)
            wait(lambda:viewer.video.videoSink().videoFrame().isValid() and viewer.player.position()>100)
            QTest.keyRelease(viewer,Qt.Key_Space)
            assert viewer.stack.currentWidget()==viewer.picture
            wheel(v,-60)
            assert viewer.index==0
            wheel(v,-60)
            assert viewer.index==1
            wait(lambda:viewer.video.videoSink().videoFrame().isValid() and viewer.player.position()>100)
            wheel(viewer.video,-120)
            assert viewer.index==2
            wait(lambda:viewer.stack.currentWidget()==viewer.picture)
            wheel(v,120)
            assert viewer.index==1
            wheel(viewer.video,120)
            assert viewer.index==0
            viewer.reject()
            duplicate=next(it for it in win.items if it.duplicates)
            viewer=Viewer(win,[duplicate],0,catalog)
            viewer.show()
            wait(lambda:bool(viewer.picture.scene().items()))
            def buttons():
                return viewer.info.widget().findChildren(QPushButton,"trash")
            assert len(buttons())==2
            shot(viewer,"duplicates")
            original=viewer_module.execute_removal
            def simulate(catalog,request):
                return original(catalog,request,lambda p:Path(p).rename(root/"simulated-trash"))
            viewer_module.execute_removal=simulate
            try:
                QTimer.singleShot(80,lambda:app.activeModalWidget().reject())
                buttons()[1].click()
                assert not viewer.modified and len(buttons())==2
                first=Path(duplicate.main.path)
                QTimer.singleShot(80,lambda:app.activeModalWidget().accept())
                buttons()[0].click()
                assert viewer.modified and not first.exists() and len(buttons())==1
                assert Path(viewer.current.main.path).is_file()
                viewer.reject()
                (root/"simulated-trash").rename(first)
            finally:
                viewer_module.execute_removal=original
            win.scan()
            wait(lambda:not win.job and not win.loading)
            dest=root/"out"
            dest.mkdir()
            d=ArchiveDialog(win,catalog,win.items,"测试范围")
            d.show()
            d.dest.setText(str(dest))
            d.prepare()
            wait(lambda:d.job is None)
            assert d.plan and d.start.isEnabled()
            shot(d,"archive")
            d.start.click()
            wait(lambda:d.job is None)
            assert d.result_info["copied"]==14 and d.result_info["pending"]==1,d.result_info
            d.reject()
            win.close()
            wait(lambda:not win.grid.jobs)
            assert any(it.favorite and it.labels for it in Catalog(root/"db").all_items())
            # Outside changes are detected at startup, then on manual refresh.
            missing=root/"photos/no_date.jpg"
            missing.rename(root/"away.jpg")
            again=Window(catalog)
            again.show()
            wait(lambda:not again.startup_refresh and not again.loading and not again.job)
            assert len(again.grid.data)==14
            again.navigate("missing")
            assert len(again.grid.data)==1 and not again.archive_button.isEnabled()
            (root/"away.jpg").rename(missing)
            again.refresh.click()
            wait(lambda:not again.loading and not again.job)
            assert not again.grid.data
            again.navigate("all")
            assert len(again.grid.data)==15
            again.close()
            wait(lambda:not again.grid.jobs)
        return 0
    except Exception:
        traceback.print_exc()
        if Path(".trial").is_dir():
            Path(".trial/smoke-error.txt").write_text(traceback.format_exc(),encoding="utf8")
        return 1
