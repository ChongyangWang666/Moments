"""Deterministic media for testing. No user media is needed."""
import math
import struct
from pathlib import Path

import av
from PIL import Image, ImageDraw

from moments import media


CID = "79B861AF-B324-4587-B507-E75D625356FC"


def scene(index, shift=0):
    width, height = 480, 320
    im = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(im)
    colors = [
        ((87, 76, 133),(255, 175, 105),(60,60,103)),
        ((16,103,156),(146,223,228),(11,74,98)),
        ((69,111,158),(218,220,173),(34,89,77)),
        ((38,43,87),(251,140,136),(67,78,102)),
        ((24,100,161),(239,228,194),(47,161,167)),
        ((68,116,160),(239,205,175),(70,119,149)),
    ]
    a,b,c=colors[index%len(colors)]
    for y in range(height):
        amount=min(y/193,1)
        if y>193:
            a,b2=b,c
            amount=(y-193)/127
        else:
            b2=b
        draw.line((0,y,width,y),fill=tuple(round(l+(r-l)*amount) for l,r in zip(a,b2)))
    x=95+index%4*73+shift
    draw.ellipse((x-25,102,x+25,152),fill="#fff3cd")
    for k in range(2):
        pts = [(t, round(170+19*k-abs(36*math.cos(index+t/67+2*k)+12*math.sin(t/21+k)))) for t in range(0,500,10)]
        draw.polygon([(0,193)]+pts+[(490,193)],fill=tuple(min(255,v+35*(1-k)) for v in c))
    for k in range(13):
        left=x+math.sin(index+k*32)*22
        draw.line((left-21,199+6*k,left+16,199+6*k),fill="#fff1cb",width=2)
    sail=311-(index%3)*77+shift
    draw.polygon([(sail,215),(sail+50,215),(sail+38,224),(sail+7,224)],fill="#34364c")
    draw.polygon([(sail+26,161),(sail+26,210),(sail,210)],fill="#fff1cb")
    draw.polygon([(sail+29,175),(sail+29,210),(sail+48,210)],fill="#faf2dc")
    return im


def still(path, stamp="2024:10:01 18:42:05", cid="", index=0):
    info=Image.Exif()
    info[272]="iPhone Test"
    fields={36867:stamp,36881:"+08:00",37521:"293"} if stamp else {}
    if cid:
        value=cid.encode()+b"\0"
        fields[37500]=b"Apple iOS\0\0\x01MM"+struct.pack(">HHHII",1,17,2,len(value),32)+b"\0\0\0\0"+value
    if fields:
        info[34665]=fields
    scene(index).save(path,exif=info)


def clip(path, cid="", codec="libx264", index=0, seconds=1, stamp="2024-10-01T18:42:04+0800"):
    with av.open(str(path),"w",options={"movflags":"use_metadata_tags"}) as vid:
        if stamp:
            vid.metadata["com.apple.quicktime.creationdate"]=stamp
        if cid:
            vid.metadata["com.apple.quicktime.content.identifier"]=cid
        s=vid.add_stream(codec,rate=12)
        s.codec_context.width=480
        s.codec_context.height=320
        s.codec_context.pix_fmt="yuv420p"
        s.codec_context.options={"preset":"ultrafast","threads":"2"}
        if codec=="libx265":
            s.codec_context.options.update({"x265-params":"pools=2:log-level=error"})
        for i in range(seconds*12):
            frame=av.VideoFrame.from_image(scene(index,3*i))
            for pkt in s.encode(frame):
                vid.mux(pkt)
        for pkt in s.encode():
            vid.mux(pkt)


def fixture(folder):
    folder=Path(folder)
    folder.mkdir(exist_ok=True,parents=True)
    still(folder/"IMG_8300.HEIC",cid=CID)
    clip(folder/"LIVE_01.MOV",CID,"libx265",seconds=3)
    clip(folder/"IMG_8294.MOV",index=1,seconds=3)
    (folder/"IMG_8300.AAE").write_bytes(b"<plist/>")
    for i in range(12):
        still(folder/f"IMG_{8250-i}.JPG",f"2024:09:{30-i//6:02} {20-i:02}:11:02",index=i)
    still(folder/"no_date.jpg","",index=4)
    (folder/"旅行备份").mkdir(exist_ok=True)
    (folder/"旅行备份"/"IMG_8250.JPG").write_bytes((folder/"IMG_8250.JPG").read_bytes())
    return folder


P2_CID = "A1B2C3D4-E5F6-4789-8ABC-1234567890EF"


