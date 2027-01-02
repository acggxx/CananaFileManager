#!/usr/bin/env python3
"""Build the package the BananaOS Store downloads.

    python3 tools/make-store-package.py 1.0.0

Writes dist/CananaFileManager-<version>-aarch64.zip: one root folder
(CananaFileManager/) holding the server, the on-device SDL2 menu (menu.py plus
the bundled PySDL2 and Pixelify font), its launchers (launch.sh/start.sh/stop.sh),
VERSION and the 256 px icon. The name is the `asset` in BananaLinux's
store/catalog.json, so the two have to agree:

    "asset": "CananaFileManager-{version}-aarch64.zip"

Ships the bundled self-signed certificate (CananaFileManager/cert/ in the repo) in cert/
so HTTPS (8444) works even on machines without openssl (RG DS Plus etc.); on
first start make_certificate() copies it to data/cert/ and keeps using it.
"""
import os
import stat
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(HERE)
PKG = "CananaFileManager"

FILES = [
    ("CananaFileManager/CananaFileManager.py", PKG + "/CananaFileManager.py", 0o644),
    ("CananaFileManager/library.py", PKG + "/library.py", 0o644),
    ("CananaFileManager/linkrom_svc.py", PKG + "/linkrom_svc.py", 0o644),
    ("CananaFileManager/store.py", PKG + "/store.py", 0o644),
    ("CananaFileManager/store-catalog/catalog.json", PKG + "/store-catalog/catalog.json", 0o644),
    ("CananaFileManager/store-catalog/catalog.zh-CN.json", PKG + "/store-catalog/catalog.zh-CN.json", 0o644),
    ("CananaFileManager/themes.py", PKG + "/themes.py", 0o644),
    ("CananaFileManager/awake.py", PKG + "/awake.py", 0o644),
    ("CananaFileManager/media.py", PKG + "/media.py", 0o644),
    ("CananaFileManager/media_index.json.gz", PKG + "/media_index.json.gz", 0o644),
    ("CananaFileManager/media_online.py", PKG + "/media_online.py", 0o644),
    ("CananaFileManager/ndscheat.py", PKG + "/ndscheat.py", 0o644),
    ("CananaFileManager/nds_cheats_index.json.gz", PKG + "/nds_cheats_index.json.gz", 0o644),
    ("CananaFileManager/usrcheat.dat", PKG + "/usrcheat.dat", 0o644),
    ("CananaFileManager/menu.py", PKG + "/menu.py", 0o644),
    ("CananaFileManager/start.sh", PKG + "/start.sh", 0o755),
    ("CananaFileManager/stop.sh", PKG + "/stop.sh", 0o755),
    ("store/launch.sh", PKG + "/launch.sh", 0o755),
    ("store/README.md", PKG + "/README.md", 0o644),
    ("CananaFileManager/images/CananaFileManager.png", PKG + "/images/icon-256.png", 0o644),
    ("CananaFileManager/fonts/PixelifySans-Medium.ttf", PKG + "/fonts/PixelifySans-Medium.ttf", 0o644),
    ("CananaFileManager/cert/cert.pem", PKG + "/cert/cert.pem", 0o644),
    ("CananaFileManager/cert/key.pem", PKG + "/cert/key.pem", 0o600),
]
# The default theme travels with the app: themes.py puts it into data/theme on
# first run and keeps it there (it cannot be deleted from the theme library).
for f in sorted(os.listdir(os.path.join(ROOT_DIR, "CananaFileManager", "default-theme"))):
    if f.lower().endswith(".zip"):
        FILES.append(("CananaFileManager/default-theme/" + f, PKG + "/default-theme/" + f, 0o644))

# Self-contained USB RNDIS wired-network controller (insmod only to runtime, never touches /lib)
FILES.append(("CananaFileManager/usb_net/usb_net.sh", PKG + "/usb_net/usb_net.sh", 0o755))
FILES.append(("CananaFileManager/usb_net/usb_dhcp.py", PKG + "/usb_net/usb_dhcp.py", 0o755))
ko_root = os.path.join(ROOT_DIR, "CananaFileManager", "usb_net", "ko")
for dp, dns, fs in os.walk(ko_root):
    dns.sort()
    for ko in sorted(fs):
        if ko.endswith(".ko"):
            src_abs = os.path.join(dp, ko)
            src_rel = os.path.relpath(src_abs, ROOT_DIR).replace(os.sep, "/")
            dst_rel = PKG + "/usb_net/ko/" + os.path.relpath(src_abs, ko_root).replace(os.sep, "/")
            FILES.append((src_rel, dst_rel, 0o644))

# The bundled PySDL2 (pure Python, system libSDL2 is on the image) goes along
# so the Store's copy has its own menu even without PortMaster installed.
for dp, _, fs in os.walk(os.path.join(ROOT_DIR, "CananaFileManager", "libs", "sdl2")):
    for f in sorted(fs):
        if f.endswith(".py"):
            src = os.path.join(dp, f)
            FILES.append((os.path.relpath(src, ROOT_DIR).replace(os.sep, "/"),
                          PKG + "/libs/sdl2/" + os.path.relpath(os.path.join(dp, f),
                                                               os.path.join(ROOT_DIR, "CananaFileManager", "libs", "sdl2")).replace(os.sep, "/"),
                          0o644))


def main():
    version = sys.argv[1] if len(sys.argv) > 1 else ""
    if not version:
        raise SystemExit("usage: make-store-package.py <version>   e.g. 2.5")
    out_dir = os.path.join(ROOT_DIR, "dist")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "CananaFileManager-%s-aarch64.zip" % version)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        seen = set()
        for src, name, mode in FILES:
            if name in seen:
                continue
            seen.add(name)
            path = os.path.join(ROOT_DIR, src)
            info = zipfile.ZipInfo(name, date_time=(2026, 12, 12, 0, 0, 0))
            info.external_attr = (stat.S_IFREG | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            with open(path, "rb") as f:
                z.writestr(info, f.read())
        info = zipfile.ZipInfo(PKG + "/VERSION", date_time=(2026, 12, 12, 0, 0, 0))
        info.external_attr = (stat.S_IFREG | 0o644) << 16
        z.writestr(info, version + "\n")
    size = os.path.getsize(out)
    print("%s  %d bytes" % (os.path.relpath(out, ROOT_DIR), size))


if __name__ == "__main__":
    main()
