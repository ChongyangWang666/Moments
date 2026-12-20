"""Persistent user preferences and a categorized Settings dialog."""
import json
import os
from pathlib import Path

from PySide6.QtCore import Qt, QRectF, QUrl, Signal
from PySide6.QtGui import QPainter, QColor, QPen, QDesktopServices
from PySide6.QtWidgets import (QDialog, QStackedWidget, QWidget, QGridLayout,
                               QCheckBox, QSlider, QScrollArea,
                               QSizePolicy)

from . import VERSION, style
from .style import layout, panel, button, label, icon, FilterBox

DEFAULTS = {
    "theme": "sky",
    "decode": "auto",
    "default_inspector": True,
    "volume": 55,
    "live_preload": True,
}


def normalize_settings(raw):
    data = dict(DEFAULTS)
    if not isinstance(raw, dict):
        return data
    if raw.get("theme") in style.THEMES:
        data["theme"] = raw["theme"]
    if raw.get("decode") in ("auto", "software"):
        data["decode"] = raw["decode"]
    if isinstance(raw.get("default_inspector"), bool):
        data["default_inspector"] = raw["default_inspector"]
    if isinstance(raw.get("live_preload"), bool):
        data["live_preload"] = raw["live_preload"]
    vol = raw.get("volume")
    if isinstance(vol, (int, float)) and not isinstance(vol, bool):
        data["volume"] = max(0, min(100, int(vol)))
    return data


def load_settings(folder):
    path = Path(folder) / "settings.json"
    try:
        return normalize_settings(json.loads(path.read_text(encoding="utf8")))
    except (OSError, ValueError, TypeError):
        return dict(DEFAULTS)


def save_settings(folder, data):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    clean = normalize_settings(data)
    target = folder / "settings.json"
    tmp = folder / "settings.json.tmp"
    tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf8")
    os.replace(tmp, target)
    return clean


class ToggleCheck(QCheckBox):
    """Crisp rounded checkbox that stays sharp across light and dark themes."""
    def __init__(self, text):
        super().__init__(text)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(26)

    def paintEvent(self, event):
        t = style.palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        box = QRectF(1, (self.height() - 17) / 2, 17, 17)
        if self.isChecked():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(t["accent"]))
            p.drawRoundedRect(box, 4.5, 4.5)
            icon("check", "#ffffff").paint(p, box.adjusted(2, 2, -2, -2).toRect())
        else:
            p.setPen(QPen(QColor(t["border_strong"]), 1.4))
            p.setBrush(QColor(t["surface"]))
            p.drawRoundedRect(box, 4.5, 4.5)
        p.setPen(QColor(t["text"]))
        p.setFont(self.font())
        text_rect = QRectF(27, 0, max(0, self.width() - 28), self.height())
        p.drawText(text_rect, Qt.AlignLeft | Qt.AlignVCenter, self.text())
        p.end()


