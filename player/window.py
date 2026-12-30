"""Main window: the picture, controls floating over it, menus, keys, playlist, resume."""
from __future__ import annotations

import os
import re
import time

from PySide6.QtCore import QObject, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QCursor, QKeySequence
from PySide6.QtWidgets import (QApplication, QFileDialog, QHBoxLayout, QLabel, QMainWindow, QMenu, QMessageBox,
                               QPushButton, QSlider, QVBoxLayout, QWidget)

from . import APP_TITLE, AUDIO_EXT, DISC_EXT, SUB_EXT, VIDEO_EXT, VERSION, config, style, winint
from .dialogs import CHANNELS as CHANNEL_KEYS, CODEPAGES
from .i18n import lang_name, t
from .video import VideoWidget
from . import audio, keys, phrases, playlists
from .playlists import LIST_EXT, Lengths, Playlists, PlayList, is_list_file, is_url
from .plpanel import PlaylistPanel
from .widgets import (GradientPanel, Pulse, SeekBar, SeekPreview, Toast, ctl_button,
                      fmt_precise, fmt_time, parse_goto)

PICTURE_SUBS = ("hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub")
MEDIA_EXT = VIDEO_EXT + AUDIO_EXT
SPEEDS = (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 3.0)
OBSERVED = ("time-pos", "duration", "pause", "volume", "mute", "track-list", "chapter-list", "video-params",
            "audio-params", "eof-reached", "media-title", "speed", "demuxer-cache-state", "idle-active",
            "aid", "sid", "path", "chapter", "secondary-sub-text")


def natural_key(s: str):
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", s)]


def media_in(folder: str) -> list[str]:
    try:
        names = [n for n in os.listdir(folder) if n.lower().endswith(MEDIA_EXT)]
    except OSError:
        return []
    return [os.path.join(folder, n) for n in sorted(names, key=natural_key)]


def disc_of(path: str) -> tuple[str, str] | None:
    """("bd" | "dvd", device) when the path is a disc: a Blu-ray / DVD folder (or its BDMV / VIDEO_TS
    subfolder) or an .iso image. None for ordinary files and folders."""
    if os.path.isdir(path):
        base = os.path.basename(os.path.normpath(path)).upper()
        if base in ("BDMV", "VIDEO_TS"):
            return ("bd" if base == "BDMV" else "dvd"), os.path.dirname(os.path.normpath(path))
        if os.path.isdir(os.path.join(path, "BDMV")) or os.path.isfile(os.path.join(path, "index.bdmv")):
            return "bd", path
        if os.path.isdir(os.path.join(path, "VIDEO_TS")) or os.path.isfile(os.path.join(path, "VIDEO_TS.IFO")):
            return "dvd", path
        return None
    if path.lower().endswith(DISC_EXT) and os.path.isfile(path):
        return iso_kind(path), path
    return None


def iso_kind(path: str) -> str:
    """Blu-ray or DVD image: look for the BDMV / VIDEO_TS names in the file system area of the image."""
    try:
        with open(path, "rb") as f:
            head = f.read(48 << 20)
        if b"VIDEO_TS" in head and b"BDMV" not in head:
            return "dvd"
        if b"BDMV" in head:
            return "bd"
        return "bd" if os.path.getsize(path) > 9_000_000_000 else "dvd"
    except OSError:
        return "bd"



# Windows virtual-key codes of the punctuation keys (the same key in every layout)
_VK_PUNCT = {0xBE: Qt.Key_Period, 0xBC: Qt.Key_Comma, 0xDB: Qt.Key_BracketLeft, 0xDD: Qt.Key_BracketRight,
             0xBA: Qt.Key_Semicolon, 0xDE: Qt.Key_Apostrophe, 0xBF: Qt.Key_Slash, 0xC0: Qt.Key_QuoteLeft,
             0xBD: Qt.Key_Minus, 0xBB: Qt.Key_Equal, 0xDC: Qt.Key_Backslash}


def latin_key(e) -> int:
    """The key as on the English layout. With the Russian layout on, Qt reports the letter typed
    (B → И, . → Ю), so the letter shortcuts did nothing; the virtual-key code is the same in every layout."""
    k = e.key()
    if k <= 0x7F:
        return k
    vk = e.nativeVirtualKey()
    if 0x41 <= vk <= 0x5A:                     # A … Z
        return vk                              # Qt.Key_A … Qt.Key_Z have the same values
    return _VK_PUNCT.get(vk, k)

class Bridge(QObject):
    """mpv calls back from its own thread; everything is handed to the GUI thread through signals."""
    prop = Signal(str, object)
    loaded = Signal()
    failed = Signal(int)                 # end-file with an error (mpv error code)
    update = Signal(object, str)         # update check: info or None, error text


class Stage(QWidget):
    """Holds the video and the overlays; keeps the overlays laid out over the picture."""
    def __init__(self, win: "PlayerWindow"):
        super().__init__()
        self.win = win
        self.setMouseTracking(True)
        self.setObjectName("stage")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet("QWidget#stage { background: #000000; }")
        self.toast_top = 24
        self.view_w = 0                       # the width of the picture: the pinned playlist is beside it

    def resizeEvent(self, e):
        self.win.layout_overlays()


