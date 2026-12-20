import os
import sys
import traceback
import sqlite3

if "--self-test" in sys.argv:
    os.environ["QT_QPA_PLATFORM"]="offscreen"
    os.environ["QT_FFMPEG_DECODING_HW_DEVICE_TYPES"]=","

from PySide6.QtCore import QLockFile,QTranslator,QLibraryInfo
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication,QMessageBox
from moments.library import Catalog
from moments.settings import DEFAULTS,load_settings
from moments.window import Window
from moments.style import logo,theme
from moments.storage import application_data


def main():
    folder=None
    folder_error=None
    prefs=dict(DEFAULTS)
    if "--self-test" not in sys.argv:
        try:
            folder=application_data(__file__)
        except (OSError,ValueError,sqlite3.Error) as exc:
            folder_error=exc
        else:
            prefs=load_settings(folder)
            if prefs["decode"]=="software":
                os.environ["QT_FFMPEG_DECODING_HW_DEVICE_TYPES"]=","
    app=QApplication(sys.argv)
    app.setApplicationName("我的图库")
    app.setWindowIcon(QIcon(logo(160)))
    translate=QTranslator(app)
    if translate.load("qtbase_zh_CN",QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
        app.installTranslator(translate)
    theme(app,prefs["theme"])
    if "--self-test" in sys.argv:
        from tests.smoke import run
        return run(app)
    if folder_error is not None:
        QMessageBox.warning(None,"无法打开图库",f"{folder_error}\n\n请将完整程序放在可写入的目录。")
        return 0
    lock=QLockFile(str(folder/"application.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        message=("程序已经打开，请从任务栏切换到我的图库。" if lock.error()==QLockFile.LockFailedError
                 else f"无法写入图库目录，请将整个程序移到可写入的位置。\n{folder}")
        QMessageBox.information(None,"我的图库",message)
        return 0
    def error(typ,value,tb):
        with (folder/"errors.log").open("a",encoding="utf8") as stream:
            traceback.print_exception(typ,value,tb,file=stream)
        QMessageBox.warning(None,"我的图库",f"操作未完成\n{value}\n\n详情见 {folder} 下的 errors.log")
    sys.excepthook=error
    try:
        window=Window(Catalog(folder),prefs)
    except (OSError,sqlite3.Error) as exc:
        QMessageBox.warning(None,"无法读取图库",f"{folder}\n\n{exc}")
        return 0
    if app.primaryScreen().availableGeometry().height()<850:
        window.showMaximized()
    else:
        window.show()
    return app.exec()


if __name__=="__main__":
    sys.exit(main())