class ThemeSwatch(QWidget):
    """Compact miniature window preview card for selecting a color theme."""
    clicked = Signal(str)

    def __init__(self, key, selected=False):
        super().__init__()
        self.key = key
        self.selected = selected
        self.hovered = False
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumSize(160, 118)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setToolTip(f"{style.THEMES[key]['name']} — {style.THEMES[key]['desc']}")
        self.setAccessibleName(style.THEMES[key]["name"])

    def set_selected(self, value):
        if self.selected != value:
            self.selected = value
            self.update()

    def enterEvent(self, event):
        self.hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.hovered = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self.key)
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        cur = style.palette()
        t = style.THEMES[self.key]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        outer = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        border = QColor(cur["accent"] if self.selected else cur["border_strong"] if self.hovered else cur["border"])
        p.setPen(QPen(border, 2.0 if self.selected else 1.0))
        p.setBrush(QColor(cur["surface"]))
        p.drawRoundedRect(outer, 10, 10)

        # Mini app window preview
        preview = QRectF(outer.left() + 8, outer.top() + 8, outer.width() - 16, 62)
        p.save()
        p.setPen(QPen(QColor(t["border"]), 1.0))
        p.setBrush(QColor(t["canvas"]))
        p.drawRoundedRect(preview, 6, 6)
        # Mini sidebar
        side_w = max(28, preview.width() * 0.27)
        side_rect = QRectF(preview.left() + 1, preview.top() + 1, side_w, preview.height() - 2)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(t["side"]))
        p.drawRoundedRect(side_rect, 5, 5)
        p.fillRect(QRectF(side_rect.right() - 5, side_rect.top(), 5, side_rect.height()), QColor(t["side"]))
        # Active nav bar in sidebar
        p.setBrush(QColor(t["accent_soft"]))
        p.drawRoundedRect(QRectF(side_rect.left() + 5, side_rect.top() + 12, side_w - 10, 8), 3, 3)
        p.setBrush(QColor(t["muted"]))
        p.setOpacity(0.42)
        for y in (26, 36, 46):
            p.drawRoundedRect(QRectF(side_rect.left() + 5, side_rect.top() + y, side_w - 14, 5), 2, 2)
        p.setOpacity(1.0)
        # Mini canvas header & photo tiles
        cx = side_rect.right() + 7
        cw = preview.right() - cx - 7
        p.setBrush(QColor(t["ink"]))
        p.drawRoundedRect(QRectF(cx, preview.top() + 9, min(38, cw * 0.45), 6), 2.5, 2.5)
        p.setBrush(QColor(t["accent"]))
        p.drawRoundedRect(QRectF(preview.right() - 27, preview.top() + 8, 20, 8), 3, 3)
        gap = 4
        tile_w = (cw - 2 * gap) / 3
        for idx, color in enumerate(("#6ca6c1", "#d9a97c", "#7ba68f")):
            tx = cx + idx * (tile_w + gap)
            p.setBrush(QColor(color))
            p.drawRoundedRect(QRectF(tx, preview.top() + 23, tile_w, 20), 3, 3)
            p.setBrush(QColor(t["placeholder_bg"]))
            p.drawRoundedRect(QRectF(tx, preview.top() + 47, tile_w, 10), 2.5, 2.5)
        p.restore()

        # Selection badge (placed beside the label so the mini window stays clear)
        if self.selected:
            badge = QRectF(outer.right() - 25, outer.bottom() - 32, 16, 16)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(cur["accent"]))
            p.drawEllipse(badge)
            icon("check", "#ffffff").paint(p, badge.adjusted(2, 2, -2, -2).toRect())

        # Name & short description
        p.setFont(style.font(13, True))
        p.setPen(QColor(cur["ink"]))
        p.drawText(QRectF(outer.left() + 10, outer.bottom() - 40, outer.width() - 20, 18),
                   Qt.AlignLeft | Qt.AlignVCenter, t["name"])
        p.setFont(style.font(11))
        p.setPen(QColor(cur["muted"]))
        p.drawText(QRectF(outer.left() + 10, outer.bottom() - 22, outer.width() - 20, 16),
                   Qt.AlignLeft | Qt.AlignVCenter, t["desc"])
        p.end()


