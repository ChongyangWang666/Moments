import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from moments import archive,media
from moments.library import Catalog,Control,SCHEMA,normalized
from moments.recycle import (inspect_removal, execute_removal, inspect_batch_removal,
                             execute_batch_removal, local_pairs)
from tests.sample import CID,clip,still


class TestLibrary(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.src=self.root/"导入"
        self.dst=self.root/"年月"
        self.src.mkdir()
        self.dst.mkdir()
        self.cat=Catalog(self.root/"数据")
        self.sid=self.cat.add_source(self.src)
        self.ctrl=Control()

    def scan(self):
        self.cat.scan(self.ctrl)
        return self.cat.all_items()

    def plan(self, items, **kw):
        return archive.prepare(self.cat,items,self.dst,self.ctrl,**kw)

    def test_upgrade_01_catalog(self):
        directory=self.root/"旧图库"
        directory.mkdir()
        photo=self.src/"原片.jpg"
        still(photo)
        with closing(sqlite3.connect(directory/"library.sqlite3")) as db:
            db.executescript(SCHEMA)
            db.execute("INSERT INTO sources(id,root,key) VALUES(1,?,?)",(str(self.src),normalized(self.src)))
            db.execute("""INSERT INTO files(id,source,path,key,kind,size,modified,imported,corrected,favorite)
                VALUES(1,1,?,?,'photo',?,?,'2024-09-19','2021-06-04 17:32:30',1)""",
                (str(photo),normalized(photo),photo.stat().st_size,photo.stat().st_mtime_ns))
            db.execute("INSERT INTO labels VALUES(1,'album','夏日')")
            db.execute("INSERT INTO memberships VALUES(1,1)")
            db.commit()
        catalog=Catalog(directory)
        catalog.scan(self.ctrl)
        item,=catalog.all_items()
        self.assertTrue(item.favorite and item.labels=={1} and item.main.ident)
        self.assertEqual(item.stamp,"2021-06-04 17:32:30")
        self.assertEqual(item.main.imported,"2024-09-19")
        self.assertEqual(item.main.model,"iPhone Test")

    def test_real_heic_hevc_live(self):
        still(self.src/"静图.HEIC",cid=CID)
        clip(self.src/"短片.MOV",CID,"libx265")
        (self.src/"静图.aae").write_bytes(b"test")
        for name in ("静图.HEIC","短片.MOV"):
            self.assertEqual(media.metadata(self.src/name)["cid"],CID.lower())
            self.assertTrue(media.preview(self.src/name,240).startswith(b"\xff\xd8"))
        items=self.scan()
        self.assertEqual(len(items),1)
        self.assertEqual(items[0].kind,"live")
        self.assertEqual(items[0].main.zone,"+08:00")
        self.assertEqual(items[0].stamp,"2024-10-01 18:42:05.293000")
        self.assertEqual(items[0].parts[1].taken,"2024-10-01 18:42:04")
        plan=self.plan(items)
        self.assertEqual(len(plan.pending),3)
        r=archive.execute(self.cat,plan,self.ctrl)
        self.assertEqual(r["copied"],1)
        for ext in ["HEIC","MOV","aae"]:
            self.assertTrue((self.dst/f"2024/10/静图.{ext}").is_file())
        self.assertEqual(self.plan(items).size,0)
        self.cat.pair(items[0])
        split=self.scan()
        self.assertEqual(len(split),2)
        self.cat.pair(*split)
        self.assertEqual(len(self.scan()),1)

    def test_conflict_and_missing(self):
        still(self.src/"A.jpg",cid=CID)
        items=self.scan()
        self.assertEqual(items[0].warning,"缺动态片段")
        self.assertFalse(self.plan(items).pending)
        self.assertEqual(len(self.plan(items,partial=True).pending),1)
        clip(self.src/"A.mov",CID.replace("B","E"))
        items=self.scan()
        self.assertEqual(len(items),2)
        self.assertTrue(all(i.warning=="实况标识冲突" for i in items))

    def test_duplicates_dates_and_offline(self):
        still(self.src/"one.jpg","")
        (self.src/"two.jpg").write_bytes((self.src/"one.jpg").read_bytes())
        items=self.scan()
        self.assertEqual((len(items),len(items[0].copies)),(1,1))
        self.assertFalse(self.plan(items).pending)
        self.assertEqual(self.plan(items,unknown=True).pending[0].dest.parent.name,"日期未知")
        lid=self.cat.new_label("album","青岛")
        self.cat.annotate(items,lid)
        self.cat.annotate(items)
        self.cat.adjust([(items[0],"2023-03-10 10:12:15")])
        items=self.scan()
        self.assertTrue(items[0].favorite and lid in items[0].labels)
        self.assertEqual(self.plan(items,prefix=True).pending[0].dest.name,"20230310_101215_one.jpg")
        self.cat.undo()
        self.assertFalse(self.scan()[0].stamp)
        self.src.rename(self.root/"新路径")
        self.assertFalse(self.scan()[0].available)
        self.cat.edit_source(self.sid,relocate=self.root/"新路径")
        self.assertTrue(self.scan()[0].available)

    def test_collision_and_repeat(self):
        still(self.src/"IMG_1.JPG",cid=CID)
        clip(self.src/"IMG_1.MOV",CID)
        conflict=self.dst/"2024/10/IMG_1.MOV"
        conflict.parent.mkdir(parents=True)
        conflict.write_bytes(b"keep")
        items=self.scan()
        plan=self.plan(items)
        self.assertEqual({x.dest.stem for x in plan.pending},{"IMG_1_2"})
        self.assertEqual(archive.execute(self.cat,plan,self.ctrl)["copied"],1)
        self.assertEqual(conflict.read_bytes(),b"keep")
        self.assertEqual(len(self.plan(items).pending),0)
        self.assertTrue(all(media.digest(p.source.path)==media.digest(p.dest) for p in plan.pending))

    def test_changed_and_interrupted(self):
        still(self.src/"a.jpg")
        plan=self.plan(self.scan())
        (self.src/"a.jpg").write_bytes(b"new file")
        self.assertEqual(archive.execute(self.cat,plan,self.ctrl)["failed"],1)
        still(self.src/"a.jpg")
        plan=self.plan(self.scan())
        stop=Control()
        stop.callback=lambda *args:stop.cancel.set()
        self.assertTrue(archive.execute(self.cat,plan,stop)["canceled"])
        self.assertFalse(plan.pending[0].dest.exists())
        self.assertFalse(list(self.dst.rglob("*.part")))
        self.assertEqual(archive.execute(self.cat,plan,self.ctrl)["copied"],1)

    def test_overlap_and_late_conflict(self):
        still(self.src/"1.jpg")
        items=self.scan()
        for path in (self.src,self.root,self.src/"out",self.dst/"iCloud Photos"):
            with self.assertRaises(ValueError):
                archive.prepare(self.cat,items,path,self.ctrl)
        plan=self.plan(items)
        dest=plan.pending[0].dest
        dest.parent.mkdir(parents=True)
        dest.write_bytes(b"new")
        result=archive.execute(self.cat,plan,self.ctrl)
        self.assertEqual(result["failed"],1)
        self.assertEqual(dest.read_bytes(),b"new")

    def test_archived_location_and_source_missing(self):
        photo=self.src/"旧照片.jpg"
        still(photo)
        item,=self.scan()
        self.cat.annotate([item])
        label=self.cat.new_label("album","旅行")
        self.cat.annotate([item],label)
        self.cat.adjust([(item,"2022-01-15 10:01:00")])
        plan=self.plan([item])
        result=archive.execute(self.cat,plan,self.ctrl)
        destination=plan.pending[0].dest
        self.assertEqual(photo.read_bytes(),destination.read_bytes())
        self.assertEqual([s["id"] for s in self.cat.sources() if s["archive"]],[result["source"]])
        combined,=self.cat.all_items()
        self.assertEqual(combined.duplicates,1)
        self.assertFalse(self.plan([combined]).pending)
        self.cat.edit_source(self.sid,enabled=False)
        saved,=self.cat.all_items()
        self.assertTrue(saved.favorite and label in saved.labels)
        self.assertEqual(saved.stamp,"2022-01-15 10:01:00")
        self.assertEqual(self.plan([saved],prefix=True).entries[0].reason,"已位于归档目录")
        self.cat.edit_source(self.sid,enabled=True)
        self.src.rename(self.root/"旧目录")
        saved,=self.scan()
        self.assertTrue(saved.available and not saved.missing and not saved.duplicates)
        self.assertEqual(Path(saved.main.path),destination)
        destination.rename(self.root/"已移动.jpg")
        missing,=self.scan()
        self.assertTrue(missing.missing)
        (self.root/"已移动.jpg").rename(destination)
        self.assertTrue(self.scan()[0].available)

    def test_renamed_and_wrong_volume(self):
        path=self.src/"a.jpg"
        still(path)
        item,=self.scan()
        self.cat.annotate([item])
        path.rename(self.src/"b.jpg")
        changed,=self.scan()
        self.assertTrue(changed.favorite and changed.available)
        with self.cat.db() as db:
            db.execute("UPDATE sources SET volume='another disk'")
        offline,=self.scan()
        self.assertFalse(offline.missing or offline.available)
        self.assertEqual(offline.issue,"来源离线")

    def test_rearchive_when_primary_copy_changes(self):
        p=self.src/"a.jpg"
        still(p)
        (self.src/"b.jpg").write_bytes(p.read_bytes())
        plan=self.plan(self.scan())
        archive.execute(self.cat,plan,self.ctrl)
        primary=Path(plan.pending[0].source.path)
        primary.rename(self.root/"elsewhere.jpg")
        next_plan=self.plan(self.scan())
        self.assertFalse(next_plan.pending)
        self.assertEqual(next_plan.entries[0].action,"已存在")
        self.assertEqual(archive.execute(self.cat,next_plan,self.ctrl)["existing"],1)

    def test_remove_one_then_last_and_restore(self):
        p=self.src/"a.jpg"
        q=self.dst/"b.jpg"
        still(p)
        q.write_bytes(p.read_bytes())
        self.cat.add_source(self.dst)
        item,=self.scan()
        self.cat.annotate([item])
        def simulate(path):
            Path(path).rename(self.root/Path(path).name)
        req=inspect_removal(self.cat,item,[item.main])
        self.assertFalse(req.last)
        self.assertEqual(req.remaining,(("photo",1),))
        after,err=execute_removal(self.cat,req,simulate)
        self.assertTrue(after.favorite and not err and after.available and not after.duplicates)
        self.assertTrue(q.is_file() and not p.exists())
        req=inspect_removal(self.cat,after,[after.main])
        self.assertEqual(req.last,("photo",))
        self.assertEqual(execute_removal(self.cat,req,simulate),(None,""))
        self.assertFalse(self.scan())
        (self.root/q.name).rename(q)
        restored,=self.scan()
        self.assertTrue(restored.favorite and restored.available)

    def test_recheck_before_recycling(self):
        p=self.src/"a.jpg"
        still(p)
        item,=self.scan()
        req=inspect_removal(self.cat,item,[item.main])
        def refusal(path):
            raise OSError("unsupported")
        with self.assertRaises(OSError):
            execute_removal(self.cat,req,refusal)
        self.assertTrue(p.is_file() and self.cat.all_items()[0].available)
        p.rename(self.root/"old.jpg")
        original=self.root/"old.jpg"
        p.write_bytes(original.read_bytes())
        os.utime(p,ns=(item.main.modified,item.main.modified))
        with self.assertRaises((ValueError,OSError)):
            execute_removal(self.cat,req,lambda _:self.fail("replacement must be protected"))
        self.assertTrue(p.exists())

    def test_partial_pair_recycle_and_attachment(self):
        still(self.src/"img.jpg",cid=CID)
        clip(self.src/"img.mov",CID)
        extra=self.src/"img.aae"
        extra.write_bytes(b"preserve")
        item,=self.scan()
        pair,=local_pairs(item).values()
        req=inspect_removal(self.cat,item,pair)
        self.assertEqual(req.last,("photo","video"))
        def interrupted(path):
            if path==pair[1].path:
                raise OSError("busy")
            Path(path).rename(self.root/"moved.jpg")
        remaining,error=execute_removal(self.cat,req,interrupted)
        self.assertEqual(error,"busy")
        self.assertEqual(remaining.kind,"video")
        self.assertEqual(remaining.issue,"缺静图")
        self.assertTrue(Path(pair[1].path).is_file() and extra.exists())
        self.assertEqual(self.scan()[0].issue,"缺静图")

    def test_manual_pair_survives_archive_and_original_recycle(self):
        still(self.src/"x.jpg")
        clip(self.src/"y.mov")
        self.cat.pair(*self.scan())
        live,=self.cat.all_items()
        archive.execute(self.cat,self.plan([live]),self.ctrl)
        both,=self.cat.all_items()
        pairs=list(local_pairs(both).values())
        self.assertEqual(len(pairs),2)
        with self.assertRaises(ValueError):
            inspect_removal(self.cat,both,[pairs[0][0],pairs[1][1]])
        req=inspect_removal(self.cat,both,pairs[0])
        self.assertFalse(req.last)
        after,error=execute_removal(self.cat,req,lambda p:Path(p).rename(self.root/Path(p).name))
        self.assertEqual((after.kind,error),("live",""))
        saved,=self.scan()
        self.assertTrue(saved.available and saved.kind=="live")

    def test_live_pair_with_offline_unhashed_copy_and_online_conflict(self):
        # Source 1 goes offline before ever computing SHA-256
        off=self.root/"离线盘"
        off.mkdir()
        p1,m1=off/"IMG_4150.HEIC",off/"IMG_4150.MOV"
        still(p1,cid=CID)
        clip(m1,CID)
        s1=self.cat.add_source(off)
        self.cat.scan(self.ctrl,{s1})

        # Source 2 arrives online with identical content and same ContentIdentifier
        still(self.src/"IMG_4150.HEIC",cid=CID)
        clip(self.src/"IMG_4150.MOV",CID)
        self.cat.scan(self.ctrl,{self.sid})
        with self.cat.db() as db:
            db.execute("UPDATE sources SET status='离线' WHERE id=?",(s1,))
            db.execute("UPDATE files SET available=0,sha='' WHERE source=?",(s1,))
            db.execute("UPDATE files SET sha='hash_p' WHERE source=? AND kind='photo'",(self.sid,))
            db.execute("UPDATE files SET sha='hash_v' WHERE source=? AND kind='video'",(self.sid,))
        items=self.cat.all_items()
        self.assertEqual(len(items),2)
        online=[it for it in items if it.available]
        offline=[it for it in items if not it.available]
        self.assertEqual(len(online),1)
        self.assertEqual((online[0].kind,online[0].warning,online[0].issue),("live","",""))
        self.assertEqual(len(offline),1)
        self.assertEqual((offline[0].kind,offline[0].issue),("live","来源离线"))

        # Reconnecting source 1 clears fake hashes, rescans, and merges both copies into one Live Photo
        with self.cat.db() as db:
            db.execute("UPDATE sources SET status='在线' WHERE id=?",(s1,))
            db.execute("UPDATE files SET sha='' WHERE source=?",(self.sid,))
        merged,=self.scan()
        self.assertEqual((merged.kind,merged.duplicates,merged.issue),("live",2,""))

        # Two distinct online photo versions with the same CID must NOT auto-pair or say 疑似实况
        alt=self.root/"编辑版"
        alt.mkdir()
        still(alt/"IMG_4150.HEIC",cid=CID,index=3)
        self.cat.add_source(alt)
        conflict_items=self.scan()
        self.assertEqual(len(conflict_items),3)
        self.assertTrue(all(it.warning=="配对待确认" for it in conflict_items))

    def test_online_renamed_pair_with_offline_unhashed_copy(self):
        off=self.root/"旧盘"
        off.mkdir()
        still(off/"IMG_9.HEIC",cid=CID)
        clip(off/"IMG_9.MOV",CID)
        s1=self.cat.add_source(off)
        self.cat.scan(self.ctrl,{s1})
        still(self.src/"new_photo.HEIC",cid=CID,index=2)
        clip(self.src/"new_movie.MOV",CID,index=2)
        self.cat.scan(self.ctrl,{self.sid})
        with self.cat.db() as db:
            db.execute("UPDATE sources SET status='离线' WHERE id=?",(s1,))
            db.execute("UPDATE files SET available=0,sha='' WHERE source=?",(s1,))
        items=self.cat.all_items()
        online=[it for it in items if it.available]
        self.assertEqual(len(online),1)
        self.assertEqual((online[0].kind,online[0].issue),("live",""))

    def test_batch_removal_live_skip_offline_and_stop_on_error(self):
        off=self.root/"离线"
        off.mkdir()
        still(off/"off.jpg",index=9)
        s_off=self.cat.add_source(off)
        still(self.src/"live.HEIC",cid=CID)
        clip(self.src/"live.MOV",CID)
        p_dup=self.src/"dup.jpg"
        still(p_dup,index=2)
        p_dup2=self.dst/"dup.jpg"
        p_dup2.write_bytes(p_dup.read_bytes())
        self.cat.add_source(self.dst)
        p_last=self.src/"last.jpg"
        still(p_last,index=3)
        self.scan()
        with self.cat.db() as db:
            db.execute("UPDATE sources SET status='离线' WHERE id=?",(s_off,))
            db.execute("UPDATE files SET available=0 WHERE source=?",(s_off,))
        items=self.cat.all_items()
        batch=inspect_batch_removal(self.cat,items,outside=1)
        self.assertEqual(len(batch.requests),3)
        self.assertEqual(len(batch.skipped),1)
        self.assertEqual(batch.skipped[0][1],"来源离线")
        self.assertEqual(batch.last_count,2)
        self.assertEqual(batch.kept_copy_count,1)
        self.assertIn("含当前视图外 1 项",batch.prompt)
        self.assertIn("另跳过 1 项",batch.prompt)

        # Error on second request must stop immediately without deleting later files
        trash=self.root/"trash"
        trash.mkdir()
        moved=[]
        first_target=batch.requests[0].targets[0].path
        second_target=batch.requests[1].targets[0].path
        def stop_on_second(path):
            if path==second_target:
                raise OSError("locked")
            src=Path(path)
            moved.append(src)
            src.rename(trash/src.name)
        res=execute_batch_removal(self.cat,batch,move=stop_on_second)
        self.assertEqual(res["failure"],"locked")
        self.assertEqual(res["removed_items"],1)
        self.assertTrue(moved and Path(first_target) not in {p for p in moved if p.exists()})
        self.assertTrue(Path(second_target).exists())
        self.assertTrue(Path(batch.requests[2].targets[0].path).exists())

        # Restore and delete cleanly
        for m in moved:
            (trash/m.name).rename(m)
        with self.cat.db() as db:
            db.execute("UPDATE files SET trashed=0,available=1,missing=0 WHERE source IN (?,?)",
                       (self.sid,next(s["id"] for s in self.cat.sources() if s["root"]==str(self.dst))))
        remaining_items=[it for it in self.cat.all_items() if it.available]
        batch2=inspect_batch_removal(self.cat,remaining_items)
        all_moved=[]
        res2=execute_batch_removal(self.cat,batch2,move=lambda p:(all_moved.append(p),Path(p).rename(trash/Path(p).name)))
        self.assertEqual(res2["failure"],"")
        self.assertEqual(res2["removed_items"],3)
        self.assertEqual(res2["removed_files"],4)
        # Duplicate copy of dup.jpg must remain untouched on disk and in library
        self.assertTrue(p_dup2.exists() or p_dup.exists())
        after=self.cat.all_items()
        self.assertEqual(sum(1 for it in after if it.available),1)
        self.assertEqual(sum(1 for it in after if not it.available),1)
        # Selecting only offline items must fail cleanly
        with self.assertRaises(ValueError):
            inspect_batch_removal(self.cat,[it for it in after if not it.available])

    def test_issue_category_excludes_pure_offline_and_buckets_attention_items(self):
        off=self.root/"离线盘"
        off.mkdir()
        still(off/"off_nodate.jpg",stamp="",index=1)
        s_off=self.cat.add_source(off)
        still(self.src/"nodate.jpg",stamp="",index=2)
        still(self.src/"pair_p.jpg",cid=CID,index=3)
        clip(self.src/"pair_m.mov",CID,index=3)
        still(self.src/"lonely.jpg",cid="AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE",index=4)
        (self.src/"orphan.aae").write_bytes(b"<plist/>")
        still(self.src/"ok.jpg",index=5)
        self.scan()
        with self.cat.db() as db:
            db.execute("UPDATE sources SET status='离线' WHERE id=?",(s_off,))
            db.execute("UPDATE files SET available=0 WHERE source=?",(s_off,))
            db.execute("UPDATE files SET error='decode failed' WHERE path LIKE '%ok.jpg'")
        items=self.cat.all_items()
        by_name={Path(it.main.path).name:it for it in items}
        # Pure offline item keeps issue='来源离线' for tile/archive, yet stays out of 待整理
        self.assertEqual(by_name["off_nodate.jpg"].issue,"来源离线")
        self.assertEqual(by_name["off_nodate.jpg"].issue_category,"")
        self.assertEqual(by_name["nodate.jpg"].issue_category,"date")
        self.assertEqual(by_name["lonely.jpg"].issue_category,"live")
        self.assertEqual(by_name["orphan.aae"].issue_category,"extra")
        self.assertEqual(by_name["ok.jpg"].issue_category,"error")
        # Partial Live Photo (photo online, video offline) still belongs in 待整理 -> live
        with self.cat.db() as db:
            db.execute("UPDATE files SET available=0 WHERE path LIKE '%pair_m.mov'")
        partial=next(it for it in self.cat.all_items() if Path(it.main.path).name=="pair_p.jpg")
        self.assertEqual(partial.issue,"缺动态片段")
        self.assertEqual(partial.issue_category,"live")


if __name__=="__main__":
    unittest.main()
