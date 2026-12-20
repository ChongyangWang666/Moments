"""Shared visual language and small original vector icons for the desktop app."""
from PySide6.QtCore import Qt, QRectF, QSize, QPointF
from PySide6.QtGui import QPixmap, QPainter, QColor, QIcon, QFont, QLinearGradient, QPainterPath
from PySide6.QtWidgets import (QPushButton,QLabel,QHBoxLayout,QVBoxLayout,QWidget,QFrame,QComboBox,
                               QApplication,QSizePolicy)
from PySide6.QtSvg import QSvgRenderer

ACCENT = "#285fbb"
MUTED = "#506989"
INK = "#142e51"
CANVAS = "#f9fcff"
FONT = "Microsoft YaHei UI"
PATHS = {
    "trash":"M3 6h18M9 6V3h6v3M5 6l1 14q0 1 1 1h10q1 0 1-1l1-14M10 10v7M14 10v7",
    "minus":"M4 12h16",
    "down":"M6 9l6 6 6-6",
    "camera":"M3 7h4l2-3h6l2 3h4v13H3zM16 13a4 4 0 1 1-8 0 4 4 0 1 1 8 0",
    "pin":"M12 22Q4 13 4 10a8 8 0 1 1 16 0q0 3-8 12ZM15 10a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
    "missing":"M8 3h6l5 5v12H5V3zM14 3v6h5M12 12v2m0 3v.1",
    "fit":"M3 5h18v14H3zM7 12h10M9 10l-2 2 2 2m6-4 2 2-2 2",
    "back":"M20 12H4m7-7-7 7 7 7",
    "all":"M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
    "photo":"M3 3h18v18H3zM3 17l5-6 5 5 3-4 5 6M17 7a1.6 1.6 0 1 1-3.2 0 1.6 1.6 0 1 1 3.2 0",
    "video":"M2 5h13v14H2zM15 10l7-4v12l-7-4",
    "live":"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M18 12a6 6 0 1 1-12 0 6 6 0 1 1 12 0M14 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0",
    "heart":"M12 21C8 17 2 13 2 8a5.5 5.5 0 0 1 10-3 5.5 5.5 0 0 1 10 3c0 5-6 9-10 13Z",
    "issue":"M12 3 1.5 21h21zM12 9v5m0 3v.5",
    "copy":"M8 8h13v13H8zM4 16H3V3h13v1",
    "folder":"M2 19V5h7l2 3h11v11zM2 10h20",
    "source":"M3 14 6 4h12l3 10v6H3zM3 14h18M6 17h1m3 0h1",
    "archive":"M2 3h20v5H2zM4 8v12h16V8M10 12h4",
    "tag":"M3 3h9l10 10-9 9L3 12zM7 7h.1",
    "clock":"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 6v6l4 2",
    "search":"M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6",
    "album":"M3 6h18v15H3zM6 3h12M3 18l5-6 4 4 3-3 6 6",
    "plus":"M12 4v16M4 12h16", "close":"M5 5l14 14M19 5 5 19",
    "refresh":"M4 8a9 9 0 0 1 16-1l1 2M21 4v5h-5M20 16a9 9 0 0 1-16 1l-1-2M3 20v-5h5",
    "options":"M4 7h10m4 0h2M4 17h3m4 0h9M14 5h4v4h-4zM7 15h4v4H7z",
    "check":"M4 12l5 5L20 6", "left":"M15 5l-7 7 7 7", "right":"M9 5l7 7-7 7",
    "play":"M6 4l14 8-14 8Z","pause":"M8 5v14M16 5v14",
    "full":"M4 10V4h6M14 4h6v6M20 14v6h-6M10 20H4v-6",
    "info":"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 11v6M12 7h.1",
    "undo":"M4 11c5-9 16-5 16 3 0 4-3 7-7 7M4 4v7h7",
    "link":"M10 7l3-3a5 5 0 0 1 7 7l-3 3M14 17l-3 3a5 5 0 0 1-7-7l3-3M8 16l8-8",
    "calendar":"M3 5h18v16H3zM7 3v4M17 3v4M3 10h18M7 14h1m3 0h1m3 0h1M7 17h1m3 0h1",
}


def icon(name, color=MUTED, fill=False):
    pix = QPixmap(44,44)
    pix.fill(Qt.transparent)
    if name:
        d=PATHS[name]
        inside=color if fill else "none"
        svg=f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24"><path d="{d}" fill="{inside}" stroke="{color}" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/></svg>'
        painter=QPainter(pix)
        QSvgRenderer(svg.encode()).render(painter)
        painter.end()
    return QIcon(pix)


def logo(size=96):
    pix=QPixmap(size,size)
    pix.fill(Qt.transparent)
    draw_logo(pix,size)
    return pix


