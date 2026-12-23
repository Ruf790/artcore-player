"""2.0: the Settings window — sections in a tree, a search, profiles, a file with the settings, Apply.
Everything is edited in a draft; OK / Apply copies it to the settings in use. The sound is heard at once."""
from __future__ import annotations

import copy
import os

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFontComboBox, QFormLayout,
                               QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
                               QMenu, QMessageBox, QPushButton, QScrollArea, QSlider, QStackedWidget, QTableWidget,
                               QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from . import APP_TITLE, VERSION, audio, config, keys, style, winint
from .dialogs import (CHANNELS, CODEPAGES, DEINT, QUALITIES, SUB_COLORS, TONEMAP, AboutDialog, EqualizerPanel, _check,
                      _combo, _hint)
from .i18n import t

SIZES = (0.6, 0.7, 0.8, 0.9, 1.0, 1.15, 1.3, 1.5)
# section → (icon, pages); the first page opens with the section
TREE = (
    ("tab_play", "fa6s.play", ("p_seek", "p_marks")),
    ("tab_video", "fa6s.film", ("p_quality", "p_sharp", "p_shots")),
    ("tab_audio", "fa6s.volume-high", ("p_speakers", "p_eq", "p_clean")),
    ("tab_subs", "fa6s.closed-captioning", ("p_look", "p_second", "p_phrases")),
    ("p_keys", "fa6s.keyboard", ()),
    ("tab_ui", "fa6s.display", ()),
    ("tab_system", "fa6s.gear", ()),
)
LIVE = ("levels", "upmix", "upmix_center", "upmix_surround", "bass", "bass_freq", "bass_cut", "denoise", "clarity",
        "crossfeed", "eq", "audio_mode", "audio_delay", "sharpen", "upscale")


class KeyCell(QPushButton):
    """A key of a command: a click, then the new key (or a side button / the wheel of the mouse)."""
    picked = Signal(str)

    def __init__(self, text: str):
        super().__init__(text)
        self.waiting = False
        self.key = ""
        self.setObjectName("keyCell")
        self.setFocusPolicy(Qt.StrongFocus)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.clicked.connect(self._ask)

    def show_key(self, key: str):
        self.key, self.waiting = key, False
        self.setText(keys.pretty(key))
        self.setProperty("waiting", False)
        self.style().polish(self)

    def _ask(self):
        self.waiting = True
        self.setText(t("key_press"))
        self.setProperty("waiting", True)
        self.style().polish(self)
        self.setFocus()

    def _take(self, key: str):
        self.waiting = False
        self.picked.emit(key)

    def _menu(self, pos):
        m = QMenu(self)
        for k in keys.MOUSE:
            m.addAction(keys.pretty(k), lambda k=k: self._take(k))
        m.addSeparator()
        m.addAction(style.icon("fa6s.xmark"), t("key_none"), lambda: self._take(""))
        m.exec(self.mapToGlobal(pos))

    def event(self, e):
        if self.waiting and e.type() in (e.Type.ShortcutOverride, e.Type.KeyPress):
            e.accept()
            if e.type() == e.Type.KeyPress:
                from .window import latin_key
                if e.key() == Qt.Key_Escape:
                    self.show_key(self.key)
                else:
                    k = keys.key_text(latin_key(e), e.modifiers())
                    if k and k not in keys.FIXED:
                        self._take(k)
            return True
        return super().event(e)

    def mousePressEvent(self, e):
        name = {Qt.MiddleButton: "Middle", Qt.BackButton: "Back", Qt.ForwardButton: "Forward"}.get(e.button())
        if self.waiting and name:
            self._take(keys.mods_text(e.modifiers()) + name)
        else:
            super().mousePressEvent(e)

    def wheelEvent(self, e):
        d = e.angleDelta().y() or e.angleDelta().x()
        if self.waiting and d:
            self._take(keys.mods_text(e.modifiers()) + ("WheelUp" if d > 0 else "WheelDown"))
        else:
            e.ignore()

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        if self.waiting and e.reason() != Qt.PopupFocusReason:
            self.show_key(self.key)


