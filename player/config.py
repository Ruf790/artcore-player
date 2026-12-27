"""Settings and per-file state (resume positions, recent files) in %APPDATA%\\ArtCorePlayer\\config.json.
A portable.ini next to the exe keeps everything in .\\Data instead."""
from __future__ import annotations

import copy
import json
import os
import sys

DEFAULTS = {
    "language":      "ru",
    "volume":        80,
    "muted":         False,
    "hwdec":         True,          # hardware decoding (auto-safe); off = software
    "resume":        True,          # continue where you stopped
    "autoplay_next": True,          # next file of the folder when one ends (series)
    "single_window": True,          # files opened from Explorer go to the running player
    "on_top":        False,
    "alang":         "rus,ru,russian,eng,en",   # preferred audio languages
    "slang":         "",                         # preferred subtitle languages, "" = only forced/default
    "screenshot_dir": "",
    "remaining_time": False,        # time label shows -remaining instead of the duration
    "thumbs":        True,          # frame previews over the seek bar
    "audio_mode":    "off",         # off | night | level | dialog
    "eq":            [0] * 10,      # equalizer, dB per band (audio.BANDS)
    "eq_preset":     "flat",
    "check_updates": True,
    "last_update_check": 0,
    "update_notified": "",
    "reopen":        "",            # the file that was open when the player updated itself
    "smooth":        False,         # smooth motion: display-resample + interpolation
    "picture":       {"brightness": 0, "contrast": 0, "saturation": 0, "gamma": 0},
    "mini_geometry": [],            # x, y, w, h of the mini player
    "intros":        {},            # folder → {"a": start, "b": end, "auto": bool}
    # 1.3.0
    "seek_step":     5,             # ← → (Ctrl: 10 s, Shift: 1 min)
    "vol_step":      5,             # ↑ ↓ / wheel
    "repeat":        "off",         # off | file | list
    "start_fullscreen": False,
    "pause_minimized": False,
    "keep_speed":    True,          # the speed stays for the next file (off: every file starts at 1×)
    "pitch":         True,          # audio-pitch-correction
    "quality":       "normal",      # fast | normal | high (scalers)
    "deband":        False,
    "deinterlace":   "auto",        # auto | yes | no
    "tone_mapping":  "auto",        # auto | bt.2446a | spline | hable | mobius
    "renderer":      "auto",        # 1.8.0: auto (gpu-next where libmpv has it: Dolby Vision) | gpu (the old one)
    "screenshot_format": "png",     # png | jpg | webp
    "screenshot_subs": True,
    "sheet":         {"cols": 4, "rows": 5, "width": 1920, "format": "jpg", "stamp": True, "header": True},
    "audio_device":  "auto",
    "audio_channels": "auto-safe",  # auto-safe | stereo | 5.1 | 7.1
    "audio_exclusive": False,
    "volume_max":    150,
    "sub_font":      "",
    "sub_scale":     1.0,
    "sub_color":     "#FFFFFF",
    "sub_border":    "normal",      # thin | normal | thick
    "sub_bold":      False,
    "sub_force_style": False,       # sub-ass-override=force
    "sub_auto":      "fuzzy",       # fuzzy | exact | no
    "sub_codepage":  "auto",
    "hide_delay":    2.6,           # seconds
    # 1.4.0
    "upmix":         False,         # stereo → 5.1 (ffmpeg surround), for 5.1 speaker sets
    "smtc":          True,          # Windows media controls + media keys
    "jumplist":      True,          # recent files in the taskbar Jump List
    # 2.0.0 — sound
    "levels":        {"front": 100, "center": 100, "surround": 100, "lfe": 100},   # %
    "upmix_center":  100,
    "upmix_surround": 100,
    "bass":          False,         # the bass of all speakers to the subwoofer too
    "bass_freq":     80,
    "bass_cut":      False,         # …and out of the other speakers
    "audio_rate":    0,             # 0 = as in the file
    "audio_bits":    "auto",        # auto | s16 | s32 | float
    "spdif":         [],            # codecs sent to the receiver undecoded
    "audio_delay":   0,             # ms, for every film
    "denoise":       "off",         # off | light | strong
    "clarity":       False,
    "crossfeed":     False,         # headphones
    # picture
    "upscale":       "off",         # off | light | strong (FSRCNNX)
    "sharpen":       0,             # 0 … 100
    # the second subtitles
    "sub2":          False,
    "sub2_langs":    "eng,en",
    "sub2_pos":      "top",         # top | bottom (under the main ones)
    "sub2_scale":    0.8,
    "sub2_color":    "#FFE94D",
    "sub2_pause":    False,         # only while paused
    # phrases, bookmarks
    "phrase_lead":   0.2,           # seconds before the line
    "phrase_pause":  False,         # stop at the end of a repeated line
    "bookmarks":     {},            # path → [{"t": sec, "name": str}]
    "bookmark_ask":  False,         # ask for the name at once
    "bookmark_marks": True,         # marks on the seek bar
    # 2.1.0 — the playlist
    "pl_pinned":     False,         # beside the picture, not over it
    "pl_open":       False,         # the pinned panel comes back with the player
    # keys, profiles
    "keys":          {},            # action → [key, second key], only what differs from the defaults
    "profile":       "",            # "" = the usual one
    "profiles":      {},            # name → values of PROFILE_KEYS
    "geometry":      "",
    "last_dir":      "",
    "recent":        [],            # most recent first
    "positions":     {},            # path → seconds (resume)
}
MAX_RECENT = 12
MAX_POSITIONS = 400
MAX_BOOKMARKED = 300
# what a profile keeps (not the language, the keys, the window, the history)
PROFILE_KEYS = ("resume", "autoplay_next", "keep_speed", "start_fullscreen", "pause_minimized", "repeat", "seek_step",
                "alang", "hwdec", "quality", "deinterlace", "tone_mapping", "deband", "smooth", "picture", "upscale",
                "sharpen", "audio_mode", "eq", "eq_preset", "audio_device", "audio_channels", "audio_exclusive", "pitch",
                "upmix", "upmix_center", "upmix_surround", "levels", "bass", "bass_freq", "bass_cut", "audio_rate",
                "audio_bits", "spdif", "audio_delay", "denoise", "clarity", "crossfeed", "volume_max", "vol_step",
                "slang", "sub_auto", "sub_codepage", "sub_font", "sub_scale", "sub_color", "sub_border", "sub_bold",
                "sub_force_style", "sub2", "sub2_langs", "sub2_pos", "sub2_scale", "sub2_color", "sub2_pause",
                "phrase_lead", "phrase_pause", "hide_delay", "thumbs", "remaining_time")