class BrandMark(QWidget):
    """Render at the screen's native scale, including after switching monitors."""
    def __init__(self):
        super().__init__()
        self.setFixedSize(36,36)

    def paintEvent(self,event):
        draw_logo(self,self.width())


def draw_logo(pix,size):
    p=QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size/40,size/40)
    p.setPen(Qt.NoPen)
    p.save()
    p.translate(24,17)
    p.rotate(10)
    p.setBrush(QColor("#80befe"))
    p.drawRoundedRect(QRectF(-14,-14,28,28),6,6)
    p.restore()
    p.setBrush(QColor(ACCENT))
    p.drawRoundedRect(QRectF(2,9,31,29),7,7)
    p.setBrush(QColor("#ffda92"))
    p.drawEllipse(QPointF(24,17),3.1,3.1)
    p.setBrush(QColor("#f3faf6"))
    p.drawPolygon([QPointF(6,32),QPointF(14,19),QPointF(21,28),QPointF(25,24),QPointF(30,32)])
    p.end()


def font(pixels,bold=False):
    f=QFont(FONT)
    f.setPixelSize(pixels)
    f.setWeight(QFont.Bold if bold else QFont.Normal)
    f.setStyleStrategy(QFont.ForceOutline | QFont.PreferAntialias)
    f.setHintingPreference(QFont.PreferVerticalHinting)
    return f


