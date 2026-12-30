"""The real window with a real film: second subtitles, lines, bookmarks, keys, the Settings window."""
import json
import os

import pytest
from conftest import pump
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication, QCheckBox

from player import config, keys


def press(w, key, mod=Qt.NoModifier, text=""):
    QApplication.sendEvent(w, QKeyEvent(QEvent.KeyPress, key, mod, text))


@pytest.fixture()
def film(win, qapp, media):
    path = os.path.join(media, "film.mkv")
    win.open_paths([path])
    assert pump(qapp, 15, lambda: win.duration > 19 and win._get("time-pos") and len(win.tracks) == 6)
    win.mpv.pause = True
    assert pump(qapp, 5, lambda: win.paused)
    return win


def at(w, app, sec):
    w.seek_abs(sec)
    assert pump(app, 8, lambda: abs((w._get("time-pos") or 0) - sec) < 0.1), w._get("time-pos")


def test_the_second_subtitles(film, qapp):
    w = film
    assert w._get("sid") == 1 and w._sub2_now == 0
    w.toggle_sub2()
    assert w._sub2_now == 2 and w._get("secondary-sid") == 2
    at(w, qapp, 7)
    assert pump(qapp, 5, lambda: "second" in w._sub2_text)
    assert "The second" in w._sub2_drawn and "\\an8" in w._sub2_drawn
    before = w._sub_pos
    w.cfg.update(sub2_pos="bottom", sub2_pause=True)
    w._sub_room(True)
    assert "\\an2" in w._sub2_drawn and w._sub_pos < before                     # the main ones moved up
    w.mpv.pause = False
    assert pump(qapp, 5, lambda: w._sub2_drawn == "")                           # only while paused
    w.mpv.pause = True
    w.cycle("sub")                                                              # English is the main one now …
    assert pump(qapp, 5, lambda: w._get("sid") == 2 and w._sub2_now == 0)       # … then there is no second
    w.set_sub2(1)
    assert w._sub2_now == 1
    w.set_sub2(0)
    assert w._sub2_now == 0 and w._sub2_text == "" and not w.cfg["sub2"]


def test_lines(film, qapp):
    w = film
    at(w, qapp, 1)
    press(w, Qt.Key_Right, Qt.AltModifier)
    assert pump(qapp, 8, lambda: w.phrases and abs(w._get("time-pos") - 1.8) < 0.1), (w.phrases, w._get("time-pos"))
    pump(qapp, 0.3)
    press(w, Qt.Key_Right, Qt.AltModifier)
    assert pump(qapp, 8, lambda: abs(w._get("time-pos") - 5.8) < 0.1), w._get("time-pos")
    pump(qapp, 0.3)
    press(w, Qt.Key_Left, Qt.AltModifier)
    assert pump(qapp, 8, lambda: abs(w._get("time-pos") - 1.8) < 0.1)
    w.cfg["phrase_pause"] = True
    at(w, qapp, 7)
    press(w, Qt.Key_Down, Qt.AltModifier)                                       # again, and it stops at the end
    assert pump(qapp, 6, lambda: not w.paused)
    assert pump(qapp, 8, lambda: w.paused) and abs(w._get("time-pos") - 8) < 0.5
    d = w.phrases_dialog()
    assert d.list.count() == 3 and w.phrases_dialog() is d
    d.search.setText("елка")
    assert [d.list.item(i).isHidden() for i in range(3)] == [True, True, False]
    d._enter()
    assert pump(qapp, 8, lambda: abs(w._get("time-pos") - 12.3) < 0.1)
    w.cycle("sub")
    assert pump(qapp, 8, lambda: w.phrases and w.phrases[0].text == "The first line" and d.list.count() == 3)
    d.close()
    pump(qapp, 0.2)
    assert w._ph_dlg is None


def test_bookmarks_with_frames(film, qapp):
    w = film
    at(w, qapp, 5)
    press(w, Qt.Key_B, Qt.ControlModifier)
    at(w, qapp, 15)
    press(w, Qt.Key_B, Qt.ControlModifier)
    assert [round(m[0]) for m in w.seekbar.marks] == [5, 15]
    pump(qapp, 0.4)
    w.bookmark_step(-1)
    assert pump(qapp, 5, lambda: abs(w._get("time-pos") - 5) < 0.1)
    d = w.bookmarks_dialog()
    assert d.list.count() == 2

    def drawn(i):
        im = d.list.item(i).icon().pixmap(144, 81).toImage()
        return any(im.pixelColor(x, 40).lightness() > 20 for x in range(5, im.width(), 9))
    assert pump(qapp, 15, lambda: drawn(0) and drawn(1))
    d.list.setCurrentRow(0)
    d.remove()
    assert d.list.count() == 1 and len(config.load()["bookmarks"][w.path]) == 1
    d.close()
    w.close_file()
    assert w.seekbar.marks == []