# what goes to a settings file on top of that
FILE_KEYS = PROFILE_KEYS + ("language", "renderer", "screenshot_dir", "screenshot_format", "screenshot_subs",
                            "single_window", "smtc", "jumplist", "check_updates", "bookmark_ask", "bookmark_marks",
                            "keys", "profile", "profiles", "pl_pinned")


def app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def shaders_dir() -> str:
    """assets/shaders; in the build they lie beside the libraries (--add-data)."""
    base = getattr(sys, "_MEIPASS", "")
    return os.path.join(base, "shaders") if base else os.path.join(app_dir(), "assets", "shaders")


def is_portable() -> bool:
    return os.path.isfile(os.path.join(app_dir(), "portable.ini"))


def data_dir() -> str:
    if is_portable():
        path = os.path.join(app_dir(), "Data")
    else:
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
        path = os.path.join(base, "ArtCorePlayer")
    os.makedirs(path, exist_ok=True)
    return path


def _path() -> str:
    return os.path.join(data_dir(), "config.json")


def same_kind(v, default) -> bool:
    """A value of a hand-edited or foreign file fits here."""
    if isinstance(default, bool):
        return isinstance(v, bool)
    if isinstance(default, (int, float)):
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    return isinstance(v, type(default))


def load() -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    try:
        with open(_path(), encoding="utf-8") as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            cfg.update({k: v for k, v in saved.items() if k in DEFAULTS and same_kind(v, DEFAULTS[k])})
    except (OSError, ValueError):
        pass
    if cfg.get("language") not in ("ru", "en"):
        cfg["language"] = "ru"
    return cfg


KEEP_ON_RESET = ("language", "recent", "positions", "intros", "geometry", "last_dir", "mini_geometry",
                 "last_update_check", "update_notified", "reopen", "volume", "muted", "bookmarks")


def reset(cfg: dict) -> None:
    """Every setting back to default; history, resume positions, intros and the window stay."""
    keep = {k: cfg.get(k) for k in KEEP_ON_RESET if k in cfg}
    cfg.clear()
    cfg.update(copy.deepcopy(DEFAULTS))
    cfg.update(keep)


def save(cfg: dict) -> None:
    path = _path()
    try:
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
        os.replace(path + ".tmp", path)
    except OSError:
        pass