class FilterBox(QComboBox):
    def __init__(self):
        super().__init__()
        self.chevron=icon("down")

    def paintEvent(self,event):
        super().paintEvent(event)
        painter=QPainter(self)
        self.chevron.paint(painter,self.width()-23,(self.height()-15)//2,15,15)
        painter.end()


def label(text="", style="", wrap=False):
    box=QLabel(text)
    box.setTextFormat(Qt.PlainText)
    if style:
        box.setObjectName(style)
    if wrap:
        box.setWordWrap(True)
    return box


def button(text="", fn=None, glyph="", role="", tip=""):
    b=QPushButton((" "+text) if glyph and text and not text.startswith(" ") else text)
    b.setAutoDefault(False)
    if fn:
        b.clicked.connect(lambda _=False: fn())
    b.setCursor(Qt.PointingHandCursor)
    if glyph:
        b.setIcon(icon(glyph,"#ffffff" if role in ("primary","dark") else MUTED))
        b.setIconSize(QSize(17,17))
    if role:
        b.setObjectName(role)
    if tip:
        b.setToolTip(tip)
        b.setAccessibleName(tip)
    return b


def layout(parent=None,vertical=False,space=8,margins=(0,0,0,0)):
    row=QVBoxLayout(parent) if vertical else QHBoxLayout(parent)
    row.setContentsMargins(*margins)
    row.setSpacing(space)
    return row


def panel(name="",vertical=False,space=8,margins=(0,0,0,0)):
    box=QFrame()
    box.setObjectName(name)
    return box,layout(box,vertical,space,margins)


def line():
    w=QFrame()
    w.setFixedHeight(1)
    w.setStyleSheet("background:#ccdef6")
    return w


def theme(app: QApplication):
    app.setStyle("Fusion")
    app.setFont(font(15))
    app.setStyleSheet("""
    * {color:#193557; selection-color:white; selection-background-color:#285fbb}
    QMainWindow {background:#f9fcff}
    QDialog,QMenu,QScrollArea,QTableWidget,QListWidget,QMessageBox{background:white}
    QToolTip{background:#193757;color:white;border:none;padding:6px;font-size:13px}
    QLabel{background:transparent}
    QLabel#title{font-size:24px;font-weight:bold;color:#142e51}
    QLabel#brand{font-size:20px;font-weight:bold;color:#142e51}
    QLabel#heading{font-size:16px;font-weight:bold}
    QLabel#muted{color:#506989;font-size:14px}
    QLabel#tiny{color:#506989;font-size:13px}
    QLabel#accent{color:#1e56ab;font-weight:bold}
    QLabel#note{color:#885115;background:#fff6e7;border-radius:8px;padding:9px;font-size:13px}
    QFrame#side,QFrame#soft,QWidget#leftMenu{background:#e9f3ff}
    QFrame#side{border-right:1px solid #d6e7fb}
    QFrame#soft{border-radius:10px}
    QFrame#toolbar{background:#e2efff;border-radius:9px}
    QFrame#status{background:#eff6ff;border-top:1px solid #d6e7fb}
    QPushButton,QComboBox,QLineEdit,QDateTimeEdit,QSpinBox,QDoubleSpinBox{border:1px solid #ccdef4;background:white;border-radius:8px;padding:7px 11px;min-height:21px}
    QPushButton:hover,QComboBox:hover{background:#eef6ff;border-color:#91b9ea}
    QPushButton:pressed{background:#d5e7ff}
    QPushButton:focus,QLineEdit:focus,QComboBox:focus,QDateTimeEdit:focus{border:1px solid #3771ce}
    QPushButton:disabled{color:#8196b2;background:#f0f6ff;border-color:#dce8f7}
    QPushButton#primary{color:white;background:#285fbb;border-color:#285fbb;padding:7px 14px}
    QPushButton#primary:hover{background:#194f9f}
    QPushButton#primary:disabled{background:#d6e6fb;border-color:#d6e6fb;color:#587599}
    QPushButton#flat,QPushButton#nav{background:transparent;border:1px solid transparent}
    QPushButton#flat{padding:5px 7px;color:#344f76;font-size:14px}
    QPushButton#flat:hover,QPushButton#nav:hover{background:#dbeaff}
    QPushButton#nav{text-align:left;padding:8px 9px;border-radius:8px}
    QPushButton#nav:checked{background:#c9e1ff;color:#174e9a;font-weight:bold}
    QPushButton#flat:checked{background:#d3e6ff;color:#1b519d}
    QComboBox{padding-right:22px;color:#193557;font-size:15px}
    QComboBox::drop-down{border:none;width:24px}
    QComboBox QAbstractItemView{background:white;border:1px solid #ccdef4;padding:4px}
    QCheckBox,QRadioButton{spacing:6px}
    QScrollArea{border:none;background:transparent}
    QScrollBar:vertical{width:10px;border:0;background:transparent}
    QScrollBar::handle:vertical{background:#c1d7f1;border-radius:4px;min-height:36px;margin:1px}
    QScrollBar::handle:vertical:hover{background:#95b7df}
    QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0}
    QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical{background:none}
    QProgressBar{border:none;background:#e0edff;max-height:5px;border-radius:2px}
    QProgressBar::chunk{background:#285fbb;border-radius:2px}
    QMenu{border:1px solid #d6e7fb;border-radius:7px;padding:5px}
    QMenu::item{padding:8px 22px 8px 14px}
    QMenu::item:selected{background:#dfedff;color:#154990;border-radius:4px}
    QMenu::separator{height:1px;background:#dbe8fa;margin:4px 8px}
    QTableWidget,QTableView,QListWidget{border:1px solid #d6e7fb;border-radius:6px;background:white;gridline-color:#e4eeff;alternate-background-color:#f5f9ff}
    QHeaderView::section{background:#e9f3ff;color:#36547c;border:none;padding:7px;text-align:left;font-size:13px}
    QSlider::groove:horizontal{background:#d5e5f9;border:0;height:4px;border-radius:2px}
    QSlider::handle:horizontal{background:#285fbb;width:14px;margin:-5px 0;border-radius:7px}
    QSlider::sub-page:horizontal{background:#285fbb;border-radius:2px}
    """)


class WelcomeArt(QWidget):
    """Small postcard illustration used only on the empty library screen."""
    def __init__(self):
        super().__init__()
        self.setFixedSize(330,184)

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        for x,y,angle,sky,light,land in [
            (118,85,-12,"#4f9fba","#ffedbd","#2c7a80"),
            (209,93,10,"#9087bd","#ffba79","#38596b")]:
            p.save()
            p.translate(x,y)
            p.rotate(angle)
            for k in range(6):
                p.setBrush(QColor(29,49,64,6))
                p.drawRoundedRect(QRectF(-90-k, -63-k,180+2*k,135+2*k),11,11)
            p.setBrush(QColor("white"))
            p.drawRoundedRect(QRectF(-90,-65,180,135),10,10)
            frame=QPainterPath()
            frame.addRoundedRect(QRectF(-84,-59,168,117),6,6)
            p.setClipPath(frame)
            g=QLinearGradient(0,-59,0,42)
            g.setColorAt(0,QColor(sky))
            g.setColorAt(.78,QColor(light))
            g.setColorAt(1,QColor(land))
            p.fillRect(QRectF(-84,-59,168,117),g)
            p.setBrush(QColor("#fff0bd"))
            p.drawEllipse(QPointF(29,-10),13,13)
            p.setBrush(QColor(land))
            p.drawPolygon([QPointF(-85,-4),QPointF(-48,-23),QPointF(-5,13),QPointF(4,5),QPointF(34,21),QPointF(85,3),QPointF(85,62),QPointF(-85,62)])
            p.setBrush(QColor(15,46,57,120))
            p.drawPolygon([QPointF(-85,44),QPointF(-48,19),QPointF(19,44),QPointF(85,20),QPointF(85,62),QPointF(-85,62)])
            p.restore()
        p.end()