def test_keys_and_the_mouse(film, qapp):
    w = film
    w.mpv.volume = 50
    pump(qapp, 0.2)
    wheel = QWheelEvent(QPointF(9, 9), QPointF(9, 9), QPoint(), QPoint(0, 120), Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
    QApplication.sendEvent(w.video, wheel)
    assert pump(qapp, 3, lambda: round(w._get("volume")) == 55)
    keys.assign(w.cfg, "mute", 0, "Middle")
    ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(9, 9), QPointF(9, 9), Qt.MiddleButton, Qt.MiddleButton, Qt.NoModifier)
    QApplication.sendEvent(w.video, ev)
    assert pump(qapp, 3, lambda: w._get("mute") is True)
    press(w, Qt.Key_M)                                                          # it has lost its key
    pump(qapp, 0.3)
    assert w._get("mute") is True
    at(w, qapp, 1)
    press(w, Qt.Key_5)
    assert pump(qapp, 5, lambda: abs(w._get("time-pos") - 10) < 0.2)
    assert not [a for a in keys.ACTIONS if a not in w._commands()] and len(w._commands()) == len(keys.ACTIONS)
    w.settings_applied()
    assert "Ctrl" not in w.b_vol.toolTip() and "Средняя" in w.b_vol.toolTip()


def test_sound_and_sharpness_reach_mpv(film, qapp):
    w = film
    w.cfg.update(levels={"front": 100, "center": 140, "surround": 100, "lfe": 100}, bass=True, audio_delay=120,
                 audio_rate=96000, upscale="light", sharpen=40)
    w.settings_applied()
    pump(qapp, 0.5)
    assert "1.4*c2" in w._af and "amerge" in w._af
    assert abs(w._get("audio-delay") - 0.12) < 1e-6 and int(w.mpv["audio-samplerate"]) == 96000
    files = w.mpv["glsl-shaders"]
    assert len(files) == 2 and files[0].endswith("8-0-4-1.glsl") and "AMOUNT 0.40" in open(files[1]).read()
    w.mpv.pause = False
    p = w._get("time-pos")
    assert pump(qapp, 10, lambda: w._get("time-pos") > p + 0.5)                 # it plays with all of that
    w.cfg.update(upscale="off", sharpen=0)
    w.settings_applied()
    assert w.mpv["glsl-shaders"] == []


@pytest.fixture()
def dialog(win):
    from player.settings import SettingsDialog
    made = []

    def make(page=""):
        d = SettingsDialog(win.cfg, win, [{"name": "auto"}, {"name": "wasapi/x", "description": "Speakers"}], page)
        d.applied.connect(win.settings_applied)
        d.preview.connect(win._preview_draft)
        d.show()
        made.append(d)
        return d
    yield make
    for d in made:
        d.close()


def test_every_page_and_nothing_changes_by_itself(win, dialog, qapp):
    before = json.dumps(win.cfg, sort_keys=True)
    d = dialog()
    for p in list(d._index):
        d.go(p)
        pump(qapp, 0.05)
        assert d.page() == p
    d.accept()
    assert json.dumps(win.cfg, sort_keys=True) == before
    covered = {k for ks in d._page_keys.values() for k in ks}
    assert not set(config.PROFILE_KEYS) - covered - {"picture"}                 # the picture has its own window


def test_search_reset_cancel(win, dialog, qapp):
    d = dialog("p_look")
    d.search.setText("сабвуфер")
    assert d.page() == "p_speakers" and d.items["p_look"].isHidden() and not d.items["p_speakers"].isHidden()
    d.search.setText("")
    assert not d.items["p_look"].isHidden()
    d.draft["levels"] = {"front": 50, "center": 50, "surround": 50, "lfe": 50}
    d.draft["seek_step"] = 30
    d._load()
    d.reset_page()
    assert d.draft["levels"] == config.DEFAULTS["levels"] and d.draft["seek_step"] == 30        # only this section
    d.reject()
    assert win.cfg["seek_step"] == 5


def test_the_sound_is_heard_before_apply_and_goes_back(film, dialog, qapp):
    w = film
    d = dialog("p_speakers")
    box = next(b for b in d.findChildren(QCheckBox) if "сабвуфер" in b.text())
    box.click()
    assert pump(qapp, 3, lambda: "amerge" in (w._af or "")) and not w.cfg["bass"]
    d.reject()
    assert w._af == ""


