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


def clip(path, cid="", codec="libx264", index=0, seconds=1):
    with av.open(str(path),"w",options={"movflags":"use_metadata_tags"}) as vid:
        vid.metadata["com.apple.quicktime.creationdate"]="2024-10-01T18:42:04+0800"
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
