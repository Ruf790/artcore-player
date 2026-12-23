"""The lines of a subtitle track as a list: from a file beside the film (.srt .ass .vtt) or out of an .mkv.
mpv shows only the line of the moment, so the track is read here — through the index of the .mkv when the
subtitles are in it, otherwise block by block (only the headers, the picture and the sound are skipped)."""
from __future__ import annotations

import html
import os
import re
import zlib
from bisect import bisect_right
from typing import NamedTuple


class Line(NamedTuple):
    start: float
    end: float
    text: str


# ── text files ────────────────────────────────────────────────
_TIME = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})\s*-->\s*(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")


def decode(data: bytes, codepage: str = "auto") -> str:
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(bom):
            return data.decode(enc, "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp1251" if codepage in ("auto", "UTF-8", "") else codepage, "replace")
    except LookupError:
        return data.decode("cp1251", "replace")


def clean(text: str) -> str:
    """One plain line: no tags, no positions, no drawings."""
    if re.search(r"\{[^}]*\\p[1-9]", text):
        return ""
    text = re.sub(r"\{[^}]*\}", "", text)
    text = re.sub(r"\\[Nnh]", " ", text)
    text = re.sub(r"</?[a-zA-Z][^>]*>", "", text)
    return " ".join(html.unescape(text).split())


def _sec(h, m, s, ms) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def parse_srt(text: str) -> list[Line]:
    """.srt and .vtt."""
    out = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n")):
        rows = block.split("\n")
        for i, row in enumerate(rows):
            m = _TIME.search(row)
            if m:
                g = m.groups()
                words = clean(" ".join(rows[i + 1:]))
                if words:
                    out.append(Line(_sec(*g[:4]), _sec(*g[4:]), words))
                break
    return sorted(out)


def parse_ass(text: str) -> list[Line]:
    out, order, inside = [], ["start", "end", "text"], False
    for row in text.splitlines():
        row = row.strip()
        if row.startswith("["):
            inside = row.lower() == "[events]"
        elif inside and row.lower().startswith("format:"):
            order = [x.strip().lower() for x in row[7:].split(",")]
        elif inside and row.lower().startswith("dialogue:"):
            f = dict(zip(order, row[9:].split(",", len(order) - 1)))
            try:
                a, b = (sum(float(x) * k for x, k in zip(f[n].strip().split(":"), (3600, 60, 1))) for n in ("start", "end"))
            except (KeyError, ValueError):
                continue
            words = clean(f.get("text", ""))
            if words:
                out.append(Line(a, b, words))
    return sorted(out)


def from_file(path: str, codepage: str = "auto") -> list[Line]:
    with open(path, "rb") as f:
        text = decode(f.read(32 << 20), codepage)
    return parse_ass(text) if path.lower().endswith((".ass", ".ssa")) else parse_srt(text)


# ── Matroska ──────────────────────────────────────────────────
class _Reader:
    def __init__(self, f):
        self.f = f

    def vint(self, keep: bool = False) -> int | None:
        """keep: an element's id keeps its length bits. None at the end of the file, -1 = unknown size."""
        b = self.f.read(1)
        if not b or not b[0]:
            return None
        n, mask = 1, 0x80
        while not b[0] & mask:
            mask >>= 1
            n += 1
        rest = self.f.read(n - 1)
        if len(rest) != n - 1:
            return None
        v = b[0] if keep else b[0] & (mask - 1)
        v = int.from_bytes(bytes([v]) + rest, "big")
        return -1 if not keep and v == (1 << 7 * n) - 1 else v

    def children(self, end: int):
        """(id, size, position of the data) up to `end`; the next one is found whatever the caller has read."""
        while self.f.tell() < end:
            i = self.vint(True)
            size = self.vint() if i is not None else None
            if size is None:
                return
            at = self.f.tell()
            yield i, size, at
            if size < 0:
                return
            self.f.seek(at + size)

    def uint(self, size: int) -> int:
        return int.from_bytes(self.f.read(size), "big")


SEGMENT, SEEKHEAD, INFO, TRACKS, CUES, CLUSTER = 0x18538067, 0x114D9B74, 0x1549A966, 0x1654AE6B, 0x1C53BB6B, 0x1F43B675
TEXT_CODECS = ("S_TEXT/UTF8", "S_TEXT/ASS", "S_TEXT/SSA", "S_TEXT/WEBVTT", "S_ASS", "S_SSA")


class NoText(Exception):
    """The track is made of pictures (PGS, VobSub)."""


def from_mkv(path: str, number: int, stop=lambda: False, progress=lambda part: None) -> list[Line]:
    """The lines of the track with this number."""
    size = os.path.getsize(path)
    with open(path, "rb", buffering=1 << 14) as f:
        r = _Reader(f)
        seg = next(((at, n) for i, n, at in r.children(size) if i == SEGMENT), None)
        if seg is None:
            raise ValueError("not a Matroska file")
        base, end = seg[0], size if seg[1] < 0 else min(size, seg[0] + seg[1])
        scale, track, cues_at, first = 1_000_000, None, 0, 0
        f.seek(base)
        for i, n, at in r.children(end):
            if i == SEEKHEAD:
                for j, m, _a in r.children(at + n):
                    if j == 0x4DBB:
                        what = where = 0
                        for k, z, _b in r.children(_a + m):
                            if k == 0x53AB:
                                what = r.uint(z)
                            elif k == 0x53AC:
                                where = r.uint(z)
                        if what == CUES:
                            cues_at = base + where
            elif i == INFO:
                for j, m, _a in r.children(at + n):
                    if j == 0x2AD7B1:
                        scale = r.uint(m) or scale
            elif i == TRACKS:
                for j, m, a in r.children(at + n):
                    if j == 0xAE:
                        tr = _track(r, a + m)
                        if tr["number"] == number:
                            track = tr
            elif i == CUES:
                cues_at = cues_at or at - 12
            elif i == CLUSTER:
                first = at
                break
        if track is None:
            raise ValueError("no such track")
        if not track["codec"].startswith(TEXT_CODECS):
            raise NoText(track["codec"])
        if not first:
            return []
        unit = scale / 1e9
        blocks = _by_index(r, base, end, cues_at, number) if cues_at else []
        if not blocks:
            f.seek(first)
            blocks = _by_scan(r, first, end, number, stop, progress)
        out = []
        for start, length, data in blocks:
            text = _unpack(track, data)
            if track["codec"].startswith(("S_TEXT/ASS", "S_TEXT/SSA", "S_ASS", "S_SSA")):
                text = text.split(",", 8)[-1]
            words = clean(text)
            if words:
                a = start * unit
                out.append(Line(a, a + length * unit if length else a + 3.0, words))
        return sorted(set(out))


def _track(r: _Reader, end: int) -> dict:
    tr = {"number": 0, "codec": "", "zlib": False, "head": b""}
    for i, n, at in r.children(end):
        if i == 0xD7:
            tr["number"] = r.uint(n)
        elif i == 0x86:
            tr["codec"] = r.f.read(n).decode("ascii", "replace").strip("\0")
        elif i == 0x6D80:                                       # ContentEncodings
            for j, m, a in r.children(at + n):
                for k, z, b in r.children(a + m) if j == 0x6240 else ():
                    if k == 0x5034:                             # ContentCompression: zlib (0) unless it says other
                        algo, head = 0, b""
                        for x, y, _c in r.children(b + z):
                            if x == 0x4254:
                                algo = r.uint(y)
                            elif x == 0x4255:
                                head = r.f.read(y)
                        tr["zlib"], tr["head"] = algo == 0, head if algo == 3 else b""
    return tr


def _unpack(track: dict, data: bytes) -> str:
    if track["zlib"]:
        try:
            data = zlib.decompress(data)
        except zlib.error:
            return ""
    return (track["head"] + data).decode("utf-8", "replace")


def _block(r: _Reader, end: int, number: int) -> tuple[int, bytes] | None:
    """(time inside the cluster, data) when the block is of our track."""
    if r.vint() != number:
        return None
    rel = int.from_bytes(r.f.read(2), "big", signed=True)
    r.f.read(1)
    return rel, r.f.read(max(0, end - r.f.tell()))


def _group(r: _Reader, end: int, number: int) -> tuple[int, int, bytes] | None:
    got, length = None, 0
    for i, n, at in r.children(end):
        if i == 0xA1:
            got = _block(r, at + n, number)
            if got is None:
                return None
        elif i == 0x9B:
            length = r.uint(n)
    return (got[0], length, got[1]) if got else None


def _by_index(r: _Reader, base: int, end: int, cues_at: int, number: int) -> list[tuple[int, int, bytes]]:
    f = r.f
    f.seek(cues_at)
    if r.vint(True) != CUES:
        return []
    size = r.vint()
    if size is None or size < 0:
        return []
    want = []
    for i, n, at in r.children(f.tell() + size):
        if i != 0xBB:
            continue
        for j, m, a in r.children(at + n):
            if j == 0xB7:
                pos = {}
                for k, z, _b in r.children(a + m):
                    pos[k] = r.uint(z)
                if pos.get(0xF7) == number:
                    if 0xF1 not in pos or 0xF0 not in pos:
                        return []                               # the index has no exact places: read the blocks
                    want.append((base + pos[0xF1], pos[0xF0]))
    out = []
    for cluster, rel in want:
        f.seek(cluster)
        if r.vint(True) != CLUSTER or r.vint() is None:
            return []
        data = f.tell()
        tc = 0
        for i, n, at in r.children(end):
            if i == 0xE7:
                tc = r.uint(n)
            if i in (0xE7, 0xA0, 0xA3):                         # a checksum may stand before the time
                break
        f.seek(data + rel)
        i, n = r.vint(True), r.vint()
        if i is None or n is None or n < 0:
            return []
        stop_at = f.tell() + n
        got = _group(r, stop_at, number) if i == 0xA0 else None
        if i == 0xA3:
            b = _block(r, stop_at, number)
            got = (b[0], 0, b[1]) if b else None
        if got:
            out.append((tc + got[0], got[1], got[2]))
    return out


def _by_scan(r: _Reader, first: int, end: int, number: int, stop, progress) -> list[tuple[int, int, bytes]]:
    f = r.f
    out = []
    tc = 0

    def cluster(limit: int):
        nonlocal tc
        for j, m, a in r.children(limit):
            if j == 0xE7:
                tc = r.uint(m)
            elif j == 0xA0:
                g = _group(r, a + m, number)
                if g:
                    out.append((tc + g[0], g[1], g[2]))
            elif j == 0xA3:
                b = _block(r, a + m, number)
                if b:
                    out.append((tc + b[0], 0, b[1]))
            elif j == CLUSTER:                                  # a live recording: clusters of unknown size
                f.seek(a)
                return a
        return None
    # `first` is the data of the first cluster: its size is right before it
    at = first
    size = _size_before(r, first)
    while at is not None and not stop():
        limit = end if size is None or size < 0 else at + size
        f.seek(at)
        nxt = cluster(limit)
        progress((at - first) / max(1, end - first))
        if nxt is not None:
            at, size = nxt, -1
            continue
        f.seek(limit)
        at = None
        for i, n, a in r.children(end):
            if i == CLUSTER:
                at, size = a, n
                break
    return out


def _size_before(r: _Reader, at: int) -> int | None:
    for n in range(1, 9):
        r.f.seek(at - n - 4)
        if r.vint(True) == CLUSTER:
            size = r.vint()
            if size is not None and r.f.tell() == at:
                return size
    return None


# ── moving over the lines ─────────────────────────────────────
def current(lines: list[Line], sec: float) -> int:
    """The line on screen or the last one before; -1 = none yet."""
    return bisect_right([ln.start for ln in lines], sec + 0.05) - 1


def step(lines: list[Line], sec: float, d: int) -> int:
    """The line to go to: d = 1 next, -1 the one before, 0 the current one again. -1 = nowhere."""
    i = current(lines, sec)
    j = i + d
    return j if 0 <= j < len(lines) else -1
