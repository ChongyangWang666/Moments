"""Shared visual language, theme palettes, and original vector icons."""
from PySide6.QtCore import Qt, QRectF, QSize, QPointF
from PySide6.QtGui import QPixmap, QPainter, QColor, QIcon, QFont, QLinearGradient, QPainterPath, QPalette
from PySide6.QtWidgets import (QPushButton,QLabel,QHBoxLayout,QVBoxLayout,QWidget,QFrame,QComboBox,
                               QApplication,QSizePolicy,QStyledItemDelegate,QStyleOptionViewItem,QStyle)
from PySide6.QtSvg import QSvgRenderer

THEMES = {
    "sky": dict(
        name="晴空浅蓝", desc="默认 · 清爽通透", dark=False,
        accent="#245fc1", accent_hover="#194f9f", accent_soft="#d5e6ff", accent_text="#215ebf",
        nav_active_fg="#174e9a", flat_active_bg="#d3e6ff", flat_active_fg="#1b519d",
        canvas="#ffffff", surface="#ffffff", side="#edf4ff", toolbar="#e2efff", status="#f5f8fc",
        border="#dce4ee", input_border="#dce4ee", border_strong="#91b9ea", focus_border="#3771ce",
        hover="#eef6ff", import_hover="#edf5ff", nav_hover="#dbeaff", pressed="#d5e7ff", menu_selected="#dfedff", menu_selected_fg="#154990",
        ink="#192f4c", text="#354d69", flat_fg="#344f76", muted="#5f7188",
        tooltip_bg="#193757", tooltip_fg="#ffffff",
        note_bg="#fff6e7", note_fg="#885115",
        scroll_handle="#c1d7f1", scroll_hover="#95b7df",
        progress_bg="#e0edff", table_alt="#f5f9ff", table_grid="#e4eeff", header_fg="#36547c",
        disabled_bg="#f0f6ff", disabled_fg="#8196b2", disabled_border="#dce8f7",
        primary_disabled_bg="#d6e6fb", primary_disabled_fg="#587599",
        groove_bg="#d5e5f9", placeholder_bg="#e7f2ff", placeholder_icon="#8da7c7",
        logo_back="#80befe", logo_sun="#ffda92", logo_hill="#f3faf6",
        viewer_bg="#101a2d", viewer_hover="#314967", viewer_checked="#2d568c",
        viewer_text="#edf3f5", viewer_quiet="#adc0df", viewer_groove="#455f83",
        viewer_sub="#88b9ff", viewer_handle="#e7f8f6",
        inspector_bg="#1b2940", inspector_card="#263b59", inspector_rule="#314665",
        inspector_text="#edf1f3", inspector_sub="#b6c8e3", inspector_datum="#a8bfdf",
        inspector_section="#e6efef", inspector_state="#91c6ff", inspector_alert="#ffca8d",
        inspector_mini_hover="#405d81", inspector_icon="#9bbce7", inspector_folder="#c4d8f8",
        dialog_bg="#1d2b45", dialog_path_bg="#151b21", dialog_path_fg="#cfdae1",
    ),
    "paper": dict(
        name="素纸米白", desc="温暖柔和 · 纸感护眼", dark=False,
        accent="#8c5a2b", accent_hover="#70461f", accent_soft="#e9dbc8", accent_text="#7a4c21",
        nav_active_fg="#633d19", flat_active_bg="#e5d5bf", flat_active_fg="#633d19",
        canvas="#fcfaf6", surface="#fffdf9", side="#f2ece1", toolbar="#ece4d6", status="#f5f0e7",
        border="#e1d6c5", input_border="#d8cbb8", border_strong="#bea486", focus_border="#9d6836",
        hover="#f4ede2", nav_hover="#e7dccb", pressed="#dfd1bc", menu_selected="#ebe0cf", menu_selected_fg="#5e3a18",
        ink="#2c2218", text="#382c20", flat_fg="#594838", muted="#6f6050",
        tooltip_bg="#33281d", tooltip_fg="#fffcf7",
        note_bg="#faeedc", note_fg="#7e4a12",
        scroll_handle="#d5c6b1", scroll_hover="#b5a085",
        progress_bg="#eae0d2", table_alt="#f7f2ea", table_grid="#ebe2d5", header_fg="#5b4938",
        disabled_bg="#f3ede4", disabled_fg="#9c8d7c", disabled_border="#e3d9cb",
        primary_disabled_bg="#e2d5c4", primary_disabled_fg="#8a755f",
        groove_bg="#dfd3c2", placeholder_bg="#efe8dc", placeholder_icon="#b39f88",
        logo_back="#d6b48a", logo_sun="#ffe19e", logo_hill="#fbf6ed",
        viewer_bg="#181512", viewer_hover="#383028", viewer_checked="#6d4827",
        viewer_text="#f4efe8", viewer_quiet="#c7b8a6", viewer_groove="#564a3e",
        viewer_sub="#d8a878", viewer_handle="#f7efe4",
        inspector_bg="#231e19", inspector_card="#302922", inspector_rule="#3f362d",
        inspector_text="#f2ece4", inspector_sub="#cbbda9", inspector_datum="#bba994",
        inspector_section="#f4ede4", inspector_state="#dfb07e", inspector_alert="#ffcb8f",
        inspector_mini_hover="#4b4036", inspector_icon="#cdb090", inspector_folder="#e4cfb6",
        dialog_bg="#27211c", dialog_path_bg="#181410", dialog_path_fg="#ded3c5",
    ),
    "sage": dict(
        name="青岚薄荷", desc="自然安静 · 低饱和绿", dark=False,
        accent="#2c6e58", accent_hover="#205443", accent_soft="#cfe5dc", accent_text="#215946",
        nav_active_fg="#1b4d3c", flat_active_bg="#c6dfd5", flat_active_fg="#1b4d3c",
        canvas="#f7fbf9", surface="#ffffff", side="#e7f1ec", toolbar="#dfece5", status="#eef5f1",
        border="#cfe0d7", input_border="#c4d9ce", border_strong="#8ab5a2", focus_border="#347d64",
        hover="#e8f3ed", nav_hover="#d8e9e0", pressed="#c8dfd3", menu_selected="#d8ebe2", menu_selected_fg="#184b3a",
        ink="#173329", text="#1e3c31", flat_fg="#38574b", muted="#527064",
        tooltip_bg="#19342a", tooltip_fg="#f5fbf8",
        note_bg="#fbf3e1", note_fg="#7e4f16",
        scroll_handle="#b9d1c5", scroll_hover="#8db09f",
        progress_bg="#dbeae2", table_alt="#f1f7f4", table_grid="#e0ece6", header_fg="#345649",
        disabled_bg="#edf4f0", disabled_fg="#839c91", disabled_border="#d6e4dc",
        primary_disabled_bg="#cfe0d7", primary_disabled_fg="#5a7b6d",
        groove_bg="#cfe0d7", placeholder_bg="#e4efe9", placeholder_icon="#85a697",
        logo_back="#7ec2a9", logo_sun="#ffe096", logo_hill="#f2faf6",
        viewer_bg="#111a17", viewer_hover="#2a3f38", viewer_checked="#29604d",
        viewer_text="#edf4f1", viewer_quiet="#a8c3b8", viewer_groove="#3e594f",
        viewer_sub="#7dc9ae", viewer_handle="#e7f6f0",
        inspector_bg="#192621", inspector_card="#243730", inspector_rule="#314a41",
        inspector_text="#edf3f0", inspector_sub="#b2cabe", inspector_datum="#9fb9ae",
        inspector_section="#e9f2ee", inspector_state="#82d0b4", inspector_alert="#ffcb8d",
        inspector_mini_hover="#39564b", inspector_icon="#91c8b4", inspector_folder="#bddfd1",
        dialog_bg="#1d2c26", dialog_path_bg="#111916", dialog_path_fg="#cddbd4",
    ),
    "slate": dict(
        name="晨雾极简", desc="中性灰白 · 专注影像", dark=False,
        accent="#3d5a80", accent_hover="#2e4665", accent_soft="#dce3ec", accent_text="#314b6e",
        nav_active_fg="#233a57", flat_active_bg="#d7e0eb", flat_active_fg="#233a57",
        canvas="#fafafa", surface="#ffffff", side="#f0f1f3", toolbar="#e9ebee", status="#f3f4f6",
        border="#dcdfe4", input_border="#d2d6dc", border_strong="#9ea9b8", focus_border="#4c6f9c",
        hover="#eff1f4", nav_hover="#e2e5ea", pressed="#d7dbe2", menu_selected="#e2e8f0", menu_selected_fg="#22364f",
        ink="#1c2127", text="#262c34", flat_fg="#49525e", muted="#616b78",
        tooltip_bg="#24292f", tooltip_fg="#ffffff",
        note_bg="#fdf3e3", note_fg="#834d11",
        scroll_handle="#c7cdd6", scroll_hover="#9ea7b4",
        progress_bg="#e2e5e9", table_alt="#f5f6f8", table_grid="#e7e9ed", header_fg="#46505c",
        disabled_bg="#f2f3f5", disabled_fg="#8d95a0", disabled_border="#dee1e6",
        primary_disabled_bg="#d8dee7", primary_disabled_fg="#687484",
        groove_bg="#d9dde3", placeholder_bg="#eceef1", placeholder_icon="#9ca5b1",
        logo_back="#8ca5c5", logo_sun="#ffd98a", logo_hill="#f5f7fa",
        viewer_bg="#14161a", viewer_hover="#2e333c", viewer_checked="#385376",
        viewer_text="#f0f2f5", viewer_quiet="#aeb6c2", viewer_groove="#464d59",
        viewer_sub="#91b4e2", viewer_handle="#eef2f7",
        inspector_bg="#1e2228", inspector_card="#292f37", inspector_rule="#39404b",
        inspector_text="#edf0f3", inspector_sub="#b5bec9", inspector_datum="#a3aebc",
        inspector_section="#e9edf2", inspector_state="#9bc0f0", inspector_alert="#ffcb8d",
        inspector_mini_hover="#3f4754", inspector_icon="#9db2cc", inspector_folder="#cbd6e6",
        dialog_bg="#232830", dialog_path_bg="#15181d", dialog_path_fg="#d1d6dd",
    ),
    "charcoal": dict(
        name="暮色深灰", desc="中性暗色 · 修图无偏色", dark=True,
        accent="#3470d1", accent_hover="#4780dd", accent_soft="#283d5e", accent_text="#88b6ff",
        nav_active_fg="#b8d4ff", flat_active_bg="#2a3a52", flat_active_fg="#b8d4ff",
        canvas="#181a1e", surface="#242830", side="#1f2227", toolbar="#24282f", status="#1d2025",
        border="#30353e", input_border="#383e48", border_strong="#596475", focus_border="#5a92ec",
        hover="#2c313a", nav_hover="#282d35", pressed="#333944", menu_selected="#2d3c52", menu_selected_fg="#d8e7ff",
        ink="#f1f3f6", text="#dfe4eb", flat_fg="#b4bcc8", muted="#95a0b0",
        tooltip_bg="#333a45", tooltip_fg="#f3f5f8",
        note_bg="#3d2e18", note_fg="#ffd08f",
        scroll_handle="#3e4552", scroll_hover="#566070",
        progress_bg="#2b3038", table_alt="#20242b", table_grid="#2e333c", header_fg="#b5becc",
        disabled_bg="#21252b", disabled_fg="#646d7b", disabled_border="#2d323a",
        primary_disabled_bg="#273245", primary_disabled_fg="#6f83a3",
        groove_bg="#3b424f", placeholder_bg="#23272e", placeholder_icon="#677282",
        logo_back="#5c93eb", logo_sun="#ffd885", logo_hill="#eef3fa",
        viewer_bg="#121417", viewer_hover="#2f3540", viewer_checked="#2d568c",
        viewer_text="#eff2f6", viewer_quiet="#a7b1c0", viewer_groove="#454c58",
        viewer_sub="#7eb2ff", viewer_handle="#eef3fa",
        inspector_bg="#1d2025", inspector_card="#282c34", inspector_rule="#363c46",
        inspector_text="#edf0f4", inspector_sub="#b2bac6", inspector_datum="#9ca6b6",
        inspector_section="#eceff4", inspector_state="#8ebeff", inspector_alert="#ffcb8d",
        inspector_mini_hover="#3b424f", inspector_icon="#94a8c4", inspector_folder="#c4d3e8",
        dialog_bg="#22262d", dialog_path_bg="#15181c", dialog_path_fg="#d1d7e0",
    ),
    "midnight": dict(
        name="深海夜蓝", desc="暗夜蓝调 · 与查看器呼应", dark=True,
        accent="#2f6dd0", accent_hover="#417de0", accent_soft="#243f6b", accent_text="#8bc0ff",
        nav_active_fg="#b9d8ff", flat_active_bg="#243d63", flat_active_fg="#b9d8ff",
        canvas="#111a2b", surface="#1c2a44", side="#162238", toolbar="#1c2c47", status="#142035",
        border="#283b5c", input_border="#31476e", border_strong="#5476aa", focus_border="#5e9cff",
        hover="#233657", nav_hover="#1f314f", pressed="#2a4066", menu_selected="#264069", menu_selected_fg="#dbeaff",
        ink="#eef4fc", text="#dce7f5", flat_fg="#a9bedc", muted="#8fa8c9",
        tooltip_bg="#2a3e61", tooltip_fg="#f2f7ff",
        note_bg="#3b2d1b", note_fg="#ffd294",
        scroll_handle="#354d73", scroll_hover="#4f6d9b",
        progress_bg="#20324f", table_alt="#17243b", table_grid="#263856", header_fg="#aec4e3",
        disabled_bg="#172338", disabled_fg="#5e7496", disabled_border="#243450",
        primary_disabled_bg="#203455", primary_disabled_fg="#6985ae",
        groove_bg="#334a6e", placeholder_bg="#1a2840", placeholder_icon="#627ea6",
        logo_back="#6ca8ff", logo_sun="#ffd885", logo_hill="#f0f6ff",
        viewer_bg="#101a2d", viewer_hover="#314967", viewer_checked="#2d568c",
        viewer_text="#edf3f5", viewer_quiet="#adc0df", viewer_groove="#455f83",
        viewer_sub="#88b9ff", viewer_handle="#e7f8f6",
        inspector_bg="#18263d", inspector_card="#233654", inspector_rule="#314665",
        inspector_text="#edf1f3", inspector_sub="#b6c8e3", inspector_datum="#a8bfdf",
        inspector_section="#e6efef", inspector_state="#91c6ff", inspector_alert="#ffca8d",
        inspector_mini_hover="#3a557a", inspector_icon="#9bbce7", inspector_folder="#c4d8f8",
        dialog_bg="#1d2b45", dialog_path_bg="#131a24", dialog_path_fg="#cfdae8",
    ),
}
for _t in THEMES.values():
    _t.update(danger="#ff9693" if _t["dark"] else "#b9343a",
              danger_bg="#482930" if _t["dark"] else "#fff0ef",
              success="#67d7ab" if _t["dark"] else "#137656",
              success_bg="#153d37" if _t["dark"] else "#e6f6f0",
              # The viewer always uses a dark canvas, including in light themes.
              viewer_favorite="#ff829f", inspector_danger="#efb3ad",
              inspector_danger_hover="#59383d")