def archive_fixture(root):
    """Build fixed 0.4.0 acceptance fixture: sources A/B, targets X/Y, items P1-P6."""
    import os
    import shutil

    root = Path(root)
    src_a = root / "来源A"
    src_b = root / "来源B"
    dst_x = root / "目标X"
    dst_y = root / "目标Y"
    for p in (src_a, src_b, dst_x, dst_y):
        p.mkdir(parents=True, exist_ok=True)

    # P1: Photo in A, identical copy in B, independent verified copy in X.
    p1_a = src_a / "P1_photo.JPG"
    still(p1_a, "2024:08:10 10:00:00", index=0)
    p1_b = src_b / "P1_photo.JPG"
    shutil.copy2(p1_a, p1_b)
    p1_x = dst_x / "2024" / "08" / "P1_photo.JPG"
    p1_x.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(p1_a, p1_x)

    # P2: Complete Live Photo + AAE in A, JPG only in B, JPG + AAE (missing MOV) in X.
    p2_jpg_a = src_a / "P2_live.JPG"
    p2_mov_a = src_a / "P2_live.MOV"
    p2_aae_a = src_a / "P2_live.AAE"
    still(p2_jpg_a, "2024:09:15 12:30:00", cid=P2_CID, index=1)
    clip(p2_mov_a, P2_CID, codec="libx264", index=1, seconds=1, stamp="2024-09-15T12:30:00+0800")
    p2_aae_a.write_bytes(b"<plist><key>item</key><string>P2</string></plist>")
    p2_jpg_b = src_b / "P2_live.JPG"
    shutil.copy2(p2_jpg_a, p2_jpg_b)
    p2_jpg_x = dst_x / "2024" / "09" / "P2_live.JPG"
    p2_aae_x = dst_x / "2024" / "09" / "P2_live.AAE"
    p2_jpg_x.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(p2_jpg_a, p2_jpg_x)
    shutil.copy2(p2_aae_a, p2_aae_x)

    # P3: Dated video in A, absent in X.
    p3_a = src_a / "P3_video.MOV"
    clip(p3_a, codec="libx264", index=2, seconds=1, stamp="2024-10-02T09:00:00+0800")

    # P4: Undated photo in A, absent in X (deferred by default in preview).
    p4_a = src_a / "P4_nodate.JPG"
    still(p4_a, "", index=3)

    # P5: Photo in A, old receipt in X whose file was replaced with same size & restored mtime.
    p5_a = src_a / "P5_replaced.JPG"
    still(p5_a, "2024:07:20 15:00:00", index=4)
    p5_orig_bytes = p5_a.read_bytes()
    p5_st = p5_a.stat()
    p5_x = dst_x / "2024" / "07" / "P5_replaced.JPG"
    p5_x.parent.mkdir(parents=True, exist_ok=True)
    p5_x.write_bytes(b"R" * len(p5_orig_bytes))
    os.utime(p5_x, ns=(p5_st.st_atime_ns, p5_st.st_mtime_ns))

    # P6: Standalone photo in B, absent in X (test simulates unreadable after scan).
    p6_b = src_b / "P6_unreadable.JPG"
    still(p6_b, "2024:11:05 08:20:00", index=5)

    return dict(
        root=root,
        src_a=src_a,
        src_b=src_b,
        dst_x=dst_x,
        dst_y=dst_y,
        p1=dict(a=p1_a, b=p1_b, x=p1_x),
        p2=dict(jpg_a=p2_jpg_a, mov_a=p2_mov_a, aae_a=p2_aae_a, jpg_b=p2_jpg_b, jpg_x=p2_jpg_x, aae_x=p2_aae_x, cid=P2_CID),
        p3=dict(a=p3_a),
        p4=dict(a=p4_a),
        p5=dict(a=p5_a, x=p5_x, sha=media.digest(p5_a), modified=p5_st.st_mtime_ns),
        p6=dict(b=p6_b),
    )


def seed_archive_receipts(catalog, fx):
    """Insert historical P5 receipt pointing to the replaced file in target X."""
    from moments.library import normalized

    with catalog.db() as db:
        row = db.execute("SELECT id, modified FROM files WHERE key=?", (normalized(fx["p5"]["a"]),)).fetchone()
        if not row:
            raise ValueError("P5 source file must be scanned before seeding receipt")
        db.execute(
            "INSERT OR REPLACE INTO receipts(file, modified, dest, sha, stamp) VALUES(?,?,?,?,?)",
            (row["id"], row["modified"], str(fx["p5"]["x"]), fx["p5"]["sha"], "20240720-160000"),
        )


def regression_fixture_041(root):
    """Build 0.4.1 regression fixture on top of archive_fixture with distinct A/B differences."""
    import shutil

    root = Path(root)
    src_a = root / "来源A"
    src_b = root / "来源B"
    dst_x = root / "目标X"
    dst_y = root / "目标Y"
    for p in (src_a, src_b, dst_x, dst_y):
        p.mkdir(parents=True, exist_ok=True)

    a_only = src_a / "A_only.JPG"
    still(a_only, "2024:04:01 09:00:00", index=10)
    b_only = src_b / "B_only.JPG"
    still(b_only, "2024:04:02 10:00:00", index=11)

    same_a = src_a / "alpha_name.JPG"
    same_b = src_b / "beta_name.JPG"
    still(same_a, "2024:04:03 11:00:00", index=12)
    shutil.copy2(same_a, same_b)

    live_cid = "D1E2F3A4-B5C6-4789-8ABC-041041041041"
    live_a_jpg = src_a / "live_041.JPG"
    live_a_mov = src_a / "live_041.MOV"
    live_b_jpg = src_b / "live_041.JPG"
    still(live_a_jpg, "2024:04:04 12:00:00", cid=live_cid, index=13)
    clip(live_a_mov, live_cid, codec="libx264", index=13, seconds=1, stamp="2024-04-04T12:00:00+0800")
    shutil.copy2(live_a_jpg, live_b_jpg)

    originals = [a_only, b_only, same_a, same_b, live_a_jpg, live_a_mov, live_b_jpg]
    return dict(
        root=root,
        src_a=src_a,
        src_b=src_b,
        dst_x=dst_x,
        dst_y=dst_y,
        a_only=a_only,
        b_only=b_only,
        same_a=same_a,
        same_b=same_b,
        live_cid=live_cid,
        live_a_jpg=live_a_jpg,
        live_a_mov=live_a_mov,
        live_b_jpg=live_b_jpg,
        digests={p: media.digest(p) for p in originals},
    )
