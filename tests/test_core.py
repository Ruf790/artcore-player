"""What needs no window: the settings, the keys, the sound filters, the lines of the subtitles."""
import json
import os
import re
import subprocess
import wave

import pytest

from player import audio, config, keys, phrases

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8-sig") as f:
        return f.read()


def test_the_version_is_the_same_everywhere():
    from player import VERSION, VERSION_TUPLE
    assert VERSION == ".".join(map(str, VERSION_TUPLE[:3]))
    assert f'#define AppVersion   "{VERSION}"' in re.sub(r'(AppVersion) +"', r'\1   "', read("setup.iss"))
    vi = read("version_info.txt")
    assert vi.count(f"'{VERSION}'") == 2 and vi.count(str(VERSION_TUPLE)) == 2


def test_every_text_is_there_once():
    src = read("player/i18n.py")
    have = re.findall(r'^    "(\w+)": *\(', src, re.M)
    assert len(have) == len(set(have))
    used = set()
    for f in os.listdir(os.path.join(ROOT, "player")):
        if f.endswith(".py"):
            used |= set(re.findall(r'\bt\("(\w+)"[,)]', read("player/" + f)))
    used |= {text for text, _k in keys.ACTIONS.values()} | {g for g, _i in keys.GROUPS} | {"mouse_" + m for m in keys.MOUSE}
    from player.settings import TREE
    used |= {s for s, _i, _p in TREE} | {p for _s, _i, ps in TREE for p in ps}
    assert not used - set(have)
    from player.i18n import STRINGS
    for k, (ru, en) in STRINGS.items():
        assert set(re.findall(r"\{\d\}", ru)) == set(re.findall(r"\{\d\}", en)), k


# ── settings ──
def test_a_strange_config_does_no_harm(data):
    os.makedirs(config.data_dir(), exist_ok=True)
    with open(config._path(), "w") as f:
        json.dump({"levels": 5, "volume": "loud", "keys": [], "sub2": 1, "seek_step": 10, "nonsense": 1}, f)
    c = config.load()
    assert c["levels"] == config.DEFAULTS["levels"] and c["volume"] == 80 and c["keys"] == {} and c["sub2"] is False
    assert c["seek_step"] == 10 and "nonsense" not in c


def test_profiles(data):
    c = config.load()
    c["audio_mode"] = "level"
    config.add_profile(c, "Night", {"audio_mode": "night"})
    assert c["profile"] == "Night" and c["audio_mode"] == "night"
    c["seek_step"] = 30
    assert config.switch_profile(c, "")
    assert c["audio_mode"] == "level" and c["seek_step"] == 5
    assert config.switch_profile(c, "Night") and c["seek_step"] == 30           # it kept what was changed in it
    config.rename_profile(c, "Night", "Late")
    assert c["profile"] == "Late" and config.profile_names(c) == ["", "Late"]
    assert not config.switch_profile(c, "Night")
    config.remove_profile(c, "Late")
    assert c["profile"] == "" and c["audio_mode"] == "level" and config.profile_names(c) == [""]
    for k in config.PROFILE_KEYS + config.FILE_KEYS:
        assert k in config.DEFAULTS


def test_a_file_with_the_settings(data, tmp_path):
    c = config.load()
    c["levels"]["center"] = 140
    c["recent"] = ["secret.mkv"]
    keys.assign(c, "pause", 0, "Q")
    path = str(tmp_path / "s.json")
    config.export_file(c, path)
    assert "secret" not in read(path)
    d = config.load()
    config.import_file(d, path)
    assert d["levels"]["center"] == 140 and keys.table(d)["Q"] == "pause"
    with open(path, "w") as f:
        json.dump({"app": "other", "settings": {}}, f)
    with pytest.raises(ValueError):
        config.import_file(d, path)
    with open(path, "w") as f:
        json.dump({"app": "ArtCore Player", "settings": {"language": "xx", "volume_max": "a", "profiles": {"x": 1}}}, f)
    config.import_file(d, path)
    assert d["language"] == "ru" and d["volume_max"] == 150 and d["profiles"] == {}


