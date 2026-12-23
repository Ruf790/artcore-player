"""Sound processing: stereo → 5.1 upmix, night mode, loudness levelling, clear dialogue, a 10-band equalizer."""
from __future__ import annotations

BANDS = (31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
PRESETS = {                          # dB per band
    "flat":     (0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
    "bass":     (6, 5, 4, 2, 0, 0, 0, 0, 0, 0),
    "treble":   (0, 0, 0, 0, 0, 0, 2, 4, 5, 6),
    "voice":    (-4, -3, -1, 1, 3, 4, 4, 3, 1, 0),
    "cinema":   (4, 3, 1, 0, -1, 0, 1, 2, 3, 3),
    "music":    (4, 3, 2, 0, -1, 0, 2, 3, 4, 4),
    "loudness": (5, 4, 2, 0, -1, 0, 1, 2, 4, 5),
}
MODES = ("off", "night", "level", "dialog")


def eq_filter(gains) -> str:
    if not any(gains):
        return ""
    entries = ";".join(f"entry({f},{g:g})" for f, g in zip(BANDS, gains))
    return f"lavfi=[firequalizer=gain_entry='{entries}']"


def mode_filter(mode: str, channels: int, layout: str = "") -> str:
    if mode == "night":          # quiet loud scenes, lift quiet ones: no waking the neighbours
        return "lavfi=[acompressor=threshold=0.1:ratio=6:attack=5:release=200:makeup=4,dynaudnorm=f=200:g=11]"
    if mode == "level":          # same loudness for every film / episode
        return "lavfi=[loudnorm=I=-18:LRA=7:TP=-2]"
    if mode == "dialog":
        if channels >= 6:        # the centre channel carries the voices: louder centre, softer rest
            weights = ["1.6" if i == 2 else "0.6" if i == 3 else "0.7" for i in range(channels)]
            lay = layout if layout else f"{channels}c"
            return "lavfi=[pan=" + lay + "|" + "|".join(f"c{i}={w}*c{i}" for i, w in enumerate(weights)) + "]"
        if channels == 2:
            return "lavfi=[dialoguenhance=original=0.6:enhance=1.6]"
        return eq_filter(PRESETS["voice"])              # mono: lift the speech frequencies
    return ""


UPMIX = "lavfi=[surround=chl_out=5.1:lfe=1]"     # the same filter as ArtCore Music
LEVELS = ("front", "center", "surround", "lfe")
DENOISE = {"light": "afftdn=nr=8:nf=-45:tn=1", "strong": "afftdn=nr=18:nf=-38:tn=1"}


def lavfi(graph: str) -> str:
    """A graph with [labels] inside: mpv's %length% quoting, brackets would end the argument early."""
    return f"lavfi=graph=%{len(graph.encode())}%{graph}"


def upmix_filter(center: int = 100, surround: int = 100) -> str:
    if center == 100 and surround == 100:
        return UPMIX
    c, s = center / 100, surround / 100
    return f"lavfi=[surround=chl_out=5.1:lfe=1:fc_out={c:g}:bl_out={s:g}:br_out={s:g}]"


def role(i: int, channels: int) -> str:
    """Which speaker group a channel is: FL FR FC LFE and then the surrounds (5.1, 6.1, 7.1)."""
    if i < 2:
        return "front"
    if channels >= 6:
        return "center" if i == 2 else "lfe" if i == 3 else "surround"
    if channels == 3:
        return "lfe"                                  # 2.1
    return "surround" if channels == 4 else "center" if i == 2 else "surround"


def levels_filter(levels: dict, channels: int, layout: str = "") -> str:
    """Each group of speakers louder / quieter (100 = as it is)."""
    g = [max(0, min(300, int(levels.get(role(i, channels), 100)))) / 100 for i in range(channels)]
    if channels < 1 or all(abs(x - 1) < 1e-6 for x in g):
        return ""
    lay = layout or f"{channels}c"
    return "lavfi=[pan=" + lay + "|" + "|".join(f"c{i}={x:g}*c{i}" for i, x in enumerate(g)) + "]"


def bass_filter(freq: int, cut: bool, channels: int, layout: str = "") -> str:
    """The bass of all speakers goes to the subwoofer as well (cut: and leaves them). Needs an LFE channel."""
    if channels < 6:
        return ""
    freq = max(40, min(200, int(freq)))
    main = [i for i in range(channels) if i != 3]
    share = round(1 / len(main) ** 0.5, 3)
    lay = layout or f"{channels}c"
    low = "pan=mono|c0=" + "+".join(f"{share}*c{i}" for i in main) + f",lowpass=f={freq},lowpass=f={freq}"
    # the sum: every channel as it is, the LFE with the bass added; «cut» takes the same bass out of its own channel
    if cut:
        split = f"asplit=3[m][b][x];[x]highpass=f={freq},highpass=f={freq}[h];[b]{low}[l];"
        n = 2 * channels
        pan = "|".join(f"c{i}=c{channels + i}" if i != 3 else f"c3=c3+c{n}" for i in range(channels))
        return lavfi(split + f"[m][h][l]amerge=inputs=3,pan={lay}|{pan}")
    pan = "|".join(f"c{i}=c{i}" if i != 3 else f"c3=c3+c{channels}" for i in range(channels))
    return lavfi(f"asplit=2[m][b];[b]{low}[l];[m][l]amerge=inputs=2,pan={lay}|{pan}")


def clean_filters(cfg: dict, channels: int) -> list[str]:
    out = []
    if cfg.get("denoise") in DENOISE:
        out.append(f"lavfi=[{DENOISE[cfg['denoise']]}]")
    if cfg.get("clarity"):
        out.append("lavfi=[crystalizer=i=2]")
    if cfg.get("crossfeed") and channels == 2:
        out.append("lavfi=[crossfeed=strength=0.4]")
    return out


def build(mode: str, gains, channels: int, layout: str = "", upmix: bool = False, cfg: dict | None = None) -> str:
    """upmix: a stereo source becomes 5.1 first (voices to the centre, bass to the sub, ambience to the rears);
    the sound modes then work on 6 channels (clear dialogue lifts the new centre). cfg: 2.0 — cleaning, the levels
    of the speakers, the bass."""
    c = cfg or {}
    parts = clean_filters(c, channels)
    if upmix and channels == 2:
        parts.append(upmix_filter(int(c.get("upmix_center", 100)), int(c.get("upmix_surround", 100))))
        channels, layout = 6, "5.1"
    parts += [p for p in (mode_filter(mode, channels, layout), eq_filter(gains),
                          levels_filter(c.get("levels") or {}, channels, layout),
                          bass_filter(c.get("bass_freq", 80), bool(c.get("bass_cut")), channels, layout)
                          if c.get("bass") else "") if p]
    return ",".join(parts)


def upmix_active(cfg: dict, channels: int) -> bool:
    return bool(cfg.get("upmix")) and channels == 2 and cfg.get("audio_channels", "auto-safe") != "stereo"


SPDIF = (("ac3", "AC-3"), ("dts", "DTS"), ("eac3", "E-AC-3"), ("truehd", "TrueHD"), ("dts-hd", "DTS-HD"))


def passthrough(cfg: dict, codec: str) -> bool:
    """This track goes to the receiver as it is — no filter may touch it."""
    on = cfg.get("spdif") or []
    codec = (codec or "").lower()
    return codec in on or (codec in ("dts", "dca") and ("dts" in on or "dts-hd" in on))