class PlayerWindow(QMainWindow):
    phrases_ready = Signal()
    phrases_part = Signal(int)
    _phrases_got = Signal(int, object, str)      # from the reading thread: which reading, the lines, an error

    def __init__(self, mpv_module, cfg: dict):
        super().__init__()
        self.cfg = cfg
        self.mpvmod = mpv_module
        self.setWindowTitle(APP_TITLE)
        self.setWindowIcon(style.app_icon())
        self.setAcceptDrops(True)
        self.resize(1280, 760)
        self.setMinimumSize(560, 340)
        self.pl = Playlists()                   # the folder of the film and the user's own lists
        self.index = -1
        self.path = ""
        self.duration = 0.0
        self.position = 0.0
        self.paused = True
        self.tracks: list[dict] = []
        self._resume_note = ""
        self._last_seek_ui = 0.0
        self._was_maximized = False

        self.bridge = Bridge()
        self.bridge.prop.connect(self._on_prop)
        self.bridge.loaded.connect(self._on_loaded)
        self.bridge.failed.connect(self._on_failed)
        self.bridge.update.connect(self._on_update_result)
        self.update_info: dict | None = None
        self._af = None
        self._draft: dict | None = None         # Settings is open: the sound of its draft is heard
        self.phrases: list | None = None        # the lines of the subtitle track in use (None = not read)
        self.phrases_error = ""
        self._ph_key = None                     # the track they belong to
        self._ph_run = 0
        self._phrases_got.connect(self._phrases_read)
        self._ph_then = None
        self._ph_stop_at = None                 # the end of a repeated line: pause there
        self._sub2_text = ""
        self._sub2_own: object = None           # chosen in the menu for this file: None = by language, 0 = off, id
        self._chapters: list[dict] = []
        self.disc: tuple[str, str] | None = None
        self.disc_title: int | None = None      # None = the longest title (the film)
        self.mpv = self._make_mpv()

        # ── stage: video + overlays
        self.stage = Stage(self)
        self.setCentralWidget(self.stage)
        self.video = VideoWidget(mpv_module, self.mpv, self.stage, cfg.get("renderer", "auto"))
        self.video.clicked.connect(lambda: self.run_key("Click") if self.path else None)
        self.video.double_clicked.connect(lambda: self.toggle_fullscreen() if self.mini else self.run_key("DoubleClick"))
        self.video.context_menu.connect(self.show_context_menu)
        self.video.mouse.connect(self.run_key)
        self.video.moved.connect(self.poke)
        self.video.ready.connect(self._video_ready)
        self.video.restarting.connect(self._picture_lost)
        self.video.no_picture.connect(lambda: self.toast.show_text(t("no_picture"), 8000))
        self._back: dict | None = None          # 2.1.1: what played when the picture had to be made anew
        self._pending_index: int | None = None


        self._build_top()
        self._build_controls()
        self.bubble = SeekPreview(self.stage)
        self.bubble.want_images = bool(cfg.get("thumbs", True))
        from .thumbs import Thumbnailer
        self.thumbs = Thumbnailer(mpv_module, bool(cfg.get("hwdec", True)))
        self.thumbs.ready.connect(self._thumb_ready)
        self._hover = (-1.0, -1)              # bucket under the mouse, x
        self.toast = Toast(self.stage)
        self.pulse = Pulse(self.stage)
        self.skip_btn = QPushButton(style.icon("fa6s.forward", "#ffffff"), "  " + t("skip_intro"), self.stage)
        self.skip_btn.setObjectName("primary")
        self.skip_btn.setCursor(Qt.PointingHandCursor)
        self.skip_btn.setFocusPolicy(Qt.NoFocus)
        self.skip_btn.clicked.connect(self.skip_intro)
        self.skip_btn.hide()
        self._intro_done = False              # skipped (or left) once for this file
        self.mini = False
        self._normal_geo = None
        from PySide6.QtWidgets import QSizeGrip
        self._grip = QSizeGrip(self.stage)            # resizing the frameless mini player
        self._grip.setFixedSize(18, 18)
        self._grip.setStyleSheet("background: transparent;")
        self._grip.hide()
        self.plpanel = PlaylistPanel(self.stage)
        self._pl_wire()

        self.idle = QTimer(self)
        self.idle.setSingleShot(True)
        self.idle.setInterval(int(float(cfg.get("hide_delay", 2.6)) * 1000))
        self.idle.timeout.connect(self._hide_overlays)
        QApplication.instance().installEventFilter(self)

        self.ui_timer = QTimer(self)         # time label / seek bar at a calm rate
        self.ui_timer.setInterval(250)
        self.ui_timer.timeout.connect(self._refresh_time)
        self.ui_timer.start()

        if cfg.get("on_top"):
            self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.after_action = "nothing"          # when playback ends: nothing | close | sleep | shutdown (this session)
        self._paused_by_minimize = False
        self.smtc = None
        self._smtc_sent = (0.0, -1.0)                 # (time, position) of the last timeline update
        self._smtc_frame: tuple[str, float] | None = None
        self._media_key_at = (None, 0.0)              # a media key Qt already handled (no double press via SMTC)
        self.jl_timer = QTimer(self)
        self.jl_timer.setSingleShot(True)
        self.jl_timer.setInterval(1500)
        self.jl_timer.timeout.connect(self.update_jumplist)
        self.apply_prefs()
        self.apply_picture()
        QTimer.singleShot(0, self._setup_smtc)
        self.jl_timer.start()
        QTimer.singleShot(0, self.apply_smooth)
        self._set_idle_view(True)
        if cfg.get("pl_pinned") and cfg.get("pl_open"):
            self.toggle_playlist(True)
        self.layout_overlays()

    # ── mpv ───────────────────────────────────────────────────
    def _make_mpv(self):
        cfg = self.cfg
        shots = cfg.get("screenshot_dir") or os.path.join(winint.pictures_dir(), "ArtCore Player")
        self.renderer_used = ""                    # gpu-next | gpu — from libmpv's "Using the … renderer." line
        m = self.mpvmod.MPV(
            log_handler=self._mpv_log, loglevel="v",   # only until the render context exists (_video_ready)
            vo="libmpv", hwdec="auto-safe" if cfg.get("hwdec", True) else "no",
            keep_open="yes", idle="yes", osc=False, input_default_bindings=False, input_vo_keyboard=False,
            config=False, terminal=False, ytdl=False,
            volume=min(int(cfg.get("volume", 80)), int(cfg.get("volume_max", 150))), mute=bool(cfg.get("muted")),
            volume_max=int(cfg.get("volume_max", 150)),
            sub_auto=cfg.get("sub_auto", "fuzzy"), audio_file_auto="fuzzy", alang=cfg.get("alang", ""), slang=cfg.get("slang", ""),
            screenshot_directory=shots, screenshot_template="%F_%wH-%wM-%wS", screenshot_format=cfg.get("screenshot_format", "png"),
            osd_font_size=30, osd_bar=False, sub_font_size=46, sub_border_size=2.6, sub_shadow_offset=1,
            demuxer_max_bytes="400MiB", demuxer_max_back_bytes="100MiB", cache="auto",
            hr_seek="yes", hr_seek_framedrop=True,
            gpu_shader_cache_dir=os.path.join(config.data_dir(), "shader-cache"),   # not shared with mpv itself
        )
        for name in OBSERVED:
            m.observe_property(name, lambda n, v: self.bridge.prop.emit(n, v))
        m.event_callback("file-loaded")(lambda _e: self.bridge.loaded.emit())

        def end_file(ev):
            try:
                d = ev.data
                if d.reason == self.mpvmod.MpvEventEndFile.ERROR:
                    self.bridge.failed.emit(int(d.error))
            except Exception:
                pass
        m.event_callback("end-file")(end_file)
        return m

    def _mpv_log(self, level, prefix, text):
        """mpv's thread. 1.8.0: catch which renderer the render API took (gpu-next draws Dolby Vision)."""
        if str(prefix).endswith("libmpv_render") and str(text).startswith("Using the "):
            self.renderer_used = str(text).split()[2]

    def renderer_name(self) -> str:
        """gpu-next | gpu: what draws the picture."""
        if self.renderer_used:
            return self.renderer_used
        try:
            return "gpu-next" if self.mpvmod._mpv_client_api_version() >= (2, 7) and \
                self.cfg.get("renderer", "auto") != "gpu" else "gpu"
        except Exception:
            return "gpu"

    def _get(self, name, default=None):
        """A playback property (mpv["x"] in python-mpv would read the *option* x instead)."""
        try:
            v = getattr(self.mpv, name.replace("-", "_"))
            return default if v is None else v
        except Exception:
            return default

    # ── building the overlays ─────────────────────────────────
    def _build_top(self):
        self.top = GradientPanel(False, self.stage)
        lay = QHBoxLayout(self.top)
        lay.setContentsMargins(20, 12, 14, 34)
        lay.setSpacing(8)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.title_lbl = QLabel()
        self.title_lbl.setObjectName("title")
        col.addWidget(self.title_lbl)
        self.chapter_lbl = QLabel()
        self.chapter_lbl.setStyleSheet("color: rgba(255,255,255,190); font-size: 9.5pt; background: transparent;")
        self.chapter_lbl.setCursor(Qt.PointingHandCursor)
        self.chapter_lbl.setToolTip(t("chapters"))
        self.chapter_lbl.mousePressEvent = lambda e: self._chapters_popup(e.globalPosition().toPoint())
        self.chapter_lbl.hide()
        col.addWidget(self.chapter_lbl)
        lay.addLayout(col, 1)
        self.upd_btn = QPushButton(style.icon("fa6s.circle-arrow-up", "#ffffff"), "")
        self.upd_btn.setObjectName("primary")
        self.upd_btn.setCursor(Qt.PointingHandCursor)
        self.upd_btn.setFocusPolicy(Qt.NoFocus)
        self.upd_btn.clicked.connect(self.show_update)
        self.upd_btn.hide()
        lay.addWidget(self.upd_btn)
        self.badges = QHBoxLayout()
        self.badges.setSpacing(6)
        lay.addLayout(self.badges)
        # full screen beside the badges too (the window's own «maximize» is not full screen)
        self.top_full = ctl_button("fa6s.expand", t("fullscreen"), 16, self.toggle_fullscreen)
        lay.addWidget(self.top_full)
        self.top_close = ctl_button("fa6s.xmark", t("close_file"), 16, self.close_file)
        lay.addWidget(self.top_close)

    def _build_controls(self):
        self.ctl = GradientPanel(True, self.stage)
        v = QVBoxLayout(self.ctl)
        v.setContentsMargins(16, 30, 16, 10)
        v.setSpacing(2)
        self.seekbar = SeekBar()
        self.seekbar.seek.connect(self._seek_from_bar)
        self.seekbar.hover.connect(self._seek_hover)
        v.addWidget(self.seekbar)
        row = QHBoxLayout()
        row.setSpacing(2)
        self.b_prev = ctl_button("fa6s.backward-step", t("prev"), 18, self.play_prev)
        self.b_back = ctl_button("fa6s.rotate-left", t("back10"), 18, lambda: self.seek_rel(-10))
        self.b_play = ctl_button("fa6s.play", t("play"), 24, self.toggle_pause)
        self.b_fwd = ctl_button("fa6s.rotate-right", t("fwd10"), 18, lambda: self.seek_rel(10))
        self.b_next = ctl_button("fa6s.forward-step", t("next"), 18, self.play_next)
        for b in (self.b_prev, self.b_back, self.b_play, self.b_fwd, self.b_next):
            row.addWidget(b)
        self.b_vol = ctl_button("fa6s.volume-high", t("mute"), 18, self.toggle_mute)
        row.addSpacing(6)
        row.addWidget(self.b_vol)
        self.vol = QSlider(Qt.Horizontal)
        self.vol.setObjectName("volume")
        self.vol.setRange(0, int(self.cfg.get("volume_max", 150)))
        self.vol.setFixedWidth(96)
        self.vol.setFocusPolicy(Qt.NoFocus)
        self.vol.setValue(int(self.cfg.get("volume", 80)))
        self.vol.valueChanged.connect(self._vol_slider)
        row.addWidget(self.vol)
        self.time_lbl = QLabel("0:00 / 0:00")
        self.time_lbl.setObjectName("time")
        self.time_lbl.setCursor(Qt.PointingHandCursor)
        self.time_lbl.setToolTip(t("time_tip"))
        self.time_lbl.mousePressEvent = lambda _e: self._toggle_remaining()
        row.addSpacing(8)
        row.addWidget(self.time_lbl)
        row.addStretch(1)
        self.b_speed = ctl_button("fa6s.gauge-high", t("speed"), 18)
        self.b_speed.setObjectName("ctlText")
        self.b_speed.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.b_speed.setText("1×")
        self.b_speed.setPopupMode(self.b_speed.ToolButtonPopupMode.InstantPopup)
        self.b_speed.setMenu(self._lazy_menu(self._fill_speed_menu))
        self.b_audio = ctl_button("fa6s.headphones", t("audio"), 18)
        self.b_audio.setPopupMode(self.b_audio.ToolButtonPopupMode.InstantPopup)
        self.b_audio.setMenu(self._lazy_menu(self._fill_audio_menu))
        self.b_subs = ctl_button("fa6s.closed-captioning", t("subs"), 18)
        self.b_subs.setPopupMode(self.b_subs.ToolButtonPopupMode.InstantPopup)
        self.b_subs.setMenu(self._lazy_menu(self._fill_subs_menu))
        self.b_list = ctl_button("fa6s.list-ul", t("playlist"), 18, lambda: self.toggle_playlist())
        self.b_more = ctl_button("fa6s.sliders", t("more"), 18)
        self.b_more.setPopupMode(self.b_more.ToolButtonPopupMode.InstantPopup)
        self.b_more.setMenu(self._lazy_menu(self._fill_more_menu))
        self.b_full = ctl_button("fa6s.expand", t("fullscreen"), 18, self.toggle_fullscreen)
        for b in (self.b_speed, self.b_audio, self.b_subs, self.b_list, self.b_more, self.b_full):
            row.addWidget(b)
        v.addLayout(row)
        self.refresh_tips()

    def k(self, action: str) -> str:
        """The key of a command as it is shown to people ("" = it has none)."""
        return keys.shown(self.cfg, action)

    def _tip(self, text: str, *actions: str) -> str:
        ks = " / ".join(x for x in (self.k(a) for a in actions) if x)
        return f"{text} ({ks})" if ks else text

    def _mk(self, action: str) -> str:
        """The key at the right side of a menu item."""
        k = self.k(action)
        return "\t" + k if k else ""

    def refresh_tips(self):
        for b, text, a in ((self.b_prev, "prev", "chapter_prev"), (self.b_back, "back10", "back10"),
                           (self.b_fwd, "fwd10", "fwd10"), (self.b_next, "next", "chapter_next"), (self.b_vol, "mute", "mute"),
                           (self.b_audio, "audio", "audio"), (self.b_subs, "subs", "subs"), (self.b_list, "playlist", "playlist"),
                           (self.top_full, "fullscreen", "fullscreen"), (self.b_full, "fullscreen", "fullscreen")):
            b.setToolTip(self._tip(t(text), a))
        self.chapter_lbl.setToolTip(self._tip(t("chapters"), "chapter_prev", "chapter_next"))
        self.b_play.setToolTip(self._tip(t("play"), "pause") if self.path else self._tip(t("open_file"), "open"))
        if self.isFullScreen():
            self._full_icons()

    def _lazy_menu(self, fill) -> QMenu:
        m = QMenu(self)
        m.setWindowFlag(Qt.WindowStaysOnTopHint, True)   # в полноэкранном режиме меню не должно уходить за окно (Windows)
        m.aboutToShow.connect(lambda: (m.clear(), fill(m)))
        m.aboutToShow.connect(self.poke)
        return m

    def layout_overlays(self):
        full, h = self.stage.width(), self.stage.height()
        pw = min(400, max(300, full // 3))
        beside = min(pw, full - max(420, self.ctl.minimumSizeHint().width()))     # what the controls leave to the panel
        docked = beside >= 280 and self._pl_docks()
        if docked:
            pw = beside
        w = full - pw if docked else full
        self.stage.view_w = w
        if self.plpanel.docked != docked:
            self.plpanel.set_docked(docked)
        self.video.setGeometry(0, 0, w, h)
        self.top.setGeometry(0, 0, w, 86)
        ch = self.ctl.sizeHint().height()
        self.ctl.setGeometry(0, h - ch, w, ch)
        self.plpanel.setGeometry(full - pw, 0, pw, h if docked else h - (ch if self.ctl.isVisible() else 0))
        self.stage.toast_top = 70 if self.top.isVisible() else 24
        self.pulse.move((w - self.pulse.width()) // 2, (h - self.pulse.height()) // 2)
        self._grip.move(full - 18, h - 18)
        self._grip.raise_()
        self.skip_btn.adjustSize()
        self.skip_btn.move(w - self.skip_btn.width() - 24, h - (ch if self.ctl.isVisible() else 0) - self.skip_btn.height() - 18)
        for wdg in (self.top, self.ctl, self.plpanel, self.bubble, self.toast, self.pulse, self.skip_btn):
            wdg.raise_()

    # ── idle: hide controls and the cursor while watching ─────
    def eventFilter(self, obj, e):
        if e.type() == e.Type.MouseMove and self.isActiveWindow():
            self.poke()
        elif e.type() == e.Type.MouseButtonPress and self.plpanel.search.hasFocus() and isinstance(obj, QWidget) \
                and obj is not self.plpanel.search and not self.plpanel.search.isAncestorOf(obj):
            self.plpanel.search.clearFocus()           # the keys are the player's again
        return False

    def poke(self):
        if not self.path:
            return
        if not self.ctl.isVisible():
            self.top.setVisible(not self.mini)
            self.ctl.setVisible(True)
            self.layout_overlays()
        self._sub_room(True)
        if self.stage.cursor().shape() == Qt.BlankCursor:
            self.stage.unsetCursor()
            self.video.unsetCursor()
        self.idle.start()

    def _hide_overlays(self):
        if not self.path or self.paused or QApplication.activePopupWidget() is not None:
            self.idle.start()
            return
        local = self.stage.mapFromGlobal(QCursor.pos())
        if self.ctl.isVisible() and self.ctl.geometry().contains(local) and self.stage.rect().contains(local):
            self.idle.start()                      # the mouse rests on the controls
            return
        if self.plpanel.isVisible() and self.plpanel.geometry().contains(local):
            self.idle.start()
            return
        self.top.hide()
        self.ctl.hide()
        self.bubble.hide()
        self.layout_overlays()
        self._sub_room(False)
        self.video.setCursor(Qt.BlankCursor)
        self.stage.setCursor(Qt.BlankCursor)

    def _sub_room(self, controls: bool):
        """Lift the subtitles above the control bar while it is shown (and drop them back after)."""
        h = max(1, self.stage.height())
        pos = 100 if not controls else max(70, min(100, int(100 - 100 * (self.ctl.height() + 6) / h)))
        self._sub_base = pos
        if self._sub2_text and self.cfg.get("sub2_pos") == "bottom" and self._sub2_shown():
            rows = min(3, self._sub2_text.count("\n") + 1)       # the main ones make room for the second
            pos = max(40, pos - int(100 * (rows * 46 * float(self.cfg.get("sub2_scale", 0.8)) * 1.25 + 8) / 720))
        if pos != getattr(self, "_sub_pos", None):
            self._sub_pos = pos
            try:
                self.mpv.sub_pos = pos
            except Exception:
                pass
        self._draw_sub2()

    def _set_idle_view(self, idle: bool):
        """No file: the player itself — black picture, title and controls (▶ / Ctrl+O / drop opens a file)."""
        self.top.setVisible(True)
        self.ctl.setVisible(True)
        self.top_close.setVisible(not idle)
        if idle:
            self.idle.stop()
            self.setWindowTitle(APP_TITLE)
            self.title_lbl.setText(APP_TITLE)
            self.chapter_lbl.hide()
            self._clear_badges()
            self._chapters = []
            self.seekbar.chapters = []
            self.seekbar.cached = []
            self.seekbar.set_state(0, 0)
            self.time_lbl.setText("0:00 / 0:00")
            self.b_play.setIcon(style.icon("fa6s.play", "#ffffff"))
            self.b_play.setToolTip(self._tip(t("open_file"), "open"))
            self.b_prev.setEnabled(False)
            self.b_next.setEnabled(False)
            self.video.unsetCursor()
            self.stage.unsetCursor()
            self.video.update()
        self.layout_overlays()

    # ── opening files ─────────────────────────────────────────
    def open_dialog(self):
        exts = " ".join("*" + e for e in MEDIA_EXT)
        files, _ = QFileDialog.getOpenFileNames(self, t("open_file"), self.cfg.get("last_dir") or "",
                                                f"{t('media_files')} ({exts});;{t('disc_images')} (*.iso);;"
                                                f"{t('pl_files')} (*.m3u8 *.m3u);;"
                                                f"{t('all_files')} (*)")
        if files:
            self.open_paths(files)

    def open_folder_dialog(self):
        d = QFileDialog.getExistingDirectory(self, t("open_folder"), self.cfg.get("last_dir") or "")
        if d:
            if disc_of(d):
                self.cfg["last_dir"] = os.path.dirname(os.path.normpath(d))
                self._start_playlist([d], 0)
                return
            items = media_in(d)
            if items:
                self.cfg["last_dir"] = d
                self._start_playlist(items, 0)
            else:
                self.toast.show_text(t("no_media"))

    def open_paths(self, paths: list[str]):
        """One file → its folder becomes the playlist; several → exactly those; subtitles → loaded;
        an .m3u8 → a playlist of its own."""
        paths = [p for p in paths if p]
        if len(paths) == 1 and is_list_file(paths[0]):
            self.open_list_file(paths[0])
            return
        subs = [p for p in paths if p.lower().endswith(SUB_EXT)]
        media = [p for p in paths if not p.lower().endswith(SUB_EXT)]
        if subs and self.path and not media:
            for s in subs:
                self.mpv.command("sub-add", s, "select")
            self.toast.show_text(t("sub_loaded", os.path.basename(subs[0])))
            return
        discs = [p for p in media if os.path.isdir(p) and disc_of(p)]
        if discs:                                   # a Blu-ray / DVD folder: play the disc, not its files
            self._start_playlist([os.path.abspath(p) for p in discs], 0)
            return
        folders = [p for p in media if os.path.isdir(p)]
        if folders and len(media) == 1:
            items = media_in(folders[0])
            if items:
                self._start_playlist(items, 0)
            return
        media = [p for p in media if not os.path.isdir(p)]
        if not media:
            return
        if len(media) == 1 and os.path.isfile(media[0]):
            folder_items = media_in(os.path.dirname(os.path.abspath(media[0])))
            target = os.path.normcase(os.path.abspath(media[0]))
            idx = next((i for i, p in enumerate(folder_items) if os.path.normcase(p) == target), -1)
            if idx < 0:
                folder_items, idx = [os.path.abspath(media[0])], 0
            self._start_playlist(folder_items, idx)
        else:
            self._start_playlist([os.path.abspath(p) if os.path.exists(p) else p for p in media], 0)
        self.cfg["last_dir"] = os.path.dirname(os.path.abspath(media[0])) if os.path.exists(media[0]) else ""

    def _start_playlist(self, items: list[str], idx: int):
        """The files go to the first tab, «Folder»; the user's own lists are not touched."""
        self.pl.folder.items[:] = items
        self.pl.playing = self.pl.folder
        self.pl.view = 0
        self.play_index(idx)

    def _video_ready(self):
        # the "Using the … renderer." line is out: verbose messages are not needed any more
        QTimer.singleShot(1500, lambda: self._quiet_log())
        if self._pending_index is not None:
            idx, self._pending_index = self._pending_index, None
            self.play_index(idx)
        elif self._back:
            QTimer.singleShot(0, self._picture_back)

    # ── 2.1.1: a new OpenGL context ───────────────────────────
    def _picture_lost(self):
        """mpv drops the video with its render context: a film with sound plays on without a picture, one without
        sound is closed. Remember the place and the tracks."""
        if not self.path or self._back:
            return
        url = self._get("path")
        if url:
            self._back = {"film": self.path, "url": url, "pos": self._get("time-pos"), "pause": self.paused,
                          "tracks": {k: self._get(k) for k in ("vid", "aid", "sid", "secondary-sid")}}

    def _picture_back(self):
        b = self._back
        if not b or self.path != b["film"]:
            self._back = None
            return
        if b["tracks"]["vid"]:
            self._set("vid", b["tracks"]["vid"])
        QTimer.singleShot(300, lambda: self._picture_check(b))

    def _picture_check(self, b: dict):
        if self._back is not b:
            return
        if self.path != b["film"] or self._get("path"):       # another film, or this one is still open: done
            self._back = None
            return
        self.mpv.play(b["url"])                                # closed: open it again, _on_loaded does the rest

    def _picture_reopened(self, b: dict):
        for k, v in b["tracks"].items():
            self._set(k, v if v else "no")
        if b["pos"]:
            self.mpv.command("seek", b["pos"], "absolute+exact")
        self.mpv.pause = b["pause"]

    def _quiet_log(self):
        try:
            self.mpv.set_loglevel("error")
        except Exception:
            pass

    def play_index(self, idx: int):
        if not (0 <= idx < len(self.playlist)):
            return
        if self.video.ctx is None:
            # libmpv's video output needs the render context first, or the file plays without a picture
            self._pending_index = idx
            self.video.show()
            self.video.update()
            return
        self._save_position()
        self._back = None
        from_idle = not self.path
        self.index = idx
        self.path = self.playlist[idx]
        self.duration = self.position = 0.0
        self._resume_note = ""
        config.add_recent(self.cfg, self.path)
        config.save(self.cfg)
        self._set_idle_view(False)
        self.title_lbl.setText(os.path.basename(self.path))
        self.setWindowTitle(f"{os.path.basename(self.path)} — {APP_TITLE}")
        self._clear_badges()
        self._chapters = []
        self.chapter_lbl.hide()
        self._intro_done = False
        self.skip_btn.hide()
        self.seekbar.intro = None
        self.clear_ab(quiet=True)
        self._new_track_state()
        self.mpv.pause = False
        if not self.cfg.get("keep_speed", True) and abs(float(self._get("speed", 1.0)) - 1.0) > 1e-6:
            self.mpv.speed = 1.0
        if from_idle and self.cfg.get("start_fullscreen") and not self.isFullScreen() and not self.mini:
            QTimer.singleShot(0, self.toggle_fullscreen)
        self.disc = disc_of(self.path)
        self.thumbs.set_file(self.path, False)
        if self.disc:
            kind, dev = self.disc
            name = os.path.basename(os.path.normpath(dev))
            self.title_lbl.setText(f"{'Blu-ray' if kind == 'bd' else 'DVD'} · {name}")
            self.setWindowTitle(f"{name} — {APP_TITLE}")
            try:
                if kind == "bd":
                    self.mpv.bluray_device = dev
                else:
                    self.mpv.dvd_device = dev
            except Exception:
                pass
            self.disc_title = None
            self.mpv.play(f"{kind}://longest")
        else:
            self.mpv.play(self.path)
        self.pl_refresh()
        self._smtc_track()
        self.jl_timer.start()
        self.poke()

    def play_next(self):
        if self.index < len(self.playlist) - 1:
            self.play_index(self.index + 1)

    def play_prev(self):
        if self.position > 5 or self.index < (1 if self._pl_row() >= 0 else 0):
            self.seek_abs(0)
        else:
            # the file itself was taken out of the list: the one before it is at its place already
            self.play_index(self.index - 1 if self._pl_row() >= 0 else self.index)

    def close_file(self):
        self._save_position()
        config.save(self.cfg)
        self.mpv.command("stop")
        self.path = ""
        self.index = -1
        self.paused = True
        self._new_track_state()
        self._set_idle_view(True)
        self.pl_refresh()
        self._smtc_status()
        self.jl_timer.start()

    # ── resume ────────────────────────────────────────────────
    def _save_position(self):
        if not self.path or not self.cfg.get("resume", True):
            return
        if self.disc and self.disc_title is not None:
            return                                 # extras of a disc: only the film keeps its place
        pos, dur = self._get("time-pos"), self._get("duration")
        if pos is None or not dur:
            return
        keep = dur > 120 and 30 < pos < dur - 45
        config.set_position(self.cfg, self.path, pos if keep else None)

    def _on_loaded(self):
        self.duration = float(self._get("duration", 0) or 0)
        pos = self.cfg.get("positions", {}).get(self.path)
        back, self._back = self._back, None
        if back and back["film"] == self.path:
            self._picture_reopened(back)
        elif self.cfg.get("resume", True) and pos and self.duration and pos < self.duration - 10:
            self.mpv.command("seek", pos, "absolute")
            self._resume_note = fmt_time(pos)
            self.toast.show_text(t("resumed", fmt_time(pos)), 3500)
        self._update_badges()
        self._af = None
        self.apply_audio(quiet=True)
        self._pick_sub2()
        self._smtc_request_frame()
        self._smtc_status()

    def _on_failed(self, code: int):
        if not self.path or self._back:                # 2.1.1: closed with the old picture, it comes back
            return
        name = os.path.basename(os.path.normpath(self.path))
        if self.disc and self.disc_title is not None:
            self.toast.show_text(t("title_none", self.disc_title + 1), 3000)
        elif self.disc:
            self.toast.show_text(t("disc_fail", name), 6000)
        else:
            self.toast.show_text(t("open_fail", name), 5000)
        self.poke()

    # ── mpv → UI ──────────────────────────────────────────────
    def _on_prop(self, name: str, val):
        if name == "pause":
            self.paused = bool(val)
            if not self.path:                  # nothing open: ▶ means "open a file"
                self.b_play.setIcon(style.icon("fa6s.play", "#ffffff"))
                self.b_play.setToolTip(self._tip(t("open_file"), "open"))
                return
            self.b_play.setIcon(style.icon("fa6s.play" if self.paused else "fa6s.pause", "#ffffff"))
            self.b_play.setToolTip(self._tip(t("play") if self.paused else t("pause"), "pause"))
            self._smtc_status()
            self._draw_sub2()
            if self.paused:
                self.poke()
                self.idle.stop()
            else:
                self.idle.start()
        elif name == "duration":
            self.duration = float(val or 0)
            if self.path and self.duration and not self.disc and self._get("path") == self.path:
                self.lengths.put(self.path, self.duration)
        elif name == "volume" and val is not None:
            self.vol.blockSignals(True)
            self.vol.setValue(int(round(val)))
            self.vol.blockSignals(False)
            self.cfg["volume"] = int(round(val))
            self._vol_icon()
        elif name == "mute":
            self.cfg["muted"] = bool(val)
            self._vol_icon()
        elif name == "track-list":
            self.tracks = list(val or [])
            self._update_badges()
            if self.path and self.thumbs.hdr != "dovi" and self._hdr_kind(None) == "dovi":
                self.thumbs.set_file(self.path, "dovi")         # the track list came after video-params
            self._pick_sub2()
        elif name == "sid":
            self._pick_sub2()
            self._forget_phrases()
        elif name == "secondary-sub-text":
            self._sub2_text = str(val or "").strip()
            self._sub_room(self.ctl.isVisible())
        elif name in ("video-params", "audio-params"):
            self._update_badges()
            if name == "video-params" and val and self.path:
                self.thumbs.set_file(self.path, self._hdr_kind(val))
            if name == "audio-params":
                self.apply_audio(quiet=True)
        elif name == "chapter-list":
            self._chapters = list(val or [])
            self.seekbar.chapters = [float(c.get("time", 0)) for c in self._chapters]
            self.seekbar.update()
            self._update_chapter_label()
        elif name == "chapter":
            self._update_chapter_label()
        elif name == "demuxer-cache-state":
            rng = (val or {}).get("seekable-ranges") or []
            self.seekbar.cached = [(float(r.get("start", 0)), float(r.get("end", 0))) for r in rng]
        elif name == "speed" and val is not None:
            self.b_speed.setText(f"{val:g}×")
        elif name == "eof-reached" and val:
            self._on_eof()
        elif name == "media-title" and val and self.path and not os.path.exists(self.path):
            self.title_lbl.setText(str(val))

    def _on_eof(self):
        config.set_position(self.cfg, self.path, None)         # watched to the end
        config.save(self.cfg)
        rep = self.cfg.get("repeat", "off")
        has_next = self.index < len(self.playlist) - 1
        if has_next and (self.cfg.get("autoplay_next", True) or rep == "list"):
            self.toast.show_text(t("next_file", os.path.basename(self.playlist[self.index + 1])), 2500)
            QTimer.singleShot(400, self.play_next)
        elif rep == "list" and self.playlist and not self.disc:
            self.toast.show_text(t("next_file", os.path.basename(self.playlist[0])), 2500)
            QTimer.singleShot(400, lambda: self.play_index(0))
        else:
            self.poke()
            if self.after_action != "nothing":
                QTimer.singleShot(600, self._after_playback)

    # ── repeat / when playback ends ───────────────────────────
    def set_repeat(self, mode: str, quiet: bool = False):
        self.cfg["repeat"] = mode if mode in ("off", "file", "list") else "off"
        config.save(self.cfg)
        try:
            self.mpv.loop_file = "inf" if self.cfg["repeat"] == "file" else "no"
        except Exception:
            pass
        if not quiet:
            self.toast.show_text(t("rep_toast_" + self.cfg["repeat"]), 1500)

    def cycle_repeat(self):
        order = ("off", "file", "list")
        cur = self.cfg.get("repeat", "off")
        self.set_repeat(order[(order.index(cur) + 1) % 3 if cur in order else 0])

    def set_after(self, action: str):
        self.after_action = action
        self.toast.show_text(t("after_toast", t("after_" + action)), 2000)

    def _after_playback(self):
        action, self.after_action = self.after_action, "nothing"
        if action == "close":
            self.close()
            return
        if action not in ("sleep", "shutdown"):
            return
        from .dialogs import CountdownDialog
        if CountdownDialog(t("after_" + action), 30, self).exec():
            self._save_position()
            config.save(self.cfg)
            if action == "sleep":
                winint.suspend()
            else:
                self.close()
                winint.shutdown()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == e.Type.WindowStateChange and self.cfg.get("pause_minimized") and self.path:
            if self.isMinimized() and not self.paused:
                self._paused_by_minimize = True
                self.mpv.pause = True
            elif not self.isMinimized() and self._paused_by_minimize:
                self._paused_by_minimize = False
                self.mpv.pause = False

    def _refresh_time(self):
        if not self.path:
            return
        pos = self._get("time-pos")
        if pos is None:
            return
        self.position = float(pos)
        if time.monotonic() - self._last_seek_ui > 0.3:
            self.seekbar.set_state(self.position, self.duration)
        dur = self.duration
        force_h = dur >= 3600
        if self.cfg.get("remaining_time") and dur:
            right = "-" + fmt_time(max(0.0, dur - self.position), force_h)
        else:
            right = fmt_time(dur, force_h)
        self.time_lbl.setText(f"{fmt_time(self.position, force_h)} / {right}")
        self._check_intro()
        self._smtc_timeline()
        if self._ph_stop_at is not None and self.position >= self._ph_stop_at - 0.12:
            self._ph_stop_at = None
            self.mpv.pause = True

    def _check_intro(self):
        intro = self.intro_for(self.path)
        self.seekbar.intro = (intro["a"], intro["b"]) if intro else None
        if not intro or self._intro_done or self.disc:
            self.skip_btn.hide()
            return
        a, b = intro["a"], intro["b"]
        inside = a - 0.5 <= self.position < b - 1
        if inside and intro.get("auto"):
            self.skip_intro(auto=True)
        elif inside:
            if not self.skip_btn.isVisible():
                self.skip_btn.show()
                self.layout_overlays()
        else:
            if self.skip_btn.isVisible():
                self.skip_btn.hide()
            if self.position >= b:
                self._intro_done = True

    def _toggle_remaining(self):
        self.cfg["remaining_time"] = not self.cfg.get("remaining_time")
        self._refresh_time()

    # ── badges: 4K · HDR · HEVC · 5.1 ─────────────────────────
    def _clear_badges(self):
        while self.badges.count():
            w = self.badges.takeAt(0).widget()
            if w:
                w.deleteLater()

    def _update_badges(self):
        if not self.path:
            return
        self._clear_badges()
        vp = self._get("video-params", {}) or {}
        ap = self._get("audio-params", {}) or {}
        vt = next((tr for tr in self.tracks if tr.get("type") == "video" and tr.get("selected")), {})
        at = next((tr for tr in self.tracks if tr.get("type") == "audio" and tr.get("selected")), {})
        out = []
        h = int(vp.get("h") or vt.get("demux-h") or 0)
        w = int(vp.get("w") or vt.get("demux-w") or 0)
        if h > w:                      # 1.7.2: a vertical video — 736×1280 is 720p, 1080×1920 is 1080p
            w, h = h, w
        if w >= 3800 or h >= 2100:
            out.append(("4K", False))
        elif w >= 2500 or h >= 1400:
            out.append(("1440p", False))
        elif w >= 1900 or h >= 1060:
            out.append(("1080p", False))
        elif h >= 700:
            out.append(("720p", False))
        elif h:
            out.append((f"{h}p", False))
        dv = vt.get("dolby-vision-profile")
        gamma = str(vp.get("gamma") or "")
        if dv:
            out.append((f"Dolby Vision {dv}", True))
        elif gamma == "pq":
            out.append(("HDR10", True))
        elif gamma == "hlg":
            out.append(("HLG", True))
        codec = str(vt.get("codec") or "").upper().replace("H264", "AVC")
        if codec:
            out.append(({"HEVC": "HEVC", "AVC": "AVC", "AV1": "AV1", "VP9": "VP9"}.get(codec, codec[:8]), False))
        ch = int(ap.get("channel-count") or at.get("demux-channel-count") or 0)
        if ch:
            label = {1: "1.0", 2: "2.0", 3: "2.1", 6: "5.1", 7: "6.1", 8: "7.1"}.get(ch, f"{ch}ch")
            out.append((label + (" → 5.1" if audio.upmix_active(self.cfg, ch) else ""), False))
        acodec = str(at.get("codec") or "").upper()
        if acodec in ("TRUEHD", "DTS", "EAC3", "AC3", "FLAC", "OPUS", "AAC"):
            out.append(({"EAC3": "DD+", "AC3": "DD", "TRUEHD": "TrueHD"}.get(acodec, acodec), False))
        for text, hdr in out:
            lab = QLabel(text)
            lab.setObjectName("badgeHdr" if hdr else "badge")
            self.badges.addWidget(lab)

    # ── commands ──────────────────────────────────────────────
    def toggle_pause(self):
        if not self.path:
            if self.plpanel.isVisible() and self.pl.shown.items:
                self.play_row((self.plpanel.rows() or [0])[0])
            else:
                self.open_dialog()
            return
        if self._get("eof-reached") and self.paused:
            self.seek_abs(0)
        self.mpv.pause = not self.paused
        self.pulse.pulse("fa6s.pause" if not self.paused else "fa6s.play")

    def seek_rel(self, sec: float):
        if not self.path:
            return
        self.mpv.command("seek", sec, "relative+exact")
        sign = "+" if sec > 0 else "−"
        self.toast.show_text(f"{sign}{fmt_time(abs(sec))}   ·   {fmt_time(max(0.0, self.position + sec))}", 900)
        self.poke()

    # ── frames: step, number, go to, copy the time ────────────
    def fps(self) -> float:
        for name in ("container-fps", "estimated-vf-fps"):
            try:
                v = float(self._get(name, 0) or 0)
            except (TypeError, ValueError):
                v = 0.0
            if v > 0:
                return v
        return 0.0

    def frame_info(self) -> dict:
        """The frame on screen: number, exact time, I/P/B (when mpv knows it), fps."""
        pos = self._get("time-pos", None)
        try:
            pos = float(pos) if pos is not None else None
        except (TypeError, ValueError):
            pos = None
        n = self._get("estimated-frame-number", None)
        fps = self.fps()
        if n is None and pos is not None and fps:
            n = int(pos * fps + 0.5)
        ptype = ""
        try:
            info = self._get("video-frame-info", None) or {}
            ptype = str(info.get("picture-type", "") or "") if isinstance(info, dict) else ""
        except Exception:
            ptype = ""
        return {"n": None if n is None else int(n), "pos": pos, "type": ptype, "fps": fps}

    def frame_text(self) -> str:
        fi = self.frame_info()
        bits = []
        if fi["n"] is not None:
            bits.append(t("frame_n", f"{fi['n']:,}".replace(",", "\u202f")))
        bits.append(fmt_precise(fi["pos"]))
        if fi["type"]:
            bits.append(t("frame_type", fi["type"]))
        if fi["fps"]:
            bits.append(f"{fi['fps']:.3f}".rstrip("0").rstrip(".") + " fps")
        return " · ".join(bits)

    def frame_step(self, d: int):
        """. / , — one frame forward / back (pauses), then the frame's number and exact time."""
        if not self.path:
            return
        self.mpv.command("frame-step" if d > 0 else "frame-back-step")
        QTimer.singleShot(120, lambda: self.toast.show_text(self.frame_text(), 4000) if self.path else None)

    def goto_dialog(self):
        """Ctrl+G: to a frame number or a time."""
        if not self.path:
            return
        from PySide6.QtWidgets import QInputDialog
        fps = self.fps()
        cur = self.frame_info()
        text, ok = QInputDialog.getText(self, t("goto"), t("goto_q", self.frame_text()),
                                        text=fmt_precise(cur["pos"]))
        if not ok:
            return
        sec = parse_goto(text, fps)
        if sec is None:
            self.toast.show_text(t("goto_bad"), 2200)
            return
        if self.duration:
            sec = min(sec, max(0.0, self.duration - 0.001))
        # an exact seek shows the first frame that starts at or after the target: aim a quarter frame early
        self.mpv.command("seek", max(0.0, sec - (0.25 / fps if fps else 0.0005)), "absolute+exact")
        self.mpv.pause = True
        QTimer.singleShot(250, lambda: self.toast.show_text(self.frame_text(), 4000) if self.path else None)

    def copy_time(self):
        """Ctrl+Shift+C: the exact time of the frame on screen → clipboard (a trim point for ArtCore Convert)."""
        if not self.path:
            return
        fi = self.frame_info()
        txt = fmt_precise(fi["pos"])
        QApplication.clipboard().setText(txt)
        self.toast.show_text(t("time_copied", txt), 2200)

    def seek_abs(self, sec: float):
        self._ph_stop_at = None
        if self.path:
            self.mpv.command("seek", max(0.0, sec), "absolute+exact")

    def _seek_from_bar(self, sec: float, exact: bool):
        self._last_seek_ui = time.monotonic()
        self.seekbar.set_state(sec, self.duration)
        self.mpv.command("seek", sec, "absolute+exact" if exact else "absolute+keyframes")

    def _chapter_at(self, sec: float) -> tuple[int, str]:
        idx, name = -1, ""
        for i, c in enumerate(self._chapters):
            if float(c.get("time", 0)) <= sec + 0.01:
                idx, name = i, c.get("title") or ""
        return idx, name

    def _thumb_step(self) -> float:
        return max(2.0, self.duration / 400) if self.duration else 2.0

    def _thumbs_ok(self) -> bool:
        return bool(self.cfg.get("thumbs", True)) and not self.disc and os.path.isfile(self.path)

    def _seek_hover(self, sec: float, x: int):
        if sec < 0:
            self.bubble.hide()
            self._hover = (-1.0, -1)
            return
        step = self._thumb_step()
        bucket = round(sec / step) * step
        self._hover = (bucket, x)
        img = self.thumbs.request(sec, bucket) if self._thumbs_ok() else None
        self._show_preview(sec, x, img)

    def _frame_size(self) -> QSize | None:
        if not self._thumbs_ok():
            return None
        vp = self._get("video-params", {}) or {}
        w, h = int(vp.get("dw") or vp.get("w") or 16), int(vp.get("dh") or vp.get("h") or 9)
        fw = 224
        return QSize(fw, max(60, min(170, int(fw * h / max(1, w)))))

    def _show_preview(self, sec: float, x: int, img):
        idx, name = self._chapter_at(sec)
        chap = (name or t("chapter_n", idx + 1)) if idx >= 0 and len(self._chapters) > 1 else ""
        near = min(self.seekbar.marks, key=lambda m: abs(m[0] - sec), default=None)
        if near and self.duration and abs(near[0] - sec) / self.duration * self.seekbar.width() < 7:
            chap = "★ " + (near[1] or fmt_time(near[0]))
        self.bubble.want_images = self._thumbs_ok()
        self.bubble.set_content(fmt_time(sec, self.duration >= 3600), chap, img, self._frame_size())
        gp = self.seekbar.mapTo(self.stage, QPoint(x, 0))
        bx = max(6, min(self.stage.view_w - self.bubble.width() - 6, gp.x() - self.bubble.width() // 2))
        self.bubble.move(bx, gp.y() - self.bubble.height() - 6)
        self.bubble.show()
        self.bubble.raise_()

    def _thumb_ready(self, path: str, bucket: float, img):
        if self._smtc_frame == (path, bucket):
            self._smtc_frame = None
            self._smtc_track(img)
        if path == self.path and self.bubble.isVisible() and abs(bucket - self._hover[0]) < 1e-6:
            self._show_preview(bucket, self._hover[1], img)

    # ── chapters ──────────────────────────────────────────────
    def chapter_step(self, d: int) -> bool:
        if len(self._chapters) < 2:
            return False
        self.mpv.command("add", "chapter", d)
        QTimer.singleShot(200, self._announce_chapter)
        return True

    def _announce_chapter(self):
        i = self._get("chapter", -1)
        if i is not None and 0 <= i < len(self._chapters):
            name = self._chapters[i].get("title") or ""
            self.toast.show_text(t("chapter_toast", i + 1, len(self._chapters)) + (f" · {name}" if name else ""), 1600)

    def _update_chapter_label(self):
        i = self._get("chapter", -1)
        if len(self._chapters) > 1 and i is not None and 0 <= i < len(self._chapters):
            name = self._chapters[i].get("title") or ""
            self.chapter_lbl.setText(t("chapter_toast", i + 1, len(self._chapters)) + (f"  ·  {name}" if name else ""))
            self.chapter_lbl.show()
        else:
            self.chapter_lbl.hide()

    def _fill_chapters_menu(self, m: QMenu):
        cur = self._get("chapter", -1)
        grp = QActionGroup(m)
        force_h = self.duration >= 3600
        for i, c in enumerate(self._chapters):
            tm = float(c.get("time", 0))
            a = m.addAction(f"{fmt_time(round(tm), force_h)}   {c.get('title') or t('chapter_n', i + 1)}")
            a.setCheckable(True)
            a.setChecked(i == cur)
            a.triggered.connect(lambda _=False, i=i: (setattr(self.mpv, "chapter", i), self.poke()))
            grp.addAction(a)
        if not self._chapters:
            m.addAction(t("no_chapters")).setEnabled(False)

    def _chapters_popup(self, pos: QPoint):
        m = QMenu(self)
        m.setWindowFlag(Qt.WindowStaysOnTopHint, True)   # поверх полноэкранного окна (Windows)
        self._fill_chapters_menu(m)
        m.exec(pos)

    def change_volume(self, delta: int):
        if not self.path:
            return
        v = max(0, min(int(self.cfg.get("volume_max", 150)), int(round(self._get("volume", 80))) + delta))
        self.mpv.volume = v
        if self._get("mute"):
            self.mpv.mute = False
        self.toast.show_text(t("volume_v", v), 900)

    def _vol_slider(self, v: int):
        self.mpv.volume = v
        if self._get("mute") and v:
            self.mpv.mute = False

    def toggle_mute(self):
        self.mpv.mute = not self._get("mute", False)
        self.toast.show_text(t("muted") if self.mpv.mute else t("volume_v", int(self._get("volume", 0))), 900)

    def _vol_icon(self):
        v = self.vol.value()
        muted = bool(self.cfg.get("muted"))
        name = "fa6s.volume-xmark" if muted or v == 0 else "fa6s.volume-low" if v < 50 else "fa6s.volume-high"
        self.b_vol.setIcon(style.icon(name, "#ffffff"))

    def set_speed(self, s: float):
        self.mpv.speed = s
        self.toast.show_text(t("speed_v", f"{s:g}"), 900)

    def step_speed(self, up: bool):
        cur = float(self._get("speed", 1.0))
        nxt = [s for s in SPEEDS if (s > cur + 1e-6 if up else s < cur - 1e-6)]
        if nxt:
            self.set_speed(nxt[0] if up else nxt[-1])

    def toggle_fullscreen(self):
        if self.mini:                          # double-click on the mini player: back to the big window
            self.toggle_mini()
            return
        if self.isFullScreen():
            self.showMaximized() if self._was_maximized else self.showNormal()
        else:
            self._was_maximized = self.isMaximized()
            self._pl_hidden_full = self.plpanel.docked           # beside the picture only in the window
            if self._pl_hidden_full:
                self.plpanel.hide()
            self.showFullScreen()
        if not self.isFullScreen() and self._pl_hidden_full:
            self._pl_hidden_full = False
            self.plpanel.show()
            self.pl_refresh()
        self._full_icons()
        self.layout_overlays()
        self.poke()

    def _full_icons(self):
        """Both full-screen buttons (bottom bar, top right) show what a click does."""
        full = self.isFullScreen()
        for b in (self.b_full, getattr(self, "top_full", None)):
            if b is None or (b is self.b_full and self.mini):
                continue
            b.setIcon(style.icon("fa6s.compress" if full else "fa6s.expand", "#ffffff"))
            b.setToolTip(self._tip(t("fullscreen_exit"), "fullscreen") if full else self._tip(t("fullscreen"), "fullscreen"))

    def toggle_playlist(self, on: bool | None = None):
        on = not self.plpanel.isVisible() if on is None else on
        if on and self.mini:
            return
        if on and self.path and self.pl.playing in self.pl.lists:
            self.pl.view = self.pl.lists.index(self.pl.playing)      # the list with the film that is on
        self.plpanel.setVisible(on)
        if not on:
            self.plpanel.search.clearFocus()
        if not self.isFullScreen():
            self.cfg["pl_open"] = on
        self.layout_overlays()
        if on:
            self.lengths.again(self.pl.shown.items)
        self.pl_refresh()

    # ── 2.1: the playlists ────────────────────────────────────
    @property
    def playlist(self) -> list[str]:
        """The files that are played one after another."""
        return self.pl.playing.items

    def _pl_wire(self):
        p = self.plpanel
        self.lengths = Lengths(self.mpvmod)
        self._len_new: set[str] = set()                # many answers a second: the panel is updated a few times
        self._len_timer = QTimer(self)
        self._len_timer.setSingleShot(True)
        self._len_timer.setInterval(200)
        self._len_timer.timeout.connect(self._lengths_show)
        self.lengths.ready.connect(self._length_ready)
        p.play.connect(self.play_row)
        p.close_btn.clicked.connect(lambda: self.toggle_playlist(False))
        p.pin_btn.clicked.connect(lambda: self.pin_playlist())
        p.view.connect(self.pl_view)
        p.new_btn.clicked.connect(lambda: self.pl_new())
        p.rename.connect(self.pl_rename)
        p.tab_menu.connect(self._pl_tab_menu)
        p.file_menu.connect(self._pl_file_menu)
        # after the drag is over: the rows are made anew
        p.list.moved.connect(lambda rows, to: QTimer.singleShot(0, lambda: self.pl_move(rows, to)))
        p.list.dropped.connect(lambda paths, at: QTimer.singleShot(0, lambda: self.pl_add(paths, at)))
        p.add_btn.setMenu(self._lazy_menu(self._fill_pl_add))
        p.del_btn.clicked.connect(lambda: self.pl_remove())
        p.sort_btn.setMenu(self._lazy_menu(self._fill_pl_sort))
        p.more_btn.setMenu(self._lazy_menu(self._fill_pl_more))
        p.set_pinned(bool(self.cfg.get("pl_pinned")))
        self._pl_hidden_full = False                   # the pinned panel left for the full screen

    def _pl_docks(self) -> bool:
        """The panel stands beside the picture: pinned, in the ordinary window."""
        return bool(self.cfg.get("pl_pinned") and self.plpanel.isVisibleTo(self.stage) and not self.isFullScreen()
                    and not self.mini)

    def pin_playlist(self):
        on = not self.cfg.get("pl_pinned")
        self.cfg["pl_pinned"] = on
        self.cfg["pl_open"] = self.plpanel.isVisible()
        config.save(self.cfg)
        self.plpanel.set_pinned(on)
        self.layout_overlays()
        if on and not self.plpanel.docked and not self.isFullScreen():
            self.toast.show_text(t("pl_narrow"), 3000)

    def _pl_row(self) -> int:
        """The row of the open film in its list; -1 when it was taken out of it."""
        items = self.playlist
        return self.index if self.path and 0 <= self.index < len(items) and items[self.index] == self.path else -1

    def pl_refresh(self, select=(), scroll: bool = True):
        """The panel and the previous / next buttons after any change."""
        n, row = len(self.playlist), self._pl_row()
        self.b_prev.setEnabled(bool(self.path) and (self.index > 0 or (row < 0 and self.index >= 0)))
        self.b_next.setEnabled(bool(self.path) and self.index < n - 1)
        if not self.plpanel.isVisibleTo(self.stage):
            self.lengths.ask([])                       # nobody looks at the list: no files are opened for it
            return
        names = [p.name or t("pl_folder") for p in self.pl.lists]
        playing = self.pl.lists.index(self.pl.playing) if self.path and self.pl.playing in self.pl.lists else -1
        self.plpanel.set_tabs(names, self.pl.view, playing)
        shown = self.pl.shown
        self.plpanel.set_items(shown.items, row if shown is self.pl.playing else -1, self.lengths, select, scroll)
        self.lengths.ask(shown.items)

    def _length_ready(self, path: str):
        self._len_new.add(path)
        if not self._len_timer.isActive():
            self._len_timer.start()

    def _lengths_show(self):
        new, self._len_new = self._len_new, set()
        if self.plpanel.isVisible():
            self.plpanel.set_lengths(self.lengths, new)

    def play_row(self, row: int):
        """A file of the shown list: from now on this list is played."""
        if 0 <= row < len(self.pl.shown.items):
            self.pl.playing = self.pl.shown
            self.play_index(row)

    def pl_view(self, i: int):
        if 0 <= i < len(self.pl.lists):
            self.pl.view = i
            self.pl.save()
            self.plpanel.search.clear()
            self.lengths.again(self.pl.shown.items)
            self.pl_refresh()

    def _pl_edit(self, change, select=()):
        """change(list, index) → index: the shown list is edited, the film that is on keeps its place in it."""
        p = self.pl.shown
        if p is self.pl.playing:
            self.index = change(p, self.index)
        else:
            change(p, -1)
        if not p.auto:
            self.pl.save()
        self.pl_refresh(select, scroll=False)

    def _pl_expand(self, paths: list[str]) -> list[str]:
        """What is added: folders → their files (or those of their subfolders: seasons), .m3u8 → its files."""
        out: list[str] = []
        for p in paths:
            if is_url(p):
                out.append(p)
            elif os.path.isdir(p):
                p = os.path.abspath(p)
                if disc_of(p):
                    out.append(p)
                    continue
                files = media_in(p)
                if not files:
                    try:
                        subs = sorted((e.path for e in os.scandir(p) if e.is_dir()), key=natural_key)
                    except OSError:
                        subs = []
                    for s in subs:
                        files += [s] if disc_of(s) else media_in(s)
                out += files
            elif is_list_file(p):
                try:
                    out += playlists.read_m3u(p)
                except OSError:
                    pass
            elif os.path.isfile(p) and not p.lower().endswith(SUB_EXT + LIST_EXT):
                out.append(os.path.abspath(p))
        return out

    def pl_add(self, paths: list[str], at: int | None = None):
        items = self._pl_expand(paths)
        if not items:
            self.toast.show_text(t("pl_none_added"), 2000)
            return
        n = len(self.pl.shown.items)
        first = n if at is None else max(0, min(at, n))
        self._pl_edit(lambda p, i: playlists.insert(p, items, first, i), range(first, first + len(items)))
        self.plpanel.list.scrollToItem(self.plpanel.list.item(first))
        self.toast.show_text(t("pl_added", len(items)), 1500)

    def pl_remove(self):
        rows = self.plpanel.rows()
        if rows:
            left = len(self.pl.shown.items) - len(rows)
            self._pl_edit(lambda p, i: playlists.remove(p, rows, i), [min(rows[0], left - 1)] if left else ())

    def pl_clear(self):
        p = self.pl.shown
        if p.items and QMessageBox.question(self, t("pl_clear"), t("pl_clear_q", p.name or t("pl_folder"))) == QMessageBox.Yes:
            self._pl_edit(lambda q, i: playlists.remove(q, range(len(q.items)), i))

    def pl_move(self, rows: list[int], to: int):
        order = playlists.moved(len(self.pl.shown.items), rows, to)
        if order != sorted(order):
            self._pl_edit(lambda p, i: playlists.reorder(p, order, i), [order.index(r) for r in rows])

    def pl_sort(self, how: str):
        order = playlists.sorted_order(self.pl.shown.items, how, self.lengths.get)
        self._pl_edit(lambda p, i: playlists.reorder(p, order, i))

    def pl_new(self, name: str = "", items: list[str] | None = None, show: bool = True) -> PlayList:
        p = self.pl.add(self.pl.free_name(name) if name else self.pl.free_name(t("pl_base"), True), items)
        if show:
            self.pl.view = len(self.pl.lists) - 1
            self.plpanel.search.clear()
        self.pl.save()
        self.pl_refresh()
        return p

    def pl_rename(self, i: int):
        from PySide6.QtWidgets import QInputDialog
        if not 0 < i < len(self.pl.lists):
            return
        p = self.pl.lists[i]
        name, ok = QInputDialog.getText(self, t("pl_rename").rstrip("…"), t("pl_rename_q"), text=p.name)
        name = " ".join((name or "").split())[:60]
        if ok and name:
            p.name = name
            self.pl.save()
            self.pl_refresh(scroll=False)

    def pl_delete(self, i: int):
        if not 0 < i < len(self.pl.lists):
            return
        p = self.pl.lists[i]
        if p.items and QMessageBox.question(self, t("pl_delete"), t("pl_delete_q", p.name)) != QMessageBox.Yes:
            return
        self.pl.delete(p)                              # a film from it plays on, and so do the files after it
        self.pl.save()
        self.pl_refresh()

    def open_list_file(self, path: str):
        """An .m3u8 becomes a tab of its own (the same one when it is opened again) and starts playing."""
        try:
            items = playlists.read_m3u(path)
        except OSError as e:
            self.toast.show_text(t("pl_open_fail", e.strerror or e), 5000)
            return
        if not items:
            self.toast.show_text(t("pl_none_added"), 3000)
            return
        self.cfg["last_dir"] = os.path.dirname(os.path.abspath(path))
        name = os.path.splitext(os.path.basename(path))[0]
        for i, p in enumerate(self.pl.lists):
            if not p.auto and p.name == name and p.items == items:
                self.pl.view = i
                break
        else:
            self.pl_new(name, items)
        self.play_row(0)

    def pl_open_dialog(self):
        f, _ = QFileDialog.getOpenFileName(self, t("pl_open").rstrip("…"), self.cfg.get("last_dir") or "",
                                           f"{t('pl_files')} (*.m3u8 *.m3u)")
        if f:
            self.open_paths([f])

    def pl_save_dialog(self):
        p = self.pl.shown
        name = p.name or (os.path.basename(os.path.dirname(p.items[0])) if p.items else "") or t("pl_base")
        folder = os.path.dirname(p.items[0]) if p.auto and p.items and not is_url(p.items[0]) else self.cfg.get("last_dir") or ""
        f, _ = QFileDialog.getSaveFileName(self, t("pl_save").rstrip("…"),
                                           os.path.join(folder, re.sub(r'[\\/:*?"<>|]', "_", name) + ".m3u8"),
                                           f"{t('pl_files')} (*.m3u8)")
        if f:
            self.pl_save_file(f if f.lower().endswith(LIST_EXT) else f + ".m3u8")

    def pl_save_file(self, path: str):
        try:
            playlists.write_m3u(path, self.pl.shown.items, self.lengths.get, self.pl.shown.name)
            self.toast.show_text(t("pl_saved", os.path.basename(path)), 2500)
        except OSError as e:
            self.toast.show_text(t("pl_save_fail", e.strerror or e), 5000)

    # ── its menus
    def _fill_pl_add(self, m: QMenu):
        def files():
            exts = " ".join("*" + e for e in MEDIA_EXT + LIST_EXT)
            got, _ = QFileDialog.getOpenFileNames(self, t("pl_add"), self.cfg.get("last_dir") or "",
                                                  f"{t('media_files')} ({exts});;{t('all_files')} (*)")
            if got:
                self.cfg["last_dir"] = os.path.dirname(got[0])
                self.pl_add(got)

        def folder():
            d = QFileDialog.getExistingDirectory(self, t("pl_add"), self.cfg.get("last_dir") or "")
            if d:
                self.cfg["last_dir"] = d
                self.pl_add([d])

        def url():
            u = self._ask_url()
            if u:
                self.pl_add([u])
        m.addAction(style.icon("fa6s.file-video"), t("pl_add_files"), files)
        m.addAction(style.icon("fa6s.folder-open"), t("pl_add_folder"), folder)
        m.addAction(style.icon("fa6s.globe"), t("pl_add_url"), url)

    def _fill_pl_sort(self, m: QMenu):
        for how, ic in (("name", "fa6s.arrow-down-a-z"), ("date", "fa6s.calendar"), ("length", "fa6s.clock"),
                        ("reverse", "fa6s.right-left"), ("shuffle", "fa6s.shuffle")):
            if how == "reverse":
                m.addSeparator()
            m.addAction(style.icon(ic), t("pl_s_" + how), lambda how=how: self.pl_sort(how))
        m.setEnabled(len(self.pl.shown.items) > 1)

    def _fill_pl_more(self, m: QMenu):
        p = self.pl.shown
        m.addAction(style.icon("fa6s.folder-open"), t("pl_open"), self.pl_open_dialog)
        m.addAction(style.icon("fa6s.floppy-disk"), t("pl_save"), self.pl_save_dialog).setEnabled(bool(p.items))
        m.addSeparator()
        m.addAction(style.icon("fa6s.eraser"), t("pl_clear"), self.pl_clear).setEnabled(bool(p.items))
        if not p.auto:
            i = self.pl.view
            m.addAction(style.icon("fa6s.pen"), t("pl_rename"), lambda: self.pl_rename(i))
            m.addAction(style.icon("fa6s.trash"), t("pl_delete"), lambda: self.pl_delete(i))

    def _pl_tab_menu(self, i: int, pos):
        m = QMenu(self)
        m.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        m.addAction(style.icon("fa6s.plus"), t("pl_new"), lambda: self.pl_new())
        if i > 0:
            m.addSeparator()
            m.addAction(style.icon("fa6s.pen"), t("pl_rename"), lambda: self.pl_rename(i))
            m.addAction(style.icon("fa6s.trash"), t("pl_delete"), lambda: self.pl_delete(i))
        m.exec(pos)

    def _pl_file_menu(self, pos):
        rows = self.plpanel.rows()
        m = QMenu(self)
        m.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        if not rows:
            self._fill_pl_add(m)
            m.exec(pos)
            return
        items = [self.pl.shown.items[r] for r in rows]
        n = len(self.pl.shown.items)
        m.addAction(style.icon("fa6s.play"), t("pl_play"), lambda: self.play_row(rows[0]))
        m.addSeparator()
        for key, ic, to, on in (("pl_up", "fa6s.arrow-up", rows[0] - 1, rows[0] > 0),
                                ("pl_down", "fa6s.arrow-down", rows[-1] + 2, rows[-1] < n - 1),
                                ("pl_first", "fa6s.angles-up", 0, rows != list(range(len(rows)))),
                                ("pl_last", "fa6s.angles-down", n, rows != list(range(n - len(rows), n)))):
            m.addAction(style.icon(ic), t(key), lambda to=to: self.pl_move(rows, to)).setEnabled(on)
        m.addSeparator()
        sub = m.addMenu(style.icon("fa6s.list-ul"), t("pl_to"))
        for p in self.pl.lists[1:]:
            if p is not self.pl.shown:
                sub.addAction(p.name.replace("&", "&&"), lambda p=p: self._pl_copy(items, p))
        sub.addSeparator()
        sub.addAction(style.icon("fa6s.plus"), t("pl_new"), lambda: self._pl_copy(items, None))
        if len(items) == 1 and not is_url(items[0]):
            m.addAction(style.icon("fa6s.folder-open"), t("show_in_folder"), lambda: winint.show_in_explorer(items[0]))
        m.addSeparator()
        m.addAction(style.icon("fa6s.minus"), t("pl_remove") + "\tDel", self.pl_remove)
        m.exec(pos)

    def _pl_copy(self, items: list[str], to: PlayList | None):
        if to is None:
            to = self.pl_new(items=items, show=False)
        else:
            to.items += items
            self.pl.save()
            self.pl_refresh(scroll=False)
        self.toast.show_text(t("pl_to_done", to.name, len(items)), 2000)

    def toggle_on_top(self):
        on = not self.cfg.get("on_top")
        self.cfg["on_top"] = on
        geo = self.geometry()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, on)
        self.show()
        self.setGeometry(geo)
        self.toast.show_text(t("on_top_on") if on else t("on_top_off"))

    def screenshot(self):
        if not self.path:
            return
        try:
            folder = self._get("screenshot-directory") or ""
            if folder:
                os.makedirs(os.path.expanduser(folder), exist_ok=True)
            self.mpv.command("screenshot", "subtitles" if self.cfg.get("screenshot_subs", True) else "video")
            self.toast.show_text(t("shot_saved", folder or "~"), 2200)
        except Exception as e:
            self.toast.show_text(t("shot_fail", e), 2500)

    def _hdr_kind(self, vp: dict | None):
        """False | True (HDR10 / HLG) | "dovi" (Dolby Vision) — for the previews and the sheet of frames."""
        vt = next((tr for tr in self.tracks if tr.get("type") == "video" and tr.get("selected")), {})
        if vt.get("dolby-vision-profile"):
            return "dovi"
        return str((vp or {}).get("gamma") or "") in ("pq", "hlg")

    def sheet_dialog(self):
        """A sheet of frames from the whole video in one picture (Ctrl+Shift+S)."""
        if not self.path or not os.path.exists(self.path):          # a local file only (not a stream)
            return None
        from .dialogs import SheetDialog
        vp = self._get("video-params", {}) or {}
        d = SheetDialog(self, self.path, self._hdr_kind(vp))
        self._sheet_dlg = d
        d.show()
        return d

    def toggle_stats(self):
        try:
            self.mpv.command("script-binding", "stats/display-stats-toggle")
        except Exception:
            self.toast.show_text(t("stats_na"))

    def show_prompt(self):
        """Промт, вшитый в метаданные файла (поле comment/description) — показываем с копированием."""
        md = self._get("metadata", {}) or {}
        text = ""
        if isinstance(md, dict):
            low = {str(k).lower(): v for k, v in md.items()}
            text = str(low.get("comment") or low.get("description") or "").strip()
        if not text:
            self.toast.show_text(t("prompt_na"))
            return
        from .dialogs import PromptDialog
        PromptDialog(text, self).exec()

    def cycle(self, kind: str):
        items = [tr for tr in self.tracks if tr.get("type") == kind]
        if not items:
            self.toast.show_text(t("no_audio") if kind == "audio" else t("no_subs"))
            return
        if kind == "audio":
            self.mpv.command("cycle", "aid")
        else:
            ids = [0] + [tr["id"] for tr in items]
            cur = self._get("sid", 0) or 0
            self.set_sid(ids[(ids.index(cur) + 1) % len(ids)] if cur in ids else ids[-1])
        QTimer.singleShot(150, lambda: self._announce_track(kind))

    def _announce_track(self, kind: str):
        sel = next((tr for tr in self._get("track-list", []) if tr.get("type") == kind and tr.get("selected")), None)
        label = self._track_label(sel) if sel else t("off")
        self.toast.show_text((t("audio") if kind == "audio" else t("subs")) + ": " + label, 1500)

    # ── smooth motion / picture ──────────────────────────────
    def apply_smooth(self):
        on = bool(self.cfg.get("smooth"))
        try:
            if on:
                scr = self.screen() or QApplication.primaryScreen()
                fps = float(scr.refreshRate()) if scr else 60.0
                self.mpv["display-fps-override"] = fps if fps > 20 else 60.0
                self.mpv.video_sync = "display-resample"
                self.mpv.interpolation = True
                self.mpv.tscale = "oversample"
            else:
                self.mpv.video_sync = "audio"
                self.mpv.interpolation = False
        except Exception:
            pass

    def toggle_smooth(self):
        self.cfg["smooth"] = not self.cfg.get("smooth")
        config.save(self.cfg)
        self.apply_smooth()
        self.toast.show_text(t("smooth_on") if self.cfg["smooth"] else t("smooth_off"), 1600)

    def moveEvent(self, e):
        super().moveEvent(e)
        if self.cfg.get("smooth"):              # another monitor may have another refresh rate
            scr = self.screen()
            fps = float(scr.refreshRate()) if scr else 0
            if fps > 20 and abs(fps - getattr(self, "_fps", 0)) > 0.5:
                self._fps = fps
                try:
                    self.mpv["display-fps-override"] = fps
                except Exception:
                    pass

    PICTURE = ("brightness", "contrast", "saturation", "gamma")

    def apply_picture(self):
        pic = self.cfg.get("picture", {}) or {}
        for k in self.PICTURE:
            try:
                setattr(self.mpv, k, int(pic.get(k, 0)))
            except Exception:
                pass

    def picture_dialog(self):
        from .dialogs import PictureDialog
        old = dict(self.cfg.get("picture", {}) or {})
        d = PictureDialog(self.cfg, self)
        d.changed.connect(self.apply_picture)
        if not d.exec():
            self.cfg["picture"] = old
            self.apply_picture()
        config.save(self.cfg)

    # ── mini player ──────────────────────────────────────────
    def toggle_mini(self):
        from PySide6.QtCore import QRect
        if self.isFullScreen():
            self.toggle_fullscreen()
        geo_list = self.cfg.get("mini_geometry") or []
        if not self.mini:
            self._normal_geo = (self.geometry(), self.isMaximized())
            self.mini = True
            self._pl_before_mini = self.plpanel.isVisible()
            self.plpanel.hide()
            self.setWindowFlag(Qt.FramelessWindowHint, True)
            self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
            self.setMinimumSize(240, 135)
            self.showNormal()
            scr = (self.screen() or QApplication.primaryScreen()).availableGeometry()
            if len(geo_list) == 4 and scr.intersects(QRect(*geo_list)):
                self.setGeometry(QRect(*geo_list))
            else:
                vp = self._get("video-params", {}) or {}
                w = 480
                h = int(w * int(vp.get("dh") or 9) / max(1, int(vp.get("dw") or 16)))
                self.setGeometry(scr.right() - w - 24, scr.bottom() - h - 24, w, h)
            self.top.hide()
            self._mini_controls(True)
            self.video.drag_window = True
            self._grip.show()
        else:
            self.cfg["mini_geometry"] = [self.x(), self.y(), self.width(), self.height()]
            self.mini = False
            self._mini_controls(False)
            self.video.drag_window = False
            self._grip.hide()
            self.setWindowFlag(Qt.FramelessWindowHint, False)
            self.setWindowFlag(Qt.WindowStaysOnTopHint, bool(self.cfg.get("on_top")))
            self.setMinimumSize(560, 340)
            geo, maxed = self._normal_geo or (None, False)
            self.show()
            if geo is not None:
                self.setGeometry(geo)
            if maxed:
                self.showMaximized()
            if self._pl_before_mini:
                self.toggle_playlist(True)
        self.show()
        config.save(self.cfg)
        self.layout_overlays()
        self.poke()

    def _mini_controls(self, mini: bool):
        """The mini player keeps only what fits: seek bar, play, time, volume button, back to big."""
        for b in (self.b_prev, self.b_back, self.b_fwd, self.b_next, self.vol, self.b_speed, self.b_audio,
                  self.b_subs, self.b_list, self.b_more):
            b.setVisible(not mini)
        self.b_full.setIcon(style.icon("fa6s.up-right-and-down-left-from-center" if mini else "fa6s.expand", "#ffffff"))
        self.b_full.setToolTip(t("mini_back") + " (Esc)" if mini else self._tip(t("fullscreen"), "fullscreen"))
        self.ctl.layout().setContentsMargins(8, 18, 8, 4) if mini else self.ctl.layout().setContentsMargins(16, 30, 16, 10)

    # ── opening titles of series ─────────────────────────────
    def _folder_of(self, path: str) -> str:
        return os.path.normcase(os.path.dirname(os.path.abspath(path))) if path else ""

    def intro_for(self, path: str) -> dict | None:
        it = (self.cfg.get("intros", {}) or {}).get(self._folder_of(path))
        if it and it.get("b", 0) > it.get("a", 0):
            return it
        return None

    def mark_intro(self, which: str):
        if not self.path:
            return
        key = self._folder_of(self.path)
        intros = self.cfg.setdefault("intros", {})
        it = dict(intros.get(key) or {"a": 0.0, "b": 0.0, "auto": False})
        it[which] = round(self.position, 1)
        if which == "a" and it.get("b", 0) <= it["a"]:
            it["b"] = 0.0
        intros[key] = it
        config.save(self.cfg)
        self._intro_done = True                  # don't jump while marking
        if it["b"] > it["a"]:
            self.toast.show_text(t("intro_saved", fmt_time(it["a"]), fmt_time(it["b"])), 3000)
        else:
            self.toast.show_text(t("intro_start_set", fmt_time(it["a"])), 2500)
        self._check_intro()

    def forget_intro(self):
        (self.cfg.get("intros", {}) or {}).pop(self._folder_of(self.path), None)
        config.save(self.cfg)
        self.seekbar.intro = None
        self.skip_btn.hide()
        self.toast.show_text(t("intro_forgot"))

    def toggle_intro_auto(self):
        it = self.intro_for(self.path)
        if not it:
            return
        it["auto"] = not it.get("auto")
        config.save(self.cfg)
        self.toast.show_text(t("intro_auto_on") if it["auto"] else t("intro_auto_off"))

    def skip_intro(self, auto: bool = False):
        it = self.intro_for(self.path)
        if not it:
            return
        self._intro_done = True
        self.skip_btn.hide()
        self.seek_abs(it["b"])
        self.toast.show_text(t("intro_skipped"), 1500)

    def _fill_intro_menu(self, m: QMenu):
        it = self.intro_for(self.path)
        m.addAction(style.icon("fa6s.flag"), t("intro_mark_a", fmt_time(self.position)), lambda: self.mark_intro("a"))
        m.addAction(style.icon("fa6s.flag-checkered"), t("intro_mark_b", fmt_time(self.position)), lambda: self.mark_intro("b"))
        if it:
            m.addSeparator()
            m.addAction(t("intro_current", fmt_time(it["a"]), fmt_time(it["b"]))).setEnabled(False)
            a = m.addAction(t("intro_auto"), self.toggle_intro_auto)
            a.setCheckable(True)
            a.setChecked(bool(it.get("auto")))
            m.addAction(style.icon("fa6s.trash"), t("intro_forget"), self.forget_intro)
        m.addSeparator()
        m.addAction(t("intro_hint")).setEnabled(False)

    # ── audio delay / A-B repeat ─────────────────────────────
    def shift_audio(self, v: float | None):
        cur = float(self._get("audio-delay", 0))
        self.mpv.audio_delay = 0 if v is None else round(cur + v, 3)
        self.toast.show_text(t("audio_delay", f"{float(self._get('audio-delay', 0)):+.2f}"), 1300)

    def ab_step(self):
        """B: set A → set B (repeat starts) → clear."""
        if not self.path:
            return
        a, b = self.seekbar.loop
        pos = self.position
        if a is None:
            self.mpv["ab-loop-a"] = pos
            self.seekbar.loop = (pos, None)
            self.toast.show_text(t("ab_a", fmt_time(pos)), 1800)
        elif b is None:
            if pos <= a + 0.3:
                self.toast.show_text(t("ab_after_a"), 1800)
                return
            self.mpv["ab-loop-b"] = pos
            self.seekbar.loop = (a, pos)
            self.toast.show_text(t("ab_on", fmt_time(a), fmt_time(pos)), 2200)
        else:
            self.clear_ab()
        self.seekbar.update()

    def clear_ab(self, quiet: bool = False):
        try:
            self.mpv["ab-loop-a"] = "no"
            self.mpv["ab-loop-b"] = "no"
        except Exception:
            pass
        had = self.seekbar.loop[0] is not None
        self.seekbar.loop = (None, None)
        self.seekbar.update()
        if had and not quiet:
            self.toast.show_text(t("ab_off"), 1300)

    # ── cut the A–B segment / hand the file to ArtCore Convert ─
    def _clip_streams(self) -> tuple[str, bool, bool]:
        """(ffmpeg -map for the audio on now, has a real video track, HDR picture)."""
        tracks = self._get("track-list", []) or []
        sel = next((tr for tr in tracks if tr.get("type") == "audio" and tr.get("selected")), None)
        if sel and not sel.get("external") and sel.get("ff-index") is not None:
            amap = f"0:{int(sel['ff-index'])}"
        else:
            amap = "0:a:0?"
        has_video = any(tr.get("type") == "video" and not tr.get("albumart") for tr in tracks)
        vp = self._get("video-params", {}) or {}
        hdr = str(vp.get("gamma", "")).lower() in ("pq", "hlg") if isinstance(vp, dict) else False
        return amap, has_video, hdr

    def cut_clip(self):
        """Menu → Cut clip…: the A–B segment into a file (ffmpeg)."""
        if not self.path or self.disc or not os.path.isfile(self.path):
            self.toast.show_text(t("clip_no_file"), 2600)
            return
        a, b = self.seekbar.loop
        if a is None or b is None:
            self.toast.show_text(t("clip_need_ab"), 3000)
            return
        dlg = getattr(self, "_clip_dlg", None)
        if dlg is not None and dlg.isVisible():          # one at a time
            dlg.raise_()
            dlg.activateWindow()
            return
        from . import clip
        ff = clip.find_ffmpeg(self.cfg) or clip.ask_ffmpeg(self, self.cfg)
        if not ff:
            return
        amap, has_video, hdr = self._clip_streams()
        self._clip_dlg = clip.ClipDialog(self, ff, self.path, a, b, self.cfg,
                                         audio_map=amap, has_video=has_video, hdr=hdr)
        self._clip_dlg.show()

    def open_in_convert(self):
        """Menu → Open in ArtCore Convert: the current file in one action."""
        if not self.path or not os.path.isfile(self.path):
            self.toast.show_text(t("clip_no_file"), 2600)
            return
        from PySide6.QtCore import QProcess
        from . import clip
        exe = clip.find_convert(self.cfg) or clip.ask_convert(self, self.cfg)
        if not exe:
            return
        args = [self.path]
        a, b = self.seekbar.loop
        if a is not None and b is not None:            # the A–B segment opens on Convert's Trim tab
            args += [f"--start={a:.3f}", f"--end={b:.3f}"]       # "=" form: an older Convert simply ignores them
        if not QProcess.startDetached(exe, args, os.path.dirname(exe)):
            self.toast.show_text(t("convert_fail"), 3000)

    # ── menus ─────────────────────────────────────────────────
    @staticmethod
    def _track_label(tr: dict) -> str:
        parts = []
        if tr.get("title"):
            parts.append(str(tr["title"]))
        lang = tr.get("lang")
        if lang and (not parts or lang_name(lang).lower() not in parts[0].lower()):
            parts.append(lang_name(lang))
        meta = []
        if tr.get("codec"):
            meta.append(str(tr["codec"]).upper().replace("SUBRIP", "SRT").replace("HDMV_PGS_SUBTITLE", "PGS"))
        ch = tr.get("demux-channel-count")
        if ch:
            meta.append({1: "1.0", 2: "2.0", 6: "5.1", 8: "7.1"}.get(int(ch), f"{ch}ch"))
        flags = []
        if tr.get("forced"):
            flags.append(t("forced"))
        if tr.get("external"):
            flags.append(t("external"))
        name = " · ".join(parts) or f"#{tr.get('id')}"
        tail = ", ".join(meta + flags)
        return f"{name}  ({tail})" if tail else name

    def _fill_tracks(self, m: QMenu, kind: str):
        items = [tr for tr in self.tracks if tr.get("type") == kind]
        grp = QActionGroup(m)
        if kind == "sub":
            a = m.addAction(t("off"))
            a.setCheckable(True)
            a.setChecked(not any(tr.get("selected") for tr in items))
            a.triggered.connect(lambda: self.set_sid(0))
            grp.addAction(a)
        for tr in items:
            a = m.addAction(self._track_label(tr))
            a.setCheckable(True)
            a.setChecked(bool(tr.get("selected")))
            pick = self.set_sid if kind == "sub" else (lambda i: setattr(self.mpv, "aid", i))
            a.triggered.connect(lambda _=False, i=tr["id"], pick=pick: pick(i))
            grp.addAction(a)
        if kind == "audio" and not items:
            m.addAction(t("no_audio")).setEnabled(False)

    def apply_audio(self, quiet: bool = False):
        """Sound mode + equalizer → mpv's audio filter chain (rebuilt when the channel count changes)."""
        c = self._draft or self.cfg
        ap = self._get("audio-params", {}) or {}
        ch = int(ap.get("channel-count") or 2)
        layout = str(ap.get("channels") or "")
        at = next((tr for tr in self.tracks if tr.get("type") == "audio" and tr.get("selected")), {})
        if audio.passthrough(self.cfg, str(at.get("codec") or "")):
            af = ""                                   # an undecoded stream takes no filters
        else:
            af = audio.build(c.get("audio_mode", "off"), c.get("eq", [0] * 10), ch, layout, audio.upmix_active(c, ch), c)
        if af == self._af:
            return
        try:
            self.mpv.af = af
            self._af = af
        except Exception as e:
            self._af = None
            if not quiet:
                self.toast.show_text(t("af_fail", e), 2500)

    def set_audio_mode(self, mode: str):
        self.cfg["audio_mode"] = mode
        config.save(self.cfg)
        self.apply_audio()
        self.toast.show_text(t("sound") + ": " + t("am_" + mode), 1500)

    def _fill_sound_menu(self, m: QMenu):
        grp = QActionGroup(m)
        cur = self.cfg.get("audio_mode", "off")
        for mode in audio.MODES:
            a = m.addAction(t("am_" + mode))
            a.setCheckable(True)
            a.setChecked(mode == cur)
            a.setToolTip(t("am_" + mode + "_tip"))
            a.triggered.connect(lambda _=False, md=mode: self.set_audio_mode(md))
            grp.addAction(a)
        m.setToolTipsVisible(True)
        m.addSeparator()
        eq_on = any(self.cfg.get("eq", [0] * 10))
        m.addAction(style.icon("fa6s.sliders", "#6ea8fe" if eq_on else style.TEXT),
                    t("equalizer") + ("  ✓" if eq_on else "") + "…" + self._mk("eq"), self.equalizer_dialog)

    def equalizer_dialog(self):
        from .dialogs import EqualizerDialog
        old = list(self.cfg.get("eq", [0] * 10))
        d = EqualizerDialog(self.cfg, self)
        d.changed.connect(lambda: self.apply_audio())
        if not d.exec():
            self.cfg["eq"] = old
            self.apply_audio()
        config.save(self.cfg)

    def _fill_audio_menu(self, m: QMenu):
        self._fill_tracks(m, "audio")
        m.addSeparator()
        self._fill_sound_menu(m.addMenu(style.icon("fa6s.wave-square"), t("sound")))
        d = m.addMenu(style.icon("fa6s.clock"), t("audio_delay", f"{float(self._get('audio-delay', 0)):+.2f}"))
        for v, txt in ((-0.1, "−0.1 s" + self._mk("adelay_down")), (-0.05, "−0.05 s"), (0.05, "+0.05 s"),
                       (0.1, "+0.1 s" + self._mk("adelay_up"))):
            d.addAction(txt, lambda v=v: self.shift_audio(v))
        d.addAction(t("reset"), lambda: self.shift_audio(None))
        ch = m.addMenu(style.icon("fa6s.circle-nodes"), t("ch_menu"))
        self._radio(ch, [(v, t(k)) for v, k in CHANNEL_KEYS], self.cfg.get("audio_channels", "auto-safe"),
                    self.set_channels)
        up = m.addAction(style.icon("fa6s.expand", style.ACCENT_LIGHT if self.cfg.get("upmix") else style.TEXT),
                         t("upmix") + self._mk("upmix"), self.toggle_upmix)
        up.setCheckable(True)
        up.setChecked(bool(self.cfg.get("upmix")))
        dev = m.addMenu(style.icon("fa6s.volume-high"), t("adevice"))
        devs = [("auto", t("adevice_auto"))] + [(str(d.get("name")), str(d.get("description") or d.get("name")))
                                               for d in (self._get("audio-device-list", []) or [])
                                               if d.get("name") and d.get("name") != "auto"]
        self._radio(dev, devs, self.cfg.get("audio_device", "auto"),
                    lambda v: self.set_audio_device(v, dict(devs).get(v, v)))
        m.addSeparator()
        m.addAction(style.icon("fa6s.file-audio"), t("load_audio"), self._load_audio)

    def _fill_subs_menu(self, m: QMenu):
        self._fill_tracks(m, "sub")
        m.addSeparator()
        m.addAction(style.icon("fa6s.file-lines"), t("load_subs"), self._load_subs)
        self._fill_sub2_menu(m.addMenu(style.icon("fa6s.clone"), t("sub2_menu") + self._mk("subs2")))
        if self.path:
            m.addAction(style.icon("fa6s.align-left"), t("ph_menu") + self._mk("phrases"), self.phrases_dialog)
        d = m.addMenu(style.icon("fa6s.clock"), t("sub_delay", f"{float(self._get('sub-delay', 0)):+.1f}"))
        for v, txt in ((-0.5, "−0.5 s" + self._mk("sdelay_down")), (-0.1, "−0.1 s" + self._mk("sdelay_down1")),
                       (0.1, "+0.1 s" + self._mk("sdelay_up1")), (0.5, "+0.5 s" + self._mk("sdelay_up"))):
            d.addAction(txt, lambda v=v: self.shift_sub(v))
        d.addAction(t("reset"), lambda: self.shift_sub(None))
        sz = m.addMenu(style.icon("fa6s.text-height"), t("sub_size"))
        scur = float(self._get("sub-scale", 1.0) or 1.0)
        sizes = (0.8, 0.9, 1.0, 1.15, 1.3, 1.5)
        self._radio(sz, [(v, f"{int(round(v * 100))} %") for v in sizes], min(sizes, key=lambda v: abs(v - scur)),
                    self.set_sub_scale)
        cp = m.addMenu(style.icon("fa6s.language"), t("codepage"))
        self._radio(cp, [(c, n or t("cp_auto")) for c, n in CODEPAGES], self.cfg.get("sub_codepage", "auto"),
                    self.set_codepage)
        m.addSeparator()
        m.addAction(style.icon("fa6s.gear"), t("tab_subs") + " — " + t("settings").lower() + "…",
                    lambda: self.settings_dialog("p_look"))

    # ── the second subtitles ──────────────────────────────────
    def _new_track_state(self):
        """Another file: no lines, no second subtitles of the old one."""
        self._sub2_own = None
        self._sub2_text = ""
        self._forget_phrases()
        self._draw_sub2()
        self.bookmarks_changed()

    def _forget_phrases(self):
        self._ph_run += 1                       # a reading in progress is not wanted any more
        self.phrases, self.phrases_error, self._ph_key, self._ph_then, self._ph_stop_at = None, "", None, None, None
        dlg = getattr(self, "_ph_dlg", None)
        if dlg is not None and self.path:
            self.read_phrases()
        self.phrases_ready.emit()

    def _sub2_wanted(self) -> int:
        """The track to show as the second one, 0 = none."""
        if not self.path or not (self.cfg.get("sub2") or self._sub2_own):
            return 0
        subs = [tr for tr in self.tracks if tr.get("type") == "sub"]
        sid = self._get("sid", 0)
        main = next((tr for tr in subs if tr.get("id") == sid), None)
        if self._sub2_own is not None:
            return int(self._sub2_own) if any(tr["id"] == self._sub2_own for tr in subs) and self._sub2_own != sid else 0
        if main is None:
            return 0
        for lang in (x.strip() for x in str(self.cfg.get("sub2_langs", "")).split(",")):
            name = lang_name(lang).lower() if lang else ""
            same = [tr for tr in subs if tr is not main and tr.get("lang") and name == lang_name(str(tr["lang"])).lower()]
            if name and name == lang_name(str(main.get("lang") or "")).lower():
                continue                                       # the main ones are in this language already
            if same:
                return int(min(same, key=lambda tr: bool(tr.get("forced")))["id"])
        return 0

    def set_sid(self, track: int):
        """The main subtitles (0 = off). mpv passes over a track that is in use as the second one: free it first."""
        if track and track == getattr(self, "_sub2_now", 0):
            self._sub2_now = 0
            self._sub2_own = None
            self._set("secondary-sid", "no")
        self.mpv.sid = track or "no"

    def _pick_sub2(self):
        want = self._sub2_wanted()
        if want == getattr(self, "_sub2_now", None):
            return
        self._sub2_now = want
        tr = next((x for x in self.tracks if x.get("type") == "sub" and x.get("id") == want), {})
        self._sub2_pics = str(tr.get("codec") or "") in PICTURE_SUBS
        self._set("secondary-sub-visibility", self._sub2_pics)     # text is drawn here, in its own size and colour
        self._set("secondary-sid", want or "no")
        if not want:
            self._sub2_text = ""
            self._draw_sub2()

    def _sub2_shown(self) -> bool:
        return bool(getattr(self, "_sub2_now", 0)) and (self.paused or not self.cfg.get("sub2_pause"))

    def _draw_sub2(self):
        """mpv draws the second subtitles in the look of the main ones; as an overlay they have their own."""
        text = self._sub2_text if self._sub2_shown() and not getattr(self, "_sub2_pics", False) else ""
        c = self.cfg
        data = ""
        if text:
            col = str(c.get("sub2_color", "#FFE94D")).lstrip("#")
            size = 46 * float(c.get("sub2_scale", 0.8))
            top = c.get("sub2_pos", "top") != "bottom"
            y = 16 if top else int(720 * getattr(self, "_sub_base", 100) / 100) - 18
            if top and self.top.isVisible() and self.stage.height():
                y = max(y, int(720 * 62 / self.stage.height()))        # under the title while it is shown
            body = text.replace("\\", "\\\u2060").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")
            data = (f"{{\\an{8 if top else 2}\\pos(640,{y})\\fn{c.get('sub_font') or 'sans-serif'}\\fs{size:.0f}"
                    f"\\b{1 if c.get('sub_bold') else 0}\\bord{self.SUB_BORDERS.get(c.get('sub_border', 'normal'), 2.6)}\\shad1"
                    f"\\1c&H{col[4:6]}{col[2:4]}{col[0:2]}&\\3c&H000000&}}" + body)
        if data == getattr(self, "_sub2_drawn", ""):
            return
        self._sub2_drawn = data
        try:
            self.mpv.command("osd-overlay", 7, "ass-events" if data else "none", data, 1280, 720)
        except Exception:
            pass

    def toggle_sub2(self):
        if not self.path:
            return
        if self._sub2_now:
            self.set_sub2(0)
            return
        self._sub2_own = None
        self.cfg["sub2"] = True
        config.save(self.cfg)
        self._pick_sub2()
        if not self._sub2_now:
            self.toast.show_text(t("sub2_none", self.cfg.get("sub2_langs", "")), 2400)
        else:
            self._sub2_toast()

    def set_sub2(self, track):
        """None = by language, 0 = off, a number = this track (for this file)."""
        self._sub2_own = track if track else None
        self.cfg["sub2"] = track != 0
        config.save(self.cfg)
        self._pick_sub2()
        self._sub2_toast()

    def _sub2_toast(self):
        tr = next((x for x in self.tracks if x.get("type") == "sub" and x.get("id") == self._sub2_now), None)
        self.toast.show_text(t("sub2_on", self._track_label(tr)) if tr else t("sub2_off"), 1600)

    def _fill_sub2_menu(self, m: QMenu):
        sid = self._get("sid", 0)
        items = [(0, t("off")), (None, t("sub2_auto"))]
        cur = 0 if not self.cfg.get("sub2") else self._sub2_own
        self._radio(m, items, cur, self.set_sub2)
        m.addSeparator()
        self._radio(m, [(tr["id"], self._track_label(tr)) for tr in self.tracks
                        if tr.get("type") == "sub" and tr["id"] != sid], cur, self.set_sub2)
        m.addSeparator()
        m.addAction(style.icon("fa6s.gear"), t("settings") + "…", lambda: self.settings_dialog("p_second"))

    # ── lines of the subtitles ────────────────────────────────
    def sub_time(self) -> float:
        """The place of the film in the time of the subtitles."""
        pos = self._get("time-pos")
        return float(pos if pos is not None else self.position) - float(self._get("sub-delay", 0) or 0)

    def read_phrases(self):
        """The lines of the main subtitle track, in a thread; phrases_ready when they are here."""
        tr = next((x for x in self.tracks if x.get("type") == "sub" and x.get("selected")
                   and x.get("id") == self._get("sid", 0)), None)
        if tr is None:
            self.phrases, self.phrases_error = None, t("ph_off")
            self.phrases_ready.emit()
            return
        key = (self.path, tr["id"])
        if key == self._ph_key:
            return
        self._ph_key = key
        self._ph_run += 1
        run, path = self._ph_run, self.path
        self.phrases, self.phrases_error = None, ""
        ext, codec = str(tr.get("external-filename") or ""), str(tr.get("codec") or "")
        number, cp = int(tr.get("src-id") or 0), str(self.cfg.get("sub_codepage", "auto"))
        last = [-1]

        def part(x: float):
            n = int(x * 100)
            if n != last[0]:
                last[0] = n
                self.phrases_part.emit(n)

        def work():
            lines, err = None, ""
            try:
                if codec in PICTURE_SUBS:
                    raise phrases.NoText(codec)
                if tr.get("external") and ext.lower().endswith((".srt", ".vtt", ".ass", ".ssa")):
                    lines = phrases.from_file(ext, cp)
                elif not tr.get("external") and path.lower().endswith((".mkv", ".mk3d", ".webm", ".mka")):
                    lines = phrases.from_mkv(path, number, lambda: run != self._ph_run, part)
                else:
                    err = t("ph_format")
            except phrases.NoText:
                err = t("ph_pictures")
            except Exception:
                err = t("ph_format")
            try:
                self._phrases_got.emit(run, lines, err)
            except RuntimeError:                      # the window is gone
                pass
        import threading
        threading.Thread(target=work, daemon=True, name="phrases").start()
        self.phrases_ready.emit()

    def _phrases_read(self, run: int, lines, err: str):
        if run != self._ph_run:
            return
        self.phrases, self.phrases_error = lines, err
        self.phrases_ready.emit()
        then, self._ph_then = self._ph_then, None
        if then is not None and lines:
            self._step_in_list(then)

    def go_phrase(self, i: int, stop: bool = False):
        if not self.phrases or not 0 <= i < len(self.phrases):
            return
        ln = self.phrases[i]
        delay = float(self._get("sub-delay", 0) or 0)
        self.seek_abs(ln.start + delay - float(self.cfg.get("phrase_lead", 0.2)))
        if stop and self.cfg.get("phrase_pause"):
            self._ph_stop_at = ln.end + delay
        self.toast.show_text(ln.text, 1500)

    def phrase_step(self, d: int):
        """1 the next line, -1 the one before, 0 the current one again."""
        if not self.path:
            return
        if self.phrases is None and not self.phrases_error:
            self.read_phrases()
        if self.phrases:
            self._step_in_list(d)
        elif self.phrases_error:                     # pictures or another container: mpv knows the lines it has read
            if not self._get("sid", 0):
                self.toast.show_text(t("ph_off"), 1800)
                return
            self._ph_stop_at = None
            self.mpv.command("sub-seek", d)
        else:
            self._ph_then = d                         # as soon as they are read

    def _step_in_list(self, d: int):
        now = self.sub_time()
        if d < 0:                                     # we land a moment before the line: that is still this line
            now += float(self.cfg.get("phrase_lead", 0.2))
        elif d > 0:
            now += float(self.cfg.get("phrase_lead", 0.2)) + 0.05
        else:
            now += float(self.cfg.get("phrase_lead", 0.2))
        i = phrases.step(self.phrases, now, d)
        if i < 0:
            self.toast.show_text(t("ph_no_more"), 1500)
            return
        self.go_phrase(i, stop=d == 0)
        if d == 0 and self.paused:
            self.mpv.pause = False

    def phrases_dialog(self):
        if not self.path:
            return None
        dlg = getattr(self, "_ph_dlg", None)
        if dlg is None:
            from .lists import PhrasesDialog
            self.read_phrases()
            dlg = self._ph_dlg = PhrasesDialog(self)
            dlg.destroyed.connect(lambda: setattr(self, "_ph_dlg", None))
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        return dlg

    # ── bookmarks ─────────────────────────────────────────────
    def add_bookmark(self):
        if not self.path:
            return
        sec, name = float(self._get("time-pos", self.position) or 0), ""
        if self.cfg.get("bookmark_ask"):
            from PySide6.QtWidgets import QInputDialog
            name, ok = QInputDialog.getText(self, t("bm_add"), t("bm_name"))
            if not ok:
                return
        if config.add_bookmark(self.cfg, self.path, sec, name.strip()):
            self.toast.show_text(t("bm_set", name.strip() or fmt_time(sec)), 1600)
            self.bookmarks_changed()
        else:
            self.toast.show_text(t("bm_there"), 1600)

    def bookmarks_changed(self):
        marks = config.bookmarks(self.cfg, self.path) if self.path and self.cfg.get("bookmark_marks", True) else []
        self.seekbar.marks = [(m["t"], m.get("name", "")) for m in marks]
        self.seekbar.update()
        config.save(self.cfg)
        dlg = getattr(self, "_bm_dlg", None)
        if dlg is not None:
            dlg.fill()

    def bookmark_step(self, d: int):
        marks = config.bookmarks(self.cfg, self.path) if self.path else []
        pos = self.position
        nxt = [m for m in marks if (m["t"] > pos + 0.5 if d > 0 else m["t"] < pos - 1.5)]
        if not nxt:
            self.toast.show_text(t("bm_no_more"), 1500)
            return
        m = nxt[0] if d > 0 else nxt[-1]
        self.seek_abs(m["t"])
        self.toast.show_text("★ " + (m.get("name") or fmt_time(m["t"])), 1500)

    def bookmarks_dialog(self):
        if not self.path:
            return None
        dlg = getattr(self, "_bm_dlg", None)
        if dlg is None:
            from .lists import BookmarksDialog
            dlg = self._bm_dlg = BookmarksDialog(self)
            dlg.destroyed.connect(lambda: setattr(self, "_bm_dlg", None))
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        return dlg

    def _fill_bookmarks_menu(self, m: QMenu):
        m.addAction(style.icon("fa6s.plus"), t("bm_add") + self._mk("bookmark"), self.add_bookmark)
        marks = config.bookmarks(self.cfg, self.path)
        if marks:
            m.addAction(style.icon("fa6s.list-ul"), t("bm_list") + self._mk("bookmarks"), self.bookmarks_dialog)
            m.addSeparator()
        for bm in marks[:25]:
            m.addAction(fmt_time(bm["t"]) + (f"   {bm['name']}" if bm.get("name") else ""),
                        lambda s=bm["t"]: self.seek_abs(s))

    def _fill_speed_menu(self, m: QMenu):
        cur = float(self._get("speed", 1.0))
        grp = QActionGroup(m)
        for s in SPEEDS:
            a = m.addAction(t("normal_speed") if s == 1.0 else f"{s:g}×")
            a.setCheckable(True)
            a.setChecked(abs(cur - s) < 1e-6)
            a.triggered.connect(lambda _=False, s=s: self.set_speed(s))
            grp.addAction(a)

    def play_disc_title(self, n: int | None):
        """mpv has no title list for discs any more: a title is chosen by loading bd://N / dvd://N again."""
        if not self.disc:
            return
        if n is not None and n < 0:
            return
        self._save_position()
        self.disc_title = n
        kind = self.disc[0]
        self.mpv.play(f"{kind}://{'longest' if n is None else n}")
        self.toast.show_text(t("main_film_on") if n is None else t("title_n", n + 1), 1800)

    def _fill_titles_menu(self, m: QMenu):
        cur = self.disc_title
        a = m.addAction(t("main_film"))
        a.setCheckable(True)
        a.setChecked(cur is None)
        a.triggered.connect(lambda: self.play_disc_title(None))
        m.addSeparator()
        if cur is not None:
            m.addAction(t("title_now", cur + 1)).setEnabled(False)
        nxt = 0 if cur is None else cur + 1
        m.addAction(style.icon("fa6s.forward-step"), t("title_next", nxt + 1), lambda: self.play_disc_title(nxt))
        if cur:
            m.addAction(style.icon("fa6s.backward-step"), t("title_prev", cur), lambda: self.play_disc_title(cur - 1))

    @staticmethod
    def _radio(m: QMenu, items, current, slot):
        """Checkable items in a group: items = (value, text[, icon]) …; slot(value)."""
        grp = QActionGroup(m)
        for it in items:
            val, txt = it[0], it[1]
            a = m.addAction(style.icon(it[2]), txt) if len(it) > 2 and it[2] else m.addAction(txt)
            a.setCheckable(True)
            a.setChecked(val == current)
            a.triggered.connect(lambda _=False, v=val: slot(v))
            grp.addAction(a)
        return grp

    def _fill_video_menu(self, m: QMenu):
        m.addAction(style.icon("fa6s.circle-half-stroke"), t("picture") + "…" + self._mk("picture"), self.picture_dialog)
        sm = m.addAction(style.icon("fa6s.wand-magic-sparkles"), t("smooth") + self._mk("smooth"), self.toggle_smooth)
        sm.setCheckable(True)
        sm.setChecked(bool(self.cfg.get("smooth")))
        db = m.addAction(style.icon("fa6s.droplet"), t("deband"),
                         lambda: self.toggle_pref("deband", "deband", t("deband")))
        db.setCheckable(True)
        db.setChecked(bool(self.cfg.get("deband")))
        q = m.addMenu(style.icon("fa6s.gem"), t("set_quality"))
        self._radio(q, [(k, t("q_menu_" + k)) for k in ("fast", "normal", "high")], self.cfg.get("quality", "normal"),
                    self.set_quality)
        up = m.addMenu(style.icon("fa6s.up-right-and-down-left-from-center"), t("ka_upscale") + self._mk("upscale"))
        self._radio(up, [(k, t("up_" + k)) for k in ("off", "light", "strong")], self.cfg.get("upscale", "off"),
                    self.set_upscale)
        di = m.addMenu(style.icon("fa6s.bars-staggered"), t("deint"))
        self._radio(di, [(k, t("deint_" + k)) for k in ("auto", "yes", "no")], self.cfg.get("deinterlace", "auto"),
                    self.set_deint)
        m.addSeparator()
        asp = m.addMenu(style.icon("fa6s.crop"), t("aspect"))
        cur = str(self._get("video-aspect-override", "-1"))
        if cur in ("-1", "-1.000000", "no"):
            cur = "-1"
        self._radio(asp, [(v, txt) for v, txt in (("-1", t("aspect_auto")), ("16:9", "16:9"), ("4:3", "4:3"),
                                                  ("2.35:1", "2.35:1"), ("1.85:1", "1.85:1"), ("21:9", "21:9"))],
                    cur, lambda v: setattr(self.mpv, "video_aspect_override", v))
        zoom = m.addMenu(style.icon("fa6s.magnifying-glass-plus"), t("zoom"))
        zcur = float(self._get("video-zoom", 0) or 0)
        self._radio(zoom, [(0, "100 %"), (0.1, "110 %"), (0.2, "120 %"), (0.33, "133 % — " + t("zoom_crop"))],
                    min((0, 0.1, 0.2, 0.33), key=lambda v: abs(v - zcur)),
                    lambda v: setattr(self.mpv, "video_zoom", v))
        rot = m.addMenu(style.icon("fa6s.rotate"), t("rotate"))
        self._radio(rot, [(d, f"{d}°" + (self._mk("rotate") if d == 90 else "")) for d in (0, 90, 180, 270)],
                    int(self._get("video-rotate", 0) or 0), self.rotate)

    def _fill_repeat_menu(self, m: QMenu):
        self._radio(m, [("off", t("rep_off"), "fa6s.ban"), ("file", t("rep_file"), "fa6s.repeat"),
                        ("list", t("rep_list"), "fa6s.list-ol")], self.cfg.get("repeat", "off"), self.set_repeat)

    def _fill_after_menu(self, m: QMenu):
        self._radio(m, [("nothing", t("after_nothing")), ("close", t("after_close"), "fa6s.xmark"),
                        ("sleep", t("after_sleep"), "fa6s.moon"), ("shutdown", t("after_shutdown"), "fa6s.power-off")],
                    self.after_action, self.set_after)
        m.addSeparator()
        m.addAction(t("after_hint")).setEnabled(False)

    def _fill_more_menu(self, m: QMenu):
        if len(self._chapters) > 1:
            self._fill_chapters_menu(m.addMenu(style.icon("fa6s.bookmark"), t("chapters") + f" · {len(self._chapters)}"))
            m.addSeparator()
        if self.disc:
            self._fill_titles_menu(m.addMenu(style.icon("fa6s.compact-disc"), t("disc_titles")))
            m.addSeparator()
        if self.path and not self.disc:
            self._fill_intro_menu(m.addMenu(style.icon("fa6s.forward"), t("intro_menu")))
            self._fill_bookmarks_menu(m.addMenu(style.icon("fa6s.star"), t("bookmarks")))
        a, b = self.seekbar.loop
        ab_txt = t("ab_menu_set_a") if a is None else t("ab_menu_set_b") if b is None else t("ab_menu_clear")
        m.addAction(style.icon("fa6s.arrows-left-right-to-line"), ab_txt + self._mk("ab"), self.ab_step)
        if self.path and not self.disc and os.path.isfile(self.path):
            m.addAction(style.icon("fa6s.scissors"), t("clip_cut"), self.cut_clip)
        rep = self.cfg.get("repeat", "off")
        self._fill_repeat_menu(m.addMenu(style.icon("fa6s.repeat", style.ACCENT_LIGHT if rep != "off" else style.TEXT),
                                         t("set_repeat") + ("" if rep == "off" else " · " + t("rep_" + rep)) + self._mk("repeat")))
        after = m.addMenu(style.icon("fa6s.power-off", style.ACCENT_LIGHT if self.after_action != "nothing" else style.TEXT),
                          t("after") + ("" if self.after_action == "nothing" else " · " + t("after_" + self.after_action)))
        self._fill_after_menu(after)
        m.addSeparator()
        self._fill_video_menu(m.addMenu(style.icon("fa6s.film"), t("video_menu")))
        mi = m.addAction(style.icon("fa6s.clone"), t("mini") + self._mk("mini"), self.toggle_mini)
        mi.setCheckable(True)
        mi.setChecked(self.mini)
        a = m.addAction(style.icon("fa6s.thumbtack"), t("on_top") + self._mk("on_top"), self.toggle_on_top)
        a.setCheckable(True)
        a.setChecked(bool(self.cfg.get("on_top")))
        m.addSeparator()
        m.addAction(style.icon("fa6s.camera"), t("screenshot") + self._mk("screenshot"), self.screenshot)
        m.addAction(style.icon("fa6s.table-cells"), t("sheet") + "…" + self._mk("sheet"), lambda: self.sheet_dialog())
        m.addAction(style.icon("fa6s.location-crosshairs"), t("goto") + "…" + self._mk("goto"), lambda: self.goto_dialog())
        m.addAction(style.icon("fa6s.copy"), t("copy_time") + self._mk("copy_time"), lambda: self.copy_time())
        if self.path and not self.disc and os.path.isfile(self.path):
            m.addAction(style.icon("fa6s.arrow-up-right-from-square"), t("convert_open"), self.open_in_convert)
        m.addAction(style.icon("fa6s.circle-info"), t("stats") + self._mk("stats"), self.toggle_stats)
        m.addAction(style.icon("fa6s.quote-left"), t("prompt"), self.show_prompt)
        if self.path and os.path.exists(self.path):
            m.addAction(style.icon("fa6s.folder-open"), t("show_in_folder"), lambda: winint.show_in_explorer(self.path))
        m.addSeparator()
        self._fill_help(m)

    def _fill_help(self, m: QMenu):
        m.addAction(style.icon("fa6s.gear"), t("settings") + "…" + self._mk("settings"), lambda: self.settings_dialog())
        names = config.profile_names(self.cfg)
        if len(names) > 1:
            self._radio(m.addMenu(style.icon("fa6s.layer-group"), t("pr_menu") + self._mk("profile_next")),
                        [(n, n or t("pr_usual")) for n in names], self.cfg.get("profile", ""), self.set_profile)
        m.addAction(style.icon("fa6s.keyboard"), t("keys") + self._mk("keys"), self.keys_dialog)
        m.addAction(style.icon("fa6s.circle-question"), t("about") + "…", self.about_dialog)

    def show_context_menu(self, pos: QPoint):
        m = QMenu(self)
        m.setWindowFlag(Qt.WindowStaysOnTopHint, True)   # иначе в полноэкранном режиме меню уходит за окно (Windows)
        m.addAction(style.icon("fa6s.file-video"), t("open_file") + self._mk("open"), self.open_dialog)
        m.addAction(style.icon("fa6s.folder-open"), t("open_folder"), self.open_folder_dialog)
        m.addAction(style.icon("fa6s.globe"), t("open_url") + self._mk("url"), self.open_url_dialog)
        recent = [p for p in self.cfg.get("recent", []) if os.path.exists(p)][:10]
        if recent:
            rm = m.addMenu(style.icon("fa6s.clock-rotate-left"), t("recent_menu"))
            saved = self.cfg.get("positions", {})
            for p in recent:
                txt = os.path.basename(os.path.normpath(p))
                if p in saved:
                    txt += "   ·   " + t("resume_at", fmt_time(saved[p]))
                ic = style.format_icon(p) if p not in saved else None
                rm.addAction(ic or style.icon("fa6s.circle-play" if p in saved else "fa6s.film"), txt,
                             lambda p=p: self.open_paths([p]))
        if self.path:
            m.addSeparator()
            m.addAction(style.icon("fa6s.pause" if not self.paused else "fa6s.play"),
                        (t("pause") if not self.paused else t("play")) + self._mk("pause"), self.toggle_pause)
            self._fill_audio_menu(m.addMenu(style.icon("fa6s.headphones"), t("audio")))
            self._fill_subs_menu(m.addMenu(style.icon("fa6s.closed-captioning"), t("subs")))
            self._fill_speed_menu(m.addMenu(style.icon("fa6s.gauge-high"), t("speed")))
            m.addSeparator()
            self._fill_more_menu(m)
            m.addSeparator()
            m.addAction(style.icon("fa6s.xmark"), t("close_file"), self.close_file)
        else:
            m.addSeparator()
            self._fill_repeat_menu(m.addMenu(style.icon("fa6s.repeat"), t("set_repeat")))
            m.addSeparator()
            self._fill_help(m)
        m.exec(pos)

    def _load_subs(self):
        exts = " ".join("*" + e for e in SUB_EXT)
        f, _ = QFileDialog.getOpenFileName(self, t("load_subs"), os.path.dirname(self.path) if self.path else "",
                                           f"{t('subs')} ({exts})")
        if f:
            self.mpv.command("sub-add", f, "select")
            self.toast.show_text(t("sub_loaded", os.path.basename(f)))

    def _load_audio(self):
        exts = " ".join("*" + e for e in AUDIO_EXT)
        f, _ = QFileDialog.getOpenFileName(self, t("load_audio"), os.path.dirname(self.path) if self.path else "",
                                           f"{t('audio')} ({exts})")
        if f:
            self.mpv.command("audio-add", f, "select")

    def shift_sub(self, v: float | None):
        cur = float(self._get("sub-delay", 0))
        self.mpv.sub_delay = 0 if v is None else cur + v
        self.toast.show_text(t("sub_delay", f"{float(self._get('sub-delay', 0)):+.1f}"), 1100)

    # ── stereo → 5.1 ─────────────────────────────────────────
    def toggle_upmix(self):
        self.cfg["upmix"] = not self.cfg.get("upmix")
        config.save(self.cfg)
        self._af = None
        self.apply_audio()
        self._update_badges()
        ap = self._get("audio-params", {}) or {}
        ch = int(ap.get("channel-count") or 0)
        if self.cfg["upmix"] and self.path and ch and ch != 2:
            self.toast.show_text(t("upmix_not_stereo", {1: "1.0", 6: "5.1", 8: "7.1"}.get(ch, f"{ch} ch")), 2200)
        else:
            self.toast.show_text(t("upmix_on") if self.cfg["upmix"] else t("upmix_off"), 1500)

    # ── Windows media controls (the card over the volume flyout, media keys) ──
    def _setup_smtc(self):
        want = bool(self.cfg.get("smtc", True)) and winint.IS_WIN
        if want and self.smtc is None:
            try:
                from .smtc import Smtc
                self.smtc = Smtc()
            except Exception:
                self.smtc = None
                return
            self.smtc.button.connect(self._smtc_button)
            self.smtc.seek.connect(self.seek_abs)
            if self.path:
                self._smtc_track()
            self._smtc_status()
        elif not want and self.smtc is not None:
            self.smtc.stop()
            self.smtc = None

    def _smtc_title(self) -> tuple[str, str]:
        p = self.path
        if self.disc:
            kind, dev = self.disc
            return os.path.basename(os.path.normpath(dev)), "Blu-ray" if kind == "bd" else "DVD"
        if not os.path.exists(p):
            return str(self._get("media-title", "") or p), APP_TITLE
        folder = os.path.basename(os.path.dirname(os.path.abspath(p)))
        return os.path.splitext(os.path.basename(p))[0], folder

    def _smtc_track(self, img=None):
        if self.smtc is None or not self.path:
            return
        from PySide6.QtCore import QBuffer, QIODevice
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        (img if img is not None else style.app_icon_pixmap(256)).save(buf, "PNG")
        title, sub = self._smtc_title()
        self.smtc.set_track(title, sub, bytes(buf.data()))
        self._smtc_timeline(force=True)

    def _smtc_request_frame(self):
        """A frame of the film for the card: 10 % in (at most 5 min), by the seek-bar thumbnailer."""
        if self.smtc is None or not self.duration or self.disc or not os.path.exists(self.path):
            return
        sec = float(int(min(self.duration * 0.1, 300)))
        self._smtc_frame = (self.path, sec)
        img = self.thumbs.request(sec, sec)
        if img is not None:
            self._smtc_frame = None
            self._smtc_track(img)

    def _smtc_button(self, name: str):
        key, at = self._media_key_at
        if key and time.monotonic() - at < 0.5:
            return                                    # Qt got this key already (the window is active)
        if name == "play":
            if not self.path or self.paused:
                self.toggle_pause()
        elif name in ("pause", "stop"):
            if self.path and not self.paused:
                self.mpv.pause = True
        elif name == "next":
            self.play_next()
        elif name == "prev":
            self.play_prev()

    def _smtc_status(self):
        if self.smtc is None:
            return
        self.smtc.set_status("closed" if not self.path else "paused" if self.paused else "playing")
        self._smtc_timeline(force=True)

    def _smtc_timeline(self, force: bool = False):
        """The position on the card: on every change of state, else every 5 s (as Windows asks)."""
        if self.smtc is None or not self.path or not self.duration:
            return
        now = time.monotonic()
        t0, p0 = self._smtc_sent
        expect = p0 + (now - t0 if not self.paused else 0)
        if force or now - t0 > 5 or abs(self.position - expect) > 2:
            self._smtc_sent = (now, self.position)
            self.smtc.set_timeline(self.position, self.duration)

    # ── taskbar Jump List ─────────────────────────────────────
    def update_jumplist(self):
        if not winint.IS_WIN:
            return
        from . import APP_ID, jumplist
        if not self.cfg.get("jumplist", True):
            jumplist.clear(APP_ID)
            return
        saved = self.cfg.get("positions", {}) or {}
        recent = []
        for p in self.cfg.get("recent", []):
            local = "://" not in p
            if local and not os.path.exists(p):
                continue
            name = os.path.basename(os.path.normpath(p)) if local else p
            if p in saved:
                name += "  ·  " + fmt_time(saved[p])
            ext = os.path.splitext(p)[1].lower().lstrip(".")
            icon = os.path.join(config.app_dir(), "formats", ext + ".ico") if local and ext else ""
            recent.append((name, p, icon if icon and os.path.isfile(icon) else ""))
        tasks = [(t("open_file") + "…", "--open-dialog", ""), (t("open_url"), "--open-url", "")]
        ok, err, gone = jumplist.update(APP_ID, recent, tasks, t("recent_menu"))
        self._jumplist_result = (ok, err)
        if gone:
            g = {os.path.normcase(x) for x in gone}
            self.cfg["recent"] = [p for p in self.cfg.get("recent", []) if os.path.normcase(p) not in g]
            config.save(self.cfg)

    def run_command(self, cmd: str):
        """--open-dialog / --open-url from the Jump List (or a second copy of the player)."""
        if cmd == "--open-dialog":
            self.open_dialog()
        elif cmd == "--open-url":
            self.open_url_dialog()

    # ── updates ───────────────────────────────────────────────
    UPDATE_EVERY = 24 * 3600

    def maybe_check_updates(self):
        from . import updater
        if self.cfg.get("check_updates", True) and updater.can_self_update() \
                and time.time() - float(self.cfg.get("last_update_check", 0)) > self.UPDATE_EVERY:
            self.check_updates()

    def check_updates(self, manual: bool = False):
        import threading
        from . import updater
        self._update_manual = manual
        self.cfg["last_update_check"] = int(time.time())
        config.save(self.cfg)

        def work():
            try:
                self.bridge.update.emit(updater.check(), "")
            except Exception as e:
                self.bridge.update.emit(None, str(e))
        threading.Thread(target=work, daemon=True).start()

    def _on_update_result(self, info, err: str):
        manual = getattr(self, "_update_manual", False)
        if err:
            if manual:
                QMessageBox.warning(self, APP_TITLE, t("upd_error", err))
            return
        if not info:
            if manual:
                QMessageBox.information(self, APP_TITLE, t("upd_none", VERSION))
            return
        self.update_info = info
        self.upd_btn.setText("  " + t("upd_available", info["version"]))
        self.upd_btn.show()
        if manual:
            self.show_update()
        elif self.cfg.get("update_notified") != info["version"]:
            self.cfg["update_notified"] = info["version"]
            config.save(self.cfg)
            self.toast.show_text(t("upd_available", info["version"]), 4000)

    def show_update(self):
        info = self.update_info
        if not info:
            return
        from . import updater
        if not updater.can_self_update() or not info.get("url"):
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl(info["page"]))
            return
        from .dialogs import UpdateDialog
        d = UpdateDialog(info, self)
        if d.exec() and d.path:
            self._installer = d.path
            self.cfg["reopen"] = self.path if self.path and os.path.exists(self.path) else ""
            self.close()

    # ── dialogs ───────────────────────────────────────────────
    def settings_dialog(self, page: str = ""):
        from .settings import SettingsDialog
        d = SettingsDialog(self.cfg, self, self._get("audio-device-list", []) or [], page)
        d.applied.connect(self.settings_applied)
        d.preview.connect(self._preview_draft)
        d.exec()
        if d.lang_changed:
            QMessageBox.information(self, APP_TITLE, t("restart_lang"))
        elif d.renderer_changed:
            QMessageBox.information(self, APP_TITLE, t("restart_renderer"))

    def _preview_draft(self, draft: dict | None):
        """The sound and the sharpness of the settings being edited (None = back to the ones in use)."""
        self._draft = draft
        self.apply_audio(quiet=True)
        self._set("audio-delay", int((draft or self.cfg).get("audio_delay", 0)) / 1000)
        self.apply_shaders(draft)

    def settings_applied(self):
        self._draft = None
        config.save(self.cfg)
        self.apply_prefs()
        self.apply_smooth()
        self.apply_picture()
        on_top = bool(self.windowFlags() & Qt.WindowStaysOnTopHint)
        if bool(self.cfg.get("on_top")) != on_top and not self.mini:
            self.cfg["on_top"] = on_top
            self.toggle_on_top()
        self.bubble.want_images = bool(self.cfg.get("thumbs", True))
        self._af = None
        self.apply_audio(quiet=True)
        self._update_badges()
        self._setup_smtc()
        self.jl_timer.start()
        self.refresh_tips()
        self.bookmarks_changed()
        self._pick_sub2()
        self._sub_room(self.ctl.isVisible())

    def set_profile(self, name: str):
        if config.switch_profile(self.cfg, name):
            self.settings_applied()
            self.toast.show_text(t("pr_name", name or t("pr_usual")), 1800)

    def next_profile(self):
        names = config.profile_names(self.cfg)
        if len(names) > 1:
            cur = self.cfg.get("profile", "")
            self.set_profile(names[((names.index(cur) if cur in names else 0) + 1) % len(names)])

    def about_dialog(self):
        from .dialogs import AboutDialog
        AboutDialog(self).exec()

    # ── settings → mpv ───────────────────────────────────────
    QUALITY = {
        "fast":   {"scale": "bilinear", "cscale": "bilinear", "dscale": "bilinear", "correct-downscaling": False,
                   "linear-downscaling": False, "sigmoid-upscaling": False},
        "normal": {"scale": "lanczos", "cscale": "lanczos", "dscale": "hermite", "correct-downscaling": True,
                   "linear-downscaling": True, "sigmoid-upscaling": True},
        "high":   {"scale": "ewa_lanczossharp", "cscale": "ewa_lanczossharp", "dscale": "mitchell",
                   "correct-downscaling": True, "linear-downscaling": True, "sigmoid-upscaling": True},
    }
    SUB_BORDERS = {"thin": 1.6, "normal": 2.6, "thick": 3.8}

    def _set(self, name: str, value, fallback=None) -> bool:
        """Set one mpv option/property; an older libmpv may not know a value — then the fallback."""
        try:
            self.mpv[name] = value
            return True
        except Exception:
            if fallback is not None:
                try:
                    self.mpv[name] = fallback
                    return True
                except Exception:
                    pass
        return False

    def apply_prefs(self):
        """Everything from Settings that lives in mpv (called at start and after the Settings dialog)."""
        c = self.cfg
        self._set("hwdec", "auto-safe" if c.get("hwdec", True) else "no")
        self._set("alang", c.get("alang", ""))
        self._set("slang", c.get("slang", ""))
        self._set("screenshot-directory", c.get("screenshot_dir") or
                  os.path.join(winint.pictures_dir(), "ArtCore Player"))
        self._set("screenshot-format", c.get("screenshot_format", "png"), "png")
        for k, v in self.QUALITY.get(c.get("quality", "normal"), self.QUALITY["normal"]).items():
            self._set(k, v, "mitchell" if k == "dscale" else None)
        self._set("deband", bool(c.get("deband")))
        self._set("deinterlace", c.get("deinterlace", "auto"), "no")
        self._set("tone-mapping", c.get("tone_mapping", "auto"), "auto")
        self._set("audio-device", c.get("audio_device") or "auto", "auto")
        self._set("audio-channels", c.get("audio_channels", "auto-safe"), "auto-safe")
        self._set("audio-exclusive", bool(c.get("audio_exclusive")))
        rate = int(c.get("audio_rate", 0) or 0)
        self._set("audio-samplerate", rate)
        self._set("audio-format", {"s16": "s16", "s32": "s32", "float": "float"}.get(c.get("audio_bits"), "no"))
        self._set("audio-spdif", ",".join(x for x, _n in audio.SPDIF if x in (c.get("spdif") or [])))
        self._set("audio-delay", int(c.get("audio_delay", 0)) / 1000)
        self.apply_shaders()
        self._set("audio-pitch-correction", bool(c.get("pitch", True)))
        vmax = int(c.get("volume_max", 150))
        self._set("volume-max", vmax)
        self.vol.setMaximum(vmax)
        if int(c.get("volume", 80)) > vmax:
            self._set("volume", vmax)
        self._set("sub-auto", c.get("sub_auto", "fuzzy"))
        self._set("sub-codepage", c.get("sub_codepage", "auto"), "auto")
        self._set("sub-font", c.get("sub_font") or "sans-serif")
        self._set("sub-scale", float(c.get("sub_scale", 1.0)))
        self._set("sub-color", c.get("sub_color", "#FFFFFF"))
        self._set("sub-border-size", self.SUB_BORDERS.get(c.get("sub_border", "normal"), 2.6))
        self._set("sub-bold", bool(c.get("sub_bold")))
        self._set("sub-ass-override", "force" if c.get("sub_force_style") else "yes")
        self._set("loop-file", "inf" if c.get("repeat") == "file" else "no")
        self.idle.setInterval(int(float(c.get("hide_delay", 2.6)) * 1000))

    # ── sharpness: shaders on the graphics card ──────────────
    UPSCALERS = {"light": "FSRCNNX_x2_8-0-4-1.glsl", "strong": "FSRCNNX_x2_16-0-4-1.glsl"}

    def shader_files(self, cfg: dict | None = None) -> list[str]:
        c = cfg or self.cfg
        out = []
        name = self.UPSCALERS.get(c.get("upscale"))
        if name:
            out.append(os.path.join(config.shaders_dir(), name))
        amount = max(0, min(100, int(c.get("sharpen", 0))))
        if amount:
            try:                                        # the strength is written into a copy of the shader
                with open(os.path.join(config.shaders_dir(), "sharpen.glsl"), encoding="utf-8") as f:
                    text = f.read().replace("#define AMOUNT 0.6", f"#define AMOUNT {amount / 100:.2f}")
                path = os.path.join(config.data_dir(), f"sharpen-{amount // 5 * 5}.glsl")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
                out.append(path)
            except OSError:
                pass
        return [p for p in out if os.path.isfile(p)]

    def apply_shaders(self, cfg: dict | None = None):
        files = self.shader_files(cfg)
        if files != getattr(self, "_shaders", None):
            if self._set("glsl-shaders", files):
                self._shaders = files

    def set_upscale(self, mode: str):
        self.cfg["upscale"] = mode
        config.save(self.cfg)
        self.apply_shaders()
        self.toast.show_text(t("up_toast", t("up_" + mode)), 1600)

    def set_quality(self, q: str):
        self.cfg["quality"] = q
        config.save(self.cfg)
        for k, v in self.QUALITY[q].items():
            self._set(k, v, "mitchell" if k == "dscale" else None)
        self.toast.show_text(t("set_quality") + ": " + t("q_menu_" + q), 1500)

    def toggle_pref(self, key: str, prop: str, label: str):
        self.cfg[key] = not self.cfg.get(key)
        config.save(self.cfg)
        self._set(prop, bool(self.cfg[key]))
        self.toast.show_text(f"{label}: {t('on') if self.cfg[key] else t('off')}", 1300)

    def set_deint(self, mode: str):
        self.cfg["deinterlace"] = mode
        config.save(self.cfg)
        self._set("deinterlace", mode, "no")
        self.toast.show_text(t("deint") + ": " + t("deint_" + mode).split(" (")[0], 1300)

    def rotate(self, deg: int | None = None):
        cur = int(self._get("video-rotate", 0) or 0)
        val = (cur + 90) % 360 if deg is None else deg
        self._set("video-rotate", val)
        self.toast.show_text(t("rotate_v", val), 1200)

    def set_audio_device(self, name: str, desc: str):
        self.cfg["audio_device"] = name
        config.save(self.cfg)
        self._set("audio-device", name, "auto")
        self.toast.show_text(t("adevice_toast", desc), 1800)

    def set_channels(self, ch: str):
        self.cfg["audio_channels"] = ch
        config.save(self.cfg)
        self._set("audio-channels", ch, "auto-safe")
        self.toast.show_text(t("ch_menu") + ": " + t(dict(CHANNEL_KEYS)[ch]).split(" (")[0].split(" —")[0], 1500)

    def set_codepage(self, cp: str):
        from .dialogs import codepage_name
        self.cfg["sub_codepage"] = cp
        config.save(self.cfg)
        self._set("sub-codepage", cp, "auto")
        try:
            if self._get("sid") not in (None, False, "no"):
                self.mpv.command("sub-reload")
        except Exception:
            pass
        self.toast.show_text(t("cp_toast", codepage_name(cp)), 1600)

    def set_sub_scale(self, v: float):
        self.cfg["sub_scale"] = v
        config.save(self.cfg)
        self._set("sub-scale", v)

    def _ask_url(self) -> str:
        from PySide6.QtWidgets import QInputDialog
        clip = QApplication.clipboard().text().strip()
        guess = clip if re.match(r"^(https?|rtmp|rtsp|mms|udp|rtp|srt)://\S+$", clip, re.I) else ""
        url, ok = QInputDialog.getText(self, t("open_url").rstrip("…"), t("open_url_q"), text=guess)
        return (url or "").strip() if ok else ""

    def open_url_dialog(self):
        url = self._ask_url()
        if url:
            self.open_paths([url])

    def keys_dialog(self):
        from .dialogs import KeysDialog
        d = KeysDialog(self, self.cfg)
        d.exec()
        if d.change:
            self.settings_dialog("p_keys")

    # ── keyboard and mouse ────────────────────────────────────
    def _commands(self) -> dict:
        """The commands of keys.ACTIONS."""
        def cfg(key, default):
            return int(self.cfg.get(key, default))

        def chapter(d):                              # chapters first; without them — the next / previous file
            if not self.chapter_step(d):
                (self.play_next if d > 0 else self.play_prev)()

        def home():
            self.seek_abs(0)
            self.toast.show_text(t("from_start"))
        return {
            "pause": self.toggle_pause, "seek_fwd": lambda: self.seek_rel(cfg("seek_step", 5)),
            "seek_back": lambda: self.seek_rel(-cfg("seek_step", 5)), "fwd10": lambda: self.seek_rel(10),
            "back10": lambda: self.seek_rel(-10), "fwd60": lambda: self.seek_rel(60), "back60": lambda: self.seek_rel(-60),
            "home": home, "faster": lambda: self.step_speed(True), "slower": lambda: self.step_speed(False),
            "speed1": lambda: self.set_speed(1.0), "chapter_next": lambda: chapter(1), "chapter_prev": lambda: chapter(-1),
            "next": self.play_next, "prev": self.play_prev,
            "chapters": lambda: self._chapters_popup(QCursor.pos()) if self._chapters else None,
            "repeat": self.cycle_repeat, "ab": self.ab_step, "frame_fwd": lambda: self.frame_step(1),
            "frame_back": lambda: self.frame_step(-1), "goto": self.goto_dialog, "copy_time": self.copy_time,
            "bookmark": self.add_bookmark, "bookmarks": self.bookmarks_dialog, "bm_next": lambda: self.bookmark_step(1),
            "bm_prev": lambda: self.bookmark_step(-1),
            "fullscreen": self.toggle_fullscreen, "mini": self.toggle_mini, "on_top": self.toggle_on_top,
            "picture": self.picture_dialog, "smooth": self.toggle_smooth, "rotate": self.rotate,
            "upscale": lambda: self.set_upscale({"off": "light", "light": "strong"}.get(self.cfg.get("upscale", "off"), "off")),
            "screenshot": self.screenshot, "sheet": self.sheet_dialog, "stats": self.toggle_stats,
            "vol_up": lambda: self.change_volume(cfg("vol_step", 5)), "vol_down": lambda: self.change_volume(-cfg("vol_step", 5)),
            "mute": self.toggle_mute, "audio": lambda: self.cycle("audio"), "eq": self.equalizer_dialog,
            "dialog": lambda: self.set_audio_mode("off" if self.cfg.get("audio_mode", "off") == "dialog" else "dialog"),
            "upmix": self.toggle_upmix, "adelay_down": lambda: self.shift_audio(-0.1), "adelay_up": lambda: self.shift_audio(0.1),
            "subs": lambda: self.cycle("sub"), "subs2": self.toggle_sub2, "phrase_next": lambda: self.phrase_step(1),
            "phrase_prev": lambda: self.phrase_step(-1), "phrase_repeat": lambda: self.phrase_step(0),
            "phrases": self.phrases_dialog, "sdelay_down": lambda: self.shift_sub(-0.5), "sdelay_up": lambda: self.shift_sub(0.5),
            "sdelay_down1": lambda: self.shift_sub(-0.1), "sdelay_up1": lambda: self.shift_sub(0.1),
            "open": self.open_dialog, "url": self.open_url_dialog, "playlist": self.toggle_playlist, "close": self.close_file,
            "profile_next": self.next_profile, "settings": self.settings_dialog, "keys": self.keys_dialog,
        }

    def run_key(self, key: str) -> bool:
        """A key or a mouse button by its name (keys.key_text); False = nothing is on it."""
        action = keys.table(self.cfg).get(key)
        if not action:
            return False
        self._commands()[action]()
        self.poke()
        return True

    def keyPressEvent(self, e):
        k, mod = latin_key(e), e.modifiers()
        media = {Qt.Key_MediaPlay: "play", Qt.Key_MediaTogglePlayPause: "play", Qt.Key_MediaPause: "pause",
                 Qt.Key_MediaNext: "next", Qt.Key_MediaPrevious: "prev", Qt.Key_MediaStop: "stop"}.get(k)
        if media:
            self._media_key_at = (media, time.monotonic())
            if media == "stop":
                if self.path and not self.paused:
                    self.mpv.pause = True
            else:
                {"play": self.toggle_pause, "pause": self.toggle_pause, "next": self.play_next, "prev": self.play_prev}[media]()
        elif k == Qt.Key_Escape:
            if self.mini:
                self.toggle_mini()
            elif self.isFullScreen():
                self.toggle_fullscreen()
            elif self.plpanel.isVisible():
                self.toggle_playlist(False)
        elif self.run_key(keys.key_text(k, mod)):
            return
        elif k == Qt.Key_Delete and not mod and self.plpanel.isVisible() and self.plpanel.rows():
            self.pl_remove()
        elif k in (Qt.Key_Return, Qt.Key_Enter) and not mod & Qt.ControlModifier:
            self.toggle_fullscreen()                  # Enter and K: old habits, while nothing else is on them
        elif k == Qt.Key_K and not mod:
            self.toggle_pause()
        elif Qt.Key_0 <= k <= Qt.Key_9 and self.duration and not mod & Qt.ControlModifier:
            self.seek_abs(self.duration * (k - Qt.Key_0) / 10)
        else:
            super().keyPressEvent(e)
            return
        self.poke()

    # ── drag & drop ───────────────────────────────────────────
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() if u.isLocalFile() else u.toString() for u in e.mimeData().urls()]
        e.acceptProposedAction()
        QTimer.singleShot(0, lambda: self.open_paths(paths))

    # ── window ────────────────────────────────────────────────
    def showEvent(self, e):
        super().showEvent(e)
        winint.dark_title_bar(int(self.winId()))

    def restore_geometry(self):
        from PySide6.QtCore import QByteArray
        g = self.cfg.get("geometry")
        if g:
            try:
                self.restoreGeometry(QByteArray.fromBase64(g.encode()))
            except Exception:
                pass

    def closeEvent(self, e):
        dlg = getattr(self, "_clip_dlg", None)
        if dlg is not None and dlg.proc is not None:         # 1.7.1: a clip still being made (a long GIF…)
            if QMessageBox.question(self, t("clip_title"), t("clip_ask_close")) != QMessageBox.Yes:
                e.ignore()
                return
            dlg.reject()                                     # ffmpeg stopped, the half-written file removed
        for d in (getattr(self, "_ph_dlg", None), getattr(self, "_bm_dlg", None)):
            if d is not None:
                d.close()
        self._save_position()
        self.cfg["geometry"] = bytes(self.saveGeometry().toBase64()).decode() if not self.isFullScreen() else self.cfg.get("geometry", "")
        config.save(self.cfg)
        QApplication.instance().removeEventFilter(self)
        self.ui_timer.stop()
        self.thumbs.stop()
        self.lengths.stop()
        self._len_timer.stop()
        self.jl_timer.stop()
        if self.cfg.get("jumplist", True) and winint.IS_WIN:
            self.update_jumplist()                   # the resume times of the last film
        if self.smtc is not None:
            self.smtc.stop()
            self.smtc = None
        self._ph_run += 1                                # a reading of the lines stops
        for sig in (self.bridge.prop, self.bridge.loaded, self.bridge.failed, self._phrases_got):
            sig.disconnect()                             # what mpv has still sent must not reach a player without mpv
        try:
            self.video.shutdown()
            self.mpv.terminate()
        except Exception:
            pass
        self.mpv = None                      # a timer still under way gets an exception, not a crash inside libmpv
        installer = getattr(self, "_installer", "")
        if installer:                         # self-update: settings saved, let the installer in
            from . import updater
            winint.release_mutex()
            updater.run_installer(installer)
        super().closeEvent(e)