def test_bookmarks(data):
    c = config.load()
    assert config.add_bookmark(c, "a.mkv", 100.004, "x") and not config.add_bookmark(c, "a.mkv", 100.3)
    assert config.add_bookmark(c, "a.mkv", 20)
    assert [m["t"] for m in config.bookmarks(c, "a.mkv")] == [20, 100.0]
    config.remove_bookmark(c, "a.mkv", 20)
    config.remove_bookmark(c, "a.mkv", 100.0)
    assert c["bookmarks"] == {}
    for i in range(config.MAX_BOOKMARKED + 5):
        config.add_bookmark(c, f"{i}.mkv", 1)
    assert len(c["bookmarks"]) == config.MAX_BOOKMARKED and "0.mkv" not in c["bookmarks"]


# ── keys ──
def test_no_key_has_two_commands():
    seen = {}
    for a in keys.ACTIONS:
        for k in keys.defaults(a):
            assert not k or k not in seen, (k, a, seen.get(k))
            seen[k] = a
    assert not set(seen) & set(keys.FIXED)


def test_a_key_moves_to_another_command():
    c = {}
    assert keys.assign(c, "bookmark", 0, "B") == "ab"
    assert keys.table(c)["B"] == "bookmark" and "ab" not in keys.table(c).values()
    assert keys.assign(c, "ab", 0, "Ctrl+B") == ""
    assert keys.shown(c, "ab") == "Ctrl+B"
    keys.assign(c, "ab", 0, "B")
    keys.assign(c, "bookmark", 0, "Ctrl+B")
    assert c["keys"] == {}                                                       # all as it was: nothing to keep
    assert keys.assign(c, "pause", 1, "Space") == "" and keys.of(c, "pause") == ["", "Space"]
    assert keys.pretty("Ctrl+Right") == "Ctrl+→" and keys.pretty("Ctrl++") == "Ctrl++" and keys.pretty("+") == "+"


def test_names_of_keys():
    from PySide6.QtCore import Qt
    assert keys.key_text(Qt.Key_S, Qt.ControlModifier | Qt.ShiftModifier) == "Ctrl+Shift+S"
    assert keys.key_text(Qt.Key_Enter, Qt.KeypadModifier) == "Return" and keys.key_text(Qt.Key_Shift, Qt.ShiftModifier) == ""
    known = {keys.key_text(getattr(Qt, "Key_" + n), Qt.NoModifier) for n in
             ("Space", "PageDown", "PageUp", "Backspace", "Home", "BracketLeft", "Period", "Comma", "F1", "Left")}
    assert known == {"Space", "PgDown", "PgUp", "Backspace", "Home", "[", ".", ",", "F1", "Left"}


# ── sound: the graphs run through ffmpeg ──
def graph(af):
    """mpv's lavfi wrapper off: what ffmpeg takes."""
    m = re.fullmatch(r"lavfi=graph=%(\d+)%(.*)", af)
    if m:
        assert int(m.group(1)) == len(m.group(2).encode())
        return m.group(2)
    return re.fullmatch(r"lavfi=\[(.*)\]", af).group(1)


def loudness(tmp_path, af, freq):
    """Peaks of the six channels: a tone in every channel but the LFE goes in."""
    out = str(tmp_path / "o.wav")
    src = "pan=5.1|c0=c0|c1=c0|c2=c0|c3=0*c0|c4=c0|c5=c0"
    tail = "," + graph(af) if af else ""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=f={freq}:d=1:r=48000", "-filter_complex",
                    f"[0]{src}{tail}", "-c:a", "pcm_s16le", out], check=True)
    with wave.open(out) as w:
        assert w.getnchannels() == 6
        w.setpos(24000)
        data = memoryview(w.readframes(20000)).cast("h")
    return [max(abs(x) for x in data[i::6]) for i in range(6)]


def test_levels(tmp_path):
    assert audio.levels_filter(config.DEFAULTS["levels"], 6) == ""
    base = loudness(tmp_path, "", 440)
    got = loudness(tmp_path, audio.levels_filter({"front": 100, "center": 150, "surround": 50, "lfe": 100}, 6, "5.1"), 440)
    assert [round(g / b, 1) if b else 0 for g, b in zip(got, base)] == [1, 1, 1.5, 0, 0.5, 0.5]
    assert [audio.role(i, 8) for i in range(8)] == ["front"] * 2 + ["center", "lfe"] + ["surround"] * 4
    assert audio.role(0, 2) == audio.role(1, 2) == "front" and audio.role(0, 1) == "front"