THEME_ORDER = ("sky", "paper", "sage", "slate", "charcoal", "midnight")
CURRENT_THEME = "sky"

ACCENT = THEMES["sky"]["accent"]
MUTED = THEMES["sky"]["muted"]
INK = THEMES["sky"]["ink"]
CANVAS = THEMES["sky"]["canvas"]
FONT = "Microsoft YaHei UI"
PATHS = {
    "up":"M6 15l6-6 6 6",
    "settings":"M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3h.1a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8v.1a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1Z",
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
    "more":"M4 11a1 1 0 1 0 .01 0M12 11a1 1 0 1 0 .01 0M20 11a1 1 0 1 0 .01 0",
    "options":"M4 7h10m4 0h2M4 17h3m4 0h9M14 5h4v4h-4zM7 15h4v4H7z",
    "check":"M4 12l5 5L20 6", "left":"M15 5l-7 7 7 7", "right":"M9 5l7 7-7 7",
    "play":"M6 4l14 8-14 8Z","pause":"M8 5v14M16 5v14",
    "full":"M4 10V4h6M14 4h6v6M20 14v6h-6M10 20H4v-6",
    "info":"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 11v6M12 7h.1",
    "help":"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M9.2 9.4a2.9 2.9 0 0 1 5.6 1c0 1.9-2.8 2.3-2.8 4M12 17.5h.01",
    "undo":"M4 11c5-9 16-5 16 3 0 4-3 7-7 7M4 4v7h7",
    "link":"M10 7l3-3a5 5 0 0 1 7 7l-3 3M14 17l-3 3a5 5 0 0 1-7-7l3-3M8 16l8-8",
    "cloud":"M6.5 19h11a4.5 4.5 0 0 0 .9-8.9A6 6 0 0 0 6.7 8.4 4 4 0 0 0 6.5 19Z",
    "qr":"M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h3v3h-3zM21 13v4M13 21h3M20 20h1v1h-1z",
    "phone":"M7 2h10a2 2 0 0 1 2 2v16a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2ZM11 18h2",
    "calendar":"M3 5h18v16H3zM7 3v4M17 3v4M3 10h18M7 14h1m3 0h1m3 0h1M7 17h1m3 0h1",
}


