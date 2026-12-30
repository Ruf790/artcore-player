"""Entry point: one player window; files opened from Explorer go to the running copy."""
from __future__ import annotations

import locale
import os
import sys

from PySide6.QtCore import QTimer
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from . import APP_ID, APP_TITLE, VERSION, config, winint
from .i18n import set_lang, t

SERVER_NAME = "ArtCorePlayer-" + (os.environ.get("USERNAME") or os.environ.get("USER") or "user")
COMMANDS = ("--open-dialog", "--open-url")         # tasks of the taskbar Jump List


def _send_to_running(paths: list[str]) -> bool:
    s = QLocalSocket()
    s.connectToServer(SERVER_NAME)
    if not s.waitForConnected(400):
        return False
    s.write(("\n".join(paths) if paths else "--show").encode("utf-8"))   # paths and Jump List commands
    s.waitForBytesWritten(1000)
    s.disconnectFromServer()
    return True


def _surface_format() -> None:
    """libmpv's OpenGL renderer wants a 3.3+ core context (the default compatibility one breaks on some drivers)."""
    f = QSurfaceFormat()
    f.setVersion(3, 3)
    f.setProfile(QSurfaceFormat.CoreProfile)
    f.setSwapInterval(1)
    QSurfaceFormat.setDefaultFormat(f)


def load_mpv():
    winint.prepare_libmpv()
    locale.setlocale(locale.LC_NUMERIC, "C")        # libmpv refuses to start with a non-C LC_NUMERIC
    import mpv
    return mpv


