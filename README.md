# ArtCore Player

Video player for Windows on the **mpv** engine (libmpv) with a modern Qt interface — a companion of
[ArtCore Client](https://github.com/Ruf790/artcore-torrent-client).

- **Settings** in a tree with a search, profiles (night, cinema, your own), Apply, a file to save and load them
- **sound**: the level of every group of speakers, stereo → 5.1 with its own centre and surround, bass to the subwoofer,
  noise removal, sample rate and bit depth, undecoded output to a receiver, a delay for every film
- **your own keys**: every command can have two — keys, side buttons of the mouse, the wheel
- **bookmarks** with frames, marks on the seek bar
- **two subtitle tracks at once**, the second with its own place, size and colour
- **lines**: to the next / previous line, repeat the line, the list of all lines with a search (.mkv, .srt, .ass, .vtt)
- **sharpness**: neural upscaling (FSRCNNX) and adaptive sharpening on any graphics card
- plays everything mpv plays: HEVC / AV1 / VP9, 4K, HDR10 / HLG / Dolby Vision (tone-mapped to SDR), any containers
- Dolby Vision in its right colours, profile 5 too (WEB-DL «DV» without HDR10 underneath): the picture is drawn by
  mpv's gpu-next renderer (libplacebo); frame previews and the sheet of frames go through FFmpeg's libplacebo filter.
  Settings → Video → Renderer switches back to the old «gpu» one
- all audio tracks and subtitles (embedded and external, auto-loaded by name), subtitle delay and size
- controls float over the picture and hide while you watch; subtitles move up while the controls are shown
- badges with the format: 4K · HDR10 · HEVC · 5.1 · TrueHD
- frame previews over the seek bar (HDR tone-mapped), chapters: names, list, PgUp / PgDn
- sound: night mode, volume levelling, clear dialogue, 10-band equalizer with presets
- the folder is the playlist: next episode starts by itself (Shift+PgUp / PgDn, P / N)
- your own playlists in tabs: add and remove files, drag them into order, drop them from Explorer, sort (name, date,
  length, shuffle), search, the length of every file and of the whole list; .m3u8 / .m3u open and save; the panel floats
  over the picture or is pinned beside it
- Blu-ray / DVD folders and .iso images, disc titles
- picture: brightness / contrast / saturation / gamma, smooth motion (interpolation to the monitor's refresh rate)
- mini player on top of other windows, A-B repeat, audio delay
- series: mark the intro once per folder — a Skip button (or automatic skipping) in every episode
- updates itself from GitHub Releases
- continues where you stopped (per file), recent files on the start page
- hardware decoding (D3D11VA / NVDEC / DXVA2), speed 0.25–3×, frame step with the frame number, exact time and I/P/B type, go to a frame or a time (Ctrl+G), copy the frame's exact time (Ctrl+Shift+C — a trim point for ArtCore Convert), screenshots and a sheet of frames from the whole video (Ctrl+Shift+S), always on top
- single window: files opened from Explorer go to the running player
- settings in tabs: playback, video (scaling quality, deinterlacing, debanding, HDR tone mapping), sound (output
  device, channels 2.0 / 5.1 / 7.1 downmix, WASAPI exclusive, max volume), subtitles (.srt encoding such as
  Windows-1251, font, size, colour, outline, own style for ASS), interface, system (settings folder, reset)
- repeat (file / playlist, R), rotation (Ctrl+R), open a URL / stream (Ctrl+U), "when playback ends": close the
  player, sleep or shut down the PC (with a 30-second countdown)
- stereo → 5.1 upmix for 5.1 speaker sets (voices to the centre, bass to the sub, ambience to the rears; U)
- Windows media panel (the card over the volume flyout and on the lock screen, with a frame of the film) and the
  media keys ⏮ ⏯ ⏭ — also when the player is not the active window
- Jump List: right click on the taskbar button — recent films with their format icon and resume time,
  "Open file…", "Open address…"
- About window: versions of the player, mpv, FFmpeg and Qt, decoding in use, "copy details" for bug reports
- its own icon for every video format in Explorer (MKV, MP4, AVI, M2TS, VOB, HEVC, ISO…), also in the playlist —
  `tools/make_format_icons.py` draws them and writes the installer block
- Russian and English interface

## Keys

Space — pause · F / double-click — fullscreen · ← → step from Settings, 5 s by default (Ctrl 10 s, Shift 1 min) · ↑ ↓ / wheel — volume ·
A — audio track · S — subtitles · Z / X — subtitle delay · [ ] — speed · PgUp / PgDn — previous / next ·
L — playlist · I — file info · R — repeat · Ctrl+R — rotate · Ctrl+U — open URL · U — stereo → 5.1 · Ctrl+S — screenshot · Ctrl+Shift+S — sheet of frames · . / , — frame step · Ctrl+G — go to frame · Ctrl+Shift+C — copy the frame's time · F1 — all keys
Ctrl+B — bookmark, Shift+B — the bookmarks · Shift+S — second subtitles · Alt+← → — lines, Alt+↓ — repeat the line, Ctrl+F — all lines · Shift+V — neural upscaling. All of them can be changed in Settings → Keys and mouse

## Build

`build.bat` (Python 3.12/3.13 x64, 7-Zip, Inno Setup 6). GitHub Actions builds the installer and a portable zip
on every push; publishing a release (tag `v1.2.3`) attaches them to it.

License: GNU GPL v3 — see `LICENSE` and `THIRD-PARTY.md`.