class SubPreview(QLabel):
    """Both subtitles as they will look, over a small «film»."""
    def __init__(self, dlg):
        super().__init__()
        self.dlg = dlg
        self.setFixedHeight(190)

    def paintEvent(self, _):
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
        c = self.dlg.draft
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        box = QPainterPath()
        box.addRoundedRect(QRectF(self.rect()), 10, 10)
        g = QLinearGradient(0, 0, 0, self.height())
        for at, col in ((0, "#2c4a73"), (0.55, "#8a6a66"), (1, "#1b2236")):
            g.setColorAt(at, QColor(col))
        p.fillPath(box, g)

        def draw(text, scale, color, y, border, bold):
            f = QFont(c.get("sub_font") or "Arial")
            f.setPixelSize(max(8, int(24 * scale)))
            f.setBold(bool(bold))
            path = QPainterPath()
            path.addText(0, 0, f, text)
            path.translate((self.width() - path.boundingRect().width()) / 2 - path.boundingRect().x(), y)
            p.setPen(QPen(QColor("#000000"), border, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            p.fillPath(path, QColor(color))
        border = {"thin": 1.5, "normal": 3.5, "thick": 5.5}.get(c.get("sub_border"), 3.5)
        main, second = float(c.get("sub_scale", 1)), float(c.get("sub2_scale", 0.8))
        under = c.get("sub2") and c.get("sub2_pos") == "bottom"
        bottom = self.height() - 20
        draw(t("sub_sample1"), main, c.get("sub_color", "#FFFFFF"), bottom - (30 * second if under else 0), border, c.get("sub_bold"))
        if c.get("sub2"):
            draw(t("sub_sample2"), second, c.get("sub2_color", "#FFE94D"), bottom if under else 16 + 20 * second, border,
                 c.get("sub_bold"))


class SettingsDialog(QDialog):
    applied = Signal()                    # Apply / OK: self.cfg holds the new settings
    preview = Signal(object)              # the draft while the sound / sharpness is being moved; None = as it was

    def __init__(self, cfg: dict, parent=None, devices: list | None = None, page: str = ""):
        super().__init__(parent)
        self.cfg = cfg
        self.draft = copy.deepcopy(cfg)
        self.devices = devices or []
        self.lang_changed = self.renderer_changed = False
        self._loading = False
        self._loaders: list = []                              # (keys, function): the draft → the widgets
        self._page_keys: dict[str, list[str]] = {}
        self._words: list[tuple[str, str, QWidget]] = []     # what the search looks through: text, page, widget
        self._now = ""                                        # the page being built
        self._live = QTimer(self)
        self._live.setSingleShot(True)
        self._live.setInterval(120)
        self._live.timeout.connect(lambda: self.preview.emit(self.draft))
        self.setWindowTitle(t("settings") + " — " + APP_TITLE)
        self.setStyleSheet(QSS)
        area = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        self.setMinimumSize(min(900, area.width() - 40), min(560, area.height() - 60))
        self.resize(min(1090, area.width() - 40), min(790, area.height() - 60))

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(12)
        mid = QHBoxLayout()
        mid.setSpacing(16)
        mid.addWidget(self._left())
        right = QVBoxLayout()
        right.setSpacing(8)
        self.title = QLabel()
        self.title.setStyleSheet("font-size: 14pt; font-weight: 700;")
        right.addWidget(self.title)
        self.pages = QStackedWidget()
        right.addWidget(self.pages, 1)
        mid.addLayout(right, 1)
        lay.addLayout(mid, 1)
        lay.addLayout(self._bottom())

        self._index: dict[str, int] = {}
        for sec, _icon, pages in TREE:
            for name in pages or (sec,):
                self._now = name
                self._page_keys[name] = []
                w = getattr(self, "_page_" + name)()
                sc = QScrollArea()
                sc.setWidgetResizable(True)
                sc.setFrameShape(QFrame.NoFrame)
                sc.setWidget(w)
                self._index[name] = self.pages.addWidget(sc)
        self._load()
        self.go(page or "p_seek")

    # ── the frame ─────────────────────────────────────────────
    def _left(self) -> QWidget:
        w = QWidget()
        w.setFixedWidth(262)
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(2)
        self.profile = QComboBox()
        self.profile.activated.connect(self._pick_profile)
        row.addWidget(self.profile, 1)
        for icon, tip, fill in (("fa6s.plus", t("pr_add"), self._fill_add), ("fa6s.ellipsis", t("pr_more"), self._fill_more)):
            b = QToolButton()
            b.setObjectName("ctl")
            b.setIcon(style.icon(icon))
            b.setToolTip(tip)
            b.setPopupMode(QToolButton.InstantPopup)
            m = QMenu(b)
            m.aboutToShow.connect(lambda m=m, fill=fill: (m.clear(), fill(m)))
            b.setMenu(m)
            row.addWidget(b)
        v.addLayout(row)
        self.search = QLineEdit()
        self.search.setPlaceholderText(t("set_search"))
        self.search.setClearButtonEnabled(True)
        self.search.addAction(style.icon("fa6s.magnifying-glass", style.MUTED), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(self._find)
        v.addWidget(self.search)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(14)
        pal = self.tree.palette()                  # the style sheet paints the row; the strip before it stays empty
        for g in (pal.ColorGroup.Active, pal.ColorGroup.Inactive):
            pal.setColor(g, pal.ColorRole.Highlight, Qt.transparent)
        self.tree.setPalette(pal)
        self.tree.setRootIsDecorated(False)
        self.tree.setItemsExpandable(False)
        self.tree.setIconSize(QSize(15, 15))
        self.items: dict[str, QTreeWidgetItem] = {}
        for sec, icon, pages in TREE:
            top = QTreeWidgetItem(self.tree, [t(sec)])
            top.setIcon(0, style.icon(icon, style.ACCENT_LIGHT))
            top.setData(0, Qt.UserRole, pages[0] if pages else sec)
            if not pages:
                self.items[sec] = top
            for p in pages:
                it = QTreeWidgetItem(top, [t(p)])
                it.setData(0, Qt.UserRole, p)
                self.items[p] = it
            top.setExpanded(True)
        self.tree.currentItemChanged.connect(lambda it, _old: it and self._show(it.data(0, Qt.UserRole)))
        v.addWidget(self.tree, 1)
        return w

    def _bottom(self) -> QHBoxLayout:
        row = QHBoxLayout()
        for text, slot in ((t("set_reset_page"), self.reset_page), (t("set_export"), self._export), (t("set_import"), self._import)):
            b = QPushButton(text)
            b.setAutoDefault(False)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch()
        for text, slot in ((t("cancel"), self.reject), (t("set_apply"), self.apply), ("OK", self.accept)):
            b = QPushButton(text)
            b.setAutoDefault(False)
            b.clicked.connect(slot)
            row.addWidget(b)
        b.setObjectName("primary")
        return row

    def go(self, page: str):
        if page in self.items:
            self.tree.setCurrentItem(self.items[page])

    def page(self) -> str:
        return next(p for p, i in self._index.items() if i == self.pages.currentIndex())

    def _show(self, page: str):
        self.pages.setCurrentIndex(self._index[page])
        sec = next(s for s, _i, pages in TREE if page == s or page in pages)
        self.title.setText(t(sec) if sec == page else f"{t(sec)}  ·  {t(page)}")

    def _find(self, text: str):
        """The tree keeps the pages where the words are; the settings found light up."""
        words = text.lower().replace("ё", "е").split()
        hits: set[str] = set()
        for body, page, w in self._words:
            on = bool(words) and all(x in body for x in words)
            if on:
                hits.add(page)
            if bool(w.property("found")) != on:
                w.setProperty("found", on)
                w.style().unpolish(w)
                w.style().polish(w)
        first = None
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            kids = [top.child(j) for j in range(top.childCount())]
            for it in kids:
                it.setHidden(bool(words) and it.data(0, Qt.UserRole) not in hits)
            shown = [it for it in kids if not it.isHidden()] or ([top] if top.data(0, Qt.UserRole) in hits and not kids else [])
            top.setHidden(bool(words) and not shown)
            if words and shown and first is None:
                first = shown[0]
        if first is not None and self.page() not in hits:
            self.tree.setCurrentItem(first)

    # ── widgets bound to the draft ────────────────────────────
    def _changed(self, key: str, value):
        if self._loading:
            return
        if self.draft.get(key) != value:
            self.draft[key] = value
            if key in LIVE:
                self._live.start()
            if getattr(self, "sample", None) is not None:
                for s in self.sample:
                    s.update()

    def _bind(self, key, load, *watch):
        self._page_keys[self._now].append(key)
        self._loaders.append(load)
        for w in watch:
            self._words.append((self._text_of(w), self._now, w))

    @staticmethod
    def _text_of(w) -> str:
        text = w.text() if hasattr(w, "text") else w.title() if isinstance(w, QGroupBox) else ""
        return (text + " " + (w.toolTip() or "")).lower().replace("ё", "е")

    def _label(self, text: str, tip: str = "") -> QLabel:
        lab = QLabel(text)
        lab.setToolTip(tip)
        return lab

    def check(self, form, key: str, text: str, tip: str = "") -> QCheckBox:
        cb = _check(text, False)
        cb.setToolTip(tip)
        cb.toggled.connect(lambda on: self._changed(key, on))
        self._bind(key, lambda: cb.setChecked(bool(self.draft.get(key))), cb)
        form.addRow(cb)
        return cb

    def combo(self, form, key: str, text: str, items, tip: str = "", near: bool = False) -> QComboBox:
        cb = _combo(items, None)
        cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        cb.setMinimumContentsLength(8)

        def load():
            v = self.draft.get(key)
            if near:
                i = min(range(cb.count()), key=lambda n: abs(float(cb.itemData(n)) - float(v)))
            else:
                i = cb.findData(v)
                if i < 0 and v is not None:
                    cb.addItem(str(v), v)
                    i = cb.count() - 1
            cb.setCurrentIndex(i)
        cb.currentIndexChanged.connect(lambda _i: self._changed(key, cb.currentData()))
        lab = self._label(text, tip)
        self._bind(key, load, lab)
        if form is not None:
            form.addRow(lab, cb)
        cb.setProperty("label", text)
        return cb

    def line(self, form, key: str, text: str, hint: str = "") -> QLineEdit:
        ed = QLineEdit()
        ed.setPlaceholderText(hint)
        ed.textEdited.connect(lambda s: self._changed(key, s.strip()))
        lab = self._label(text)
        self._bind(key, lambda: ed.setText(str(self.draft.get(key, ""))), lab)
        if form is not None:
            form.addRow(lab, ed)
        return ed

    def slider(self, form, key: str, text: str, lo: int, hi: int, fmt, step: int = 5, part: str = "", tip: str = "") -> QSlider:
        """part: a value inside a dict (the levels of the speakers)."""
        sl = QSlider(Qt.Horizontal)
        sl.setRange(lo, hi)
        sl.setSingleStep(step)
        sl.setPageStep(step * 2)
        sl.setFocusPolicy(Qt.StrongFocus)
        sl.wheelEvent = lambda e: e.ignore()                  # the wheel scrolls the page
        val = QLabel()
        val.setFixedWidth(62)
        val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        base = config.DEFAULTS[key][part] if part else config.DEFAULTS[key]
        back = QToolButton()
        back.setObjectName("ctl")
        back.setIcon(style.icon("fa6s.rotate-left", style.MUTED))
        back.setIconSize(QSize(11, 11))
        back.setToolTip(t("set_back", fmt(base)))
        back.clicked.connect(lambda: sl.setValue(int(base)))

        def load():
            v = self.draft.get(key)
            sl.setValue(int((v or {}).get(part, base) if part else v))
            moved(sl.value())

        def moved(v: int):
            val.setText(fmt(v))
            back.setEnabled(v != base)
            if part:
                self._changed(key, {**(self.draft.get(key) or {}), part: v})
            else:
                self._changed(key, v)
        sl.valueChanged.connect(moved)
        lab = self._label(text, tip)
        self._bind(key, load, lab)
        row = QHBoxLayout()
        row.setSpacing(6)
        for w, s in ((sl, 1), (val, 0), (back, 0)):
            row.addWidget(w, s)
        form.addRow(lab, row)
        return sl

    @staticmethod
    def _group(text: str) -> tuple[QGroupBox, QFormLayout]:
        g = QGroupBox(text)
        f = QFormLayout(g)
        f.setHorizontalSpacing(14)
        f.setVerticalSpacing(9)
        f.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        f.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        return g, f

    @staticmethod
    def _column(*parts) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 4, 6, 4)
        v.setSpacing(10)
        for p in parts:
            v.addWidget(p)
        v.addStretch(1)
        return w

    # ── playback ──────────────────────────────────────────────
    def _page_p_seek(self) -> QWidget:
        a, f = self._group(t("g_start"))
        self.check(f, "resume", t("set_resume"))
        self.check(f, "start_fullscreen", t("set_start_full"))
        self.check(f, "pause_minimized", t("set_pause_min"))
        self.line(f, "alang", t("set_alang"), "rus,eng")
        b, f = self._group(t("g_next"))
        self.check(f, "autoplay_next", t("set_autonext"))
        self.check(f, "keep_speed", t("set_keep_speed"))
        self.combo(f, "repeat", t("set_repeat"), (("off", t("rep_off")), ("file", t("rep_file")), ("list", t("rep_list"))))
        c, f = self._group(t("g_seek"))
        self.combo(f, "seek_step", t("set_seek_step"), [(v, t("sec_n", v)) for v in (3, 5, 10, 15, 30)], near=True)
        return self._column(a, b, c)

    def _page_p_marks(self) -> QWidget:
        a, f = self._group(t("bookmarks"))
        self.check(f, "bookmark_marks", t("set_bm_marks"))
        self.check(f, "bookmark_ask", t("set_bm_ask"))
        f.addRow(_hint(t("set_bm_hint", keys.shown(self.cfg, "bookmark") or "—", keys.shown(self.cfg, "bookmarks") or "—")))
        row = QHBoxLayout()
        self.bm_clear = QPushButton(style.icon("fa6s.eraser"), "  " + t("set_bm_clear"))
        self.bm_clear.setAutoDefault(False)
        self.bm_clear.clicked.connect(self._clear_marks)
        row.addWidget(self.bm_clear)
        row.addStretch()
        f.addRow(row)
        return self._column(a)

    def _clear_marks(self):
        n = sum(len(v) for v in (self.cfg.get("bookmarks") or {}).values())
        if n and QMessageBox.question(self, t("bookmarks"), t("set_bm_clear_q", n)) == QMessageBox.Yes:
            self.cfg["bookmarks"] = {}
            self.draft["bookmarks"] = {}
            config.save(self.cfg)
            self.applied.emit()

    # ── video ─────────────────────────────────────────────────
    def _page_p_quality(self) -> QWidget:
        a, f = self._group(t("g_decode"))
        self.check(f, "hwdec", t("set_hwdec"))
        f.addRow(_hint(t("set_hwdec_hint")))
        self.combo(f, "renderer", t("set_renderer"), [("auto", t("rend_auto")), ("gpu", t("rend_gpu"))])
        f.addRow(_hint(t("set_renderer_hint")))
        b, f = self._group(t("g_picture"))
        self.combo(f, "quality", t("set_quality"), [(q, t("q_" + q)) for q in QUALITIES])
        self.combo(f, "deinterlace", t("set_deint"), [(d, t("deint_" + d)) for d in DEINT])
        self.combo(f, "tone_mapping", t("set_tonemap"), [(v, t(k)) for v, k in TONEMAP])
        self.check(f, "deband", t("set_deband"))
        self.check(f, "smooth", t("smooth"))
        return self._column(a, b)

    def _page_p_sharp(self) -> QWidget:
        a, f = self._group(t("g_upscale"))
        self.combo(f, "upscale", t("set_upscale"), [(v, t("up_" + v)) for v in ("off", "light", "strong")])
        f.addRow(_hint(t("set_upscale_hint")))
        b, f = self._group(t("g_sharpen"))
        self.slider(f, "sharpen", t("set_sharpen"), 0, 100, lambda v: f"{v} %")
        f.addRow(_hint(t("set_sharpen_hint")))
        return self._column(a, b)

    def _page_p_shots(self) -> QWidget:
        a, f = self._group(t("p_shots"))
        row = QHBoxLayout()
        self.shots = self.line(None, "screenshot_dir", t("set_shots"), winint.pictures_dir() + "\\ArtCore Player")
        b = QPushButton("…")
        b.setFixedWidth(42)
        b.setAutoDefault(False)
        b.clicked.connect(self._pick_shots)
        row.addWidget(self.shots)
        row.addWidget(b)
        f.addRow(self._words[-1][2], row)
        self.combo(f, "screenshot_format", t("set_shot_fmt"), (("png", "PNG"), ("jpg", "JPEG"), ("webp", "WebP")))
        self.check(f, "screenshot_subs", t("set_shot_subs"))
        return self._column(a)

    def _pick_shots(self):
        d = QFileDialog.getExistingDirectory(self, t("set_shots"), self.shots.text())
        if d:
            self.shots.setText(os.path.normpath(d))
            self._changed("screenshot_dir", os.path.normpath(d))

    # ── sound ─────────────────────────────────────────────────
    def _page_p_speakers(self) -> QWidget:
        w = QWidget()
        g = QGridLayout(w)
        g.setContentsMargins(0, 4, 6, 4)
        g.setSpacing(10)
        a, f = self._group(t("g_output"))
        devs = [("auto", t("adevice_auto"))] + [(str(d["name"]), str(d.get("description") or d["name"]))
                                               for d in self.devices if d.get("name") and d["name"] != "auto"]
        self.combo(f, "audio_device", t("set_adevice"), devs)
        self.combo(f, "audio_channels", t("set_channels"), [(v, t(k)) for v, k in CHANNELS])
        row = QHBoxLayout()
        row.setSpacing(12)
        rate = self.combo(None, "audio_rate", t("set_rate"), [(0, t("as_file"))] + [(r, f"{r / 1000:g} kHz") for r in
                                                                                  (44100, 48000, 96000, 192000)])
        rate_label = self._words[-1][2]
        bits = self.combo(None, "audio_bits", t("set_bits"), (("auto", t("auto")), ("s16", "16 bit"), ("s32", "24 / 32 bit"),
                                                            ("float", "32 bit float")))
        row.addWidget(rate, 1)
        row.addWidget(self._words[-1][2])
        row.addWidget(bits, 1)
        f.addRow(rate_label, row)
        row = QHBoxLayout()
        row.setSpacing(16)
        self.spdif: dict[str, QCheckBox] = {}
        for codec, name in audio.SPDIF:
            cb = _check(name, False)
            cb.toggled.connect(lambda _on: self._changed("spdif", [c for c, b in self.spdif.items() if b.isChecked()]))
            self.spdif[codec] = cb
            row.addWidget(cb)
        row.addStretch()
        lab = self._label(t("set_spdif"), "S/PDIF HDMI bitstream passthrough")

        def load():
            on = self.draft.get("spdif") or []
            for c, b in self.spdif.items():
                b.setChecked(c in on)
        self._bind("spdif", load, lab)
        f.addRow(lab, row)
        f.addRow(_hint(t("set_spdif_hint")))
        self.check(f, "audio_exclusive", t("set_exclusive"))
        g.addWidget(a, 0, 0, 1, 2)

        def pct(v):
            return f"{v} %"
        a, f = self._group(t("g_levels"))
        for part in audio.LEVELS:
            self.slider(f, "levels", t("lv_" + part), 0, 200, pct, part=part)
        g.addWidget(a, 1, 0)
        a, f = self._group(t("g_upmix"))
        self.check(f, "upmix", t("set_upmix"), "5.1 upmix")
        self.slider(f, "upmix_center", t("lv_center"), 0, 200, pct)
        self.slider(f, "upmix_surround", t("lv_surround"), 0, 200, pct)
        f.addRow(_hint(t("set_upmix_hint")))
        g.addWidget(a, 1, 1)
        a, f = self._group(t("g_bass"))
        self.check(f, "bass", t("set_bass"), "LFE")
        self.slider(f, "bass_freq", t("set_bass_freq"), 40, 200, lambda v: t("hz_n", v), 10)
        self.check(f, "bass_cut", t("set_bass_cut"))
        g.addWidget(a, 2, 0)
        a, f = self._group(t("g_shift"))
        self.slider(f, "audio_delay", t("set_adelay"), -1000, 1000, lambda v: t("ms_n", f"{v:+d}" if v else "0"), 10)
        self.combo(f, "volume_max", t("set_vol_max2"), [(v, f"{v} %") for v in (100, 130, 150, 200)], near=True)
        self.combo(f, "vol_step", t("set_vol_step"), [(v, f"{v} %") for v in (1, 2, 5, 10)], near=True)
        g.addWidget(a, 2, 1)
        g.setRowStretch(3, 1)
        g.setColumnStretch(0, 1)
        g.setColumnStretch(1, 1)
        return w

    def _page_p_eq(self) -> QWidget:
        a = QGroupBox(t("equalizer"))
        v = QVBoxLayout(a)
        self.eq = EqualizerPanel(self.draft)
        self.eq.changed.connect(lambda: None if self._loading else self._live.start())
        v.addWidget(self.eq)
        self._bind("eq", lambda: self.eq.load(self.draft), a)
        self._page_keys[self._now].append("eq_preset")
        return self._column(a)

    def _page_p_clean(self) -> QWidget:
        a, f = self._group(t("g_loud"))
        self.combo(f, "audio_mode", t("set_mode"), [(m, t("am_" + m)) for m in audio.MODES],
                   " ".join(t(f"am_{m}_tip") for m in audio.MODES if m != "off"))
        for m in audio.MODES[1:]:
            f.addRow(_hint(f"{t('am_' + m)}: {t(f'am_{m}_tip')}"))
        b, f = self._group(t("g_clean"))
        self.combo(f, "denoise", t("set_denoise"), [(v, t("dn_" + v)) for v in ("off", "light", "strong")])
        f.addRow(_hint(t("set_denoise_hint")))
        self.check(f, "clarity", t("set_clarity"))
        c, f = self._group(t("g_other"))
        self.check(f, "crossfeed", t("set_crossfeed"))
        self.check(f, "pitch", t("set_pitch"))
        return self._column(a, b, c)

    # ── subtitles ─────────────────────────────────────────────
    def _colors(self, box: QComboBox):
        for i, (v, _k) in enumerate(SUB_COLORS):
            box.setItemIcon(i, style.icon("fa6s.square", v))

    def _page_p_look(self) -> QWidget:
        p = SubPreview(self)
        self.sample = [p]
        a, f = self._group(t("p_look"))
        font = QFontComboBox()
        font.setEditable(False)
        font.insertItem(0, t("sub_font_def"))
        font.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        font.setMinimumContentsLength(8)

        def load():
            name = self.draft.get("sub_font")
            if name:
                font.setCurrentFont(QFont(name))
            else:
                font.setCurrentIndex(0)
        font.currentIndexChanged.connect(lambda i: self._changed("sub_font", "" if i == 0 else font.itemText(i)))
        lab = self._label(t("set_sub_font"))
        self._bind("sub_font", load, lab)
        f.addRow(lab, font)
        self.combo(f, "sub_scale", t("set_sub_size"), [(v, f"{round(v * 100)} %") for v in SIZES], near=True)
        self._colors(self.combo(f, "sub_color", t("set_sub_color"), [(v, t(k)) for v, k in SUB_COLORS]))
        self.combo(f, "sub_border", t("set_sub_border"), (("thin", t("col_none")), ("normal", t("col_black")),
                                                         ("thick", t("col_thick"))))
        self.check(f, "sub_bold", t("set_sub_bold"))
        self.check(f, "sub_force_style", t("set_sub_force"))
        b, f = self._group(t("g_which"))
        self.line(f, "slang", t("set_slang"), t("set_slang_ph"))
        self.combo(f, "sub_auto", t("set_sub_auto"), [(v, t("sa_" + v)) for v in ("fuzzy", "exact", "no")])
        self.combo(f, "sub_codepage", t("set_codepage"), [(cp, name or t("cp_auto")) for cp, name in CODEPAGES])
        return self._column(p, a, b)

    def _page_p_second(self) -> QWidget:
        p = SubPreview(self)
        self.sample.append(p)
        a, f = self._group(t("p_second"))
        self.check(f, "sub2", t("set_sub2"))
        self.line(f, "sub2_langs", t("set_sub2_langs"), "eng,en")
        self.combo(f, "sub2_pos", t("set_sub2_pos"), (("top", t("pos_top")), ("bottom", t("pos_bottom"))))
        self.combo(f, "sub2_scale", t("set_sub_size"), [(v, f"{round(v * 100)} %") for v in SIZES], near=True)
        self._colors(self.combo(f, "sub2_color", t("set_sub_color"), [(v, t(k)) for v, k in SUB_COLORS]))
        self.check(f, "sub2_pause", t("set_sub2_pause"))
        f.addRow(_hint(t("set_sub2_hint")))
        return self._column(p, a)

    def _page_p_phrases(self) -> QWidget:
        a, f = self._group(t("p_phrases"))
        self.combo(f, "phrase_lead", t("set_ph_lead"), [(v, t("sec_n", f"{v:g}")) for v in (0.0, 0.2, 0.5, 1.0)], near=True)
        self.check(f, "phrase_pause", t("set_ph_pause"))
        f.addRow(_hint(t("set_ph_hint", *(keys.shown(self.cfg, k) or "—" for k in
                                         ("phrase_next", "phrase_prev", "phrase_repeat", "phrases")))))
        return self._column(a)

    # ── keys ──────────────────────────────────────────────────
    def _page_p_keys(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 4, 6, 4)
        v.setSpacing(8)
        rows = sum(len(items) + 1 for _g, items in keys.GROUPS)
        tb = self.key_table = QTableWidget(rows, 3)
        tb.setHorizontalHeaderLabels([t("key_action"), t("key_first"), t("key_second")])
        tb.verticalHeader().hide()
        tb.verticalHeader().setDefaultSectionSize(34)
        tb.setSelectionMode(QTableWidget.NoSelection)
        tb.setEditTriggers(QTableWidget.NoEditTriggers)
        tb.setFocusPolicy(Qt.NoFocus)
        tb.setShowGrid(False)
        hh = tb.horizontalHeader()
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in (1, 2):
            hh.setSectionResizeMode(c, QHeaderView.Fixed)
            tb.setColumnWidth(c, 168)
        self.cells: dict[tuple[str, int], KeyCell] = {}
        r = 0
        for group, items in keys.GROUPS:
            lab = QLabel(t(group))
            lab.setStyleSheet(f"color: {style.ACCENT_LIGHT}; font-weight: 600; padding-left: 8px;")
            tb.setCellWidget(r, 0, lab)
            tb.setSpan(r, 0, 1, 3)
            r += 1
            for action, text, _keys in items:
                lab = QLabel(t(text))
                lab.setStyleSheet("padding-left: 8px;")
                tb.setCellWidget(r, 0, lab)
                self._words.append((self._text_of(lab), "p_keys", lab))
                for slot in (0, 1):
                    cell = KeyCell("")
                    cell.setAutoDefault(False)
                    cell.picked.connect(lambda k, a=action, s=slot: self._assign(a, s, k))
                    self.cells[action, slot] = cell
                    tb.setCellWidget(r, slot + 1, cell)
                r += 1
        self._page_keys["p_keys"].append("keys")
        self._loaders.append(self._load_keys)
        v.addWidget(tb, 1)
        self.key_note = _hint("")
        v.addWidget(self.key_note)
        return w

    def _load_keys(self):
        for (a, slot), cell in self.cells.items():
            cell.show_key(keys.of(self.draft, a)[slot])
        self.key_note.setText(t("key_hint"))

    def _assign(self, action: str, slot: int, key: str):
        lost = keys.assign(self.draft, action, slot, key)
        self._load_keys()
        if lost:
            self.key_note.setText(t("key_taken", keys.pretty(key), t(keys.ACTIONS[lost][0])))

    # ── interface, system ─────────────────────────────────────
    def _page_tab_ui(self) -> QWidget:
        a, f = self._group(t("tab_ui"))
        self.combo(f, "language", t("set_lang"), (("ru", "Русский"), ("en", "English")))
        self.combo(f, "hide_delay", t("set_hide_delay"), [(v, t("sec_n", f"{v:g}")) for v in (1.5, 2.6, 4.0, 6.0)], near=True)
        self.check(f, "thumbs", t("set_thumbs"))
        self.check(f, "remaining_time", t("set_remaining"))
        b, f = self._group("Windows")
        for key, text in (("single_window", "set_single"), ("on_top", "on_top"), ("smtc", "set_smtc"), ("jumplist", "set_jumplist")):
            self.check(f, key, t(text))
        return self._column(a, b)

    def _page_tab_system(self) -> QWidget:
        parent = self.parent()

        def row(*buttons):
            h = QHBoxLayout()
            for icon, text, slot in buttons:
                b = QPushButton(style.icon(icon), "  " + text)
                b.setAutoDefault(False)
                b.clicked.connect(slot)
                h.addWidget(b)
            h.addStretch()
            return h
        a, f = self._group(t("g_updates"))
        self.check(f, "check_updates", t("set_updates"))
        f.addRow(row(("fa6s.rotate", t("upd_check_now"),
                      lambda: parent.check_updates(manual=True) if hasattr(parent, "check_updates") else None)))
        b, f = self._group(t("g_files"))
        path = QLineEdit(config.data_dir())
        path.setReadOnly(True)
        f.addRow(t("set_data"), path)
        f.addRow(row(("fa6s.folder-open", t("set_open_data"), lambda: winint.open_folder(config.data_dir())),
                     ("fa6s.eraser", t("set_clear_hist"), self._clear)))
        c, f = self._group(t("about"))
        f.addRow(row(("fa6s.arrow-rotate-left", t("set_reset_all"), self._reset),
                     ("fa6s.circle-info", t("about") + "…", lambda: AboutDialog(parent, self).exec())))
        f.addRow(_hint(t("about_line", VERSION)))
        return self._column(a, b, c)

    def _clear(self):
        for c in (self.cfg, self.draft):
            c["recent"], c["positions"] = [], {}
        config.save(self.cfg)
        self.sender().setText("  " + t("set_cleared"))
        self.sender().setEnabled(False)

    def _reset(self):
        if QMessageBox.question(self, t("set_reset_all"), t("set_reset_q")) == QMessageBox.Yes:
            config.reset(self.draft)
            self._load()
            self._live.start()

    def reset_page(self):
        """Only this section back to its defaults (OK / Apply keeps it)."""
        for k in self._page_keys[self.page()]:
            self.draft[k] = copy.deepcopy(config.DEFAULTS[k])
        self._load()
        self._live.start()

    # ── profiles ──────────────────────────────────────────────
    def _fill_profiles(self):
        self.profile.clear()
        for n in config.profile_names(self.draft):
            self.profile.addItem(t("pr_name", n or t("pr_usual")), n)
        self.profile.setCurrentIndex(max(0, self.profile.findData(self.draft.get("profile", ""))))

    def _pick_profile(self, _i: int):
        if config.switch_profile(self.draft, self.profile.currentData()):
            self._load()
            self._live.start()

    def _fill_add(self, m: QMenu):
        m.addAction(style.icon("fa6s.copy"), t("pr_copy"), lambda: self.add_profile())
        m.addSeparator()
        for name, icon, changes in (("pr_night", "fa6s.moon", {"audio_mode": "night", "volume_max": 100, "bass": False}),
                                    ("pr_film", "fa6s.film", {"quality": "high", "start_fullscreen": True, "hide_delay": 1.5}),
                                    ("pr_learn", "fa6s.language", {"sub2": True, "phrase_pause": True})):
            a = m.addAction(style.icon(icon), t(name), lambda n=name, c=changes: self.add_profile(t(n), c))
            a.setToolTip(t(name + "_tip"))
        m.setToolTipsVisible(True)

    def add_profile(self, name: str = "", changes: dict | None = None):
        if not name:
            name, ok = QInputDialog.getText(self, t("pr_add"), t("pr_ask"))
            name = name.strip()
            if not ok or not name:
                return
        base, n = name, 2
        while name in self.draft.get("profiles", {}) or name == t("pr_usual"):
            name, n = f"{base} {n}", n + 1
        config.add_profile(self.draft, name, changes)
        self._load()
        self._live.start()

    def _fill_more(self, m: QMenu):
        cur = self.draft.get("profile", "")
        m.addAction(style.icon("fa6s.pen"), t("pr_rename"), self._rename_profile).setEnabled(bool(cur))
        m.addAction(style.icon("fa6s.trash"), t("pr_delete"), self._remove_profile).setEnabled(bool(cur))

    def _rename_profile(self):
        cur = self.draft.get("profile", "")
        name, ok = QInputDialog.getText(self, t("pr_rename"), t("pr_ask"), text=cur)
        if ok and name.strip():
            config.rename_profile(self.draft, cur, name.strip())
            self._fill_profiles()

    def _remove_profile(self):
        cur = self.draft.get("profile", "")
        if QMessageBox.question(self, t("pr_delete"), t("pr_delete_q", cur)) == QMessageBox.Yes:
            config.remove_profile(self.draft, cur)
            self._load()
            self._live.start()

    # ── a file ────────────────────────────────────────────────
    def _export(self):
        path, _ = QFileDialog.getSaveFileName(self, t("set_export"), "ArtCore Player.json", "JSON (*.json)")
        if path:
            try:
                config.export_file(self.draft, path)
            except OSError as e:
                QMessageBox.warning(self, APP_TITLE, str(e))

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(self, t("set_import"), "", "JSON (*.json)")
        if path:
            self.import_file(path)

    def import_file(self, path: str) -> bool:
        try:
            config.import_file(self.draft, path)
        except (OSError, ValueError):
            QMessageBox.warning(self, APP_TITLE, t("set_import_bad"))
            return False
        self._load()
        self._live.start()
        return True

    # ── the draft → the widgets; the draft → the settings ─────
    def _load(self):
        self._loading = True
        self.eq.cfg = self.draft
        for load in self._loaders:
            load()
        self._fill_profiles()
        self._loading = False
        for s in self.sample:
            s.update()

    def apply(self):
        self._live.stop()
        self.lang_changed |= self.draft.get("language") != self.cfg.get("language")
        self.renderer_changed |= self.draft.get("renderer") != self.cfg.get("renderer")
        for k in config.FILE_KEYS + ("on_top",):
            if k in self.draft:
                self.cfg[k] = copy.deepcopy(self.draft[k])
        self.applied.emit()

    def accept(self):
        self.apply()
        super().accept()

    def reject(self):
        self._live.stop()
        self.preview.emit(None)
        super().reject()


QSS = f"""
QTreeWidget, QTableWidget {{ background: {style.PANEL}; border: 1px solid {style.BORDER}; border-radius: 10px; outline: none; }}
QTreeWidget {{ padding: 6px; show-decoration-selected: 0; }}
QTreeWidget::item {{ padding: 6px 4px; border-radius: 6px; }}
QTreeWidget::item:hover {{ background: rgba(255,255,255,18); }}
QTreeWidget::item:selected {{ background: {style.ACCENT}; color: #ffffff; }}
QTreeWidget::branch, QTreeWidget::branch:selected, QTreeWidget::branch:hover {{ background: transparent; border-image: none; }}
QHeaderView::section {{ background: {style.PANEL2}; color: {style.MUTED}; border: none; padding: 7px 10px; font-weight: 600; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; }}
QGroupBox {{ border: 1px solid {style.BORDER}; border-radius: 10px; margin-top: 11px; padding: 12px 12px 8px 12px;
             background: {style.PANEL}; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 14px; padding: 0 5px; color: {style.ACCENT_LIGHT}; font-weight: 600; }}
QGroupBox[found="true"]::title {{ color: #ffd43b; }}
QLabel[found="true"], QCheckBox[found="true"] {{ color: #ffd43b; font-weight: 600; }}
QSlider::groove:horizontal {{ height: 4px; background: rgba(255,255,255,50); border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {style.ACCENT}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: #ffffff; width: 13px; height: 13px; margin: -5px 0; border-radius: 6px; }}
QPushButton#keyCell {{ background: {style.PANEL2}; border: 1px solid {style.BORDER}; border-radius: 7px; padding: 4px 10px;
                       margin: 3px 6px; text-align: left; font-weight: 600; }}
QPushButton#keyCell:hover {{ border-color: {style.ACCENT}; }}
QPushButton#keyCell[waiting="true"] {{ border-color: {style.ACCENT}; color: {style.ACCENT_LIGHT}; }}
"""
