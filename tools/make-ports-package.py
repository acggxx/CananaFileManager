#!/usr/bin/env python3
"""Build the MiniLoong Pocket 1 (LoongOS) Ports package.

    python3 tools/make-ports-package.py 1.0.22

Writes dist/CananaFileManager-<version>-LoongOS-ports.zip. Unzip its contents
straight into the card's roms/ports/ directory (same layout as the SaveDeck
package):

    CananaFileManager.sh                     Ports launcher (Wayland, falls back
                                             to server-only if the SDL menu fails)
    cfm_app/                                 the whole app: server, modules,
                                             bundled sdl2, fonts, cert, start/stop
    media/box/CananaFileManager.png          Ports tile icon
    CananaFileManager-安装说明.txt           install notes

Mutable state (logs, cert copy, cfm_media_dest.json, pid) lives outside the
package in /userdata/CananaFileManager, kept across updates.
"""
import os
import stat
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(HERE)
APP_SRC = os.path.join(ROOT_DIR, "CananaFileManager")
LOONG_SRC = os.path.join(ROOT_DIR, "loongos")
PKG = "cfm_app"
DATE = (2026, 12, 23, 0, 0, 0)
SKIP_DIRS = {"__pycache__", ".git", "ports"}
SKIP_FILES = {"README.md", "README-FIRST.txt", "install.sh"}


def collect(src_dir):
    out = []
    for base, dirs, files in os.walk(src_dir):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            if name in SKIP_FILES or name.endswith((".pyc", ".miora")):
                continue
            path = os.path.join(base, name)
            rel = os.path.relpath(path, src_dir).replace(os.sep, "/")
            mode = 0o755 if name.endswith(".sh") else 0o644
            out.append((path, PKG + "/" + rel, mode))
    return out


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: make-ports-package.py <version>   e.g. 1.0.22")
    version = sys.argv[1]
    if not os.path.isdir(APP_SRC):
        raise SystemExit("no app folder: %s" % APP_SRC)

    out_dir = os.path.join(ROOT_DIR, "dist")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "CananaFileManager-%s-LoongOS-ports.zip" % version)

    entries = collect(APP_SRC)
    extras = [
        (os.path.join(LOONG_SRC, "CananaFileManager.sh"), "CananaFileManager.sh", 0o755),
        (os.path.join(APP_SRC, "images", "CananaFileManager.png"),
         "media/box/CananaFileManager.png", 0o644),
        (os.path.join(LOONG_SRC, "安装说明.txt"), "CananaFileManager-安装说明.txt", 0o644),
    ]
    for path, _name, _mode in extras:
        if not os.path.isfile(path):
            raise SystemExit("missing for the package: %s" % path)

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, name, mode in entries + extras:
            info = zipfile.ZipInfo(name, date_time=DATE)
            info.external_attr = (stat.S_IFREG | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            with open(path, "rb") as f:
                z.writestr(info, f.read())
    print("%s  %d files  %d bytes" % (os.path.relpath(out, ROOT_DIR),
                                      len(entries) + len(extras), os.path.getsize(out)))


if __name__ == "__main__":
    main()
