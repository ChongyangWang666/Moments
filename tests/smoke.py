from pathlib import Path
from importlib.util import find_spec
from contextlib import ExitStack
from tempfile import TemporaryDirectory
from threading import Event
import time
import traceback

from PySide6.QtGui import QFontDatabase,QWheelEvent,QKeyEvent
from PySide6.QtCore import Qt,QPoint,QTimer,QPointF,QRect,QEvent
from PySide6.QtWidgets import QPushButton,QTextEdit
from PySide6.QtTest import QTest
from moments.library import Catalog,Control
from moments.window import Window
from moments.dialogs import ArchiveDialog,TimeDialog,SourceDialog
from moments.viewer import Viewer
from moments import previews
from moments.timeline import cached_preview
from moments import viewer as viewer_module
from moments.inspector import BatchRecycleDialog,RecycleDialog
from moments.recycle import inspect_batch_removal,inspect_removal
from moments import recycle as recycle_module
from moments.settings import SettingsDialog,load_settings
from moments.icloud_dialog import ICloudDialog
from moments.transfer_dialog import TransferChoiceDialog,TransferDialog
from moments.smb_dialog import SmbTransferDialog
from moments import icloud,smb,style,transfer
from tests.sample import fixture,still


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
        def release_viewers():
            for widget in app.topLevelWidgets():
                if isinstance(widget, Viewer) and not widget.closing:
                    widget.reject()
            app.processEvents()

        with TemporaryDirectory() as td, ExitStack() as cleanup:
            cleanup.callback(release_viewers)
            root=Path(td)
            catalog=Catalog(root/"db")
            win=Window(catalog)
            win.show()
            shot(win,"empty")
            win.add_dirs([fixture(root/"photos")])
            wait(lambda: not win.job and not win.loading and len(win.grid.cache)>=6)
            assert len(win.items)==15
            shot(win,"timeline")
            assert win.group.checkedId()==1 and not win.filters.isVisible()
            win.nav["recent"][0].click()
            assert win.grid.by_import
            win.navigate("all")
            win.source_filter.setCurrentIndex(1)
            win.state_filter.setCurrentIndex(1)
            win.filter()
            win.grid.select({win.grid.data[0].id,win.grid.data[2].id})
            shot(win,"overview")
            win.reset_filters()
            assert not win.grid.selected
            win.group.button(0).click()
            grid=win.grid
            QTest.mouseClick(grid.viewport(),Qt.LeftButton,pos=QPoint(grid.w-14,60))
            assert grid.selected=={grid.data[0].id}
            QTest.keyClick(grid,Qt.Key_Down)
            assert grid.anchor==2
            QTest.keyClick(grid,Qt.Key_Up)
            assert grid.anchor==0
            grid.select(set())
            for expected in (True,False):
                QTest.mouseClick(grid.viewport(),Qt.LeftButton,pos=QPoint(grid.w-14,44+grid.h-18))
                assert grid.data[0].favorite==expected and not grid.selected
            assert win.heading.font().family()==win.sort.font().family()==win.group.button(0).font().family()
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
            # Verify minimum width timeline toolbar still fits cleanly with online/offline filter.
            win.resize(975,600)
            shot(win,"timeline-min")
            win.resize(1250,795)
            # Verify select-all toggles between selecting and deselecting current scope.
            assert "全选当前范围" in win.all_btn.text()
            win.all_btn.click()
            assert len(win.grid.selected)==len(win.grid.data)==15
            assert "取消全选当前范围" in win.all_btn.text()
            shot(win,"selected-all")
            win.all_btn.click()
            assert not win.grid.selected
            assert "全选当前范围" in win.all_btn.text()
            QTest.keyClick(win.grid,Qt.Key_A,Qt.ControlModifier)
            assert len(win.grid.selected)==15
            QTest.keyClick(win.grid,Qt.Key_A,Qt.ControlModifier)
            assert not win.grid.selected
            # Verify online/offline state filter works cleanly.
            off_dir=root/"offline_src"
            off_dir.mkdir()
            still(off_dir/"off.jpg",index=99)
            off_sid=catalog.add_source(off_dir)
            win.update_sources()
            win.scan({off_sid})
            wait(lambda:not win.job and not win.loading)
            with catalog.db() as db:
                db.execute("UPDATE sources SET status='离线' WHERE id=?",(off_sid,))
                db.execute("UPDATE files SET available=0 WHERE source=?",(off_sid,))
            win.update_sources()
            win.reload()
            wait(lambda:not win.loading)
            win.state_filter.setCurrentIndex(2)
            win.filter()
            assert len(win.grid.data)==1 and win.grid.data[0].issue=="来源离线"
            off_item=win.grid.data[0]
            win.grid.select({off_item.id})
            assert not win.del_btn.isEnabled()
            win.state_filter.setCurrentIndex(1)
            win.filter()
            assert len(win.grid.data)==15 and all(it.available for it in win.grid.data)
            # Navigating across tabs resets filters (Option A) while preserving sort/group,
            # excludes pure offline items from 待整理, and shows issue sub-filter & sidebar counts.
            assert win.heading.text()=="全部项目"
            win.sort.setCurrentIndex(1)
            win.group.button(1).click()
            win.source_filter.setCurrentIndex(1)
            win.navigate("issue")
            win.filter_btn.click()
            assert win.state_filter.isHidden() and win.issue_filter.isVisible()
            assert win.source_filter.currentIndex()==0 and win.state_filter.currentIndex()==0
            assert win.sort.currentIndex()==1 and win.group.checkedId()==1
            assert len(win.grid.data)==1 and win.grid.data[0].issue_category=="date"
            assert win.nav["issue"][0].count_text()=="1" and "1" in win.nav["issue"][0].accessibleName()
            assert win.nav["dup"][0].count_text()=="1" and "1" in win.nav["dup"][0].accessibleName()
            assert win.nav["missing"][0].count_text()==""
            shot(win,"issue-view")
            win.issue_filter.setCurrentIndex(2)
            win.filter()
            assert len(win.grid.data)==1
            win.issue_filter.setCurrentIndex(1)
            win.filter()
            assert not win.grid.data
            win.navigate("missing")
            assert win.state_filter.isHidden() and win.issue_filter.isHidden()
            win.sort.setCurrentIndex(0)
            win.group.button(0).click()
            win.navigate("all")
            assert win.state_filter.isVisible() and win.issue_filter.isHidden()
            win.filter_btn.click()
            assert win.issue_filter.currentIndex()==0 and win.state_filter.currentIndex()==0
            # Verify batch recycle dialog, Esc cancel, Enter confirm (skipping offline item), and restore.
            batch_photo=next(it for it in win.items if it.available and it.kind=="photo" and not it.duplicates)
            batch_live=next(it for it in win.items if it.available and it.kind=="live")
            win.grid.select({batch_photo.id,batch_live.id,off_item.id})
            assert win.del_btn.isEnabled()
            b_preview=inspect_batch_removal(catalog,win.chosen(),outside=0)
            bdlg=BatchRecycleDialog(win,b_preview)
            bdlg.show()
            shot(bdlg,"batch-confirm")
            bdlg.reject()
            bdlg.deleteLater()
            batch_trash=root/"batch-trash"
            batch_trash.mkdir()
            batch_moved=[]
            orig_batch_exec=recycle_module.execute_batch_removal
            def sim_batch_exec(cat,batch,move=None,control=None):
                def mover(p):
                    src=Path(p)
                    batch_moved.append(src)
                    src.rename(batch_trash/src.name)
                return orig_batch_exec(cat,batch,move=mover,control=control)
            recycle_module.execute_batch_removal=sim_batch_exec
            try:
                QTimer.singleShot(80,lambda:QTest.keyPress(app.activeModalWidget(),Qt.Key_Escape))
                QTest.keyPress(win.grid,Qt.Key_Delete)
                assert not batch_moved
                QTimer.singleShot(80,lambda:QTest.keyPress(app.activeModalWidget(),Qt.Key_Return))
                QTest.keyPress(win.grid,Qt.Key_Delete)
                wait(lambda:not win.job and not win.loading and len(batch_moved)==3)
                assert len([it for it in win.items if it.kind!="extra"])==14
                assert any(it.kind=="extra" and Path(it.main.path).name=="IMG_8300.AAE" for it in win.items)
                assert off_item.id in win.grid.selected
            finally:
                recycle_module.execute_batch_removal=orig_batch_exec
                for src in batch_moved:
                    (batch_trash/src.name).rename(src)
                with catalog.db() as db:
                    db.execute("UPDATE files SET trashed=0,available=1,missing=0 WHERE source!=?",(off_sid,))
                    db.execute("DELETE FROM files WHERE source=?",(off_sid,))
                    db.execute("DELETE FROM sources WHERE id=?",(off_sid,))
                win.grid.select(set())
                win.update_sources()
                win.reload()
                wait(lambda:not win.loading)
                assert len(win.items)==15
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
            wait(lambda:viewer.full_quality)
            assert viewer.picture.scene().items()[0].pixmap().width()==480
            assert viewer.info.isVisible()
            shot(viewer,"viewer")
            viewer.info_button.click()
            assert viewer.info.isHidden()
            viewer.info_button.click()
            dialog=RecycleDialog(viewer,inspect_removal(catalog,item,[item.main]))
            dialog.show()
            shot(dialog,"confirm")
            dialog.reject()
            viewer.activateWindow()
            v=viewer.picture.viewport()
            wait(lambda: viewer.isActiveWindow() and viewer.full_quality and v.isVisible())
            QTest.qWait(60)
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
            # Drain the preceding drag's queued motion before starting the hold.
            point=v.rect().center()
            QTest.mouseMove(v,point)
            QTest.qWait(80)
            wait(lambda: viewer.isActiveWindow() and viewer.picture.itemAt(point) is not None)
            QTest.mousePress(v,Qt.LeftButton,pos=point)
            assert viewer.press_timer.isActive()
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
            # Verify live photo playback does not switch away from the still photo before a frame arrives.
            viewer.toggle_live()
            if viewer.awaiting_frame:
                assert viewer.stack.currentWidget()==viewer.picture
            wait(lambda:viewer.stack.currentWidget()==viewer.video)
            viewer.toggle_live()
            assert viewer.stack.currentWidget()==viewer.picture
            # Verify video EndOfMedia returns to the first frame poster and can replay.
            wheel(v,-120)
            assert viewer.index==1
            wait(lambda:viewer.stack.currentWidget()==viewer.video and viewer.player.duration()>0)
            viewer.player.setPosition(max(0,viewer.player.duration()-150))
            wait(lambda:viewer.stack.currentWidget()==viewer.picture and not viewer.want_video
                 and viewer.scrub.value()==0 and viewer.video_controls.isVisible())
            assert viewer.picture.scene().items()
            viewer.toggle_video()
            wait(lambda:viewer.stack.currentWidget()==viewer.video and viewer.player.isPlaying())
            # A transient invalid frame well before the end must not freeze playback on the poster.
            mid_pos=viewer.player.position()
            assert mid_pos<viewer.player.duration()-500
            viewer.on_video_frame(viewer.video.videoSink().videoFrame().__class__())
            assert viewer.want_video and viewer.stack.currentWidget()==viewer.video
            viewer.reject()
            # Delay one real image past the next decode. Neither completing late
            # nor prefetching may change the active pixels or the zoom level.
            photos=[it for it in win.grid.data if it.kind=="photo" and not it.duplicates][:4]
            for it in photos:
                assert cached_preview(win.grid.folder,it.main)
            original_decode=previews.decode_photo
            started,release=Event(),Event()
            def slow_decode(f):
                if f.id==photos[0].id:
                    started.set()
                    release.wait(8)
                return original_decode(f)
            previews.decode_photo=slow_decode
            try:
                viewer=Viewer(win,photos,0,catalog)
                viewer.show()
                wait(started.is_set)
                assert viewer.stack.currentWidget()==viewer.picture and not viewer.full_quality
                v=viewer.picture.viewport()
                wheel(v,-120)
                assert viewer.index==1 and viewer.stack.currentWidget()==viewer.picture
                wheel(v,120,Qt.ControlModifier)
                wait(lambda:viewer.full_quality)
                assert viewer.picture.level==1
                expected=original_decode(photos[1].main).pixel(12,12)
                def color():
                    return viewer.picture.scene().items()[0].pixmap().toImage().pixel(12,12)
                assert color()==expected
                release.set()
                wait(lambda:not viewer.photos.jobs)
                assert color()==expected
                wheel(v,120)
                assert viewer.index==0 and viewer.full_quality and viewer.picture.level==0
                assert color()==original_decode(photos[0].main).pixel(12,12)!=expected
                for _ in range(3):
                    wheel(v,-120)
                wait(lambda:viewer.full_quality)
                assert viewer.index==3 and color()==original_decode(photos[3].main).pixel(12,12)
                assert viewer.photos.used<=viewer.photos.limit
            finally:
                release.set()
                previews.decode_photo=original_decode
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
            # Verify Delete key opens confirmation for single photo and co-located live pair,
            # ignores auto-repeat, cancels safely, and advances on confirm.
            single_photo=next(it for it in win.items if it.kind=="photo" and not it.duplicates)
            live_item=next(it for it in win.items if it.kind=="live")
            trash_dir=root/"key-trash"
            trash_dir.mkdir()
            removed_paths=[]
            def sim_key(catalog,request):
                def mover(p):
                    src=Path(p)
                    removed_paths.append(src)
                    src.rename(trash_dir/src.name)
                return original(catalog,request,mover)
            viewer_module.execute_removal=sim_key
            try:
                viewer=Viewer(win,[single_photo,live_item],0,catalog)
                viewer.show()
                wait(lambda:bool(viewer.picture.scene().items()))
                repeat=QKeyEvent(QEvent.KeyPress,Qt.Key_Delete,Qt.NoModifier,autorep=True)
                app.sendEvent(viewer,repeat)
                assert app.activeModalWidget() is None
                QTimer.singleShot(80,lambda:QTest.keyPress(app.activeModalWidget(),Qt.Key_Escape))
                QTest.keyPress(viewer,Qt.Key_Delete)
                assert not removed_paths and len(viewer.items)==2
                QTimer.singleShot(80,lambda:QTest.keyPress(app.activeModalWidget(),Qt.Key_Return))
                QTest.keyPress(viewer,Qt.Key_Delete)
                assert removed_paths==[Path(single_photo.main.path)] and len(viewer.items)==1
                assert viewer.current.id==live_item.id
                live_paths=[Path(p.path) for p in live_item.parts]
                QTimer.singleShot(80,lambda:QTest.keyPress(app.activeModalWidget(),Qt.Key_Enter))
                QTest.keyPress(viewer,Qt.Key_Delete)
                assert set(removed_paths)=={Path(single_photo.main.path),*live_paths}
                viewer.reject()
                for p in [Path(single_photo.main.path),*live_paths]:
                    (trash_dir/p.name).rename(p)
            finally:
                viewer_module.execute_removal=original
            # Verify Settings dialog switches themes live, persists preferences, and supports screenshots.
            settings_dlg=SettingsDialog(win,catalog.folder,win.settings,win.initial_decode)
            settings_dlg.changed.connect(win.apply_settings)
            settings_dlg.show()
            shot(settings_dlg,"settings-light")
            settings_dlg.choose_theme("charcoal")
            assert style.CURRENT_THEME=="charcoal"
            assert load_settings(catalog.folder)["theme"]=="charcoal"
            shot(win,"timeline-dark")
            shot(settings_dlg,"settings-dark")
            settings_dlg.show_page(1)
            settings_dlg.inspector_check.setChecked(False)
            assert not load_settings(catalog.folder)["default_inspector"]
            settings_dlg.decode_box.setCurrentIndex(1)
            assert load_settings(catalog.folder)["decode"]=="software"
            assert settings_dlg.restart_note.isVisible()
            shot(settings_dlg,"settings-playback")
            settings_dlg.show_page(2)
            assert settings_dlg.pages.currentIndex()==2
            shot(settings_dlg,"settings-help-dark")
            settings_dlg.choose_theme("sky")
            shot(settings_dlg,"settings-help")
            settings_dlg.show_page(0)
            settings_dlg.inspector_check.setChecked(True)
            settings_dlg.decode_box.setCurrentIndex(0)
            settings_dlg.accept()
            settings_dlg.deleteLater()
            assert style.CURRENT_THEME=="sky"
            # Verify offline GPS reverse geocoding renders address in inspector and supports search.
            gps_item=next(it for it in win.items if it.kind=="photo" and not it.duplicates)
            gps_item.main.gps="30.24305, 120.14893"
            viewer=Viewer(win,[gps_item],0,catalog,win.settings)
            viewer.show()
            wait(lambda:bool(viewer.picture.scene().items()))
            shot(viewer,"viewer-gps")
            texts=[w.text() for w in viewer.info.widget().findChildren(type(viewer.title))]
            # The public ZIP uses only the bundled GeoNames city index.
            district_data = find_spec("GeoToolCN") is not None
            expected = "浙江省 · 杭州市 · 西湖区" if district_data else "中国 · 杭州市"
            assert expected in texts,texts
            viewer.reject()
            win.search.setText("西湖" if district_data else "杭州")
            win.filter()
            wait(lambda:not win.geocoding)
            assert [it.id for it in win.grid.data]==[gps_item.id]
            win.search.clear()
            win.filter()
            gps_item.main.gps=""
            # Verify iCloud inventory dialog (empty state, populated inventory, month summary, and batch tabs).
            icloud_dlg=ICloudDialog(win,catalog)
            icloud_dlg.show()
            assert icloud_dlg.stat_cards["cloud"][0].text()=="未接入"
            shot(icloud_dlg,"icloud-empty")
            sync_sample=root/"icloud_sample"
            sync_sample.mkdir()
            (sync_sample/"20241001_cloud.jpg").write_bytes(b"C"*2048)
            (sync_sample/"nodate_clip.mov").write_bytes(b"V"*4096)
            rid=icloud.add_root(catalog,sync_sample,mode="sync")
            import os
            def fake_probe(path):
                st=os.lstat(path)
                return dict(size=st.st_size,modified=st.st_mtime_ns,attrs=0,reparse_tag=0,on_disk=0,pin_state=0,cloud_state="cloud_only",error="")
            icloud.inventory(catalog,Control(),{rid},probe_fn=fake_probe)
            icloud_dlg.reload_state()
            assert icloud_dlg.inv_model.rowCount()==2
            shot(icloud_dlg,"icloud-inventory")
            icloud_dlg.tabs.setCurrentIndex(1)
            assert icloud_dlg.month_model.rowCount()==2
            shot(icloud_dlg,"icloud-months")
            icloud_dlg.tabs.setCurrentIndex(0)
            icloud_dlg.select_all_visible()
            bid=icloud.create_batch(catalog,rid,[r["id"] for r in icloud_dlg.inv_model.rows],name="测试批次")
            icloud_dlg.current_batch_id=bid
            icloud_dlg.reload_batches()
            icloud_dlg.tabs.setCurrentIndex(2)
            assert icloud_dlg.batch_item_model.rowCount()==2
            shot(icloud_dlg,"icloud-batches")
            icloud_dlg.reject()
            icloud_dlg.deleteLater()
            # Verify LAN transfer dialog starts cleanly on loopback, renders QR code, and stops on close.
            recv_dir=root/"phone_recv"
            recv_dir.mkdir()
            tdlg=TransferDialog(win,catalog)
            tdlg.receive_dir=str(recv_dir)
            tdlg.dir_edit.setText(str(recv_dir))
            tdlg.open_dir_btn.setEnabled(True)
            tdlg.show()
            from functools import partial
            from unittest.mock import patch
            with patch.object(transfer,"TransferSession",partial(transfer.TransferSession,bind_host="127.0.0.1")):
                tdlg.start_session()
            assert tdlg.session and not tdlg.session.stopped
            assert not tdlg.qr_label.pixmap().isNull()
            shot(tdlg,"transfer-light")
            style.theme(app,"charcoal")
            tdlg.refresh_theme()
            shot(tdlg,"transfer-dark")
            style.theme(app,"sky")
            tdlg.refresh_theme()
            sess=tdlg.session
            tdlg.reject()
            assert sess.stopped
            tdlg.deleteLater()
            # Verify TransferChoiceDialog and SmbTransferDialog (including leftover warning state) render cleanly.
            choice_dlg=TransferChoiceDialog(win,catalog)
            choice_dlg.show()
            shot(choice_dlg,"transfer-choice-light")
            style.theme(app,"charcoal")
            choice_dlg.refresh_theme()
            shot(choice_dlg,"transfer-choice-dark")
            style.theme(app,"sky")
            choice_dlg.refresh_theme()
            choice_dlg.reject()
            choice_dlg.deleteLater()
            fake_state=smb.SmbState(share_name="Moments-AB12",path=str(recv_dir),username="Moments_XY34",
                                    created_user=True,ip="192.168.1.9",started_at="2026-12-22 21:50:00",
                                    network_category="Private")
            smb.save_session(catalog.folder,fake_state)
            choice_left=TransferChoiceDialog(win,catalog)
            choice_left.show()
            shot(choice_left,"transfer-choice-leftover")
            choice_left.reject()
            choice_left.deleteLater()
            sdlg=SmbTransferDialog(win,catalog,network_fn=lambda:("Private","专用网络（Wi-Fi）"))
            sdlg.show()
            assert sdlg.leftover_bar.isVisible()
            shot(sdlg,"smb-leftover")
            style.theme(app,"charcoal")
            sdlg.refresh_theme()
            shot(sdlg,"smb-dark")
            style.theme(app,"sky")
            sdlg.refresh_theme()
            smb.clear_session(catalog.folder)
            sdlg.state=None
            sdlg._apply_state(is_leftover=False)
            sdlg.reject()
            sdlg.deleteLater()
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
            # Two copies, one selected source. Check the actual viewer and Delete confirmation.
            a,b=root/"来源A",root/"来源B"
            a.mkdir()
            b.mkdir()
            still(a/"shared.jpg")
            other=b/"shared.jpg"
            other.write_bytes((a/"shared.jpg").read_bytes())
            sc=Catalog(root/"scope-db")
            sc.add_source(a)
            sid=sc.add_source(b)
            sw=Window(sc)
            sw.show()
            wait(lambda:not sw.startup_refresh and not sw.loading and not sw.job)
            sw.filter_btn.click()
            sw.source_filter.setCurrentIndex(sw.source_filter.findData(sid))
            sw.filter()
            assert len(sw.grid.data)==1 and sw.chips[sw.source_filter].isVisible()
            viewed=[]
            def check_source():
                dlg=app.activeModalWidget()
                if isinstance(dlg,Viewer):
                    viewed.append(dlg.current.main.path)
                if dlg:
                    dlg.reject()
            QTimer.singleShot(100,check_source)
            QTest.mouseDClick(sw.grid.viewport(),Qt.LeftButton,pos=QPoint(65,105))
            assert viewed==[str(other.resolve())]
            sw.grid.select({sw.grid.data[0].id})
            paths=[]
            def check_paths():
                dlg=app.activeModalWidget()
                if dlg:
                    paths.extend(w.toPlainText() for w in dlg.findChildren(QTextEdit))
                    dlg.reject()
            QTimer.singleShot(100,check_paths)
            QTest.keyClick(sw.grid,Qt.Key_Delete)
            assert paths==viewed and other.read_bytes()==(a/"shared.jpg").read_bytes()
            sw.chips[sw.source_filter].click()
            assert not sw.grid.selected and not sw.source_filter.currentData()
            with sc.db() as db:
                db.execute("UPDATE sources SET status='离线' WHERE id=?",(sid,))
                db.execute("UPDATE files SET available=0 WHERE source=?",(sid,))
            sw.update_sources()
            sw.reload()
            wait(lambda:not sw.loading)
            sw.source_filter.setCurrentIndex(sw.source_filter.findData(sid))
            sw.state_filter.setCurrentIndex(1)
            sw.filter()
            assert not sw.grid.data
            sw.state_filter.setCurrentIndex(2)
            sw.filter()
            assert len(sw.grid.data)==1 and sw.grid.data[0].issue=="来源离线"
            sw.grid.select({sw.grid.data[0].id})
            assert not sw.del_btn.isEnabled()
            sw.close()
            wait(lambda:not sw.grid.jobs)
        return 0
    except Exception:
        traceback.print_exc()
        if Path(".trial").is_dir():
            Path(".trial/smoke-error.txt").write_text(traceback.format_exc(),encoding="utf8")
        return 1
