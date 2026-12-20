import os
import sys
import traceback
import tempfile
from pathlib import Path

if "--self-test" in sys.argv:
    os.environ["QT_QPA_PLATFORM"]="offscreen"
    os.environ["QT_FFMPEG_DECODING_HW_DEVICE_TYPES"]=","

from PySide6.QtCore import QLockFile,QLocale,QTranslator,QLibraryInfo
from PySide6.QtGui import QIcon,QFontDatabase
from PySide6.QtWidgets import QApplication,QMessageBox
from moments.library import Catalog
from moments.window import Window
from moments.style import logo,theme


def main():
    app=QApplication(sys.argv)
    app.setApplicationName("我的图库")
    app.setWindowIcon(QIcon(logo(160)))
    translate=QTranslator(app)
    if translate.load("qtbase_zh_CN",QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
        app.installTranslator(translate)
    theme(app)
    if "--self-test" in sys.argv:
        from tests.smoke import run
        return run(app)
    folder=Path(os.getenv("LOCALAPPDATA",str(Path.home())))/"MomentsPhoto"
    folder.mkdir(parents=True,exist_ok=True)
    lock=QLockFile(str(folder/"application.lock"))
    if not lock.tryLock(100):
        QMessageBox.information(None,"我的图库","程序已经打开，请从任务栏切换到我的图库。")
        return 0
    def error(typ,value,tb):
        with (folder/"errors.log").open("a",encoding="utf8") as stream:
            traceback.print_exception(typ,value,tb,file=stream)
        QMessageBox.warning(None,"我的图库",f"操作未完成\n{value}\n\n详情见 {folder} 下的 errors.log")
    sys.excepthook=error
    window=Window(Catalog(folder))
    if app.primaryScreen().availableGeometry().height()<850:
        window.showMaximized()
    else:
        window.show()
    return app.exec()


if __name__=="__main__":
    sys.exit(main())
