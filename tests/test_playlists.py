"""2.1: the playlists — the logic, the files, the lengths, and the panel in the real window."""
import json
import os
import shutil

import pytest
from conftest import pump
from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent, QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from player import config, playlists as pls


def test_editing_keeps_the_playing_file():
    p = pls.PlayList("x", list("abcde"))
    i = pls.insert(p, ["1", "2"], 1, 2)                  # before the playing «c»
    assert p.items == list("a12bcde") and p.items[i] == "c"
    i = pls.insert(p, ["9"], None, i)
    assert p.items[-1] == "9" and p.items[i] == "c"
    i = pls.remove(p, [0, 1, 7], i)
    assert p.items == list("2bcde") and p.items[i] == "c"
    order = pls.moved(5, [2, 0], 5)
    i = pls.reorder(p, order, i)
    assert p.items == list("bde2c") and p.items[i] == "c"
    i = pls.remove(p, [i], i)                            # the playing one itself: next = i + 1
    assert p.items == list("bde2") and i == 3
    assert pls.remove(p, range(4), i) == -1 and p.items == []
    assert pls.moved(4, [1], 1) == pls.moved(4, [1], 2) == [0, 1, 2, 3]
    assert pls.moved(4, [0], 4) == [1, 2, 3, 0]


def test_sorting(tmp_path):
    names = ["s1e10.mkv", "S1E2.mkv", "s1e1.mkv", "1 x.mkv"]
    files = [str(tmp_path / n) for n in names]
    for k, f in enumerate(files[:3]):
        open(f, "w").close()
        os.utime(f, (1000 - k, 1000 - k))
    got = lambda how, **k: [names[i] for i in pls.sorted_order(files, how, **k)]
    assert got("name") == ["1 x.mkv", "s1e1.mkv", "S1E2.mkv", "s1e10.mkv"]
    assert got("date") == ["s1e1.mkv", "S1E2.mkv", "s1e10.mkv", "1 x.mkv"]            # no such file: the last
    assert got("length", length={files[0]: 5, files[2]: 9}.get)[:2] == ["s1e10.mkv", "s1e1.mkv"]
    assert got("reverse") == names[::-1] and sorted(got("shuffle")) == sorted(names)


def test_m3u(tmp_path):
    d = tmp_path / "Мои фильмы"
    (d / "sub").mkdir(parents=True)
    items = [str(d / "Ёлка.mkv"), str(d / "sub" / "b.mp4"), str(d / "#1.mkv"), str(tmp_path / "up.avi"), "https://x.y/live.m3u8"]
    f = str(d / "list.m3u8")
    pls.write_m3u(f, items, {items[0]: 61.6}.get, "Список")
    text = open(f, encoding="utf-8").read()
    assert text.startswith("#EXTM3U\n#PLAYLIST:Список\n#EXTINF:62,Ёлка\nЁлка.mkv\n") and str(tmp_path / "up.avi") in text
    assert pls.read_m3u(f) == items
    shutil.move(str(d), str(tmp_path / "new"))                                  # the folder is moved with its list
    assert pls.read_m3u(str(tmp_path / "new" / "list.m3u8"))[0] == str(tmp_path / "new" / "Ёлка.mkv")
    old = tmp_path / "old.m3u"
    old.write_bytes("Кино.avi\r\nav://lavfi:sine\r\n".encode("cp1251"))
    assert pls.read_m3u(str(old)) == [str(tmp_path / "Кино.avi")]
    old.write_text("#EXTM3U\n" + QUrl.fromLocalFile(str(tmp_path / "a b.mkv")).toString(QUrl.FullyEncoded) + "\n")
    assert pls.read_m3u(str(old)) == [str(tmp_path / "a b.mkv")]
    hls = tmp_path / "hls.m3u8"
    hls.write_text("#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\na.ts\n")
    assert pls.is_list_file(f) is False and pls.is_list_file(str(old)) and not pls.is_list_file(str(hls))
    assert not pls.is_list_file("https://x.y/live.m3u8")


def test_saved_lists(tmp_path):
    f = str(tmp_path / "p.json")
    a = pls.Playlists(f)
    a.folder.items[:] = ["/x"]
    a.add(a.free_name("Плейлист", True), ["/1", "/2"])
    a.add(a.free_name("Плейлист", True), [])
    a.view = 2
    a.save()
    b = pls.Playlists(f)
    assert [(p.name, p.items) for p in b.lists] == [("", []), ("Плейлист 1", ["/1", "/2"]), ("Плейлист 2", [])] and b.view == 2
    assert not b.delete(b.folder) and b.delete(b.lists[1]) and b.view == 1
    with open(f, "w") as h:
        h.write("{broken")
    assert len(pls.Playlists(f).lists) == 1 and os.path.isfile(f + ".bad")       # kept, not overwritten
    with open(f, "w") as h:
        json.dump({"view": 9, "lists": [{"name": "a", "items": ["/1", 5, ""]}, 3]}, h)
    c = pls.Playlists(f)
    assert c.view == 0 and [p.items for p in c.lists] == [[], ["/1"]]


