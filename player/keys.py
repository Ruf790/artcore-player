"""Every command of the player with its keys. The keys are strings: «Ctrl+Shift+S», «Left», «WheelUp», «Back»
(a side button of the mouse). The settings keep only what differs from the defaults."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence

from .i18n import t

# (group, ((action, text, keys), …))
GROUPS = (
    ("tab_play", (
        ("pause", "k_pause", ("Space", "Click")), ("seek_fwd", "ka_fwd", ("Right", "Forward")),
        ("seek_back", "ka_back", ("Left", "Back")), ("fwd10", "ka_fwd10", ("Ctrl+Right",)),
        ("back10", "ka_back10", ("Ctrl+Left",)), ("fwd60", "ka_fwd60", ("Shift+Right",)),
        ("back60", "ka_back60", ("Shift+Left",)), ("home", "k_home", ("Home",)),
        ("faster", "ka_faster", ("]",)), ("slower", "ka_slower", ("[",)), ("speed1", "ka_speed1", ("Backspace",)),
        ("chapter_next", "ka_chnext", ("PgDown",)), ("chapter_prev", "ka_chprev", ("PgUp",)),
        ("next", "ka_next", ("N", "Shift+PgDown")), ("prev", "ka_prev", ("P", "Shift+PgUp")),
        ("chapters", "k_chapter_list", ("C",)), ("repeat", "k_repeat", ("R",)), ("ab", "k_ab", ("B",)),
        ("frame_fwd", "ka_frfwd", (".",)), ("frame_back", "ka_frback", (",",)), ("goto", "k_goto", ("Ctrl+G",)),
        ("copy_time", "k_copytime", ("Ctrl+Shift+C",)))),
    ("bookmarks", (
        ("bookmark", "ka_bookmark", ("Ctrl+B",)), ("bookmarks", "ka_bookmarks", ("Shift+B",)),
        ("bm_next", "ka_bmnext", ()), ("bm_prev", "ka_bmprev", ()))),
    ("tab_video", (
        ("fullscreen", "k_full", ("F", "DoubleClick")), ("mini", "k_mini", ("Ctrl+M",)),
        ("on_top", "k_ontop", ("T",)), ("picture", "k_picture", ("V",)), ("upscale", "ka_upscale", ("Shift+V",)),
        ("smooth", "k_smooth", ("H",)), ("rotate", "k_rotate", ("Ctrl+R",)), ("screenshot", "k_shot", ("Ctrl+S",)),
        ("sheet", "k_sheet", ("Ctrl+Shift+S",)), ("stats", "k_stats", ("I",)))),
    ("tab_audio", (
        ("vol_up", "ka_volup", ("Up", "WheelUp")), ("vol_down", "ka_voldown", ("Down", "WheelDown")),
        ("mute", "k_mute", ("M",)), ("audio", "k_audio", ("A",)), ("eq", "k_eq", ("E",)),
        ("dialog", "k_dialog", ("D",)), ("upmix", "k_upmix", ("U",)), ("adelay_down", "ka_addown", ("Ctrl+Z",)),
        ("adelay_up", "ka_adup", ("Ctrl+X",)))),
    ("tab_subs", (
        ("subs", "k_subs", ("S",)), ("subs2", "ka_subs2", ("Shift+S",)), ("phrase_next", "ka_phnext", ("Alt+Right",)),
        ("phrase_prev", "ka_phprev", ("Alt+Left",)), ("phrase_repeat", "ka_phrep", ("Alt+Down",)),
        ("phrases", "ka_phrases", ("Ctrl+F",)), ("sdelay_down", "ka_sddown", ("Z",)), ("sdelay_up", "ka_sdup", ("X",)),
        ("sdelay_down1", "ka_sddown1", ("Shift+Z",)), ("sdelay_up1", "ka_sdup1", ("Shift+X",)))),
    ("ka_program", (
        ("open", "k_open", ("Ctrl+O",)), ("url", "k_url", ("Ctrl+U",)), ("playlist", "k_playlist", ("L",)),
        ("close", "k_close", ("Ctrl+W",)), ("profile_next", "ka_profile", ()), ("settings", "k_settings", ("Ctrl+,",)),
        ("keys", "keys", ("F1",)))),
)
ACTIONS = {a: (text, keys) for _g, items in GROUPS for a, text, keys in items}
MOUSE = ("Click", "DoubleClick", "Middle", "Back", "Forward", "WheelUp", "WheelDown")
# always the same: 0 … 9 (a place of the film), Esc, the media keys
FIXED = ("Esc",) + tuple("0123456789")
PRETTY = {"Left": "←", "Right": "→", "Up": "↑", "Down": "↓", "PgDown": "PgDn"}


def defaults(action: str) -> list[str]:
    return (list(ACTIONS[action][1]) + ["", ""])[:2]


def of(cfg: dict, action: str) -> list[str]:
    """The two keys of a command ("" = none)."""
    own = (cfg.get("keys") or {}).get(action)
    if isinstance(own, list):
        return ([str(k) for k in own] + ["", ""])[:2]
    return defaults(action)


def table(cfg: dict) -> dict[str, str]:
    """key → command."""
    out: dict[str, str] = {}
    for a in ACTIONS:
        for k in of(cfg, a):
            if k:
                out.setdefault(k, a)
    return out


def assign(cfg: dict, action: str, slot: int, key: str) -> str:
    """The key goes to this command; the command that had it is returned (it has lost it)."""
    lost = ""
    if key:
        for a in ACTIONS:
            ks = of(cfg, a)
            if key in ks and (a, ks.index(key)) != (action, slot):
                _store(cfg, a, ["" if k == key else k for k in ks])
                lost = a if a != action else ""
    ks = of(cfg, action)
    ks[slot] = key
    _store(cfg, action, ks)
    return lost


def _store(cfg: dict, action: str, ks: list[str]) -> None:
    own = dict(cfg.get("keys") or {})
    if ks == defaults(action):
        own.pop(action, None)
    else:
        own[action] = ks
    cfg["keys"] = own


def mods_text(mod) -> str:
    return ("Ctrl+" if mod & Qt.ControlModifier else "") + ("Shift+" if mod & Qt.ShiftModifier else "") + \
           ("Alt+" if mod & Qt.AltModifier else "")


def key_text(key: int, mod) -> str:
    """"" for a modifier alone and for keys without a name."""
    if key in (Qt.Key_Control, Qt.Key_Shift, Qt.Key_Alt, Qt.Key_Meta, Qt.Key_AltGr, Qt.Key_unknown, 0):
        return ""
    if key == Qt.Key_Enter:
        key = int(Qt.Key_Return)
    name = QKeySequence(int(key)).toString(QKeySequence.PortableText)
    return mods_text(mod) + name if name else ""


def pretty(key: str) -> str:
    if not key:
        return ""
    head, sep, name = key.rpartition("+")
    if not name:                                   # «+» itself
        head, sep, name = key[:-1].rstrip("+"), "+" if len(key) > 1 else "", "+"
    name = t("mouse_" + name) if name in MOUSE else PRETTY.get(name, name)
    return head + sep + name


def shown(cfg: dict, action: str) -> str:
    """For menus and tips: the first key of the keyboard, else of the mouse."""
    ks = [k for k in of(cfg, action) if k]
    return pretty(next((k for k in ks if k.rpartition("+")[2] not in MOUSE), ks[0] if ks else ""))
