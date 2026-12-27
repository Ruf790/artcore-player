"""2.1: the playlists. The first one is the folder of the open film (made anew every time, not saved);
the others are the user's own, kept in %APPDATA%\\ArtCorePlayer\\playlists.json."""
from __future__ import annotations

import json
import os
import random
import re
import threading
import time
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname

from PySide6.QtCore import QObject, Signal

from . import AUDIO_EXT, config

LIST_EXT = (".m3u8", ".m3u")
# what an address in a playlist may be: mpv has more protocols, and a playlist can come from anywhere
URL_RE = re.compile(r"^(https?|rtmps?|rtsp|mms|udp|rtp|srt|ftp)://\S", re.I)
MAX_LENGTHS = 5000


class PlayList:
    def __init__(self, name: str = "", items: list[str] | None = None, auto: bool = False):
        self.name = name
        self.items: list[str] = list(items or [])
        self.auto = auto                        # the folder of the open film


def same(a: str, b: str) -> bool:
    return os.path.normcase(a) == os.path.normcase(b)


def is_url(path: str) -> bool:
    return bool(URL_RE.match(path))


class Playlists:
    def __init__(self, path: str | None = None):
        self.path = path or os.path.join(config.data_dir(), "playlists.json")
        self.lists: list[PlayList] = [PlayList(auto=True)]
        self.view = 0                           # the tab that is shown
        self.playing = self.lists[0]            # the list being played (it stays even when its tab is deleted)
        self._load()

    @property
    def folder(self) -> PlayList:
        return self.lists[0]

    @property
    def shown(self) -> PlayList:
        return self.lists[self.view]

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict) or not isinstance(data.get("lists"), list):
            try:
                os.replace(self.path, self.path + ".bad")      # not overwritten by the next save
            except OSError:
                pass
            return
        for d in data["lists"]:
            if isinstance(d, dict) and isinstance(d.get("items"), list):
                self.lists.append(PlayList(str(d.get("name") or "?"), [p for p in d["items"] if isinstance(p, str) and p]))
        v = data.get("view")
        if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < len(self.lists):
            self.view = v

    def save(self):
        data = {"view": self.view, "lists": [{"name": p.name, "items": p.items} for p in self.lists[1:]]}
        try:
            with open(self.path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(self.path + ".tmp", self.path)
        except OSError:
            pass

    def free_name(self, base: str, numbered: bool = False) -> str:
        """base, base 2, base 3 … (numbered: base 1 at once)."""
        used = {p.name.lower() for p in self.lists[1:]}
        n = 1
        while True:
            name = f"{base} {n}" if numbered or n > 1 else base
            if name.lower() not in used:
                return name
            n += 1

    def add(self, name: str, items: list[str] | None = None) -> PlayList:
        p = PlayList(name, items)
        self.lists.append(p)
        return p

    def delete(self, p: PlayList) -> bool:
        if p.auto or p not in self.lists:
            return False
        i = self.lists.index(p)
        self.lists.pop(i)
        if self.view >= i:
            self.view = max(0, self.view - 1)
        return True


# ── editing: every change answers where the playing file went ──
def insert(p: PlayList, paths: list[str], at: int | None, index: int) -> int:
    at = len(p.items) if at is None else max(0, min(at, len(p.items)))
    p.items[at:at] = paths
    return index + len(paths) if index >= at else index


def remove(p: PlayList, rows, index: int) -> int:
    """When the playing file itself is removed, the row before it is the answer: «next» then goes to the right one."""
    rows = {r for r in rows if 0 <= r < len(p.items)}
    p.items[:] = [x for i, x in enumerate(p.items) if i not in rows]
    return index - sum(1 for r in rows if r <= index)


def reorder(p: PlayList, order: list[int], index: int) -> int:
    """order: the old rows in their new order."""
    old = list(p.items)
    p.items[:] = [old[i] for i in order]
    return order.index(index) if 0 <= index < len(old) else index


def moved(n: int, rows, to: int) -> list[int]:
    """The order after the rows are dropped before the row `to`."""
    rows = sorted(r for r in set(rows) if 0 <= r < n)
    to = max(0, min(to, n))
    rest = [i for i in range(n) if i not in rows]
    at = sum(1 for i in rest if i < to)
    return rest[:at] + rows + rest[at:]


def sorted_order(items: list[str], how: str, length=lambda _p: None) -> list[int]:
    """how: name | date | length | reverse | shuffle. Files without a date / a length go last."""
    n = list(range(len(items)))
    if how == "reverse":
        return n[::-1]
    if how == "shuffle":
        random.shuffle(n)
        return n

    def name(i):
        base = os.path.basename(items[i])
        return [(0, int(x), "") if x.isdecimal() else (1, 0, x.lower()) for x in re.split(r"(\d+)", base) if x]

    def date(i):
        try:
            return 0, os.path.getmtime(items[i])
        except (OSError, ValueError):
            return 1, 0.0

    def dur(i):
        d = length(items[i])
        return (0, d) if d else (1, 0.0)
    if how == "name":
        return sorted(n, key=name)
    keyed = {i: (date if how == "date" else dur)(i) for i in n}
    return sorted(n, key=lambda i: (keyed[i], name(i)))


# ── .m3u / .m3u8 ──────────────────────────────────────────────
def is_list_file(path: str) -> bool:
    """A playlist of files; an HLS stream has the same extension, but mpv plays that one itself."""
    if is_url(path) or not path.lower().endswith(LIST_EXT) or not os.path.isfile(path):
        return False
    try:
        with open(path, "rb") as f:
            return b"#EXT-X-" not in f.read(65536)
    except OSError:
        return False


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode("utf-8", "replace")


def read_m3u(path: str) -> list[str]:
    """The files and addresses of a playlist; relative paths are counted from its folder."""
    with open(path, "rb") as f:
        text = _decode(f.read())
    base = os.path.dirname(os.path.abspath(path))
    out = []
    for line in text.splitlines():
        s = line.strip().strip('"')
        if not s or s.startswith("#"):
            continue
        if s.lower().startswith("file:"):
            u = urlsplit(s)
            s = url2pathname(unquote(u.path)) if os.name != "nt" else url2pathname(u.path)
            if u.netloc and u.netloc.lower() != "localhost":
                s = f"\\\\{u.netloc}{s}"
        elif is_url(s):
            out.append(s)
            continue
        elif re.match(r"^[a-z][a-z0-9+.\-]+://", s, re.I):       # av://, edl://, … have no place in a playlist
            continue
        out.append(os.path.normpath(os.path.join(base, s)))
    return out


def write_m3u(path: str, items: list[str], length=lambda _p: None, name: str = "") -> None:
    """Files beside the playlist (and deeper) are written relative to it: the folder can be moved."""
    base = os.path.dirname(os.path.abspath(path))
    rows = ["#EXTM3U"]
    if name:
        rows.append("#PLAYLIST:" + " ".join(name.split()))
    for p in items:
        d = length(p)
        title = p if is_url(p) else os.path.splitext(os.path.basename(p))[0]
        rows.append(f"#EXTINF:{int(round(d)) if d else -1},{' '.join(title.split())}")
        if not is_url(p):
            try:
                rel = os.path.relpath(p, base)
                if not rel.startswith(".."):
                    # a name like «#1.mkv» would be read as a comment
                    p = os.path.join(".", rel) if rel.startswith("#") else rel
            except ValueError:                                   # another drive
                pass
        rows.append(p)
    with open(path + ".tmp", "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(rows) + "\n")
    os.replace(path + ".tmp", path)


# ── lengths ───────────────────────────────────────────────────
class Lengths(QObject):
    """How long the files are: a second mpv without picture and sound opens them one by one in its own thread.
    The answers are kept in lengths.json (path → size, date, seconds), so every file is opened once."""
    ready = Signal(str)                      # this file's length is known (or it is missing)

    def __init__(self, mpv_module, path: str | None = None):
        super().__init__()
        self.mpvmod = mpv_module
        self.file = path or os.path.join(config.data_dir(), "lengths.json")
        self._known: dict[str, float] = {}   # this session: seconds, 0 = could not be read, -1 = no such file
        self._kept: dict[str, list] = {}
        self._queue: list[str] = []
        self._lock = threading.Lock()
        self._writing = threading.Lock()     # both threads save: one after the other
        self._wake = threading.Event()
        self._stop = False
        self._changed = False
        self._thread: threading.Thread | None = None
        try:
            with open(self.file, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self._kept = {k: v for k, v in data.items() if isinstance(v, list) and len(v) == 3
                              and all(isinstance(x, (int, float)) for x in v)}
        except (OSError, ValueError):
            pass

    # ── GUI thread ────────────────────────────────────────────
    def get(self, path: str) -> float | None:
        d = self._known.get(path)
        return d if d and d > 0 else None

    def missing(self, path: str) -> bool:
        return self._known.get(path) == -1

    def waiting(self, path: str) -> bool:
        return path not in self._known and not is_url(path)

    def put(self, path: str, sec: float):
        """The player itself has just opened the file."""
        if sec > 0 and not is_url(path) and self._known.get(path) != sec:
            self._known[path] = sec
            threading.Thread(target=self._keep, args=(path, sec), daemon=True).start()
            self.ready.emit(path)

    def ask(self, paths: list[str]):
        """These files are on the screen: the ones asked for before are not needed any more."""
        todo = [p for p in dict.fromkeys(paths) if self.waiting(p)]
        with self._lock:
            self._queue = todo
        if not todo or self._stop:
            return
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True, name="lengths")
            self._thread.start()
        self._wake.set()

    def again(self, paths: list[str]):
        """Files that were missing (a drive not plugged in) are looked at once more."""
        for p in paths:
            if self._known.get(p) == -1:
                self._known.pop(p, None)

    def stop(self):
        self._stop = True
        self._wake.set()
        if self._thread is not None:
            self._thread.join(1.5)           # not longer: it may wait for a network drive
        self._save()

    # ── worker thread ─────────────────────────────────────────
    def _stat(self, path: str):
        st = os.stat(path)
        return [st.st_size, round(st.st_mtime, 1)]

    def _keep(self, path: str, sec: float):
        try:
            mark = self._stat(path)
        except OSError:
            return
        with self._lock:
            self._kept.pop(path, None)
            self._kept[path] = mark + [round(sec, 2)]
            while len(self._kept) > MAX_LENGTHS:
                self._kept.pop(next(iter(self._kept)))
            self._changed = True

    def _save(self):
        with self._writing:
            with self._lock:
                if not self._changed:
                    return
                self._changed = False
                data = dict(self._kept)
            try:
                with open(self.file + ".tmp", "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False)
                os.replace(self.file + ".tmp", self.file)
            except OSError:
                pass

    def _run(self):
        import locale
        locale.setlocale(locale.LC_NUMERIC, "C")
        m = None
        try:
            while not self._stop:
                with self._lock:
                    path = self._queue.pop(0) if self._queue else None
                if path is None:
                    self._save()
                    if m is not None:                  # nothing to do: no idle mpv in the memory
                        m.terminate()
                        m = None
                    self._wake.wait()
                    self._wake.clear()
                    continue
                if path in self._known:
                    continue
                try:
                    mark = self._stat(path)
                except (OSError, ValueError):
                    self._tell(path, -1)
                    continue
                kept = self._kept.get(path)
                if kept and kept[:2] == mark:
                    self._tell(path, kept[2])
                    continue
                if os.path.isdir(path) or path.lower().endswith(".iso"):       # a disc: no length without its titles
                    self._tell(path, 0)
                    continue
                if m is None:
                    m = self.mpvmod.MPV(vo="null", ao="null", sid="no", pause=True, cache="no", demuxer_readahead_secs=0,
                                        idle="yes", keep_open="yes", config=False, terminal=False, ytdl=False, osc=False,
                                        load_scripts=False, hwdec="no", sub_auto="no", audio_file_auto="no",
                                        vd_lavc_threads=1)
                sec = self._read(m, path)
                if sec > 0:
                    self._keep(path, sec)
                self._tell(path, sec)
        except Exception:
            pass
        finally:
            if m is not None:
                try:
                    m.terminate()
                except Exception:
                    pass

    def _tell(self, path: str, sec: float):
        self._known[path] = sec
        if not self._stop:
            try:
                self.ready.emit(path)
            except RuntimeError:                       # the player is gone
                self._stop = True

    def _read(self, m, path: str) -> float:
        done, failed = threading.Event(), threading.Event()

        def loaded(_e):
            done.set()

        def ended(ev):
            try:
                if ev.data.reason == self.mpvmod.MpvEventEndFile.ERROR:
                    failed.set()
                    done.set()
            except Exception:
                pass
        a = m.event_callback("file-loaded")(loaded)
        b = m.event_callback("end-file")(ended)
        try:
            m.aid = "auto" if path.lower().endswith(AUDIO_EXT) else "no"
            m.play(path)
            end = time.monotonic() + 10
            while not done.wait(0.1):
                if self._stop or time.monotonic() > end:
                    return 0
            if failed.is_set():
                return 0
            return float(m.duration or 0)
        except Exception:
            return 0
        finally:
            for f in (a, b):
                try:
                    f.unregister_mpv_events()
                except Exception:
                    pass
            try:
                m.command("stop")
            except Exception:
                pass