# ── the window ────────────────────────────────────────────────
@pytest.fixture()
def shelf(media, tmp_path):
    """Four files of a folder and one outside."""
    d = tmp_path / "shelf"
    d.mkdir()
    for n in ("e1.mp4", "e2.mp4", "e10.mp4", "e3.mp4"):
        shutil.copy(os.path.join(media, "plain.mp4"), d / n)
    shutil.copy(os.path.join(media, "film.mkv"), tmp_path / "other.mkv")
    return str(d)


def names(w):
    return [os.path.basename(p) for p in w.pl.shown.items]


def key(w, k):
    QApplication.sendEvent(w, QKeyEvent(QEvent.KeyPress, k, Qt.NoModifier, ""))


def test_the_panel(win, qapp, shelf, tmp_path):
    w, p = win, win.plpanel
    w.toggle_playlist(True)                                       # without a film: a list can be made first
    assert p.isVisible() and p.list.hint and p.list.count() == 0
    w.toggle_playlist(False)
    w.open_paths([os.path.join(shelf, "e2.mp4")])
    assert pump(qapp, 15, lambda: w.duration > 19)
    w.mpv.pause = True
    assert not w.lengths._thread                                  # the panel is closed: no other file is opened
    w.toggle_playlist(True)
    assert names(w) == ["e1.mp4", "e2.mp4", "e3.mp4", "e10.mp4"] and w.index == 1
    assert pump(qapp, 20, lambda: p.total.text().endswith(("1:19", "1:20"))), p.total.text()
    # the rows follow the total a moment later
    assert pump(qapp, 5, lambda: all(p.list.item(i).data(Qt.UserRole + 1) in ("0:19", "0:20") for i in range(4)))
    assert not p.rows()                                           # nothing chosen: Del does nothing
    key(w, Qt.Key_Delete)
    assert len(w.playlist) == 4
    p.list.item(0).setSelected(True)
    p.list.item(1).setSelected(True)                              # the playing one too
    key(w, Qt.Key_Delete)
    assert names(w) == ["e3.mp4", "e10.mp4"] and w.index == -1 and w.path.endswith("e2.mp4")
    assert w.b_next.isEnabled() and not w.b_prev.isEnabled()
    w.play_next()
    assert w.path.endswith("e3.mp4") and w.index == 0
    # Explorer → between the rows
    pump(qapp, 0.3)
    m = QMimeData()
    m.setUrls([QUrl.fromLocalFile(str(tmp_path / "other.mkv"))])
    r = p.list.visualItemRect(p.list.item(1))
    e = QDropEvent(QPointF(r.center().x(), r.top() + 2), Qt.CopyAction, m, Qt.LeftButton, Qt.NoModifier)
    p.list.dropEvent(e)
    assert pump(qapp, 3, lambda: names(w) == ["e3.mp4", "other.mkv", "e10.mp4"]) and w.index == 0 and p.rows() == [1]
    w.pl_move([0], 3)
    assert names(w)[-1] == "e3.mp4" and w.index == 2 and not w.b_next.isEnabled() and w.b_prev.isEnabled()
    w.pl_sort("name")
    assert names(w) == ["e3.mp4", "e10.mp4", "other.mkv"] and w.index == 0


def test_the_own_lists(win, qapp, shelf, monkeypatch):
    w, p = win, win.plpanel
    w.toggle_playlist(True)
    w.pl_new()
    w.pl_add([shelf])
    assert w.pl.view == 1 and len(w.pl.shown.items) == 4 and p.tabs.count() == 2
    w.toggle_pause()                                              # ▶ with the list open and no film
    assert w.pl.playing is w.pl.lists[1] and w.path.endswith("e1.mp4")
    assert pump(qapp, 15, lambda: w.duration > 19)
    p.tabs.setCurrentIndex(0)
    assert w.pl.view == 0 and p.list.count() == 0 and w.playlist is w.pl.lists[1].items      # looking changes nothing
    w.open_paths([os.path.join(shelf, "e3.mp4")])
    assert w.pl.playing is w.pl.folder and len(w.pl.lists[1].items) == 4
    p.tabs.setCurrentIndex(1)
    w.play_row(2)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    w.pl_delete(1)                                                # its film plays on, the next one is still known
    assert len(w.pl.lists) == 1 and w.path.endswith("e3.mp4") and w.b_next.isEnabled()
    w.play_next()
    assert w.path.endswith("e10.mp4")
    w.pl_new("Сериал", [os.path.join(shelf, "e1.mp4")])
    out = os.path.join(shelf, "s.m3u8")
    w.pl_save_file(out)
    w.open_paths([out])
    assert [x.name for x in w.pl.lists] == ["", "Сериал", "s"] and w.path.endswith("e1.mp4")
    w.open_paths([out])
    assert len(w.pl.lists) == 3                                   # opened again: the same tab
    assert [x.name for x in pls.Playlists().lists] == ["", "Сериал", "s"]


