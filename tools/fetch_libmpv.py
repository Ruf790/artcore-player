"""Download libmpv-2.dll (Windows x86-64) into ./libmpv/: the newest build of shinchiro/mpv-winbuild-cmake and
zhongfly/mpv-winbuild (the same build scripts, zhongfly builds every day). Used by CI and build.bat; needs 7-Zip
(7z.exe) or `pip install py7zr`.

1.8.0: the newest of the two — mpv's render API (what the player draws with) has the gpu-next renderer since
2026-11-22 (client API 2.7): Dolby Vision profile 5 in its right colours. Older builds draw it green and purple.

Usage: python tools/fetch_libmpv.py [--v3]     (--v3 = build for CPUs with AVX2, faster, not for old PCs)
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "libmpv")
SOURCES = ("shinchiro/mpv-winbuild-cmake", "zhongfly/mpv-winbuild")


def _get(url: str, accept: str = "application/vnd.github+json"):
    headers = {"User-Agent": "artcore-player-build", "Accept": accept}
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if tok and "api.github.com" in url:
        headers["Authorization"] = f"Bearer {tok}"
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120)


def _latest(repo: str, pat: re.Pattern) -> tuple[str, str, dict] | None:
    """(build date YYYYMMDD, release tag, asset) of a repo's latest release, None if it has no such asset."""
    try:
        with _get(f"https://api.github.com/repos/{repo}/releases/latest") as r:
            rel = json.load(r)
    except Exception as e:
        print(f"{repo}: {e}")
        return None
    for a in rel.get("assets", []):
        m = pat.match(a["name"])
        if m:
            return m.group(1), rel.get("tag_name", ""), a
    print(f"{repo}: no mpv-dev asset in {rel.get('tag_name')}")
    return None


def main() -> int:
    v3 = "--v3" in sys.argv
    pat = re.compile(r"^mpv-dev-x86_64-v3-(\d{8})-git-[0-9a-f]+\.7z$" if v3 else r"^mpv-dev-x86_64-(\d{8})-git-[0-9a-f]+\.7z$")
    found = [(b[0], repo, b[1], b[2]) for repo in SOURCES if (b := _latest(repo, pat))]
    if not found:
        return 1
    date, repo, tag, a = max(found, key=lambda x: x[0])        # the newest build wins
    print("libmpv:", repo, tag, a["name"], f"{a['size'] / 1e6:.1f} MB")
    tmp = tempfile.mkdtemp()
    arc = os.path.join(tmp, a["name"])
    with _get(a["browser_download_url"], "application/octet-stream") as r, open(arc, "wb") as f:
        shutil.copyfileobj(r, f)
    os.makedirs(OUT, exist_ok=True)
    seven = shutil.which("7z") or shutil.which("7z.exe") or r"C:\Program Files\7-Zip\7z.exe"
    if os.path.isfile(seven) or shutil.which("7z"):
        subprocess.check_call([seven, "e", "-y", f"-o{OUT}", arc, "libmpv-2.dll"], stdout=subprocess.DEVNULL)
    else:
        import py7zr
        with py7zr.SevenZipFile(arc) as z:
            names = [n for n in z.getnames() if n.endswith("libmpv-2.dll")]
            z.extract(path=tmp, targets=names)
        shutil.copy(os.path.join(tmp, names[0]), os.path.join(OUT, "libmpv-2.dll"))
    dll = os.path.join(OUT, "libmpv-2.dll")
    if not os.path.isfile(dll):
        print("libmpv-2.dll not found in", a["name"])
        return 1
    with open(os.path.join(OUT, "VERSION.txt"), "w", encoding="utf-8") as f:
        f.write(f"{repo} {tag} {a['name']}\n")
    print("saved", dll, f"{os.path.getsize(dll) / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
