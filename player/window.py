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
from . import audio
from .widgets import (GradientPanel, Pulse, PlaylistPanel, SeekBar, SeekPreview, Toast, ctl_button,
                      fmt_precise, fmt_time, parse_goto)

MEDIA_EXT = VIDEO_EXT + AUDIO_EXT
SPEEDS = (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 3.0)
OBSERVED = ("time-pos", "duration", "pause", "volume", "mute", "track-list", "chapter-list", "video-params",
            "audio-params", "eof-reached", "media-title", "speed", "demuxer-cache-state", "idle-active",
            "aid", "sid", "path", "chapter")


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

    def resizeEvent(self, e):
        self.win.layout_overlays()


class PlayerWindow(QMainWindow):
    def __init__(self, mpv_module, cfg: dict):
        super().__init__()
        self.cfg = cfg
        self.mpvmod = mpv_module
        self.setWindowTitle(APP_TITLE)
        self.setWindowIcon(style.app_icon())
        self.setAcceptDrops(True)
        self.resize(1280, 760)
        self.setMinimumSize(560, 340)
        self.playlist: list[str] = []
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
        self._chapters: list[dict] = []
        self.disc: tuple[str, str] | None = None
        self.disc_title: int | None = None      # None = the longest title (the film)
        self.mpv = self._make_mpv()

        # ── stage: video + overlays
        self.stage = Stage(self)
        self.setCentralWidget(self.stage)
        self.video = VideoWidget(mpv_module, self.mpv, self.stage, cfg.get("renderer", "auto"))
        self.video.clicked.connect(lambda: self.toggle_pause() if self.path else None)
        self.video.double_clicked.connect(self.toggle_fullscreen)
        self.video.context_menu.connect(self.show_context_menu)
        self.video.wheel.connect(lambda d: self.change_volume(int(self.cfg.get("vol_step", 5)) * d))
        self.video.moved.connect(self.poke)
        self.video.ready.connect(self._video_ready)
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
        self.plpanel.play.connect(self.play_index)
        self.plpanel.close_btn.clicked.connect(lambda: self.toggle_playlist(False))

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
        self.chapter_lbl.setToolTip(t("chapters") + " (PgUp / PgDn)")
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
        self.top_full = ctl_button("fa6s.expand", t("fullscreen") + " (F)", 16, self.toggle_fullscreen)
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
        self.b_prev = ctl_button("fa6s.backward-step", t("prev") + " (PgUp)", 18, self.play_prev)
        self.b_back = ctl_button("fa6s.rotate-left", t("back10") + " (←)", 18, lambda: self.seek_rel(-10))
        self.b_play = ctl_button("fa6s.play", t("play") + " (Space)", 24, self.toggle_pause)
        self.b_fwd = ctl_button("fa6s.rotate-right", t("fwd10") + " (→)", 18, lambda: self.seek_rel(10))
        self.b_next = ctl_button("fa6s.forward-step", t("next") + " (PgDn)", 18, self.play_next)
        for b in (self.b_prev, self.b_back, self.b_play, self.b_fwd, self.b_next):
            row.addWidget(b)
        self.b_vol = ctl_button("fa6s.volume-high", t("mute") + " (M)", 18, self.toggle_mute)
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
        self.b_audio = ctl_button("fa6s.headphones", t("audio") + " (A)", 18)
        self.b_audio.setPopupMode(self.b_audio.ToolButtonPopupMode.InstantPopup)
        self.b_audio.setMenu(self._lazy_menu(self._fill_audio_menu))
        self.b_subs = ctl_button("fa6s.closed-captioning", t("subs") + " (S)", 18)
        self.b_subs.setPopupMode(self.b_subs.ToolButtonPopupMode.InstantPopup)
        self.b_subs.setMenu(self._lazy_menu(self._fill_subs_menu))
        self.b_list = ctl_button("fa6s.list-ul", t("playlist") + " (L)", 18, lambda: self.toggle_playlist())
        self.b_more = ctl_button("fa6s.sliders", t("more"), 18)
        self.b_more.setPopupMode(self.b_more.ToolButtonPopupMode.InstantPopup)
        self.b_more.setMenu(self._lazy_menu(self._fill_more_menu))
        self.b_full = ctl_button("fa6s.expand", t("fullscreen") + " (F)", 18, self.toggle_fullscreen)
        for b in (self.b_speed, self.b_audio, self.b_subs, self.b_list, self.b_more, self.b_full):
            row.addWidget(b)
        v.addLayout(row)

    def _lazy_menu(self, fill) -> QMenu:
        m = QMenu(self)
        m.setWindowFlag(Qt.WindowStaysOnTopHint, True)   # в полноэкранном режиме меню не должно уходить за окно (Windows)
        m.aboutToShow.connect(lambda: (m.clear(), fill(m)))
        m.aboutToShow.connect(self.poke)
        return m

    def layout_overlays(self):
        w, h = self.stage.width(), self.stage.height()
        self.video.setGeometry(0, 0, w, h)
        self.top.setGeometry(0, 0, w, 86)
        ch = self.ctl.sizeHint().height()
        self.ctl.setGeometry(0, h - ch, w, ch)
        pw = min(380, max(260, w // 3))
        self.plpanel.setGeometry(w - pw, 0, pw, h - (ch if self.ctl.isVisible() else 0))
        self.stage.toast_top = 70 if self.top.isVisible() else 24
        self.pulse.move((w - self.pulse.width()) // 2, (h - self.pulse.height()) // 2)
        self._grip.move(w - 18, h - 18)
        self._grip.raise_()
        self.skip_btn.adjustSize()
        self.skip_btn.move(w - self.skip_btn.width() - 24, h - (ch if self.ctl.isVisible() else 0) - self.skip_btn.height() - 18)
        for wdg in (self.top, self.ctl, self.plpanel, self.bubble, self.toast, self.pulse, self.skip_btn):
            wdg.raise_()

    # ── idle: hide controls and the cursor while watching ─────
    def eventFilter(self, obj, e):
        if e.type() == e.Type.MouseMove and self.isActiveWindow():
            self.poke()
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
        if pos != getattr(self, "_sub_pos", None):
            self._sub_pos = pos
            try:
                self.mpv.sub_pos = pos
            except Exception:
                pass

    def _set_idle_view(self, idle: bool):
        """No file: the player itself — black picture, title and controls (▶ / Ctrl+O / drop opens a file)."""
        self.top.setVisible(True)
        self.ctl.setVisible(True)
        self.top_close.setVisible(not idle)
        if idle:
            self.idle.stop()
            self.plpanel.hide()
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
            self.b_play.setToolTip(t("open_file") + " (Ctrl+O)")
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
        """One file → its folder becomes the playlist; several → exactly those; subtitles → loaded."""
        paths = [p for p in paths if p]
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
        self.playlist = items
        self.play_index(idx)

    def _video_ready(self):
        # the "Using the … renderer." line is out: verbose messages are not needed any more
        QTimer.singleShot(1500, lambda: self._quiet_log())
        if self._pending_index is not None:
            idx, self._pending_index = self._pending_index, None
            self.play_index(idx)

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
        self.plpanel.set_items(self.playlist, self.index)
        self._smtc_track()
        self.jl_timer.start()
        self.b_prev.setEnabled(idx > 0)
        self.b_next.setEnabled(idx < len(self.playlist) - 1)
        self.poke()

    def play_next(self):
        if self.index < len(self.playlist) - 1:
            self.play_index(self.index + 1)

    def play_prev(self):
        if self.position > 5 or self.index <= 0:
            self.seek_abs(0)
        else:
            self.play_index(self.index - 1)

    def close_file(self):
        self._save_position()
        config.save(self.cfg)
        self.mpv.command("stop")
        self.path = ""
        self.index = -1
        self.paused = True
        self._set_idle_view(True)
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
        if self.cfg.get("resume", True) and pos and self.duration and pos < self.duration - 10:
            self.mpv.command("seek", pos, "absolute")
            self._resume_note = fmt_time(pos)
            self.toast.show_text(t("resumed", fmt_time(pos)), 3500)
        self._update_badges()
        self._af = None
        self.apply_audio(quiet=True)
        self._smtc_request_frame()
        self._smtc_status()

    def _on_failed(self, code: int):
        if not self.path:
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
                self.b_play.setToolTip(t("open_file") + " (Ctrl+O)")
                return
            self.b_play.setIcon(style.icon("fa6s.play" if self.paused else "fa6s.pause", "#ffffff"))
            self.b_play.setToolTip((t("play") if self.paused else t("pause")) + " (Space)")
            self._smtc_status()
            if self.paused:
                self.poke()
                self.idle.stop()
            else:
                self.idle.start()
        elif name == "duration":
            self.duration = float(val or 0)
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
        self.bubble.want_images = self._thumbs_ok()
        self.bubble.set_content(fmt_time(sec, self.duration >= 3600), chap, img, self._frame_size())
        gp = self.seekbar.mapTo(self.stage, QPoint(x, 0))
        bx = max(6, min(self.stage.width() - self.bubble.width() - 6, gp.x() - self.bubble.width() // 2))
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
        v = max(0, min(150, int(round(self._get("volume", 80))) + delta))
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
            self.showFullScreen()
        self._full_icons()
        self.poke()

    def _full_icons(self):
        """Both full-screen buttons (bottom bar, top right) show what a click does."""
        full = self.isFullScreen()
        for b in (self.b_full, getattr(self, "top_full", None)):
            if b is None or (b is self.b_full and self.mini):
                continue
            b.setIcon(style.icon("fa6s.compress" if full else "fa6s.expand", "#ffffff"))
            b.setToolTip((t("fullscreen_exit") + " (F / Esc)") if full else (t("fullscreen") + " (F)"))

    def toggle_playlist(self, on: bool | None = None):
        on = not self.plpanel.isVisible() if on is None else on
        if on and not self.playlist:
            return
        self.plpanel.set_items(self.playlist, self.index)
        self.plpanel.setVisible(on)
        self.layout_overlays()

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
        self.mpv.command("cycle", "aid" if kind == "audio" else "sid")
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
        self.b_full.setToolTip(t("mini_back") + " (Esc)" if mini else t("fullscreen") + " (F)")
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
            a.triggered.connect(lambda: setattr(self.mpv, "sid", "no"))
            grp.addAction(a)
        for tr in items:
            a = m.addAction(self._track_label(tr))
            a.setCheckable(True)
            a.setChecked(bool(tr.get("selected")))
            prop = "aid" if kind == "audio" else "sid"
            a.triggered.connect(lambda _=False, i=tr["id"], p=prop: setattr(self.mpv, p, i))
            grp.addAction(a)
        if kind == "audio" and not items:
            m.addAction(t("no_audio")).setEnabled(False)

    def apply_audio(self, quiet: bool = False):
        """Sound mode + equalizer → mpv's audio filter chain (rebuilt when the channel count changes)."""
        ap = self._get("audio-params", {}) or {}
        ch = int(ap.get("channel-count") or 2)
        layout = str(ap.get("channels") or "")
        af = audio.build(self.cfg.get("audio_mode", "off"), self.cfg.get("eq", [0] * 10), ch, layout,
                         audio.upmix_active(self.cfg, ch))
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
                    t("equalizer") + ("  ✓" if eq_on else "") + "…\tE", self.equalizer_dialog)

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
        for v, txt in ((-0.1, "−0.1 s  (Ctrl+Z)"), (-0.05, "−0.05 s"), (0.05, "+0.05 s"), (0.1, "+0.1 s  (Ctrl+X)")):
            d.addAction(txt, lambda v=v: self.shift_audio(v))
        d.addAction(t("reset"), lambda: self.shift_audio(None))
        ch = m.addMenu(style.icon("fa6s.circle-nodes"), t("ch_menu"))
        self._radio(ch, [(v, t(k)) for v, k in CHANNEL_KEYS], self.cfg.get("audio_channels", "auto-safe"),
                    self.set_channels)
        up = m.addAction(style.icon("fa6s.expand", style.ACCENT_LIGHT if self.cfg.get("upmix") else style.TEXT),
                         t("upmix") + "\tU", self.toggle_upmix)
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
        d = m.addMenu(style.icon("fa6s.clock"), t("sub_delay", f"{float(self._get('sub-delay', 0)):+.1f}"))
        for v, txt in ((-0.5, "−0.5 s  (Z)"), (-0.1, "−0.1 s"), (0.1, "+0.1 s"), (0.5, "+0.5 s  (X)")):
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
                    lambda: self.settings_dialog(3))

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
        m.addAction(style.icon("fa6s.circle-half-stroke"), t("picture") + "…\tV", self.picture_dialog)
        sm = m.addAction(style.icon("fa6s.wand-magic-sparkles"), t("smooth") + "\tH", self.toggle_smooth)
        sm.setCheckable(True)
        sm.setChecked(bool(self.cfg.get("smooth")))
        db = m.addAction(style.icon("fa6s.droplet"), t("deband"),
                         lambda: self.toggle_pref("deband", "deband", t("deband")))
        db.setCheckable(True)
        db.setChecked(bool(self.cfg.get("deband")))
        q = m.addMenu(style.icon("fa6s.gem"), t("set_quality"))
        self._radio(q, [(k, t("q_menu_" + k)) for k in ("fast", "normal", "high")], self.cfg.get("quality", "normal"),
                    self.set_quality)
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
        self._radio(rot, [(d, f"{d}°" + ("\tCtrl+R" if d == 90 else "")) for d in (0, 90, 180, 270)],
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
        a, b = self.seekbar.loop
        ab_txt = t("ab_menu_set_a") if a is None else t("ab_menu_set_b") if b is None else t("ab_menu_clear")
        m.addAction(style.icon("fa6s.arrows-left-right-to-line"), ab_txt + "\tB", self.ab_step)
        if self.path and not self.disc and os.path.isfile(self.path):
            m.addAction(style.icon("fa6s.scissors"), t("clip_cut"), self.cut_clip)
        rep = self.cfg.get("repeat", "off")
        self._fill_repeat_menu(m.addMenu(style.icon("fa6s.repeat", style.ACCENT_LIGHT if rep != "off" else style.TEXT),
                                         t("set_repeat") + ("" if rep == "off" else " · " + t("rep_" + rep)) + "\tR"))
        after = m.addMenu(style.icon("fa6s.power-off", style.ACCENT_LIGHT if self.after_action != "nothing" else style.TEXT),
                          t("after") + ("" if self.after_action == "nothing" else " · " + t("after_" + self.after_action)))
        self._fill_after_menu(after)
        m.addSeparator()
        self._fill_video_menu(m.addMenu(style.icon("fa6s.film"), t("video_menu")))
        mi = m.addAction(style.icon("fa6s.clone"), t("mini") + "\tCtrl+M", self.toggle_mini)
        mi.setCheckable(True)
        mi.setChecked(self.mini)
        a = m.addAction(style.icon("fa6s.thumbtack"), t("on_top") + "\tT", self.toggle_on_top)
        a.setCheckable(True)
        a.setChecked(bool(self.cfg.get("on_top")))
        m.addSeparator()
        m.addAction(style.icon("fa6s.camera"), t("screenshot") + "\tCtrl+S", self.screenshot)
        m.addAction(style.icon("fa6s.table-cells"), t("sheet") + "…\tCtrl+Shift+S", lambda: self.sheet_dialog())
        m.addAction(style.icon("fa6s.location-crosshairs"), t("goto") + "…\tCtrl+G", lambda: self.goto_dialog())
        m.addAction(style.icon("fa6s.copy"), t("copy_time") + "\tCtrl+Shift+C", lambda: self.copy_time())
        if self.path and not self.disc and os.path.isfile(self.path):
            m.addAction(style.icon("fa6s.arrow-up-right-from-square"), t("convert_open"), self.open_in_convert)
        m.addAction(style.icon("fa6s.circle-info"), t("stats") + "\tI", self.toggle_stats)
        m.addAction(style.icon("fa6s.quote-left"), t("prompt"), self.show_prompt)
        if self.path and os.path.exists(self.path):
            m.addAction(style.icon("fa6s.folder-open"), t("show_in_folder"), lambda: winint.show_in_explorer(self.path))
        m.addSeparator()
        self._fill_help(m)

    def _fill_help(self, m: QMenu):
        m.addAction(style.icon("fa6s.gear"), t("settings") + "…\tCtrl+,", self.settings_dialog)
        m.addAction(style.icon("fa6s.keyboard"), t("keys") + "\tF1", self.keys_dialog)
        m.addAction(style.icon("fa6s.circle-question"), t("about") + "…", self.about_dialog)

    def show_context_menu(self, pos: QPoint):
        m = QMenu(self)
        m.setWindowFlag(Qt.WindowStaysOnTopHint, True)   # иначе в полноэкранном режиме меню уходит за окно (Windows)
        m.addAction(style.icon("fa6s.file-video"), t("open_file") + "\tCtrl+O", self.open_dialog)
        m.addAction(style.icon("fa6s.folder-open"), t("open_folder"), self.open_folder_dialog)
        m.addAction(style.icon("fa6s.globe"), t("open_url") + "\tCtrl+U", self.open_url_dialog)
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
                        (t("pause") if not self.paused else t("play")) + "\tSpace", self.toggle_pause)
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
    def settings_dialog(self, tab: int = 0):
        from .dialogs import SettingsDialog
        was_on_top = bool(self.cfg.get("on_top"))
        d = SettingsDialog(self.cfg, self, self._get("audio-device-list", []) or [], tab)
        if d.exec():
            config.save(self.cfg)
            self.apply_prefs()
            self.apply_smooth()
            if d.reset_all:
                self.apply_picture()
                self.apply_audio(quiet=True)
            if bool(self.cfg.get("on_top")) != was_on_top and not self.mini:
                self.cfg["on_top"] = was_on_top
                self.toggle_on_top()
            self.bubble.want_images = bool(self.cfg.get("thumbs", True))
            self._af = None
            self.apply_audio(quiet=True)
            self._update_badges()
            self._setup_smtc()
            self.jl_timer.start()
            if d.lang_changed:
                QMessageBox.information(self, APP_TITLE, t("restart_lang"))
            elif d.renderer_changed:
                QMessageBox.information(self, APP_TITLE, t("restart_renderer"))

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

    def open_url_dialog(self):
        from PySide6.QtWidgets import QInputDialog
        clip = QApplication.clipboard().text().strip()
        guess = clip if re.match(r"^(https?|rtmp|rtsp|mms|udp|rtp|srt)://\S+$", clip, re.I) else ""
        url, ok = QInputDialog.getText(self, t("open_url").rstrip("…"), t("open_url_q"), text=guess)
        url = (url or "").strip()
        if ok and url:
            self.open_paths([url])

    def keys_dialog(self):
        from .dialogs import KeysDialog
        KeysDialog(self).exec()

    # ── keyboard ──────────────────────────────────────────────
    def keyPressEvent(self, e):
        k, mod = latin_key(e), e.modifiers()
        ctrl, shift = bool(mod & Qt.ControlModifier), bool(mod & Qt.ShiftModifier)
        step = 60 if shift else 10 if ctrl else int(self.cfg.get("seek_step", 5))
        vstep = int(self.cfg.get("vol_step", 5))
        media = {Qt.Key_MediaPlay: "play", Qt.Key_MediaTogglePlayPause: "play", Qt.Key_MediaPause: "pause",
                 Qt.Key_MediaNext: "next", Qt.Key_MediaPrevious: "prev", Qt.Key_MediaStop: "stop"}.get(k)
        if media:
            self._media_key_at = (media, time.monotonic())
        if k == Qt.Key_MediaStop:
            if self.path and not self.paused:
                self.mpv.pause = True
        elif k in (Qt.Key_Space, Qt.Key_K, Qt.Key_MediaPlay, Qt.Key_MediaPause, Qt.Key_MediaTogglePlayPause):
            self.toggle_pause()
        elif k == Qt.Key_Right:
            self.seek_rel(step)
        elif k == Qt.Key_Left:
            self.seek_rel(-step)
        elif k == Qt.Key_Up:
            self.change_volume(vstep)
        elif k == Qt.Key_Down:
            self.change_volume(-vstep)
        elif k in (Qt.Key_F, Qt.Key_Return, Qt.Key_Enter) and not ctrl:
            self.toggle_fullscreen()
        elif k == Qt.Key_Escape:
            if self.mini:
                self.toggle_mini()
            elif self.isFullScreen():
                self.toggle_fullscreen()
            elif self.plpanel.isVisible():
                self.toggle_playlist(False)
        elif k == Qt.Key_M and not ctrl:
            self.toggle_mute()
        elif k == Qt.Key_A:
            self.cycle("audio")
        elif k == Qt.Key_S and ctrl and e.modifiers() & Qt.ShiftModifier:
            self.sheet_dialog()
        elif k == Qt.Key_S and ctrl:
            self.screenshot()
        elif k == Qt.Key_S:
            self.cycle("sub")
        elif k == Qt.Key_Z and ctrl:
            self.shift_audio(-0.1)
        elif k == Qt.Key_X and ctrl:
            self.shift_audio(0.1)
        elif k == Qt.Key_Z:
            self.shift_sub(-0.5 if not shift else -0.1)
        elif k == Qt.Key_X:
            self.shift_sub(0.5 if not shift else 0.1)
        elif k == Qt.Key_M and ctrl:
            self.toggle_mini()
        elif k == Qt.Key_B:
            self.ab_step()
        elif k == Qt.Key_V:
            self.picture_dialog()
        elif k == Qt.Key_H:
            self.toggle_smooth()
        elif k == Qt.Key_R and ctrl:
            self.rotate()
        elif k == Qt.Key_R:
            self.cycle_repeat()
        elif k == Qt.Key_U and ctrl:
            self.open_url_dialog()
        elif k == Qt.Key_U:
            self.toggle_upmix()
        elif k == Qt.Key_PageDown and not shift and self.chapter_step(1):
            pass                                   # chapters first; Shift+PgDn / N always go to the next file
        elif k == Qt.Key_PageUp and not shift and self.chapter_step(-1):
            pass
        elif k in (Qt.Key_PageDown, Qt.Key_N, Qt.Key_MediaNext):
            self.play_next()
        elif k in (Qt.Key_PageUp, Qt.Key_P, Qt.Key_MediaPrevious):
            self.play_prev()
        elif k == Qt.Key_C and self._chapters and not ctrl:
            self._chapters_popup(QCursor.pos())
        elif k == Qt.Key_E:
            self.equalizer_dialog()
        elif k == Qt.Key_D and not ctrl:
            self.set_audio_mode("off" if self.cfg.get("audio_mode", "off") == "dialog" else "dialog")
        elif k == Qt.Key_BracketRight:
            self.step_speed(True)
        elif k == Qt.Key_BracketLeft:
            self.step_speed(False)
        elif k == Qt.Key_Backspace:
            self.set_speed(1.0)
        elif k == Qt.Key_Period and self.path:
            self.frame_step(1)
        elif k == Qt.Key_Comma and self.path and not ctrl:
            self.frame_step(-1)
        elif k == Qt.Key_G and ctrl:
            self.goto_dialog()
        elif k == Qt.Key_C and ctrl and shift:
            self.copy_time()
        elif k == Qt.Key_Home:
            self.seek_abs(0)
            self.toast.show_text(t("from_start"))
        elif k == Qt.Key_I:
            self.toggle_stats()
        elif k == Qt.Key_L:
            self.toggle_playlist()
        elif k == Qt.Key_T:
            self.toggle_on_top()
        elif k == Qt.Key_O and ctrl:
            self.open_dialog()
        elif k == Qt.Key_W and ctrl:
            self.close_file()
        elif k == Qt.Key_Comma and ctrl:
            self.settings_dialog()
        elif k == Qt.Key_F1:
            self.keys_dialog()
        elif Qt.Key_0 <= k <= Qt.Key_9 and self.duration:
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
        self._save_position()
        self.cfg["geometry"] = bytes(self.saveGeometry().toBase64()).decode() if not self.isFullScreen() else self.cfg.get("geometry", "")
        config.save(self.cfg)
        QApplication.instance().removeEventFilter(self)
        self.ui_timer.stop()
        self.thumbs.stop()
        self.jl_timer.stop()
        if self.cfg.get("jumplist", True) and winint.IS_WIN:
            self.update_jumplist()                   # the resume times of the last film
        if self.smtc is not None:
            self.smtc.stop()
            self.smtc = None
        try:
            self.video.shutdown()
            self.mpv.terminate()
        except Exception:
            pass
        installer = getattr(self, "_installer", "")
        if installer:                         # self-update: settings saved, let the installer in
            from . import updater
            winint.release_mutex()
            updater.run_installer(installer)
        super().closeEvent(e)
