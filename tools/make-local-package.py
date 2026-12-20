#!/usr/bin/env python3
"""Build the "drop it in /data" package: unzip, put the folders at the root, run it.

    python3 tools/make-local-package.py 1.0.0

Writes dist/CananaFileManager-<version>-直接放根目录.zip. One package serves both
languages (the server picks the system language, the page has a 🌐 switch), so
there is no edition argument any more. The layout is the one the 2.1 folder
edition used:

    CananaFileManager/                      the whole app: server, on-device menu,
                                            start/stop scripts, install.sh, the
                                            bundled sdl2, fonts, the shipped cert
    README-FIRST.txt                        what to do with it, in both languages
    roms/ports/CananaFileManager.sh         the Ports menu entry
    roms/ports/images/CananaFileManager.png  its tile

There is no VERSION file on purpose: that belongs to the Store package, which
reads it to pick a release. Here the version only appears in the README-FIRST
title, written from the argument below so it cannot drift.

The README travels with the package, but its screenshot section does not: the
pictures live in docs/screenshots/ at the repo root and would be dead links
inside the zip, so that block is cut. __pycache__ is machine noise and is
skipped.
"""
import os
import re
import stat
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(HERE)
PKG = "CananaFileManager"
FIRST = "README-FIRST.txt"
SKIP_DIRS = {"__pycache__", ".git"}
SKIP_FILES = {FIRST}
DATE = (2026, 12, 13, 0, 0, 0)
SHOTS = re.compile(r"^## (截图|Screenshots|截图 / Screenshots)\s*$", re.M)
FIRST_LINE = re.compile(r"^CananaFileManager [0-9][0-9.]* —— ", re.M)


def clean_readme(text):
    """Drop the screenshot block: those images are not in the package."""
    m = SHOTS.search(text)
    if not m:
        return text
    nxt = re.compile(r"^## ", re.M).search(text, m.end())
    return text[:m.start()] + (text[nxt.start():] if nxt else "")


def collect(src_dir):
    """Every file under src_dir as (absolute path, path inside the zip, mode)."""
    out = []
    for base, dirs, files in os.walk(src_dir):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            if name in SKIP_FILES or name.endswith(".miora"):
                continue
            path = os.path.join(base, name)
            rel = os.path.relpath(path, src_dir).replace(os.sep, "/")
            mode = 0o755 if name.endswith(".sh") else 0o644
            out.append((path, PKG + "/" + rel, mode))
    return out


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: make-local-package.py <version>   e.g. 2.5")
    version = sys.argv[1]
    src_dir = os.path.join(ROOT_DIR, "CananaFileManager")
    if not os.path.isdir(src_dir):
        raise SystemExit("no app folder: %s" % src_dir)

    out_dir = os.path.join(ROOT_DIR, "dist")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "CananaFileManager-%s-直接放根目录.zip" % version)

    entries = collect(src_dir)
    extras = [
        (os.path.join(src_dir, FIRST), FIRST, 0o644),
        (os.path.join(src_dir, "ports", "CananaFileManager.sh"),
         "roms/ports/CananaFileManager.sh", 0o755),
        (os.path.join(src_dir, "images", "CananaFileManager.png"),
         "roms/ports/images/CananaFileManager.png", 0o644),
    ]
    for path, name, _ in extras:
        if not os.path.isfile(path):
            raise SystemExit("missing for the package: %s" % path)

    def put(z, info, data):
        z.writestr(info, data)

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, name, mode in entries:
            info = zipfile.ZipInfo(name, date_time=DATE)
            info.external_attr = (stat.S_IFREG | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            if name.endswith("README.md"):
                with open(path, encoding="utf-8") as f:
                    put(z, info, clean_readme(f.read()))
                continue
            with open(path, "rb") as f:
                put(z, info, f.read())
        for path, name, mode in extras:
            info = zipfile.ZipInfo(name, date_time=DATE)
            info.external_attr = (stat.S_IFREG | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            if name == FIRST:
                with open(path, encoding="utf-8") as f:
                    text = f.read().replace("\r\n", "\n")
                text = FIRST_LINE.sub("CananaFileManager %s —— " % version, text, count=1)
                put(z, info, text)
                continue
            with open(path, "rb") as f:
                put(z, info, f.read())

    print("%s  %d files  %d bytes" % (os.path.relpath(out, ROOT_DIR),
                                      len(entries) + len(extras), os.path.getsize(out)))


if __name__ == "__main__":
    main()