def add_recent(cfg: dict, path: str) -> None:
    rec = [p for p in cfg.get("recent", []) if os.path.normcase(p) != os.path.normcase(path)]
    cfg["recent"] = [path] + rec[:MAX_RECENT - 1]


def set_position(cfg: dict, path: str, pos: float | None) -> None:
    pos_map = cfg.setdefault("positions", {})
    pos_map.pop(path, None)
    if pos is not None:
        pos_map[path] = round(pos, 1)          # newest last: the oldest go first when trimming
        while len(pos_map) > MAX_POSITIONS:
            pos_map.pop(next(iter(pos_map)))


# ── profiles ──────────────────────────────────────────────────
def profile_values(cfg: dict) -> dict:
    return {k: copy.deepcopy(cfg.get(k, DEFAULTS[k])) for k in PROFILE_KEYS}


def _take(cfg: dict, values: dict, keys) -> int:
    n = 0
    for k in keys:
        if k in values and same_kind(values[k], DEFAULTS[k]):
            cfg[k] = copy.deepcopy(values[k])
            n += 1
    return n


def switch_profile(cfg: dict, name: str) -> bool:
    """The settings in use are kept under the current name, then the other ones come. "" = the usual profile."""
    if name == cfg.get("profile", "") or (name and name not in cfg.get("profiles", {})):
        return False
    profiles = cfg.setdefault("profiles", {})
    profiles[cfg.get("profile", "")] = profile_values(cfg)
    cfg["profile"] = name
    _take(cfg, {**profile_values(DEFAULTS), **profiles.get(name, {})}, PROFILE_KEYS)
    return True


def add_profile(cfg: dict, name: str, changes: dict | None = None) -> None:
    """A copy of the settings in use (with some changed), and it is the current one."""
    cfg.setdefault("profiles", {})[name] = {**profile_values(cfg), **(changes or {})}
    switch_profile(cfg, name)


def remove_profile(cfg: dict, name: str) -> None:
    if not name:
        return
    if cfg.get("profile") == name:
        switch_profile(cfg, "")
    cfg.get("profiles", {}).pop(name, None)


def rename_profile(cfg: dict, old: str, new: str) -> None:
    p = cfg.get("profiles", {})
    if old and old in p and new and new not in p:
        p[new] = p.pop(old)
        if cfg.get("profile") == old:
            cfg["profile"] = new


def profile_names(cfg: dict) -> list[str]:
    return [""] + sorted((n for n in cfg.get("profiles", {}) if n), key=str.lower)


# ── a file with the settings ──────────────────────────────────
def export_file(cfg: dict, path: str) -> None:
    data = {"app": "ArtCore Player", "settings": {k: cfg.get(k, DEFAULTS[k]) for k in FILE_KEYS}}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def import_file(cfg: dict, path: str) -> int:
    """How many settings were taken; ValueError when it is not a file of this program."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    values = data.get("settings") if isinstance(data, dict) and data.get("app") == "ArtCore Player" else None
    if not isinstance(values, dict):
        raise ValueError("not a settings file of ArtCore Player")
    if values.get("language") not in ("ru", "en"):
        values.pop("language", None)
    profiles = values.get("profiles")
    if isinstance(profiles, dict):
        values["profiles"] = {str(n): v for n, v in profiles.items() if isinstance(v, dict)}
    return _take(cfg, values, FILE_KEYS)


# ── bookmarks ─────────────────────────────────────────────────
def bookmarks(cfg: dict, path: str) -> list[dict]:
    return (cfg.get("bookmarks") or {}).get(path, [])


def add_bookmark(cfg: dict, path: str, sec: float, name: str = "") -> bool:
    """False when there is one at this place already."""
    every = cfg.setdefault("bookmarks", {})
    marks = every.pop(path, [])
    every[path] = marks                              # the newest film last: the oldest go first
    if any(abs(m["t"] - sec) < 0.5 for m in marks):
        return False
    marks.append({"t": round(sec, 2), "name": name})
    marks.sort(key=lambda m: m["t"])
    while len(every) > MAX_BOOKMARKED:
        every.pop(next(iter(every)))
    return True


def remove_bookmark(cfg: dict, path: str, sec: float) -> None:
    every = cfg.get("bookmarks") or {}
    left = [m for m in every.get(path, []) if abs(m["t"] - sec) > 0.005]
    if left:
        every[path] = left
    else:
        every.pop(path, None)