class SettingsDialog(QDialog):
    changed = Signal(dict)

    def __init__(self, parent, folder, current, initial_decode="auto"):
        super().__init__(parent)
        self.folder = Path(folder)
        self.settings = normalize_settings(current)
        self.initial_decode = initial_decode
        self.setWindowTitle("设置")
        self.resize(740, 520)
        self.setMinimumSize(640, 440)
        self.swatches = {}
        self.nav_buttons = []

        root = layout(self, vertical=True, space=0)
        body = layout(space=0)
        root.addLayout(body, 1)

        # Left category rail
        side, rail = panel("side", True, 5, (12, 18, 12, 14))
        side.setFixedWidth(168)
        rail.addWidget(label("设置", "heading"))
        rail.addSpacing(8)
        categories = [
            ("appearance", "外观配色", "photo"),
            ("playback", "播放与浏览", "play"),
            ("about", "数据与关于", "info"),
        ]
        for idx, (key, title, glyph) in enumerate(categories):
            b = button("  " + title, lambda idx=idx: self.show_page(idx), glyph, "nav")
            b.setCheckable(True)
            rail.addWidget(b)
            self.nav_buttons.append((b, glyph))
        rail.addStretch()
        body.addWidget(side)

        # Right content stack
        self.pages = QStackedWidget()
        self.pages.addWidget(self._wrap(self._build_appearance()))
        self.pages.addWidget(self._wrap(self._build_playback()))
        self.pages.addWidget(self._wrap(self._build_about()))
        body.addWidget(self.pages, 1)

        # Footer
        footer, fbar = panel("settingsFooter", False, 8, (18, 11, 18, 11))
        self.hint = label("更改已自动保存", "tiny")
        fbar.addWidget(self.hint, 1)
        done = button("完成", self.accept, "check", "primary")
        done.setDefault(True)
        fbar.addWidget(done)
        root.addWidget(footer)

        self.show_page(0)
        self._update_hint()

    def _wrap(self, widget):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(widget)
        return scroll

    def _section_card(self, title, subtitle=""):
        card, box = panel("settingsCard", True, 8, (16, 14, 16, 14))
        box.addWidget(label(title, "heading"))
        if subtitle:
            box.addWidget(label(subtitle, "tiny", True))
        return card, box

    def _build_appearance(self):
        page = QWidget()
        col = layout(page, True, 14, (24, 22, 24, 20))
        col.addWidget(label("外观配色", "title"))
        col.addWidget(label("选择你喜欢的界面色调，切换后立即生效并自动保存。", "muted", True))
        grid_host = QWidget()
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 4, 0, 0)
        grid.setSpacing(12)
        for i, key in enumerate(style.THEME_ORDER):
            swatch = ThemeSwatch(key, selected=(key == self.settings["theme"]))
            swatch.clicked.connect(self.choose_theme)
            self.swatches[key] = swatch
            grid.addWidget(swatch, i // 3, i % 3)
        col.addWidget(grid_host)
        note = label("提示：浅色主题（晴空浅蓝、素纸米白、青岚薄荷、晨雾极简）在查看器中仍保留深色观影背景以衬托画面；深色主题会整体切换。", "tiny", True)
        col.addWidget(note)
        col.addStretch()
        return page

    def _build_playback(self):
        page = QWidget()
        col = layout(page, True, 14, (24, 22, 24, 20))
        col.addWidget(label("播放与浏览", "title"))

        # Video decoding card
        card, box = self._section_card(
            "视频解码方式",
            "如果播放视频时偶发声音正常但画面不动、花屏或闪黑，可切换为软件解码以提高稳定性。",
        )
        self.decode_box = FilterBox()
        self.decode_box.addItem("自动（硬件加速优先，推荐）", "auto")
        self.decode_box.addItem("软件解码（兼容模式）", "software")
        self.decode_box.setCurrentIndex(max(0, self.decode_box.findData(self.settings["decode"])))
        self.decode_box.currentIndexChanged.connect(self._on_decode_changed)
        box.addWidget(self.decode_box)
        self.restart_note = label("此选项需要重启程序后生效。", "note", True)
        box.addWidget(self.restart_note)
        col.addWidget(card)

        # Viewer behavior card
        card, box = self._section_card("查看器偏好", "下次打开照片或视频详情页时生效。")
        self.inspector_check = ToggleCheck("打开详情页时默认显示右侧信息栏")
        self.inspector_check.setChecked(self.settings["default_inspector"])
        self.inspector_check.toggled.connect(lambda v: self._update(default_inspector=v))
        box.addWidget(self.inspector_check)

        self.preload_check = ToggleCheck("浏览实况照片时自动预加载短片（减少播放前黑屏）")
        self.preload_check.setChecked(self.settings["live_preload"])
        self.preload_check.toggled.connect(lambda v: self._update(live_preload=v))
        box.addWidget(self.preload_check)

        vol_row = layout(space=10)
        vol_row.addWidget(label("默认音量", "muted"))
        self.volume_slider = QSlider(Qt.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(self.settings["volume"])
        self.volume_label = label(f"{self.settings['volume']}%", "tiny")
        self.volume_label.setFixedWidth(40)
        self.volume_slider.valueChanged.connect(self._on_volume_changed)
        vol_row.addWidget(self.volume_slider, 1)
        vol_row.addWidget(self.volume_label)
        box.addLayout(vol_row)
        col.addWidget(card)

        col.addStretch()
        return page

    def _build_about(self):
        page = QWidget()
        col = layout(page, True, 14, (24, 22, 24, 20))
        col.addWidget(label("数据与关于", "title"))

        card, box = self._section_card("图库数据目录", "数据库、缩略图、归档清单及本页设置均保存在此目录中。")
        row = layout(space=8)
        path_lbl = label(str(self.folder), "muted", True)
        row.addWidget(path_lbl, 1)
        open_btn = button("打开目录", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.folder))), "folder")
        row.addWidget(open_btn)
        box.addLayout(row)
        box.addWidget(label(f"配置文件：{self.folder / 'settings.json'}", "tiny", True))
        col.addWidget(card)

        card, box = self._section_card("常用快捷键")
        shortcuts = [
            ("Ctrl + ,", "打开设置"),
            ("Ctrl + F", "搜索文件名、标签或日期"),
            ("Ctrl + O", "添加照片文件夹"),
            ("F5", "刷新全部来源"),
            ("← / → / 滚轮", "查看器切换上一项 / 下一项"),
            ("Ctrl + 滚轮", "查看器缩放照片"),
            ("空格 / 长按", "播放实况或暂停/继续视频"),
            ("Delete", "弹出移入回收站确认框（Enter 确认，Esc 取消）"),
            ("F / F11 / Esc", "收藏 / 切换全屏 / 返回"),
        ]
        sgrid = QGridLayout()
        sgrid.setContentsMargins(0, 2, 0, 0)
        sgrid.setHorizontalSpacing(18)
        sgrid.setVerticalSpacing(6)
        for r, (k, desc) in enumerate(shortcuts):
            sgrid.addWidget(label(k, "accent"), r, 0)
            sgrid.addWidget(label(desc, "muted"), r, 1)
        sgrid.setColumnStretch(1, 1)
        box.addLayout(sgrid)
        col.addWidget(card)

        col.addWidget(label(f"我的图库  ·  本地便携版  {VERSION}", "tiny"))
        col.addStretch()
        return page

    def show_page(self, index):
        self.pages.setCurrentIndex(index)
        for i, (b, glyph) in enumerate(self.nav_buttons):
            active = i == index
            b.setChecked(active)
            b.setIcon(icon(glyph, style.palette()["nav_active_fg"] if active else style.MUTED))

    def _update_hint(self):
        needs_restart = self.settings["decode"] != self.initial_decode
        self.restart_note.setVisible(needs_restart)
        self.hint.setText("视频解码设置将在下次启动程序后生效" if needs_restart else "更改已自动保存")

    def _update(self, **changes):
        self.settings.update(changes)
        self.settings = save_settings(self.folder, self.settings)
        self._update_hint()
        self.changed.emit(dict(self.settings))

    def _on_decode_changed(self):
        self._update(decode=self.decode_box.currentData())

    def _on_volume_changed(self, value):
        self.volume_label.setText(f"{value}%")
        self._update(volume=value)

    def choose_theme(self, key):
        if key not in style.THEMES:
            return
        self._update(theme=key)
        self.refresh_theme()

    def refresh_theme(self):
        for k, swatch in self.swatches.items():
            swatch.set_selected(k == self.settings["theme"])
            swatch.update()
        self.show_page(self.pages.currentIndex())
        style.refresh_icons(self)