def test_bass_goes_to_the_subwoofer(tmp_path):
    for cut in (False, True):
        af = audio.bass_filter(80, cut, 6, "5.1")
        low, high = loudness(tmp_path, af, 40), loudness(tmp_path, af, 1000)
        assert low[3] > 2000 and high[3] < 200, (cut, low, high)
        assert (low[0] < 2000) == cut and high[0] > 3500                         # cut: the bass leaves the front ones
    assert audio.bass_filter(80, True, 2) == ""


def test_the_whole_chain():
    c = dict(config.DEFAULTS, denoise="light", clarity=True, bass=True, levels={"center": 120})
    af = audio.build("dialog", [3] * 10, 2, "stereo", True, c)
    order = [af.index(x) for x in ("afftdn", "crystalizer", "surround", "firequalizer", "c2=1.2*c2", "amerge")]
    assert order == sorted(order)
    assert audio.build("off", [0] * 10, 6, "5.1", cfg=config.DEFAULTS) == ""
    assert "fc_out=0.6" in audio.upmix_filter(60, 100)
    assert audio.passthrough({"spdif": ["dts-hd"]}, "dts") and not audio.passthrough({"spdif": ["ac3"]}, "eac3")


# ── lines of subtitles ──
def test_text_files(tmp_path):
    from conftest import SRT_RU
    p = tmp_path / "a.srt"
    p.write_bytes(SRT_RU.encode("cp1251", "replace"))
    lines = phrases.from_file(str(p))
    assert [ln.text for ln in lines] == ["Первая фраза", "Вторая фраза в две строки", "Третья ёлка"]
    assert lines[2].start == 12.5 and lines[2].end == 14
    ass = "[Events]\nFormat: Layer, Start, End, Style, Text\nDialogue: 0,0:01:02.50,0:01:04.00,D,{\\i1}Hello,\\Nworld\n" \
          "Dialogue: 0,0:00:01.00,0:00:02.00,D,{\\p1}m 0 0 l 5 5\n"
    assert phrases.parse_ass(ass) == [phrases.Line(62.5, 64.0, "Hello, world")]
    vtt = "WEBVTT\n\n01:02.500 --> 01:04.000 align:start\n<v Bob>Hi &amp; bye\n"
    assert phrases.parse_srt(vtt) == [phrases.Line(62.5, 64.0, "Hi & bye")]


@pytest.mark.parametrize("extra", [[], ["-cues_to_front", "1"], ["-live", "1"], ["-cluster_time_limit", "300"]])
def test_lines_out_of_an_mkv(media, tmp_path, extra):
    from conftest import ff
    out = str(tmp_path / "x.mkv")
    ff("-i", os.path.join(media, "film.mkv"), "-map", "0", "-c", "copy", *extra, out)
    ru = phrases.from_mkv(out, 4)
    assert [ln.text for ln in ru] == ["Первая фраза", "Вторая фраза в две строки", "Третья ёлка"]
    assert abs(ru[1].start - 6) < 0.1 and abs(ru[1].end - 8) < 0.1
    assert [ln.text for ln in phrases.from_mkv(out, 5)] == ["The first line", "The second", "The third"]
    assert len(phrases.from_mkv(out, 6)) == 3                                    # ASS
    with pytest.raises(phrases.NoText):
        phrases.from_mkv(out, 1)


def test_index_and_blocks_agree(media):
    """The same lines through the index of the file and without it."""
    path = os.path.join(media, "film.mkv")
    fast = phrases.from_mkv(path, 4)
    keep = phrases._by_index
    phrases._by_index = lambda *a: []
    try:
        seen = []
        assert phrases.from_mkv(path, 4, progress=seen.append) == fast and seen
    finally:
        phrases._by_index = keep


def test_steps():
    lines = [phrases.Line(2, 4, "a"), phrases.Line(6, 8, "b"), phrases.Line(12, 14, "c")]
    assert [phrases.step(lines, 7, d) for d in (-1, 0, 1)] == [0, 1, 2]
    assert phrases.step(lines, 0, 1) == 0 and phrases.step(lines, 0, 0) == -1 and phrases.step(lines, 13, 1) == -1