def palette(name=None):
    return THEMES.get(name or CURRENT_THEME, THEMES["sky"])


def icon(name, color=None, fill=False):
    if color is None:
        color = MUTED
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
    t=palette()
    p=QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size/40,size/40)
    p.setPen(Qt.NoPen)
    p.save()
    p.translate(24,17)
    p.rotate(10)
    p.setBrush(QColor(t["logo_back"]))
    p.drawRoundedRect(QRectF(-14,-14,28,28),6,6)
    p.restore()
    p.setBrush(QColor(t["accent"]))
    p.drawRoundedRect(QRectF(2,9,31,29),7,7)
    p.setBrush(QColor(t["logo_sun"]))
    p.drawEllipse(QPointF(24,17),3.1,3.1)
    p.setBrush(QColor(t["logo_hill"]))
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
        self._chevron_color=""
        self.chevron=icon("down")

    def paintEvent(self,event):
        super().paintEvent(event)
        color=palette()["muted"]
        if color!=self._chevron_color:
            self._chevron_color=color
            self.chevron=icon("down",color)
        painter=QPainter(self)
        self.chevron.paint(painter,self.width()-23,(self.height()-15)//2,15,15)
        painter.end()


class Elided(QLabel):
    def __init__(self,text,role=""):
        super().__init__()
        self.setTextFormat(Qt.PlainText)
        self.setObjectName(role)
        self.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        self.setMinimumWidth(15)
        self.set_original(text)

    def set_original(self,text,tip=None):
        self.original=text
        self.setToolTip(text if tip is None else tip)
        self._fit()

    def _fit(self):
        self.setText(self.fontMetrics().elidedText(self.original,Qt.ElideMiddle,max(0,self.width()-2)))

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self._fit()


def label(text="", style="", wrap=False):
    box=QLabel(text)
    box.setTextFormat(Qt.PlainText)
    if style:
        box.setObjectName(style)
    if wrap:
        box.setWordWrap(True)
    return box


def _button_icon(glyph, role):
    if role == "dark":
        return icon(glyph, palette()["viewer_text"])
    return icon(glyph, "#ffffff" if role == "primary" else MUTED)


def button(text="", fn=None, glyph="", role="", tip=""):
    b=QPushButton((" "+text) if glyph and text and not text.startswith(" ") else text)
    b.setAutoDefault(False)
    if fn:
        b.clicked.connect(lambda _=False: fn())
    b.setCursor(Qt.PointingHandCursor)
    if glyph:
        b.setProperty("glyph",glyph)
        b.setProperty("role",role)
        b.setIcon(_button_icon(glyph,role))
        b.setIconSize(QSize(17,17))
    if role:
        b.setObjectName(role)
    if tip:
        b.setToolTip(tip)
        b.setAccessibleName(tip)
    return b


def refresh_icons(root):
    for b in root.findChildren(QPushButton):
        glyph=b.property("glyph")
        if glyph and not (b.isCheckable() and b.objectName()=="nav"):
            role=b.property("role")
            b.setIcon(_button_icon(glyph,role))
    for w in root.findChildren(BrandMark):
        w.update()
    for w in root.findChildren(FilterBox):
        w.update()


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
    w.setObjectName("rule")
    w.setFixedHeight(1)
    return w


def _build_qpalette(t):
    pal=QPalette()
    pal.setColor(QPalette.Window,QColor(t["canvas"]))
    pal.setColor(QPalette.WindowText,QColor(t["text"]))
    pal.setColor(QPalette.Base,QColor(t["surface"]))
    pal.setColor(QPalette.AlternateBase,QColor(t["table_alt"]))
    pal.setColor(QPalette.Text,QColor(t["text"]))
    pal.setColor(QPalette.Button,QColor(t["surface"]))
    pal.setColor(QPalette.ButtonText,QColor(t["text"]))
    pal.setColor(QPalette.Light,QColor(t["border_strong"]))
    pal.setColor(QPalette.Midlight,QColor(t["border"]))
    pal.setColor(QPalette.Mid,QColor(t["border_strong"]))
    pal.setColor(QPalette.Dark,QColor(t["muted"]))
    pal.setColor(QPalette.Shadow,QColor("#000000"))
    pal.setColor(QPalette.ToolTipBase,QColor(t["tooltip_bg"]))
    pal.setColor(QPalette.ToolTipText,QColor(t["tooltip_fg"]))
    pal.setColor(QPalette.Highlight,QColor(t["accent"]))
    pal.setColor(QPalette.HighlightedText,QColor("#ffffff"))
    pal.setColor(QPalette.PlaceholderText,QColor(t["muted"]))
    pal.setColor(QPalette.Disabled,QPalette.Text,QColor(t["disabled_fg"]))
    pal.setColor(QPalette.Disabled,QPalette.ButtonText,QColor(t["disabled_fg"]))
    pal.setColor(QPalette.Disabled,QPalette.WindowText,QColor(t["disabled_fg"]))
    return pal


def theme(app: QApplication, name="sky"):
    global CURRENT_THEME, ACCENT, MUTED, INK, CANVAS
    if name not in THEMES:
        name = "sky"
    CURRENT_THEME = name
    t = THEMES[name]
    ACCENT = t["accent"]
    MUTED = t["muted"]
    INK = t["ink"]
    CANVAS = t["canvas"]
    app.setStyle("Fusion")
    app.setFont(font(14))
    app.setPalette(_build_qpalette(t))
    app.setStyleSheet(f"""
    * {{color:{t['text']}; selection-color:white; selection-background-color:{t['accent']}}}
    QMainWindow {{background:{t['canvas']}}}
    QDialog,QMenu,QScrollArea,QTableWidget,QListWidget,QMessageBox{{background:{t['surface']}}}
    QToolTip{{background:{t['tooltip_bg']};color:{t['tooltip_fg']};border:none;padding:6px;font-size:13px}}
    QLabel{{background:transparent}}
    QLabel#title{{font-size:24px;font-weight:bold;color:{t['ink']}}}
    QLabel#brand{{font-size:20px;font-weight:bold;color:{t['ink']}}}
    QLabel#heading{{font-size:16px;font-weight:bold;color:{t['ink']}}}
    QLabel#muted{{color:{t['muted']};font-size:14px}}
    QLabel#tiny{{color:{t['muted']};font-size:13px}}
    QLabel#navSection{{color:{t['muted']};font-size:13px;font-weight:bold}}
    QLabel#accent{{color:{t['accent_text']};font-weight:bold}}
    QLabel#note{{color:{t['note_fg']};background:{t['note_bg']};border-radius:8px;padding:9px;font-size:13px}}
    QFrame#rule{{background:{t['border']}}}
    QFrame#side,QFrame#soft,QWidget#leftMenu{{background:{t['side']}}}
    QFrame#side{{border-right:1px solid {t['border']}}}
    QFrame#soft{{border-radius:10px}}
    QFrame#toolbar{{background:{t['toolbar']};border-radius:9px}}
    QFrame#status{{background:{t['status']};border-top:1px solid {t['border']}}}
    QFrame#card,QFrame#settingsCard{{background:{t['surface']};border:1px solid {t['border']};border-radius:10px}}
    QLabel#hint{{color:{t['text']};background:{t['hover']};border-radius:8px;padding:11px 14px;font-size:13px}}
    QLabel#success{{color:{t['success']};font-weight:bold}}
    QFrame#quietPanel{{background:{t['status']};border-radius:8px}}
    QPushButton#danger{{background:#c3353a;color:white;border-color:#c3353a;padding:7px 14px}}
    QPushButton#danger:hover{{background:#aa292e}}
    QPushButton#remove,QPushButton#link{{background:transparent;border-color:transparent;color:{t['muted']};padding:4px 7px;font-size:13px}}
    QPushButton#remove:hover,QPushButton#remove:focus,QPushButton#remove[chosen="true"]{{color:{t['danger']};background:{t['danger_bg']}}}
    QPushButton#link{{color:{t['accent_text']}}}
    QPushButton#link:hover{{background:{t['hover']}}}
    QFrame#switch{{background:{t['status']};border:1px solid {t['border']};border-radius:8px}}
    QPushButton#switchItem{{color:{t['muted']};background:transparent;border:none;padding:3px 12px;border-radius:6px}}
    QPushButton#switchItem:checked{{background:{t['surface']};color:{t['accent_text']};font-weight:bold}}
    QPushButton#switchItem:hover{{background:{t['hover']}}}
    QPushButton#topic{{text-align:left;font-weight:500;padding:13px 16px;border:none;border-radius:0px;background:transparent;color:{t['ink']}}}
    QPushButton#topic:hover,QPushButton#topic:checked{{background:{t['hover']};color:{t['accent_text']}}}
    QFrame#settingsFooter{{background:{t['surface']};border-top:1px solid {t['border']}}}
    QPushButton,QComboBox,QLineEdit,QDateTimeEdit,QSpinBox,QDoubleSpinBox{{border:1px solid {t['input_border']};background:{t['surface']};border-radius:8px;padding:7px 11px;min-height:21px;color:{t['text']}}}
    QPushButton:hover,QComboBox:hover{{background:{t['hover']};border-color:{t['border_strong']}}}
    QPushButton:pressed{{background:{t['pressed']}}}
    QPushButton:focus,QLineEdit:focus,QComboBox:focus,QDateTimeEdit:focus{{border:1px solid {t['focus_border']}}}
    QPushButton:disabled{{color:{t['disabled_fg']};background:{t['disabled_bg']};border-color:{t['disabled_border']}}}
    QPushButton#primary{{color:white;background:{t['accent']};border-color:{t['accent']};padding:7px 14px}}
    QPushButton#primary:hover{{background:{t['accent_hover']};border-color:{t['accent_hover']}}}
    QPushButton#primary:disabled{{background:{t['primary_disabled_bg']};border-color:{t['primary_disabled_bg']};color:{t['primary_disabled_fg']}}}
    QPushButton#flat,QPushButton#nav{{background:transparent;border:1px solid transparent}}
    QPushButton#typeFilter{{background:transparent;border:1px solid transparent;border-radius:6px;padding:3px 0px;min-height:21px;max-height:29px;font-size:14px;color:{t['text']}}}
    QPushButton#typeFilter:hover,QPushButton#typeFilter:pressed{{background:{t['hover']};border-color:transparent}}
    QPushButton#typeFilter:focus{{border:1px solid {t['focus_border']}}}
    QPushButton#typeFilter::menu-indicator{{width:0px}}
    QPushButton#flat{{padding:5px 7px;color:{t['flat_fg']};font-size:14px}}
    QPushButton#flat:hover,QPushButton#nav:hover{{background:{t['nav_hover']}}}
    QPushButton#nav{{text-align:left;padding:0px;border-radius:8px;min-height:34px;max-height:34px}}
    QPushButton#nav:focus{{border:1px solid {t['focus_border']}}}
    QPushButton#filterToggle{{background:{t['toolbar']};color:{t['accent_text']};border-color:{t['toolbar']};padding:7px 13px}}
    QPushButton#filterToggle:hover,QPushButton#filterToggle:checked{{background:{t['accent_soft']};border-color:{t['border_strong']}}}
    QPushButton#chip{{background:{t['toolbar']};color:{t['accent_text']};border:none;border-radius:6px;padding:3px 8px;font-size:13px}}
    QPushButton#chip:hover{{background:{t['accent_soft']}}}
    QPushButton#chip:checked{{background:{t['accent']};color:white;font-weight:bold}}
    QPushButton#sectionTab{{background:transparent;border:none;border-radius:0;border-bottom:2px solid transparent;color:{t['muted']};padding:6px 8px;font-size:13px}}
    QPushButton#sectionTab:checked{{border-bottom-color:{t['accent']};color:{t['accent_text']};font-weight:bold}}
    QPushButton#sectionTab:hover{{background:{t['hover']}}}
    QTreeWidget{{border:1px solid {t['border']};border-radius:8px;background:{t['surface']}}}
    QTreeWidget::item{{height:32px}}
    QTabWidget::pane{{border:none;border-top:1px solid {t['border']};background:{t['surface']}}}
    QTabBar::tab{{background:transparent;color:{t['muted']};border-bottom:2px solid transparent;padding:9px 13px;margin-right:4px}}
    QTabBar::tab:selected{{border-bottom-color:{t['accent']};color:{t['accent_text']};font-weight:bold}}
    QTabBar::tab:hover:!selected{{background:{t['hover']};color:{t['ink']}}}
    QPushButton#segment{{border:none;border-radius:0;background:transparent;color:{t['muted']};padding:3px 10px;border-bottom:2px solid transparent}}
    QPushButton#segment:hover{{background:{t['hover']}}}
    QPushButton#segment:checked{{color:{t['accent_text']};font-weight:bold;border-bottom:2px solid {t['accent']}}}
    QPushButton#segment:focus,QPushButton#chip:focus{{background:{t['accent_soft']}}}
    QPushButton#primary::menu-indicator,QPushButton#flat::menu-indicator{{width:0px}}
    QPushButton#nav:checked{{background:{t['accent_soft']};color:{t['nav_active_fg']};font-weight:bold}}
    QPushButton#flat:checked{{background:{t['flat_active_bg']};color:{t['flat_active_fg']}}}
    QComboBox{{padding-right:22px;color:{t['text']};font-size:15px}}
    QComboBox::drop-down{{border:none;width:24px}}
    QComboBox QAbstractItemView{{background:{t['surface']};border:1px solid {t['input_border']};padding:4px;color:{t['text']};selection-background-color:{t['menu_selected']};selection-color:{t['menu_selected_fg']}}}
    QCheckBox,QRadioButton{{spacing:6px;background:transparent}}
    QScrollArea{{border:none;background:transparent}}
    QScrollBar:vertical{{width:10px;border:0;background:transparent}}
    QScrollBar::handle:vertical{{background:{t['scroll_handle']};border-radius:4px;min-height:36px;margin:1px}}
    QScrollBar::handle:vertical:hover{{background:{t['scroll_hover']}}}
    QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{{height:0}}
    QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical{{background:none}}
    QProgressBar{{border:none;background:{t['progress_bg']};max-height:5px;border-radius:2px}}
    QProgressBar::chunk{{background:{t['accent']};border-radius:2px}}
    QMenu{{border:1px solid {t['border']};border-radius:7px;padding:5px;background:{t['surface']}}}
    QMenu::item{{padding:8px 22px 8px 14px;color:{t['text']}}}
    QMenu::item:selected{{background:{t['menu_selected']};color:{t['menu_selected_fg']};border-radius:4px}}
    QMenu::separator{{height:1px;background:{t['border']};margin:4px 8px}}
    QTableWidget,QTableView,QListWidget{{border:1px solid {t['border']};border-radius:6px;background:{t['surface']};gridline-color:{t['table_grid']};alternate-background-color:{t['table_alt']};color:{t['text']}}}
    QTableView::indicator{{width:16px;height:16px;border-radius:4px;border:1.4px solid {t['border_strong']};background:{t['surface']}}}
    QTableView::indicator:checked{{border-color:{t['accent']};background:{t['accent']}}}
    QListWidget::item:selected{{background:{t['menu_selected']};color:{t['menu_selected_fg']}}}
    QTableView::item{{border:none;border-bottom:1px solid {t['table_grid']};padding:3px 7px}}
    QTableView::item:selected{{background:{t['menu_selected']};color:{t['ink']}}}
    QHeaderView::section{{background:{t['status']};color:{t['muted']};border:none;padding:9px;text-align:left;font-size:13px}}
    QSlider::groove:horizontal{{background:{t['groove_bg']};border:0;height:4px;border-radius:2px}}
    QSlider::handle:horizontal{{background:{t['accent']};width:14px;margin:-5px 0;border-radius:7px}}
    QSlider::sub-page:horizontal{{background:{t['accent']};border-radius:2px}}
    """)


def glyph_tile(glyph, size=36, *, danger=False):
    t = palette()
    tile = label()
    tile.setFixedSize(size, size)
    tile.setAlignment(Qt.AlignCenter)
    bg = t["danger_bg" if danger else "hover"]
    tile.setStyleSheet(f"background:{bg};border-radius:8px")
    tile.setPixmap(icon(glyph, t["danger" if danger else "accent_text"]).pixmap(size-16, size-16))
    return tile


def badge_colors(tone):
    t = palette()
    bg, fg = {"ok": ("success_bg", "success"), "warn": ("note_bg", "note_fg"),
              "danger": ("danger_bg", "danger"), "info": ("hover", "accent_text")}.get(tone, ("status", "muted"))
    return t[bg], t[fg]


class StatusBadge(QStyledItemDelegate):
    """Draw only visible table cells, retaining selection, focus and accessible text."""
    def __init__(self, table, tones):
        super().__init__(table)
        self.tones = tones

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text, opt.text = opt.text, ""
        opt.widget.style().drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        bg, fg = badge_colors(self.tones.get(text))
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setFont(font(12))
        rect = opt.rect.adjusted(6, 0, -5, 0)
        text = painter.fontMetrics().elidedText(text, Qt.ElideRight, max(0, rect.width()-16))
        rect.setWidth(painter.fontMetrics().horizontalAdvance(text)+16)
        rect.setHeight(26)
        rect.moveCenter(QPointF(rect.center().x(), opt.rect.center().y()).toPoint())
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(bg))
        painter.drawRoundedRect(rect, 6, 6)
        painter.setPen(QColor(fg))
        painter.drawText(rect, Qt.AlignCenter, text)
        painter.restore()