def test_profiles_and_keys_in_the_window(win, dialog, qapp, tmp_path):
    d = dialog("p_keys")
    cell = d.cells["bookmark", 0]
    cell.click()
    assert cell.waiting
    QApplication.sendEvent(cell, QKeyEvent(QEvent.KeyPress, Qt.Key_B, Qt.NoModifier, "b"))
    assert keys.of(d.draft, "bookmark")[0] == "B" and "A–B" in d.key_note.text() and d.cells["ab", 0].key == ""
    d.cells["ab", 0].click()
    QApplication.sendEvent(d.cells["ab", 0], QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    assert not d.cells["ab", 0].waiting and d.isVisible()
    d.add_profile("Ночью", {"audio_mode": "night"})
    d.add_profile("Ночью", {"audio_mode": "level"})
    assert [d.profile.itemData(i) for i in range(d.profile.count())] == ["", "Ночью", "Ночью 2"]
    d.apply()
    assert win.cfg["audio_mode"] == "level" and win.k("bookmark") == "B"
    config.export_file(d.draft, str(tmp_path / "s.json"))
    d.reject()
    win.next_profile()
    assert win.cfg["profile"] == "" and win.cfg["audio_mode"] == "off"
    d = dialog()
    assert d.import_file(str(tmp_path / "s.json")) and d.draft["profile"] == "Ночью 2"
    d.reset_page()


def test_the_list_of_keys(win, qapp):
    from player.dialogs import EqualizerDialog, KeysDialog
    d = KeysDialog(win, win.cfg)
    d.show()
    pump(qapp, 0.1)
    d.close()
    e = EqualizerDialog(win.cfg, win)
    e.panel.preset.setCurrentIndex(e.panel.preset.findData("bass"))
    assert win.cfg["eq"][0] == 6 and win.cfg["eq_preset"] == "bass"
    e.close()


def test_menus_build(film, qapp):
    from PySide6.QtWidgets import QMenu
    for fill in (film._fill_more_menu, film._fill_subs_menu, film._fill_audio_menu, film._fill_help):
        m = QMenu()
        fill(m)
        assert m.actions()


def _new_gl(w):
    """What Qt does when the window gets a new OpenGL context."""
    old = w.video.ctx
    w.video.makeCurrent()
    w.video.initializeGL()
    w.video.doneCurrent()
    w.video.update()
    assert w.video.ctx is not None and w.video.ctx is not old


@pytest.mark.parametrize("paused", [True, False])
def test_a_new_opengl_context_keeps_the_film(film, qapp, paused):
    """2.1.1: no exception, the picture comes back; the place, the tracks and the pause stay."""
    w = film
    w.mpv.aid, w.mpv.sid = 2, 2
    w.mpv.pause = True
    w.mpv.command("seek", 8, "absolute+exact")
    assert pump(qapp, 10, lambda: abs((w._get("time-pos") or 0) - 8) < 0.2 and w._get("video-out-params"))
    w.mpv.pause = paused
    pump(qapp, 0.3)
    for _ in range(2):
        _new_gl(w)
        assert pump(qapp, 10, lambda: w._back is None and w._get("vid") == 1 and w._get("video-out-params"))
    pump(qapp, 0.5)
    assert w._get("aid") == 2 and w._get("sid") == 2 and w.paused is paused
    assert abs(w._get("time-pos") - 8) < 0.2 if paused else 8 < w._get("time-pos") < 15


def test_a_new_opengl_context_with_a_silent_film(win, qapp, media, tmp_path):
    from conftest import ff
    p = str(tmp_path / "silent.mp4")
    ff("-i", os.path.join(media, "plain.mp4"), "-map", "0:v", "-c", "copy", p)
    win.open_paths([p])
    assert pump(qapp, 15, lambda: win.duration > 0 and win._get("video-out-params"))
    win.mpv.pause = True
    win.mpv.command("seek", 5, "absolute+exact")
    assert pump(qapp, 10, lambda: abs((win._get("time-pos") or 0) - 5) < 0.2)
    pump(qapp, 0.3)
    _new_gl(win)
    assert pump(qapp, 10, lambda: win._back is None and win._get("path") == p and win._get("video-out-params")
                and abs((win._get("time-pos") or 0) - 5) < 0.2)
    pump(qapp, 0.5)
    assert win.paused and win.path == p
