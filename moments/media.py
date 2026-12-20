"""Read embedded metadata without changing the source or fetching cloud files."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import struct
from datetime import datetime
from pathlib import Path

import av
import pillow_heif
from PIL import Image, ImageOps

pillow_heif.register_heif_opener(decode_threads=2)

PHOTO = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tiff",
         ".tif", ".dng", ".gif", ".avif", ".hif"}
VIDEO = {".mov", ".mp4", ".m4v", ".avi", ".mkv", ".3gp", ".mts", ".mpg", ".webm"}
EXTRA = {".aae", ".xmp"}
SUPPORTED = PHOTO | VIDEO | EXTRA
REMOTE = 0x1000 | 0x40000 | 0x400000  # OFFLINE, RECALL_ON_OPEN, RECALL_ON_DATA_ACCESS


def kind(path):
    ext = Path(path).suffix.lower()
    return "video" if ext in VIDEO else "extra" if ext in EXTRA else "photo"


def local_stat(path):
    st = os.stat(path, follow_symlinks=False)
    if getattr(st, "st_file_attributes", 0) & REMOTE:
        raise OSError("仅云端或未完整下载")
    return st


def clean_id(value):
    value = str(value or "").strip().strip("{}\0").lower()
    return value if re.fullmatch(r"[a-z0-9._-]{5,128}", value) else ""


def maker_identifier(raw):
    """Apple iOS MakerNote is an IFD relative to the start of the note."""
    if not isinstance(raw, bytes) or not raw.startswith(b"Apple iOS") or len(raw) < 16:
        return ""
    order = {b"MM": ">", b"II": "<"}.get(raw[12:14])
    if not order:
        return ""
    n = struct.unpack_from(order + "H", raw, 14)[0]
    for i in range(min(n, (len(raw)-16)//12)):
        tag, fmt, size, offset = struct.unpack_from(order + "HHII", raw, 16+i*12)
        if tag == 0x11 and fmt in (2, 7) and 5 <= size <= 130 and offset+size <= len(raw):
            return clean_id(raw[offset:offset+size].decode("ascii", errors="ignore"))
    return ""


def date_value(raw, subsec="", offset=""):
    """Return the recorded wall clock and its zone separately, never use the PC zone."""
    val = str(raw or "").strip().strip("\0")
    if len(val) < 16:
        return "", ""
    val = val[:10].replace(":", "-") + val[10:]
    try:
        stamp = datetime.fromisoformat(val)
        if stamp.year < 1800 or (stamp.year in (1904, 1970) and stamp.month == stamp.day == 1
                                 and not (stamp.hour or stamp.minute or stamp.second)):
            return "", ""
        fraction = re.match(r"\d{1,6}", str(subsec or ""))
        if fraction:
            stamp = stamp.replace(microsecond=int(fraction[0].ljust(6, "0")))
        zone = stamp.strftime("%z")
        zone = zone[:3] + ":" + zone[3:] if zone else str(offset or "").strip()
        return stamp.replace(tzinfo=None).isoformat(" "), zone
    except (ValueError, TypeError, OverflowError):
        return "", ""


def date_hint(path):
    text = Path(path).stem + " " + Path(path).parent.name
    match = re.search(r"(?<!\d)((?:19|20)\d\d)[_.年 -]?([01]\d)[_.月 -]?([0-3]\d)(?:[ T_-]?([0-2]\d)[_.-]?([0-5]\d)[_.-]?([0-5]\d))?(?!\d)", text)
    if match:
        y, m, d, h, mi, s = match.groups("00")
        return date_value(f"{y}-{m}-{d} {h}:{mi}:{s}")[0]
    return ""


def gps_text(exif):
    try:
        tags = exif.get_ifd(34853)
        def degrees(key):
            a, b, c = map(float, tags[key])
            sign = -1 if str(tags[key-1]).upper() in ("S", "W") else 1
            return sign*(a+b/60+c/3600)
        return f"{degrees(2):.5f}, {degrees(4):.5f}"
    except Exception:
        return ""


def camera_info(tag):
    result={}
    lens=str(tag(42036)).strip("\0 ")
    if lens:
        result["镜头"]=lens
    for code,title in [(37386,"焦距"),(33437,"光圈"),(34855,"ISO"),(33434,"曝光")]:
        try:
            value=float(tag(code))
            if not 0<value<1e8:
                continue
            if code==33434:
                text=f"1/{round(1/value)} s" if value<.5 else f"{value:g} s"
            elif code==33437:
                text=f"ƒ/{value:g}"
            else:
                text=f"{value:g}"+(" mm" if code==37386 else "")
            result[title]=text
        except (TypeError,ValueError,ZeroDivisionError,OverflowError):
            continue
    return json.dumps(result,ensure_ascii=False) if result else ""


def photo_info(path):
    with Image.open(path) as im:
        width, height = im.size
        exif = im.getexif()
        if exif.get(274, 1) in (5, 6, 7, 8):
            width, height = height, width
        fields = exif.get_ifd(34665) if 34665 in exif else {}
        def tag(k):
            return fields.get(k) or exif.get(k) or ""
        taken, zone = date_value(tag(36867), tag(37521), tag(36881))
        evidence = "EXIF 原始拍摄时间" if taken else ""
        if not taken:
            taken, zone = date_value(tag(36868), tag(37522), tag(36882))
            evidence = "EXIF 数字化时间" if taken else ""
        cid = maker_identifier(tag(37500))
        xmp = im.info.get("xmp", b"") or im.info.get("XML:com.adobe.xmp", b"")
        if xmp:
            xmp = xmp.decode("utf8", "ignore") if isinstance(xmp, bytes) else str(xmp)
            if not cid:
                match = re.search(r'(?:ContentIdentifier|AssetIdentifier)[=" >]+([a-fA-F0-9-]{36})', xmp)
                cid = clean_id(match[1]) if match else ""
            if not taken:
                match = re.search(r'(?:DateTimeOriginal|DateCreated)[=" >]+([0-9:T .Z+-]{16,35})', xmp)
                if match:
                    taken, zone = date_value(match[1])
                    evidence = "XMP 拍摄时间" if taken else ""
        return dict(width=width, height=height, taken=taken, zone=zone, evidence=evidence,
                    cid=cid, model=str(tag(272)).strip("\0 "), gps=gps_text(exif),camera=camera_info(tag))


def open_video(path):
    # A file handle keeps the demuxer on the user's file, including Unicode paths.
    return av.open(path, options={"protocol_whitelist": "file", "enable_drefs": "0"})


def video_info(path):
    with open_video(path) as clip:
        if not clip.streams.video:
            raise ValueError("无视频轨道")
        stream = clip.streams.video[0]
        meta = {k.lower(): v for k, v in {**stream.metadata, **clip.metadata}.items()}
        def apple(name):
            return meta.get("com.apple.quicktime."+name, "")
        taken, zone = date_value(apple("creationdate"))
        evidence = "QuickTime 拍摄时间" if taken else ""
        if not taken:
            taken, zone = date_value(meta.get("creation_time"))
            evidence = "视频容器时间" if taken else ""
        duration = (clip.duration or 0) / av.time_base
        if not duration and stream.duration and stream.time_base:
            duration = float(stream.duration * stream.time_base)
        return dict(width=stream.codec_context.width, height=stream.codec_context.height, duration=max(0, duration),
                    taken=taken, zone=zone, evidence=evidence, model=apple("model"),
                    gps=apple("location.iso6709") or meta.get("location", ""),
                    cid=clean_id(apple("content.identifier") or meta.get("content_identifier")))


def metadata(path):
    defaults = dict(taken="", zone="", evidence="", cid="", model="", gps="",
                    width=0, height=0, duration=0.0, error="", camera="")
    try:
        if kind(path) == "photo":
            defaults.update(photo_info(path))
        elif kind(path) == "video":
            defaults.update(video_info(path))
    except Exception as exc:
        defaults["error"] = f"元数据读取失败 · {exc}"[:240]
    return defaults


def digest(path, checkpoint=lambda: None):
    h = hashlib.sha256()
    with open(path, "rb") as data:
        while True:
            checkpoint()
            block = data.read(2**20)
            if not block:
                return h.hexdigest()
            h.update(block)


def preview(path, limit):
    local_stat(path)
    if kind(path) == "video":
        with open_video(path) as clip:
            stream = clip.streams.video[0]
            stream.codec_context.thread_count = 2
            frame = next(clip.decode(stream))
            ratio = min(1, limit / max(frame.width, frame.height))
            image = frame.to_image(width=max(1, int(frame.width*ratio)), height=max(1, int(frame.height*ratio)))
            rotation = getattr(frame, "rotation", 0)
            if rotation:
                image = image.rotate(rotation, expand=True)
    else:
        with Image.open(path) as im:
            im.thumbnail((limit, limit), Image.Resampling.LANCZOS)
            image = ImageOps.exif_transpose(im)
    out = io.BytesIO()
    if image.mode != "RGB":
        image = image.convert("RGB")
    image.save(out, "JPEG", quality=88 if limit < 1000 else 95)
    return out.getvalue()


def human_size(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024


def elapsed(n):
    n = int(n)
    return (f"{n//3600}:" if n >= 3600 else "") + f"{n//60%60:02}:{n%60:02}"