def test_search_and_keys(win, qapp, shelf):
    w, p = win, win.plpanel
    w.open_paths([shelf])
    assert pump(qapp, 15, lambda: w.duration > 19)
    w.mpv.pause = True
    w.toggle_playlist(True)
    pump(qapp, 0.3)
    assert not p.search.hasFocus()
    p.search.setFocus()
    before = w.isFullScreen(), w._get("mute")
    QTest.keyClicks(p.search, "e1 mf")                            # letters, not «mute» and «full screen»
    assert p.search.text() == "e1 mf" and (w.isFullScreen(), w._get("mute")) == before and p.list.hint
    p.search.setText("E1")
    assert [p.list.item(i).isHidden() for i in range(4)] == [False, True, True, False]
    p.list.selectAll()
    assert p.rows() == [0, 3]
    p.search.setText("10")
    assert p.rows() == [3]                                        # what is not seen is not removed
    QTest.keyClick(p.search, Qt.Key_Return)
    assert w.path.endswith("e10.mp4") and not w.isFullScreen()
    QTest.keyClick(p.search, Qt.Key_Escape)
    assert not p.search.text() and not p.search.hasFocus() and p.isVisible()


def test_beside_the_picture(win, qapp, shelf):
    w, p = win, win.plpanel
    w.resize(1200, 600)                                           # the fonts of every system are different
    w.open_paths([shelf])
    assert pump(qapp, 15, lambda: w.duration > 19)
    w.toggle_playlist(True)
    assert w.video.width() == w.stage.width()                     # over the picture
    w.pin_playlist()
    pump(qapp, 0.2)
    assert p.docked and w.video.width() + p.width() == w.stage.width() and w.ctl.width() == w.video.width()
    assert p.geometry().left() == w.video.geometry().right() + 1 and p.height() == w.stage.height()
    w.toggle_fullscreen()
    pump(qapp, 0.4)
    assert not p.isVisible() and w.video.width() == w.stage.width()
    w.toggle_fullscreen()
    pump(qapp, 0.4)
    assert p.isVisible() and p.docked
    w.toggle_mini()
    pump(qapp, 0.4)
    assert not p.isVisible() and w.video.width() == w.stage.width()
    w.toggle_mini()
    pump(qapp, 0.4)
    assert p.isVisible() and p.docked
    w.resize(600, 400)
    pump(qapp, 0.3)
    assert not p.docked and w.video.width() == w.stage.width()    # too narrow: over the picture again
    assert w.cfg["pl_pinned"] and w.cfg["pl_open"]


def test_lengths(qapp, data, media, tmp_path):
    from player import main
    film, gone, bad = os.path.join(media, "film.mkv"), str(tmp_path / "no.mkv"), str(tmp_path / "bad.mkv")
    with open(bad, "w") as f:
        f.write("not a film")
    snd = os.path.join(media, "a.mp3")
    if not os.path.isfile(snd):
        from conftest import ff
        ff("-f", "lavfi", "-i", "sine=d=7", snd)
    n = pls.Lengths(main.load_mpv())
    n.ask([film, gone, bad, snd, "https://x.y/z.mp4"])
    assert pump(qapp, 25, lambda: not any(n.waiting(x) for x in (film, gone, bad, snd)))
    assert abs(n.get(film) - 20) < 0.3 and abs(n.get(snd) - 7) < 0.3 and n.missing(gone)
    assert n.get(bad) is None and not n.missing(bad) and n.get("https://x.y/z.mp4") is None
    n.stop()
    kept = json.load(open(os.path.join(config.data_dir(), "lengths.json"), encoding="utf-8"))
    assert set(kept) == {film, snd}
    again = pls.Lengths(None)                                     # from the file: mpv is not needed
    again.ask([film])
    assert pump(qapp, 5, lambda: again.get(film))
    again.stop()