def badge(text, tone="neutral"):
    bg, fg = badge_colors(tone)
    widget = label("●  " + text)
    widget.setStyleSheet(f"color:{fg};background:{bg};padding:4px 9px;border-radius:6px;font-size:12px")
    widget.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    return widget


def transfer_tabs(dialog, active):
    row = layout(space=12)
    for key, title in (("lan", "扫码传图"), ("smb", "SMB 共享传图")):
        tab = button(title, role="sectionTab")
        if active == key:
            tab.setCheckable(True)
            tab.setChecked(True)
            tab.setAutoExclusive(True)
        else:
            tab.clicked.connect(lambda _=False, mode=key: dialog.switch_mode(mode))
        row.addWidget(tab)
    row.addStretch()
    return row


def metrics(captions):
    bar, row = panel("card", False, 16, (16, 12, 16, 12))
    values = []
    for caption, tone in captions:
        if values:
            divider = QFrame()
            divider.setFrameShape(QFrame.NoFrame)
            divider.setFixedWidth(1)
            divider.setStyleSheet(f"background:{palette()['border']}")
            row.addWidget(divider)
        col = layout(vertical=True, space=3)
        col.addWidget(label(caption, "muted"))
        value = label("—")
        value.setStyleSheet(f"color:{palette()[tone]};font-size:22px;font-weight:bold")
        col.addWidget(value)
        values.append(value)
        row.addLayout(col, 1)
    return bar, values


