import locale
import os
import shutil
import subprocess
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SRT_RU = "1\n00:00:02,000 --> 00:00:04,000\nПервая фраза\n\n2\n00:00:06,000 --> 00:00:08,000\n<i>Вторая</i> фраза\nв две строки\n\n" \
         "3\n00:00:12,500 --> 00:00:14,000\nТретья ёлка\n"
SRT_EN = "1\n00:00:02,000 --> 00:00:04,000\nThe first line\n\n2\n00:00:06,000 --> 00:00:08,000\nThe second {line}\n\n" \
         "3\n00:00:12,500 --> 00:00:14,000\nThe third\n"


def ff(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-y", *args], check=True)


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    """film.mkv: 20 s, 5.1 (rus) and stereo (eng), subtitles rus + eng (SRT) and an ASS track; more files beside."""
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is needed")
    d = str(tmp_path_factory.mktemp("media"))
    for name, text in (("ru.srt", SRT_RU), ("en.srt", SRT_EN)):
        with open(os.path.join(d, name), "w", encoding="utf-8") as f:
            f.write(text)
    p = [os.path.join(d, x) for x in ("ru.srt", "en.srt")]
    six = "pan=5.1|" + "|".join(f"c{i}=c0" for i in range(6))
    ff("-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=20", "-f", "lavfi", "-i", "sine=f=440:d=20", "-i", p[0], "-i", p[1],
       "-filter_complex", f"[1]asplit[a][b];[a]{six}[s]", "-map", "0:v", "-map", "[s]", "-map", "[b]", "-map", "2", "-map", "3",
       "-map", "3", "-c:v", "libx264", "-preset", "ultrafast", "-c:a:0", "ac3", "-c:a:1", "aac", "-c:s:0", "srt", "-c:s:1", "srt",
       "-c:s:2", "ass", "-metadata:s:a:0", "language=rus", "-metadata:s:a:1", "language=eng", "-metadata:s:s:0", "language=rus",
       "-metadata:s:s:1", "language=eng", "-metadata:s:s:2", "language=ger", "-disposition:s:0", "default",
       "-disposition:s:1", "0", "-disposition:s:2", "0", os.path.join(d, "film.mkv"))
    ff("-i", os.path.join(d, "film.mkv"), "-map", "0:v", "-map", "0:a:1", "-c", "copy", os.path.join(d, "plain.mp4"))
    return d


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication
    from player import main, style
    main._surface_format()
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(style.stylesheet())
    locale.setlocale(locale.LC_NUMERIC, "C")
    return app


def pump(app, seconds, until=None):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if until is not None and until():
            return True
        time.sleep(0.01)
    return until is None


@pytest.fixture()
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    return str(tmp_path)


@pytest.fixture()
def win(qapp, data):
    """A real player window; the picture needs OpenGL (Xvfb on CI), the sound goes nowhere."""
    from player import config, main
    from player.window import PlayerWindow
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        pytest.skip("needs a screen with OpenGL (xvfb-run, QT_QPA_PLATFORM=xcb)")
    cfg = config.load()
    cfg.update(smtc=False, jumplist=False, check_updates=False, autoplay_next=False, slang="rus", alang="rus")
    w = PlayerWindow(main.load_mpv(), cfg)
    w.mpv["ao"] = "null"
    w.resize(1000, 600)
    w.show()
    assert pump(qapp, 15, lambda: w.video.ctx is not None)
    yield w
    w.close()
    pump(qapp, 0.2)
