"""Temporary LAN photo/video receiver with one-time token, QR code, and streaming dedup.

Design guarantees:
- Starts ONLY when the user explicitly opens the wireless transfer dialog.
- Needs no admin privileges, no SMB folder sharing, and no Windows account credentials.
- Stops immediately on close, manual stop, or idle timeout; OS reclaims the port on crash.
- Accepts uploads only (no directory listing, download, or delete) from LAN/loopback IPs.
- Streams straight to .part files with incremental SHA-256; skips duplicates and never overwrites.
"""
from __future__ import annotations

import hmac
import http.server
import io
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
from uuid import uuid4

import segno

from . import icloud, media
from .library import normalized, within

MAX_FILE_BYTES = 20 * 1024 ** 3  # 20 GiB safety cap per file
DEFAULT_IDLE_SECONDS = 15 * 60
CHUNK_SIZE = 1024 * 1024
MAX_HEADER_BYTES = 64 * 1024
MAX_PAIR_FAILURES = 15

_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class TransferError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def list_lan_ips() -> list[str]:
    """Return candidate local IPv4 addresses sorted with the default-route LAN IP first."""
    found = []
    seen = set()

    def add(ip: str):
        if ip in seen:
            return
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return
        if addr.version != 4 or addr.is_loopback or addr.is_link_local or addr.is_unspecified or addr.is_multicast:
            return
        if not addr.is_private:
            return
        seen.add(ip)
        found.append(ip)

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 80))
            add(sock.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(info[4][0])
    except OSError:
        pass
    default_ip = found[0] if found else ""
    found.sort(key=lambda ip: (
        0 if ip == default_ip else 1,
        0 if ip.startswith("192.168.") else 1 if ip.startswith("10.") else 2,
        ip,
    ))
    return found


def is_allowed_client(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if addr.version == 6 and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if addr.is_loopback:
        return True
    return addr.version == 4 and addr.is_private and not addr.is_link_local and not addr.is_multicast


def safe_receive_dir(catalog, path: str | Path) -> Path:
    if not path:
        raise ValueError("请先选择接收文件夹")
    dest = Path(path).resolve()
    if not dest.is_dir():
        raise ValueError("接收文件夹不存在或不可访问")
    if within(dest, catalog.folder):
        raise ValueError("不能将图库数据库目录作为接收文件夹")
    if icloud.is_icloud_name(dest):
        raise ValueError("不能将 iCloud 照片同步目录作为接收文件夹")
    with catalog.db() as db:
        sync_roots = db.execute("SELECT root FROM icloud_roots WHERE mode='sync' AND enabled=1").fetchall()
    for row in sync_roots:
        sroot = Path(row["root"]).resolve()
        if within(dest, sroot) or within(sroot, dest):
            raise ValueError("不能将 iCloud 照片同步目录作为接收文件夹")
    return dest


def sanitize_filename(raw: str) -> str:
    if not raw:
        raise TransferError(400, "缺少文件名")
    name = unquote(str(raw)).strip().strip('"').strip("'")
    # Take basename across both slash styles to defeat traversal attempts
    if ".." in name.replace("\\", "/").split("/"):
        raise TransferError(400, "文件名包含非法路径")
    base = re.split(r"[/\\]", name)[-1].strip()
    if not base or base in (".", ".."):
        raise TransferError(400, "文件名无效")
    if any(ord(ch) < 0x20 for ch in base):
        raise TransferError(400, "文件名包含控制字符")
    base = _ILLEGAL_CHARS.sub("_", base).rstrip(" .")
    if not base:
        raise TransferError(400, "文件名无效")
    stem, ext = os.path.splitext(base)
    if not ext or ext.lower() not in media.SUPPORTED:
        raise TransferError(415, f"不支持的文件类型：{ext or '无扩展名'}")
    if stem.upper() in _RESERVED_NAMES:
        stem = "_" + stem
    if not stem:
        stem = "media"
    if len(stem) > 140:
        stem = stem[:140].rstrip(" .")
    return stem + ext


def qr_svg_bytes(url: str, dark: str = "#142e51", light: str = "#ffffff") -> bytes:
    qr = segno.make(url, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", border=2, scale=6, dark=dark, light=light, xmldecl=False)
    return buf.getvalue()


def qr_png_bytes(url: str, dark: str = "#142e51", light: str = "#ffffff", scale: int = 8) -> bytes:
    qr = segno.make(url, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="png", border=2, scale=scale, dark=dark, light=light)
    return buf.getvalue()


def _parse_content_disposition(header_val: str) -> tuple[str, str]:
    """Extract (field_name, filename) supporting RFC 5987 UTF-8 filename*."""
    name = ""
    filename = ""
    filename_ext = ""
    for part in header_val.split(";"):
        part = part.strip()
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip().casefold()
        v = v.strip().strip('"')
        if k == "name":
            name = v
        elif k == "filename":
            filename = v
        elif k == "filename*":
            # format: UTF-8''encoded%20name.heic
            if "''" in v:
                _, encoded = v.split("''", 1)
                filename_ext = unquote(encoded)
            else:
                filename_ext = unquote(v)
    return name, (filename_ext or filename)


def _iter_multipart_parts(rfile, content_length: int, boundary: bytes):
    """Yield (field_name, filename, write_fn_driver) streaming straight from socket with bounded memory."""
    delim = b"--" + boundary
    line_delim = b"\r\n" + delim
    remaining = content_length
    buf = bytearray()

    def fill(need: int) -> bool:
        nonlocal remaining
        while len(buf) < need and remaining > 0:
            to_read = min(CHUNK_SIZE, remaining)
            chunk = rfile.read(to_read)
            if not chunk:
                remaining = 0
                return False
            remaining -= len(chunk)
            buf.extend(chunk)
        return len(buf) >= need

    # Locate opening boundary
    pos = -1
    while pos < 0:
        fill(len(buf) + CHUNK_SIZE if remaining > 0 else len(buf))
        pos = buf.find(delim)
        if pos < 0:
            if remaining <= 0 or len(buf) > MAX_HEADER_BYTES:
                raise TransferError(400, "multipart 请求边界无效")
            # Keep tail in case boundary spans chunk boundary
            if len(buf) > len(delim):
                del buf[:len(buf) - len(delim)]
    del buf[:pos + len(delim)]

    while True:
        fill(2)
        if buf[:2] == b"--":
            return
        if buf[:2] == b"\r\n":
            del buf[:2]
        elif buf[:1] == b"\n":
            del buf[:1]
        else:
            raise TransferError(400, "multipart 请求格式无效")

        # Read part headers
        header_end = -1
        while header_end < 0:
            header_end = buf.find(b"\r\n\r\n")
            if header_end >= 0:
                break
            if len(buf) > MAX_HEADER_BYTES or remaining <= 0:
                raise TransferError(400, "multipart 头部过长或不完整")
            fill(len(buf) + min(CHUNK_SIZE, remaining))
        raw_headers = bytes(buf[:header_end]).decode("utf-8", errors="replace")
        del buf[:header_end + 4]

        disp = ""
        for hline in raw_headers.split("\r\n"):
            if ":" in hline:
                hk, hv = hline.split(":", 1)
                if hk.strip().casefold() == "content-disposition":
                    disp = hv.strip()
        field_name, filename = _parse_content_disposition(disp)

        # Stream body until \r\n--<boundary>
        keep_tail = len(line_delim) + 2

        def body_chunks():
            while True:
                idx = buf.find(line_delim)
                if idx >= 0:
                    if idx > 0:
                        yield bytes(buf[:idx])
                    del buf[:idx + len(line_delim)]
                    return
                if remaining > 0:
                    if len(buf) > keep_tail:
                        emit = len(buf) - keep_tail
                        yield bytes(buf[:emit])
                        del buf[:emit]
                    got = fill(len(buf) + min(CHUNK_SIZE, remaining))
                    if not got and remaining <= 0:
                        raise TransferError(400, "multipart 请求体提前结束")
                else:
                    raise TransferError(400, "multipart 请求体缺少结束边界")

        yield field_name, filename, body_chunks


@dataclass(slots=True)
class TransferRecord:
    filename: str
    saved_name: str
    path: str
    size: int
    sha: str
    status: str  # "received" | "duplicate" | "failed"
    detail: str
    timestamp: str


@dataclass
class TransferStats:
    received: int = 0
    duplicate: int = 0
    failed: int = 0
    bytes_received: int = 0
    active: int = 0
    records: list[TransferRecord] = field(default_factory=list)


def _mobile_page_html(token: str, pairing_required: bool, base_url: str) -> bytes:
    """Self-contained Chinese mobile upload page (no external CDN, light/dark adaptive)."""
    pair_block = (
        '<div id="pair-box" class="card">'
        '  <div class="label">输入电脑窗口显示的 6 位配对码</div>'
        '  <div class="row">'
        '    <input id="pin" type="tel" inputmode="numeric" maxlength="6" placeholder="6 位数字" />'
        '    <button id="pair-btn" class="btn primary">验证</button>'
        '  </div>'
        '  <div id="pair-msg" class="hint"></div>'
        '</div>'
    ) if pairing_required else ""
    hidden_cls = "hidden" if pairing_required else ""
    upload_url = f"{base_url}/api/upload"
    html = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>手机传图 · 我的图库</title>
<style>
:root{{--bg:#f4f8ff;--card:#ffffff;--ink:#142e51;--muted:#506989;--accent:#285fbb;--accent-soft:#dbeaff;--border:#d4e4f7;--ok:#1f7a4d;--warn:#9a5b13;--err:#b93c3c}}
@media (prefers-color-scheme:dark){{:root{{--bg:#121822;--card:#1b2433;--ink:#eef3fb;--muted:#9fb2cd;--accent:#4a86e8;--accent-soft:#243857;--border:#2d3d56;--ok:#62d198;--warn:#ffcb87;--err:#ff9494}}}}
*{{box-sizing:border-box}}
body{{margin:0;padding:18px 16px 40px;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei UI",sans-serif;background:var(--bg);color:var(--ink);line-height:1.45}}
.wrap{{max-width:520px;margin:0 auto}}
h1{{font-size:22px;margin:4px 0 4px}}
.sub{{font-size:13px;color:var(--muted);margin-bottom:14px}}
.card{{background:var(--card);border:1px solid var(--border);border-radius:14px;padding:14px;margin-bottom:12px}}
.btn{{display:block;width:100%;border:1px solid var(--border);background:var(--card);color:var(--ink);border-radius:11px;padding:13px 14px;font-size:15px;font-weight:600;text-align:center;cursor:pointer}}
.btn.primary{{background:var(--accent);border-color:var(--accent);color:#fff}}
.btn+.btn{{margin-top:9px}}
.btn:disabled{{opacity:.55}}
.row{{display:flex;gap:8px;margin-top:8px}}
.row input{{flex:1;min-width:0;border:1px solid var(--border);border-radius:10px;padding:11px 12px;font-size:17px;letter-spacing:4px;text-align:center;background:var(--bg);color:var(--ink)}}
.row .btn{{width:auto;padding:11px 18px}}
.label{{font-size:14px;font-weight:600}}
.hint{{font-size:12.5px;color:var(--muted);margin-top:8px}}
.hidden{{display:none}}
details{{font-size:13px;color:var(--muted)}}
summary{{font-weight:600;color:var(--ink);cursor:pointer;padding:2px 0}}
code{{display:block;background:var(--accent-soft);color:var(--ink);padding:8px 10px;border-radius:8px;font-size:12px;word-break:break-all;margin:6px 0}}
.summary{{display:flex;justify-content:space-between;font-size:13px;margin-bottom:8px}}
.item{{border-top:1px solid var(--border);padding:9px 0}}
.item:first-child{{border-top:none}}
.item-head{{display:flex;justify-content:space-between;gap:8px;font-size:13.5px}}
.name{{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.st{{flex-shrink:0;font-size:12.5px;font-weight:600}}
.st.ok{{color:var(--ok)}}.st.dup{{color:var(--warn)}}.st.err{{color:var(--err)}}.st.run{{color:var(--accent)}}
.bar{{height:4px;border-radius:2px;background:var(--accent-soft);margin-top:6px;overflow:hidden}}
.fill{{height:100%;width:0;background:var(--accent);transition:width .12s}}
input[type=file]{{display:none}}
</style>
</head>
<body>
<div class="wrap">
  <h1>手机传图 · 我的图库</h1>
  <div class="sub">仅本次会话有效 · 关闭电脑窗口后自动断开 · 不覆盖已有文件</div>
  {pair_block}
  <div id="upload-box" class="{hidden_cls}">
    <div class="card">
      <button class="btn primary" id="btn-media">从照片图库快速选择</button>
      <button class="btn" id="btn-files">从「文件」选原片（保实况 / RAW / GPS）</button>
      <input id="pick-media" type="file" multiple accept="image/*,video/*">
      <input id="pick-files" type="file" multiple>
      <div class="hint">
        • 从图库选择时，建议点左下角「选项」打开位置 / 所有照片数据。<br>
        • iOS 浏览器相册选择器默认会丢弃实况照片的 .MOV 短片；要传完整实况原片，请先在「照片」→ 分享 →「导出未修改的原片」到「文件」，再点上方第二个按钮选取。
      </div>
    </div>
    <div class="card">
      <details>
        <summary>快捷指令直传指引（可选 · 无需先存「文件」）</summary>
        <div class="hint">
          在 iPhone「快捷指令」新建指令：接收来自「照片」的媒体 → 重复每一项 → 添加「获取 URL 内容」，方法选 <b>PUT</b>，URL 填下方地址，请求体选 <b>文件</b>（变量为“重复项目”），添加请求头 <code>X-File-Name: 文件名</code>（若有配对码再加 <code>X-Pairing-Code</code>）。<br>
          上传接口：
        </div>
        <code id="api-url">{upload_url}</code>
        <button class="btn" id="copy-url" style="padding:8px 12px;font-size:13px">复制上传接口地址</button>
        <div class="hint">提示：不同 iOS 版本下快捷指令对实况 .MOV 的保留行为有差异，建议先用少量样本实测。</div>
      </details>
    </div>
    <div class="card" id="queue-card" style="display:none">
      <div class="summary">
        <span id="q-stat">准备就绪</span>
        <a href="javascript:void(0)" id="retry-btn" style="color:var(--accent);display:none">重试失败项</a>
      </div>
      <div id="list"></div>
    </div>
  </div>
</div>
<script>
const TOKEN = {json.dumps(token)};
const BASE = "/s/" + TOKEN;
const NEED_PAIR = {json.dumps(pairing_required)};
let pairCode = "";
let queue = [];
let running = false;

const $ = id => document.getElementById(id);
const fmt = n => n < 1024 ? n + " B" : n < 1048576 ? (n/1024).toFixed(1)+" KB" : (n/1048576).toFixed(1)+" MB";

if ($("pair-btn")) {{
  $("pair-btn").onclick = async () => {{
    const code = $("pin").value.trim();
    if (!code) return;
    $("pair-btn").disabled = true;
    try {{
      const r = await fetch(BASE + "/api/pair", {{
        method: "POST",
        headers: {{"Content-Type": "application/json"}},
        body: JSON.stringify({{code}})
      }});
      const d = await r.json();
      if (r.ok && d.ok) {{
        pairCode = code;
        $("pair-box").classList.add("hidden");
        $("upload-box").classList.remove("hidden");
      }} else {{
        $("pair-msg").textContent = d.message || "配对码错误";
      }}
    }} catch (e) {{
      $("pair-msg").textContent = "连接失败，请确认与电脑同一局域网";
    }} finally {{
      $("pair-btn").disabled = false;
    }}
  }};
}}

$("btn-media").onclick = () => $("pick-media").click();
$("btn-files").onclick = () => $("pick-files").click();
$("pick-media").onchange = e => enqueue(e.target.files);
$("pick-files").onchange = e => enqueue(e.target.files);
$("copy-url").onclick = async () => {{
  const t = $("api-url").textContent;
  try {{ await navigator.clipboard.writeText(t); $("copy-url").textContent = "已复制"; }}
  catch {{ prompt("复制以下地址：", t); }}
  setTimeout(() => $("copy-url").textContent = "复制上传接口地址", 1800);
}};
$("retry-btn").onclick = () => {{
  queue.forEach(x => {{ if (x.state === "err") {{ x.state = "wait"; x.pct = 0; x.msg = "等待重试"; }} }});
  render();
  run();
}};

function enqueue(files) {{
  for (const f of files) {{
    queue.push({{file: f, state: "wait", pct: 0, msg: "等待上传"}});
  }}
  $("pick-media").value = "";
  $("pick-files").value = "";
  $("queue-card").style.display = "block";
  render();
  run();
}}

function render() {{
  const ok = queue.filter(x => x.state === "ok").length;
  const dup = queue.filter(x => x.state === "dup").length;
  const err = queue.filter(x => x.state === "err").length;
  $("q-stat").textContent = `共 ${{queue.length}} 项 · 成功 ${{ok}} · 跳过 ${{dup}} · 失败 ${{err}}`;
  $("retry-btn").style.display = err > 0 && !running ? "inline" : "none";
  const box = $("list");
  box.innerHTML = "";
  queue.forEach(x => {{
    const el = document.createElement("div");
    el.className = "item";
    const cls = x.state === "ok" ? "ok" : x.state === "dup" ? "dup" : x.state === "err" ? "err" : "run";
    el.innerHTML = `<div class="item-head"><span class="name"></span><span class="st ${{cls}}"></span></div><div class="bar"><div class="fill" style="width:${{x.pct}}%"></div></div>`;
    el.querySelector(".name").textContent = x.file.name + " (" + fmt(x.file.size) + ")";
    el.querySelector(".st").textContent = x.msg;
    box.appendChild(el);
  }});
}}

function uploadOne(item) {{
  return new Promise(resolve => {{
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", BASE + "/api/upload?name=" + encodeURIComponent(item.file.name), true);
    xhr.setRequestHeader("X-File-Name", encodeURIComponent(item.file.name));
    if (NEED_PAIR && pairCode) xhr.setRequestHeader("X-Pairing-Code", pairCode);
    xhr.upload.onprogress = e => {{
      if (e.lengthComputable) {{
        item.pct = Math.round(e.loaded / e.total * 100);
        item.msg = item.pct + "%";
        render();
      }}
    }};
    xhr.onload = () => {{
      try {{
        const d = JSON.parse(xhr.responseText || "{{}}");
        if (xhr.status >= 200 && xhr.status < 300) {{
          item.pct = 100;
          if (d.status === "duplicate") {{ item.state = "dup"; item.msg = "已有副本·跳过"; }}
          else {{ item.state = "ok"; item.msg = "已接收"; }}
        }} else {{
          item.state = "err";
          item.msg = d.message || ("失败 " + xhr.status);
        }}
      }} catch {{
        item.state = "err";
        item.msg = "响应异常 " + xhr.status;
      }}
      resolve();
    }};
    xhr.onerror = () => {{ item.state = "err"; item.msg = "网络中断"; resolve(); }};
    item.state = "run";
    item.msg = "上传中…";
    render();
    xhr.send(item.file);
  }});
}}

async function run() {{
  if (running) return;
  running = true;
  for (const item of queue) {{
    if (item.state === "wait") await uploadOne(item);
  }}
  running = false;
  render();
}}
</script>
</body>
</html>"""
    return html.encode("utf-8")


class _QuietThreadingServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def handle_error(self, request, client_address):
        # Client disconnects/timeouts happen routinely on mobile Wi-Fi; don't spam stderr.
        return


class TransferSession:
    def __init__(
        self,
        catalog,
        receive_dir: str | Path,
        *,
        bind_host: str = "0.0.0.0",
        display_ip: str | None = None,
        port: int = 0,
        require_pairing: bool = False,
        idle_seconds: float = DEFAULT_IDLE_SECONDS,
        max_file_bytes: int = MAX_FILE_BYTES,
        free_space_fn=None,
        on_event=None,
        on_timeout=None,
    ):
        self.catalog = catalog
        self.receive_dir = safe_receive_dir(catalog, receive_dir)
        self.bind_host = bind_host
        self.lan_ips = list_lan_ips()
        self.display_ip = display_ip or (self.lan_ips[0] if self.lan_ips else "127.0.0.1")
        self.token = secrets.token_urlsafe(16)
        self.require_pairing = bool(require_pairing)
        self.pairing_code = f"{secrets.randbelow(1_000_000):06d}" if self.require_pairing else ""
        self.idle_seconds = float(idle_seconds)
        self.max_file_bytes = int(max_file_bytes)
        self.free_space_fn = free_space_fn or (lambda p: shutil.disk_usage(p).free)
        self.on_event = on_event or (lambda: None)
        self.on_timeout = on_timeout or (lambda: None)

        self._lock = threading.Lock()
        self._file_lock = threading.Lock()
        self._pair_failures = 0
        self._last_activity = time.monotonic()
        self._stop_event = threading.Event()
        self._stopped = False
        self._server = None
        self._thread = None
        self._watchdog = None
        self.port = 0
        self.stats = TransferStats()
        self._received_paths: list[str] = []

        # Snapshot existing verified SHAs and candidate (kind, size) entries without blocking on hashing.
        self._known_shas: set[str] = set()
        self._lib_by_size: dict[tuple[str, int], list[tuple[int, str, int, int]]] = {}
        with catalog.db() as db:
            for row in db.execute(
                """SELECT f.id, f.path, f.kind, f.size, f.modified, f.sha, f.available, s.status
                   FROM files f JOIN sources s ON s.id=f.source
                   WHERE s.enabled=1 AND f.trashed=0 AND f.missing=0"""
            ):
                if row["sha"]:
                    self._known_shas.add(row["sha"])
                elif row["available"] and row["status"] != "离线" and row["size"] and row["size"] > 0:
                    key = (row["kind"], int(row["size"]))
                    self._lib_by_size.setdefault(key, []).append(
                        (row["id"], row["path"], int(row["size"]), int(row["modified"]))
                    )
        self._recv_by_size: dict[int, list[str]] = {}
        try:
            with os.scandir(self.receive_dir) as it:
                for ent in it:
                    if ent.is_file(follow_symlinks=False) and not ent.name.endswith(".part"):
                        ext = os.path.splitext(ent.name)[1].lower()
                        if ext in media.SUPPORTED:
                            sz = ent.stat().st_size
                            if sz > 0:
                                self._recv_by_size.setdefault(sz, []).append(ent.path)
        except OSError:
            pass

        self._requested_port = int(port)

    @property
    def base_url(self) -> str:
        return f"http://{self.display_ip}:{self.port}/s/{self.token}"

    @property
    def upload_url(self) -> str:
        return f"{self.base_url}/api/upload"

    @property
    def received_paths(self) -> list[str]:
        with self._lock:
            return list(self._received_paths)

    @property
    def stopped(self) -> bool:
        return self._stopped

    def set_display_ip(self, ip: str):
        self.display_ip = ip

    def snapshot(self) -> TransferStats:
        with self._lock:
            return TransferStats(
                received=self.stats.received,
                duplicate=self.stats.duplicate,
                failed=self.stats.failed,
                bytes_received=self.stats.bytes_received,
                active=self.stats.active,
                records=list(self.stats.records),
            )

    def touch(self):
        with self._lock:
            self._last_activity = time.monotonic()

    def _begin_upload(self):
        with self._lock:
            self.stats.active += 1
            self._last_activity = time.monotonic()

    def _end_upload(self):
        with self._lock:
            self.stats.active = max(0, self.stats.active - 1)
            self._last_activity = time.monotonic()

    def _record(self, rec: TransferRecord):
        with self._lock:
            if rec.status == "received":
                self.stats.received += 1
                self.stats.bytes_received += rec.size
                self._received_paths.append(rec.path)
            elif rec.status == "duplicate":
                self.stats.duplicate += 1
            else:
                self.stats.failed += 1
            self.stats.records.append(rec)
            self._last_activity = time.monotonic()
        self.on_event()

    def check_token(self, path_token: str) -> bool:
        if self._stopped or not self.token:
            return False
        return hmac.compare_digest(path_token, self.token)

    def verify_pairing(self, code: str) -> tuple[bool, str]:
        if not self.require_pairing:
            return True, ""
        with self._lock:
            if self._pair_failures >= MAX_PAIR_FAILURES:
                return False, "错误次数过多，请关闭并重新打开手机传图窗口"
        ok = bool(code) and hmac.compare_digest(str(code).strip(), self.pairing_code)
        if not ok:
            with self._lock:
                self._pair_failures += 1
            time.sleep(0.25)
            return False, "配对码错误"
        return True, ""

    def _find_duplicate_match(self, kind: str, size: int, sha: str) -> str:
        with self._lock:
            if sha in self._known_shas:
                return "图库或本次会话已有相同文件"
            recv_cands = list(self._recv_by_size.get(size, ()))
            lib_cands = list(self._lib_by_size.get((kind, size), ()))

        # Lazily check existing files in receive_dir with matching size
        for p in recv_cands:
            try:
                if os.path.isfile(p) and media.local_stat(p).st_size == size:
                    if media.digest(p) == sha:
                        with self._lock:
                            self._known_shas.add(sha)
                        return f"接收目录已有：{Path(p).name}"
            except OSError:
                continue

        # Lazily hash available non-cloud local library files matching (kind, size)
        cached = []
        for fid, p, sz, mod in lib_cands:
            if icloud.is_icloud_name(p):
                continue
            try:
                st = media.local_stat(p)
                if int(st.st_size) != sz or int(st.st_mtime_ns) != mod:
                    continue
                d = media.digest(p)
                cached.append((d, fid, mod))
                if d == sha:
                    with self._lock:
                        self._known_shas.add(sha)
                    if cached:
                        with self.catalog.db() as db:
                            db.executemany("UPDATE files SET sha=? WHERE id=? AND modified=?", cached)
                    return f"图库已有：{Path(p).name}"
            except OSError:
                continue
        if cached:
            with self.catalog.db() as db:
                db.executemany("UPDATE files SET sha=? WHERE id=? AND modified=?", cached)
        return ""

    def _check_space(self, needed: int):
        try:
            free = int(self.free_space_fn(self.receive_dir))
        except OSError as exc:
            raise TransferError(507, f"无法检测接收目录剩余空间：{exc}") from exc
        if free < needed:
            raise TransferError(
                507,
                f"接收磁盘空间不足（需要 {media.human_size(needed)}，剩余 {media.human_size(free)}）",
            )

    def store_stream(self, raw_filename: str, chunk_iter, expected_size: int | None = None) -> dict:
        import hashlib
        stamp = datetime.now().isoformat(" ", timespec="seconds")
        safe_name = sanitize_filename(raw_filename)
        if expected_size is not None:
            if expected_size <= 0:
                raise TransferError(400, "文件内容为空")
            if expected_size > self.max_file_bytes:
                raise TransferError(413, f"单文件超过上限 {media.human_size(self.max_file_bytes)}")
            self._check_space(expected_size)
        else:
            self._check_space(1024 * 1024)

        fd, temp_path = -1, ""
        written = 0
        h = hashlib.sha256()
        try:
            temp_path = str(self.receive_dir / f".transfer-{uuid4().hex[:12]}.part")
            fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "wb") as out:
                fd = -1
                for chunk in chunk_iter:
                    if self._stopped:
                        raise TransferError(503, "接收服务已停止")
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > self.max_file_bytes:
                        raise TransferError(413, f"单文件超过上限 {media.human_size(self.max_file_bytes)}")
                    out.write(chunk)
                    h.update(chunk)
                    self.touch()
                out.flush()
                os.fsync(out.fileno())
            if written <= 0:
                raise TransferError(400, "文件内容为空")
            if expected_size is not None and written != expected_size:
                raise TransferError(400, "文件传输不完整")

            sha = h.hexdigest()
            kind = media.kind(safe_name)
            dup_match = self._find_duplicate_match(kind, written, sha)
            if dup_match:
                os.unlink(temp_path)
                temp_path = ""
                rec = TransferRecord(
                    filename=safe_name, saved_name="", path="", size=written,
                    sha=sha, status="duplicate", detail=dup_match, timestamp=stamp,
                )
                self._record(rec)
                return dict(status="duplicate", filename=safe_name, message=dup_match, size=written)

            # Atomically move into receive_dir with collision suffix; never overwrite existing files.
            stem, ext = os.path.splitext(safe_name)
            with self._file_lock:
                for num in range(1, 100001):
                    candidate = self.receive_dir / (safe_name if num == 1 else f"{stem}_{num}{ext}")
                    if os.path.lexists(candidate):
                        continue
                    try:
                        if os.name == "nt":
                            os.rename(temp_path, candidate)
                        else:
                            os.link(temp_path, candidate)
                            os.unlink(temp_path)
                        temp_path = ""
                        saved_path = str(candidate)
                        saved_name = candidate.name
                        break
                    except FileExistsError:
                        continue
                else:
                    raise TransferError(507, "接收目录同名文件过多")

            with self._lock:
                self._known_shas.add(sha)
                self._recv_by_size.setdefault(written, []).append(saved_path)
            rec = TransferRecord(
                filename=safe_name, saved_name=saved_name, path=saved_path, size=written,
                sha=sha, status="received", detail="已接收并校验" if saved_name == safe_name else f"重名另存为 {saved_name}",
                timestamp=stamp,
            )
            self._record(rec)
            return dict(status="received", filename=safe_name, saved_name=saved_name, size=written)
        except TransferError as exc:
            self._record(TransferRecord(
                filename=safe_name, saved_name="", path="", size=written,
                sha="", status="failed", detail=exc.message, timestamp=stamp,
            ))
            raise
        except OSError as exc:
            msg = f"写入失败：{exc}"
            self._record(TransferRecord(
                filename=safe_name, saved_name="", path="", size=written,
                sha="", status="failed", detail=msg, timestamp=stamp,
            ))
            raise TransferError(500, msg) from exc
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if temp_path and os.path.exists(temp_path):
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass

    def start(self):
        session = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                return

            def _drain_small_body(self):
                if getattr(self, "_body_consumed", False) or self.command not in ("PUT", "POST"):
                    return
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    return
                if 0 < length <= 256 * 1024:
                    left = length
                    while left > 0:
                        chunk = self.rfile.read(min(65536, left))
                        if not chunk:
                            break
                        left -= len(chunk)
                    self._body_consumed = True

            def _send_json(self, code: int, payload: dict):
                if code >= 400:
                    self._drain_small_body()
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)
                self.wfile.flush()
                try:
                    self.connection.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

            def _send_bytes(self, code: int, body: bytes, content_type: str):
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

            def _route(self):
                client_ip = self.client_address[0]
                if not is_allowed_client(client_ip):
                    return None, None, TransferError(403, "仅允许局域网设备访问")
                parsed = urlparse(self.path)
                parts = [p for p in parsed.path.split("/") if p]
                if len(parts) < 2 or parts[0] != "s" or not session.check_token(parts[1]):
                    return None, None, TransferError(403, "会话令牌无效或已失效")
                rest = "/" + "/".join(parts[2:])
                return rest, parse_qs(parsed.query), None

            def _require_pair(self, query: dict):
                if not session.require_pairing:
                    return
                code = self.headers.get("X-Pairing-Code") or (query.get("code", [""])[0])
                ok, msg = session.verify_pairing(code)
                if not ok:
                    raise TransferError(401, msg)

            def do_GET(self):
                rest, query, err = self._route()
                if err:
                    return self._send_json(err.status, dict(ok=False, message=err.message))
                session.touch()
                if rest == "/":
                    body = _mobile_page_html(session.token, session.require_pairing, session.base_url)
                    return self._send_bytes(200, body, "text/html; charset=utf-8")
                if rest == "/api/info":
                    return self._send_json(200, dict(
                        ok=True,
                        pairing_required=session.require_pairing,
                        max_file_bytes=session.max_file_bytes,
                        supported_ext=sorted(media.SUPPORTED),
                    ))
                return self._send_json(404, dict(ok=False, message="未找到"))

            def do_PUT(self):
                rest, query, err = self._route()
                if err:
                    return self._send_json(err.status, dict(ok=False, message=err.message))
                if rest != "/api/upload":
                    return self._send_json(404, dict(ok=False, message="未找到"))
                self._handle_raw_upload(query)

            def do_POST(self):
                rest, query, err = self._route()
                if err:
                    return self._send_json(err.status, dict(ok=False, message=err.message))
                session.touch()
                if rest == "/api/pair":
                    length = int(self.headers.get("Content-Length") or "0")
                    if length <= 0 or length > 4096:
                        return self._send_json(400, dict(ok=False, message="请求无效"))
                    try:
                        raw = self.rfile.read(length)
                        self._body_consumed = True
                        payload = json.loads(raw.decode("utf-8"))
                        ok, msg = session.verify_pairing(payload.get("code", ""))
                    except (ValueError, UnicodeDecodeError):
                        return self._send_json(400, dict(ok=False, message="请求无效"))
                    return self._send_json(200 if ok else 401, dict(ok=ok, message=msg or "验证通过"))
                if rest != "/api/upload":
                    return self._send_json(404, dict(ok=False, message="未找到"))
                ctype = self.headers.get("Content-Type", "")
                if ctype.casefold().startswith("multipart/form-data"):
                    return self._handle_multipart_upload(query, ctype)
                self._handle_raw_upload(query)

            def _handle_raw_upload(self, query: dict):
                session._begin_upload()
                try:
                    self._require_pair(query)
                    raw_len = self.headers.get("Content-Length")
                    if raw_len is None:
                        raise TransferError(411, "缺少 Content-Length")
                    try:
                        expected = int(raw_len)
                    except ValueError as exc:
                        raise TransferError(400, "Content-Length 无效") from exc
                    raw_name = self.headers.get("X-File-Name") or (query.get("name", [""])[0])

                    def chunks():
                        left = expected
                        while left > 0:
                            data = self.rfile.read(min(CHUNK_SIZE, left))
                            if not data:
                                break
                            left -= len(data)
                            yield data

                    result = session.store_stream(raw_name, chunks(), expected_size=expected)
                    self._body_consumed = True
                    return self._send_json(200, dict(ok=True, **result))
                except TransferError as exc:
                    return self._send_json(exc.status, dict(ok=False, message=exc.message))
                finally:
                    session._end_upload()

            def _handle_multipart_upload(self, query: dict, ctype: str):
                session._begin_upload()
                try:
                    self._require_pair(query)
                    raw_len = self.headers.get("Content-Length")
                    if raw_len is None:
                        raise TransferError(411, "缺少 Content-Length")
                    try:
                        total_len = int(raw_len)
                    except ValueError as exc:
                        raise TransferError(400, "Content-Length 无效") from exc
                    boundary = ""
                    for seg in ctype.split(";"):
                        seg = seg.strip()
                        if seg.casefold().startswith("boundary="):
                            boundary = seg.split("=", 1)[1].strip().strip('"')
                    if not boundary:
                        raise TransferError(400, "缺少 multipart boundary")
                    results = []
                    for _field, filename, body_chunks in _iter_multipart_parts(self.rfile, total_len, boundary.encode("latin-1")):
                        if not filename:
                            # Drain small non-file form field without storing
                            for _ in body_chunks():
                                pass
                            continue
                        results.append(session.store_stream(filename, body_chunks(), expected_size=None))
                    if not results:
                        raise TransferError(400, "未在表单中找到文件")
                    primary = results[0] if len(results) == 1 else dict(status="batch", results=results)
                    self._body_consumed = True
                    return self._send_json(200, dict(ok=True, **primary))
                except TransferError as exc:
                    return self._send_json(exc.status, dict(ok=False, message=exc.message))
                finally:
                    session._end_upload()

            def do_DELETE(self):
                return self._send_json(405, dict(ok=False, message="仅支持上传"))

            def do_OPTIONS(self):
                return self._send_json(405, dict(ok=False, message="仅支持上传"))

        self._server = _QuietThreadingServer((self.bind_host, self._requested_port), Handler)
        self.port = int(self._server.server_address[1])
        self._stopped = False
        self._stop_event.clear()
        self.touch()
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.25}, daemon=True, name="lan-transfer")
        self._thread.start()
        if self.idle_seconds > 0:
            self._watchdog = threading.Thread(target=self._watch_idle, daemon=True, name="lan-transfer-watchdog")
            self._watchdog.start()

    def _watch_idle(self):
        interval = min(1.0, max(0.05, self.idle_seconds / 4))
        while not self._stop_event.wait(interval):
            with self._lock:
                idle = self.stats.active == 0 and (time.monotonic() - self._last_activity >= self.idle_seconds)
            if idle:
                self.stop()
                self.on_timeout()
                return

    def stop(self):
        if self._stopped:
            return
        self._stopped = True
        self._stop_event.set()
        self.token = ""
        srv, self._server = self._server, None
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
        with self._lock:
            idle_now = self.stats.active == 0
        if idle_now:
            try:
                for p in self.receive_dir.glob(".transfer-*.part"):
                    try:
                        p.unlink()
                    except OSError:
                        pass
            except OSError:
                pass