def table_style(table, height=44):
    table.setAlternatingRowColors(False)
    table.setShowGrid(False)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(height)
    table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    table.horizontalHeader().setHighlightSections(False)


def nav_separator():
    wrap=QWidget()
    wrap.setFixedHeight(17)
    lay=QVBoxLayout(wrap)
    lay.setContentsMargins(0,8,0,8)
    lay.setSpacing(0)
    lay.addWidget(line())
    return wrap


class _NavTitle(QLabel):
    def __init__(self, name):
        super().__init__(name)
        self.name = name

    def fit_title(self):
        self.setText(self.fontMetrics().elidedText(self.name, Qt.ElideRight, self.width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_title()


class NavRow(QPushButton):
    """Fixed-height sidebar row with aligned 17px icon, 15px label, and independent count/chevron column."""

    def __init__(self, text="", glyph="", fn=None, tip="", checkable=False):
        super().__init__("")
        self._raw_name = text
        self._glyph = glyph
        self._count = 0
        self._chevron = None
        self.setObjectName("nav")
        self.setCursor(Qt.PointingHandCursor)
        self.setAutoDefault(False)
        self.setCheckable(checkable)
        self.setFixedHeight(36)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        if fn:
            self.clicked.connect(lambda _=False: fn())
        row = QHBoxLayout(self)
        row.setContentsMargins(11, 0, 12, 0)
        row.setSpacing(10)
        self._icon_lbl = QLabel()
        self._icon_lbl.setFixedSize(17, 17)
        self._icon_lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        row.addWidget(self._icon_lbl)
        self._title_lbl = _NavTitle(text)
        self._title_lbl.setTextFormat(Qt.PlainText)
        self._title_lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._title_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row.addWidget(self._title_lbl, 1)
        self._badge_lbl = QLabel("")
        self._badge_lbl.setTextFormat(Qt.PlainText)
        self._badge_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._badge_lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._badge_lbl.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        row.addWidget(self._badge_lbl)
        self._chevron_lbl = QLabel()
        self._chevron_lbl.setFixedSize(13, 13)
        self._chevron_lbl.setAlignment(Qt.AlignCenter)
        self._chevron_lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._chevron_lbl.hide()
        row.addWidget(self._chevron_lbl)
        self.toggled.connect(lambda _=False: self.refresh_style())
        self.set_tooltip(tip or text)
        self.refresh_style()

    def set_tooltip(self, tip: str):
        self.setToolTip(tip)
        self.setAccessibleName(tip)

    def count_text(self) -> str:
        return self._badge_lbl.text()

    def set_count(self, n: int):
        self._count = int(n or 0)
        txt = f"{self._count:,}" if self._count > 0 else ""
        self._badge_lbl.setText(txt)
        self._badge_lbl.setVisible(bool(txt))
        self.layout().setSpacing(6 if len(txt) >= 7 else 10)
        full = f"{self._raw_name}（{self._count:,} 项）" if self._count > 0 else self._raw_name
        acc = f"{self._raw_name} {self._count:,}" if self._count > 0 else self._raw_name
        self.setToolTip(full)
        self.setAccessibleName(acc)
        self.refresh_style()

    def set_chevron(self, expanded: bool | None):
        self._chevron = expanded
        if expanded is None:
            self._chevron_lbl.hide()
        else:
            self._chevron_lbl.show()
            self._badge_lbl.hide()
            self._badge_lbl.setText("")
        self.refresh_style()

    def set_glyph(self, glyph: str):
        self._glyph = glyph
        self.refresh_style()

    def refresh_style(self):
        t = palette()
        checked = self.isChecked()
        fg = t["nav_active_fg"] if checked else t["ink"]
        icon_fg = t["nav_active_fg"] if checked else t["muted"]
        badge_fg = t["nav_active_fg"] if checked else t["muted"]
        if self._glyph:
            self._icon_lbl.setPixmap(icon(self._glyph, icon_fg).pixmap(17, 17))
        self._title_lbl.setFont(font(15, bold=checked))
        self._title_lbl.setStyleSheet(f"color:{fg};background:transparent;")
        self._title_lbl.fit_title()
        self._badge_lbl.setFont(font(13, bold=checked))
        self._badge_lbl.setStyleSheet(f"color:{badge_fg};background:transparent;")
        if self._chevron is not None:
            self._chevron_lbl.setPixmap(icon("down" if self._chevron else "right", t["muted"]).pixmap(13, 13))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.refresh_style()


class WelcomeArt(QWidget):
    """Small postcard illustration used only on the empty library screen."""
    def __init__(self):
        super().__init__()
        self.setFixedSize(330,184)

    def paintEvent(self,event):
        dark=palette()["dark"]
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
                p.setBrush(QColor(0,0,0,12) if dark else QColor(29,49,64,6))
                p.drawRoundedRect(QRectF(-90-k, -63-k,180+2*k,135+2*k),11,11)
            p.setBrush(QColor("#e8ecf2" if dark else "white"))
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
