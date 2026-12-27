"""Build a folder with an isolated CPython runtime and a small Windows launcher."""
import os
import hashlib
import sqlite3
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pefile

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from moments import VERSION

admin_db = ROOT / "moments/data/china_admin.db"
with sqlite3.connect(admin_db.as_uri() + "?mode=ro", uri=True) as conn:
    if (conn.execute("PRAGMA integrity_check").fetchone() != ("ok",)
            or conn.execute("SELECT COUNT(*) FROM regions").fetchone()[0] < 3600):
        raise SystemExit("区划数据库损坏或覆盖不完整")
conn.close()
notice = admin_db.with_name("OSM_NOTICE.txt")
if hashlib.sha256(admin_db.read_bytes()).hexdigest() not in notice.read_text("utf-8"):
    raise SystemExit("区划数据库摘要与随包说明不一致")

public="--public" in sys.argv[1:]
release=(ROOT/("build/public" if public else "release"))/"Moments"
out=release/"_internal"
out.mkdir(parents=True,exist_ok=True)
base=Path(sys.base_prefix)
site=Path(sys.prefix)/"Lib/site-packages"
qt=site/"PySide6"
written=set()

def track(dest):
    written.add(Path(dest).resolve())

def copy(src,dest):
    src,dest=Path(src),Path(dest)
    dest.parent.mkdir(parents=True,exist_ok=True)
    track(dest)
    if (dest.exists() and src.stat().st_mtime_ns==dest.stat().st_mtime_ns
            and src.stat().st_size==dest.stat().st_size):
        return
    shutil.copy2(src,dest)

def tree(src,dest):
    for f in src.rglob("*"):
        if f.name == "direct_url.json" and src.name.endswith(".dist-info"):
            continue  # May contain the absolute path to a locally installed wheel.
        if f.is_file() and "__pycache__" not in f.parts and f.suffix not in [".pyi",".pyc",".h",".pxd",".lib"]:
            copy(f,dest/f.relative_to(src))

exe=release/"Moments.exe"
if exe.exists():
    try:
        with exe.open("r+b"):
            pass
    except OSError as exc:
        raise SystemExit(f"请先退出正在运行的 {exe} 后再构建。") from exc

for f in ("pythonw.exe","python312.dll","python3.dll","vcruntime140.dll","vcruntime140_1.dll","LICENSE.txt"):
    copy(base/f,out/f)
for ext in ["*.dll","*.pyd"]:
    for f in (base/"DLLs").glob(ext):
        if not f.name.startswith(("tcl","tk","_tkinter","_test")):
            copy(f,out/f.name)
zip_path=out/"python312.zip"
track(zip_path)
with zipfile.ZipFile(zip_path,"w",compression=zipfile.ZIP_DEFLATED) as z:
    for f in (base/"Lib").rglob("*.py"):
        k=f.relative_to(base/"Lib")
        if k.parts[0] not in {"site-packages","idlelib","test","tkinter","ensurepip","turtledemo","venv"}:
            z.write(f,str(k))
pth=out/"python312._pth"
track(pth)
pth.write_text("python312.zip\n.\n",encoding="ascii")
for pkg in ["av","av.libs","pillow_heif","PIL","shiboken6","segno"]:
    tree(site/pkg,out/pkg)
for s in ("*.dll","_pillow_heif*.pyd"):
    for f in site.glob(s):
        copy(f,out/f.name)
for p in site.glob("*.dist-info"):
    if p.name.lower().startswith(("pillow","av-","pyside","shiboken","segno")):
        tree(p,out/p.name)
for f in qt.glob("*.py"):
    copy(f,out/"PySide6"/f.name)
for f in qt.glob("*.dll"):
    if not f.name.startswith("Qt6"):
        copy(f,out/"PySide6"/f.name)
needed=[qt/(x+".pyd") for x in ("QtCore","QtGui","QtWidgets","QtNetwork","QtMultimedia","QtMultimediaWidgets","QtSvg","QtTest")]
for sub in ("platforms","multimedia","styles","imageformats","iconengines","tls"):
    needed.extend((qt/"plugins"/sub).glob("*.dll"))
seen=set()
while needed:
    f=needed.pop()
    if f in seen:
        continue
    seen.add(f)
    copy(f,out/"PySide6"/f.relative_to(qt))
    with pefile.PE(str(f),fast_load=True) as pe:
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]])
        for lib in getattr(pe,"DIRECTORY_ENTRY_IMPORT",[]):
            p=qt/lib.dll.decode()
            if p.exists() and p.name.lower().startswith("qt6"):
                needed.append(p)
for f in (qt/"translations").glob("qt*_zh_CN.qm"):
    copy(f,out/"PySide6"/"translations"/f.name)
for f in ("main.py","tests/smoke.py","tests/sample.py","tests/__init__.py"):
    copy(ROOT/f,out/f)
tree(ROOT/"moments",out/"moments")
for asset in (admin_db, notice, admin_db.with_name("world_cities.sqlite3"),
              admin_db.with_name("GEONAMES_NOTICE.txt")):
    if asset.read_bytes() != (out / "moments/data" / asset.name).read_bytes():
        raise SystemExit(f"离线地名文件校验失败: {asset.name}")
# Prune stale program files inside _internal only; release/Moments/data is never touched.
for f in list(out.rglob("*")):
    if f.is_file() and f.resolve() not in written:
        f.unlink()
for d in sorted((p for p in out.rglob("*") if p.is_dir()),reverse=True):
    if not any(d.iterdir()):
        d.rmdir()
copy(ROOT/"试用说明.txt",release/"试用说明.txt")
compiler=Path(os.environ["WINDIR"])/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
subprocess.run([str(compiler),"/nologo","/target:winexe","/platform:x64","/codepage:65001",
                "/win32icon:"+str(ROOT/"build/app.ico"),"/out:"+str(release/"Moments.exe"),str(ROOT/"packaging/launcher.cs")],check=True)
# Only publish program files. A local build can already have a personal data/ folder.
package=release.with_name(f"Moments-{VERSION}-win-x64.zip")
prefix=Path(f"Moments-{VERSION}")
with zipfile.ZipFile(package,"w",zipfile.ZIP_DEFLATED,compresslevel=1) as z:
    for f in [release/"Moments.exe",release/"试用说明.txt",*sorted(out.rglob("*"))]:
        if f.is_file() and "__pycache__" not in f.parts and f.suffix!=".pyc":
            z.write(f,prefix/f.relative_to(release))
print("Ready:",release)