def selftest() -> int:
    """CI: the built exe imports everything, finds libmpv, builds the window. Result in %TEMP%."""
    import tempfile
    import traceback
    out = os.path.join(tempfile.gettempdir(), "artcore_player_selftest.txt")
    try:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication(sys.argv)
        mpvmod = load_mpv()
        cfg = config.load()
        from .window import PlayerWindow
        win = PlayerWindow(mpvmod, cfg)
        win.show()
        for _ in range(10):
            app.processEvents()
        ver = win.mpv.mpv_version
        ff = win.mpv.ffmpeg_version
        lines = [f"OK {VERSION} {ver} ffmpeg {ff}"]
        api = mpvmod._mpv_client_api_version()
        lines.append("client API %d.%d, renderer: %s" % (api + (win.renderer_name(),)))
        if api < (2, 7):           # 1.8.0: the render API without gpu-next draws Dolby Vision 5 green and purple
            raise RuntimeError("libmpv %d.%d has no gpu-next in the render API (needs client API 2.7)" % api)
        from .thumbs import chain
        if "libplacebo" not in chain("dovi") or "zscale" not in chain(True):
            raise RuntimeError("preview chains")
        from . import audio
        af = audio.build("dialog", [0] * 10, 2, "", True)
        win.mpv.af = af                                  # libmpv takes the upmix chain
        lines.append("upmix: " + af)
        # 2.0.0: every new filter is in this libmpv, the shaders are in the build, Settings opens
        import time
        errors: list[str] = []
        m = mpvmod.MPV(vo="null", ao="null", config=False, loglevel="error",
                       log_handler=lambda lv, pre, txt: errors.append(f"{pre}: {txt.strip()}"))
        six = "|".join(f"c{i}=c0" for i in range(6))
        done = []
        for ch, layout, c in ((6, "5.1", {"levels": {"center": 130}}), (6, "5.1", {"bass": True}),
                              (6, "5.1", {"bass": True, "bass_cut": True}), (6, "5.1", {"denoise": "strong", "clarity": True}),
                              (2, "stereo", {"upmix_center": 60}), (2, "stereo", {"crossfeed": True})):
            # 2.1.1: the sound before is over first, or its time and channels are taken for those of this one
            m.command("stop")
            end = time.monotonic() + 15
            while not m.core_idle or m.time_pos is not None:
                if time.monotonic() > end:
                    raise RuntimeError(f"sound filters {c}: the sound before does not stop")
                time.sleep(0.02)
            m.af = audio.build("off", [0] * 10, ch, layout, "upmix_center" in c, c)
            m.play("av://lavfi:sine=d=9," + (f"pan=5.1|{six}" if ch == 6 else "pan=stereo|c0=c0|c1=c0"))
            end = time.monotonic() + 15
            while (m.time_pos or 0) < 0.4 and time.monotonic() < end:
                time.sleep(0.02)
            got = (m.audio_out_params or {}).get("channel-count")
            if errors or not m.time_pos or got != (6 if ch == 6 or "upmix_center" in c else 2):
                raise RuntimeError(f"sound filters {c}: {errors} time {m.time_pos} channels {got}")
            done.append("+".join(c))
        m.terminate()
        lines.append("sound filters played: " + ", ".join(done))
        win.cfg.update(upscale="strong", sharpen=50)
        if len(win.shader_files()) != 2:
            raise RuntimeError("shaders are missing: " + config.shaders_dir())
        win.apply_shaders()
        for name in ("secondary-sid", "secondary-sub-visibility", "audio-spdif", "audio-format", "audio-samplerate"):
            win.mpv[name]
        win.mpv.command("osd-overlay", 7, "ass-events", "{\\an8}test", 1280, 720)
        win.mpv.command("osd-overlay", 7, "none", "", 0, 0)
        from .settings import SettingsDialog
        d = SettingsDialog(win.cfg, win, win._get("audio-device-list", []) or [])
        for page in list(d._index):
            d.go(page)
            app.processEvents()
        d.close()
        lines.append(f"2.0: {len(d._index)} pages, shaders at {config.shaders_dir()}")
        # 2.1.0: the playlist panel, pinned; an .m3u8 there and back (Windows paths)
        from . import playlists
        win.cfg["pl_pinned"] = True
        win.resize(1280, 760)
        win.toggle_playlist(True)
        app.processEvents()
        if not win.plpanel.docked:
            raise RuntimeError("the playlist does not stand beside the picture")
        tmp = tempfile.mkdtemp()
        files = [os.path.join(tmp, "Ёлка 1.mkv"), os.path.join(tmp, "s", "b.mp4"), "https://x.y/z.mp4"]
        m3u = os.path.join(tmp, "list.m3u8")
        playlists.write_m3u(m3u, files, lambda _p: 60.0, "Selftest")
        if playlists.read_m3u(m3u) != files:
            raise RuntimeError(f"m3u8: {playlists.read_m3u(m3u)}")
        from PySide6.QtCore import QUrl
        with open(m3u, "w", encoding="utf-8") as f:
            f.write(QUrl.fromLocalFile(files[0]).toString(QUrl.FullyEncoded))
        if playlists.read_m3u(m3u) != files[:1]:
            raise RuntimeError(f"file:// in m3u8: {playlists.read_m3u(m3u)}")
        lines.append("2.1: playlists")
        from .widgets import fmt_precise, parse_goto
        if fmt_precise(514.208) != "0:08:34.208" or parse_goto("200", 23.976) != 200 / 23.976 \
                or parse_goto("8:34.208", 0) != 514.208 or parse_goto("abc", 24) is not None:
            raise RuntimeError("frame time helpers")
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from .window import latin_key
        ru_b = QKeyEvent(QEvent.KeyPress, 0x418, Qt.NoModifier, 0, 0x42, 0, "и")   # B on the Russian layout
        ru_dot = QKeyEvent(QEvent.KeyPress, 0x42E, Qt.NoModifier, 0, 0xBE, 0, "ю")
        if latin_key(ru_b) != Qt.Key_B or latin_key(ru_dot) != Qt.Key_Period:
            raise RuntimeError("keys on the Russian layout")
        fi = win.frame_info()                            # nothing open: no crash, no number
        lines.append(f"frames: {fmt_precise(514.208)} {fi['n']}")
        if winint.IS_WIN:
            win._setup_smtc()
            sm = win.smtc
            if sm is None or not sm.started.wait(10) or not sm.ok:
                raise RuntimeError(f"SMTC failed: {getattr(sm, 'error', 'off')}")
            sm.set_track("Selftest film", "Selftest folder", None)
            sm.set_status("playing")
            sm.set_timeline(12.0, 5400.0)
            got = sm.probe(10)
            lines.append(f"SMTC: {got} {sm.error}".strip())
            if got.get("title") != "Selftest film" or got.get("status") != 3:
                raise RuntimeError(f"SMTC did not take the film: {got} {sm.error}")
            from . import jumplist
            ok, err, _gone = jumplist.update(APP_ID + ".Selftest", [("Selftest.mkv", "C:\\Selftest.mkv", "")],
                                             [("Open file…", "--open-dialog", "")], "Recent")
            jumplist.clear(APP_ID + ".Selftest")
            lines.append(f"jump list: {ok} {err}".strip())
            if not ok:
                raise RuntimeError("jump list failed: " + err)
        win.close()
        with open(out, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return 0
    except Exception:
        with open(out, "w", encoding="utf-8") as f:
            f.write("FAIL\n" + traceback.format_exc())
        return 1


def main() -> int:
    args = sys.argv[1:]
    if "--selftest" in args:
        return selftest()
    paths = [a for a in args if not a.startswith("--")]
    cmds = [a for a in args if a in COMMANDS]
    cfg = config.load()
    set_lang(cfg.get("language", "ru"))
    winint.init_process(APP_ID)
    _surface_format()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_TITLE)
    app.setStyle("Fusion")
    from . import style
    app.setStyleSheet(style.stylesheet())
    app.setWindowIcon(style.app_icon())
    if cfg.get("language", "ru") == "ru":
        from PySide6.QtCore import QLibraryInfo, QTranslator
        tr = QTranslator(app)
        if tr.load("qtbase_ru", QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
            app.installTranslator(tr)

    if (cfg.get("single_window", True) or cmds) and _send_to_running(paths + cmds):
        return 0

    try:
        mpvmod = load_mpv()
    except Exception as e:
        QMessageBox.critical(None, APP_TITLE, t("mpv_missing", e))
        return 1
    locale.setlocale(locale.LC_NUMERIC, "C")         # QApplication may have changed it

    from .window import PlayerWindow
    win = PlayerWindow(mpvmod, cfg)
    win.restore_geometry()
    win.show()

    server = QLocalServer()
    QLocalServer.removeServer(SERVER_NAME)
    server.listen(SERVER_NAME)

    def on_conn():
        s = server.nextPendingConnection()

        def read():
            data = bytes(s.readAll()).decode("utf-8", "replace")
            lines = [ln for ln in data.splitlines() if ln and ln != "--show"]
            got = [ln for ln in lines if ln not in COMMANDS]
            if win.isMinimized():
                win.showNormal()
            win.raise_()
            win.activateWindow()
            if got:
                win.open_paths(got)
            for c in lines:
                if c in COMMANDS:
                    QTimer.singleShot(0, lambda c=c: win.run_command(c))
        s.readyRead.connect(read)
    server.newConnection.connect(on_conn)

    reopen = cfg.get("reopen", "")
    if reopen:
        cfg["reopen"] = ""
        config.save(cfg)
        if not paths and os.path.exists(reopen):
            paths = [reopen]                     # back to the film after a self-update
    if paths:
        QTimer.singleShot(0, lambda: win.open_paths(paths))
    for c in cmds:
        QTimer.singleShot(300, lambda c=c: win.run_command(c))
    QTimer.singleShot(4000, win.maybe_check_updates)
    code = app.exec()
    server.close()
    return code
