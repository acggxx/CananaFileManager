#!/usr/bin/env python3
"""LoongOS（迷你龙 / MiniLoong）原生封面入库规则适配（CFM-LOONGOS）。

经真机实测确认的 LoongOS 封面机制（loong_service 扫描 → game_list.image → loong_pangu 缓存显示）：
1. 原生兜底封面目录：<ROM目录>/media/<ROM完整stem>/boxFront.<jpg|png>（boxFront.jpg 最通用）。
2. 元数据 <ROM目录>/metadata.pegasus.txt：
   - 只认单数 ``file: <文件名>``，不认 Pegasus 复数 ``files:``（缩进列表里的 ROM 会被跳过封面，
     导致多版本 ROM 无封面且被甩到列表末尾）；带 ``files:`` 的块需拆成多个单数 ``file:`` 块。
   - 单数 ``file:`` 块下写 ``assets.box_front: media/xxx/boxFront.png`` 会被原生扫描器采纳
     （支持 .png/.jpg 与共享封面目录，相对路径相对于该平台 ROM 目录）。
3. ``loong_pangu`` 把 game_list.image 缓存在内存中：外部改文件或元数据后，必须让
   ``loong_service`` 重新扫描并重启 ``loong_pangu`` 才会显示；重启需联动 ``loong_input``
   （保持 /dev/shm/lpcomm.* 通道配对），只杀 pangu 会导致按键/初始焦点状态错乱。
4. Ports 工具图标走 ``roms/ports/images/<名字>.png``。

本模块只做：
- 读取 LoongOS 原生 GAME_SCANNER_DIR_MAPS（system_config 表，只读），识别平台目录与扩展名；
- 规范化平台目录下 metadata.pegasus.txt（拆分 files: + 登记已存在封面 assets.box_front）；
- 提供安全、成对的重启 loong_input / loong_service / loong_pangu 刷新函数（绝不写 SQL 改库、不改主题配置）。
"""
import json
import os
import signal
import sqlite3
import subprocess
import time

STATE_DIR = os.environ.get("CFM_DIR") or os.path.dirname(os.path.abspath(__file__))

_IMG_EXTS = (".jpg", ".png", ".jpeg")
_SKIP_SUBDIRS = ("media", "images", "imgs", "videos", "downloaded_media", "metadata")

# 内置兜底扫描器目录表（与 LoongOS GAME_SCANNER_DIR_MAPS 同构；优先读真机 loong.db 里的最新值）
_FALLBACK_DIR_MAP = {
    "gba": {"extNames": ["gba", "7z", "zip"], "tagEmu": "GBA"},
    "game boy advance": {"extNames": ["gba", "7z", "zip"], "tagEmu": "GBA"},
    "gb": {"extNames": ["gb", "7z", "zip"], "tagEmu": "GB"},
    "gbc": {"extNames": ["gbc", "7z", "zip"], "tagEmu": "GBC"},
    "nds": {"extNames": ["nds", "bin", "zip", "7z"], "tagEmu": "NDS"},
    "fc": {"extNames": ["unif", "fds", "nes", "zip"], "tagEmu": "FC"},
    "nes": {"extNames": ["unif", "fds", "nes", "zip"], "tagEmu": "FC"},
    "famicom": {"extNames": ["unif", "fds", "nes", "zip"], "tagEmu": "FC"},
    "sfc": {"extNames": ["sfc", "smc", "swc", "fig", "zip", "7z"], "tagEmu": "SFC"},
    "snes": {"extNames": ["sfc", "smc", "swc", "fig", "zip", "7z"], "tagEmu": "SFC"},
    "md": {"extNames": ["smd", "md", "gen", "bin", "zip", "7z"], "tagEmu": "MD"},
    "megadrive": {"extNames": ["smd", "md", "gen", "bin", "zip", "7z"], "tagEmu": "MD"},
    "genesis": {"extNames": ["smd", "md", "gen", "bin", "zip", "7z"], "tagEmu": "MD"},
    "ps": {"extNames": ["cue", "bin", "pbp", "iso", "chd", "zip", "7z"], "tagEmu": "PS"},
    "ps1": {"extNames": ["cue", "bin", "pbp", "iso", "chd", "zip", "7z"], "tagEmu": "PS"},
    "psx": {"extNames": ["cue", "bin", "pbp", "iso", "chd", "zip", "7z"], "tagEmu": "PS"},
    "psp": {"extNames": ["pbp", "cso", "iso", "chd"], "tagEmu": "PPSSPP"},
    "n64": {"extNames": ["z64", "v64", "n64", "bin", "zip", "7z"], "tagEmu": "N64"},
    "ports": {"extNames": ["sh"], "tagEmu": "PORTS"},
}

# 目录名（小写）→ CFM 系统 id（与 library.py 的 BANANA_SYSTEMS id 对齐，如 fc->nes、sfc->snes）
_FOLDER_TO_CFM_SID = {
    "fc": "nes", "nes": "nes", "famicom": "nes",
    "sfc": "snes", "snes": "snes",
    "md": "megadrive", "megadrive": "megadrive", "genesis": "megadrive",
    "ps": "psx", "ps1": "psx", "psx": "psx",
    "gb": "gb", "gbc": "gbc", "gba": "gba", "nds": "nds",
    "psp": "psp", "ppsspp": "psp", "3ds": "3ds", "n64": "n64",
    "ports": "ports", "arcade": "arcade", "fbneo": "arcade", "mame": "arcade",
}
_TAG_TO_CFM_SID = {
    "FC": "nes", "SFC": "snes", "MD": "megadrive", "PS": "psx", "PPSSPP": "psp",
    "GB": "gb", "GBC": "gbc", "GBA": "gba", "NDS": "nds", "N64": "n64",
    "PORTS": "ports", "ARCADE": "arcade", "FBNEO": "arcade", "MAME": "arcade",
}

# GAME_SCANNER_MEDIA_DIRS（实测值）里的子目录名不算 ROM 根目录扫描对象
_CACHE = {}
_UI_RESTART_LOCK = __import__("threading").Lock()


def _loong_root():
    return os.environ.get("CFM_LOONGOS_ROOT") or "/"


def _loong_db_path():
    return os.environ.get("CFM_LOONGOS_DB") or os.path.join(_loong_root(), "oem/loong/loong.db")


def is_loongos():
    env = os.environ.get("CFM_LOONGOS")
    if env == "0":
        return False
    if env == "1":
        return True
    root = _loong_root()
    return os.path.isfile(os.path.join(root, "loong/loong_service")) and os.path.isfile(_loong_db_path())


def _fsync_dir(d):
    try:
        fd = os.open(d, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _write_atomic(path, data_bytes):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(data_bytes)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _fsync_dir(d or ".")


def scanner_dir_map():
    """读取 LoongOS system_config.GAME_SCANNER_DIR_MAPS（只读）；失败用内置兜底表。"""
    db = _loong_db_path()
    sig = None
    try:
        st = os.stat(db)
        sig = (db, st.st_mtime_ns, st.st_size)
    except OSError:
        pass
    key = ("sdm", sig)
    if sig and key in _CACHE:
        return _CACHE[key]
    mp = dict(_FALLBACK_DIR_MAP)
    if sig:
        try:
            con = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True, timeout=3)
            row = con.execute("SELECT value FROM system_config WHERE param='GAME_SCANNER_DIR_MAPS'").fetchone()
            con.close()
            if row and row[0]:
                obj = json.loads(row[0])
                if isinstance(obj, dict):
                    merged = dict(_FALLBACK_DIR_MAP)
                    for k, v in obj.items():
                        if isinstance(v, dict) and isinstance(v.get("extNames"), list):
                            merged[str(k).lower()] = {
                                "extNames": [str(x).lower().lstrip(".") for x in v["extNames"] if str(x).strip()],
                                "tagEmu": str(v.get("tagEmu") or ""),
                            }
                    mp = merged
        except Exception:
            pass
        _CACHE.clear()
        _CACHE[key] = mp
    return mp


def folder_sys_exts(folder_name):
    """把卡上平台目录名映射为 (sid, exts, tag_emu)；非平台目录返回 None。"""
    n = str(folder_name or "").strip()
    low = n.lower()
    if not low or low.startswith(".") or low in _SKIP_SUBDIRS or low in ("metadata.pegasus.txt", "savedeck.toml"):
        return None
    mp = scanner_dir_map()
    info = mp.get(low)
    matched_key = low
    if info is None:
        # 目录变体（GBA hack / GBA官方 / SFC汉化版 等）：剥掉后缀后再查基础平台映射
        base_low = low
        for _ in range(2):
            stripped = __import__("re").sub(r"(?:非官方|官方|汉化版?|中文版?|改版|vib|hack)$", "", base_low).strip()
            if stripped == base_low:
                break
            base_low = stripped
        if base_low and base_low != low:
            info = mp.get(base_low)
            matched_key = base_low
    if info is None:
        return None
    tag = str(info.get("tagEmu") or "")
    sid = _FOLDER_TO_CFM_SID.get(low) or _FOLDER_TO_CFM_SID.get(matched_key) or _TAG_TO_CFM_SID.get(tag.upper()) or tag.lower() or matched_key
    exts, seen = [], set()
    for e in info.get("extNames") or []:
        el = "." + str(e).lower().lstrip(".")
        if el not in seen:
            seen.add(el)
            exts.append(el)
    return sid, tuple(exts), tag


def is_image_file(name):
    return os.path.splitext(name)[1].lower() in _IMG_EXTS


def _listdir_safe(d):
    try:
        return sorted(os.listdir(d))
    except OSError:
        return []


def _list_media_stem_boxfront(media_dir):
    """返回 media/<stem>/ 下的封面文件名优先级列表（boxFront.jpg > boxFront.png > 其它 boxfront.*）。"""
    files = [n for n in _listdir_safe(media_dir)
             if is_image_file(n) and os.path.isfile(os.path.join(media_dir, n))]
    def rank(n):
        low = n.lower()
        if low == "boxfront.jpg":
            return 0
        if low == "boxfront.png":
            return 1
        if low.startswith("boxfront."):
            return 2
        if low.startswith("cover."):
            return 4
        return 9
    files.sort(key=lambda n: (rank(n), n.lower()))
    return files


def _norm_rel(rel):
    return str(rel or "").strip().replace("\\", "/").lstrip("./")


def _safe_rel_existing(platform_dir, rel):
    rel = _norm_rel(rel)
    if not rel or rel.startswith("/") or ".." in rel.split("/"):
        return ""
    p = os.path.join(platform_dir, *rel.split("/"))
    return rel if os.path.isfile(p) else ""


def _mroot_subdirs(mroot):
    """带 5 秒短缓存的 media/ 子目录名列表，避免逐 ROM listdir 开销。"""
    now = time.time()
    hit = _CACHE.get(("msub", mroot))
    if hit and now - hit[0] < 5.0:
        return hit[1]
    names = [n for n in _listdir_safe(mroot) if os.path.isdir(os.path.join(mroot, n))]
    _CACHE[("msub", mroot)] = (now, names)
    return names


def _cover_file_in_dir(gd):
    """目录内找封面图（优先 boxFront.*，其次 cover.*），返回 'media/<dir>/<file>' 相对路径。"""
    names = _list_media_stem_boxfront(gd)
    for n in names:
        if n.lower().startswith("boxfront."):
            return "media/%s/%s" % (os.path.basename(gd), n)
    for n in names:
        if n.lower().startswith("cover."):
            return "media/%s/%s" % (os.path.basename(gd), n)
    return ""


def pegasus_existing_map(platform_dir):
    """只读解析 metadata.pegasus.txt：{stem_lower 或 file 名 lower: 记录}（支持 files: 缩进列表）。"""
    p = os.path.join(platform_dir, "metadata.pegasus.txt")
    sig = None
    try:
        st = os.stat(p)
        sig = (p, st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    key = ("peg2", sig)
    if key in _CACHE:
        return _CACHE[key]
    out = {}
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return {}
    cur_game, cur_bf, cur_items = None, "", []
    in_files, in_assets = False, False

    def flush():
        nonlocal cur_game, cur_bf, cur_items
        if cur_game is not None:
            rec = {"game": cur_game, "box_front": cur_bf, "files": list(cur_items)}
            out.setdefault(cur_game.lower(), rec)
            for fn in cur_items:
                fn = fn.strip()
                if not fn:
                    continue
                rel_fn = _norm_rel(fn)
                if rel_fn:
                    out[rel_fn.lower()] = rec
                out[os.path.basename(fn).lower()] = rec
                out.setdefault(os.path.splitext(os.path.basename(fn))[0].lower(), rec)
        cur_game, cur_bf, cur_items = None, "", []

    for ln in lines:
        if not ln.strip():
            in_files, in_assets = False, False
            continue
        if ln[:1] in (" ", "\t"):
            s = ln.strip()
            if in_files and s:
                cur_items.append(s[2:].strip() if s.startswith("- ") else s)
            elif in_assets and ":" in s:
                ak, _, av = s.partition(":")
                if ak.strip().lower() in ("box_front", "boxfront"):
                    cur_bf = av.strip()
            continue
        in_files, in_assets = False, False
        if ":" not in ln:
            continue
        k, _, v = ln.partition(":")
        kl = k.strip().lower()
        v = v.strip()
        if kl == "game":
            flush()
            cur_game = v
        elif kl == "file":
            if v:
                cur_items.append(v)
        elif kl == "files":
            in_files = True
        elif kl == "assets":
            in_assets = True
        elif kl in ("assets.box_front", "assets.boxfront"):
            cur_bf = v
    flush()
    if len(_CACHE) > 64:
        _CACHE.clear()
    _CACHE[key] = out
    return out


def find_existing_cover_rel(platform_dir, stem, folder, rom_rel="", include_db=True):
    """找某个 ROM 当前在 LoongOS 下真正有效的封面相对路径（相对平台目录，正斜杠）；无则空串。

    优先级：LoongOS DB game_list.image（原生正在显示的） → media/<stem>/boxFront.* →
    metadata.pegasus.txt assets.box_front（文件存在） → Ports 的 images/<stem>.png。
    """
    folder = str(folder or os.path.basename(platform_dir.rstrip("/\\")))
    if include_db and is_loongos():
        try:
            rel_img = _game_list_image_rel(folder, rom_rel, stem)
            if rel_img:
                ok = _safe_rel_existing(platform_dir, rel_img)
                if ok:
                    return ok
        except Exception:
            pass
    # 1) media/<stem>/ 下的 boxFront.*（CFM 标准 per-ROM 目录）
    mroot = os.path.join(platform_dir, "media")
    subdirs = _mroot_subdirs(mroot)
    gd = os.path.join(mroot, stem)
    if not os.path.isdir(gd):
        low = stem.lower()
        for gn in subdirs:
            if gn.lower() == low:
                gd = os.path.join(mroot, gn)
                break
    if os.path.isdir(gd):
        c_main = _cover_file_in_dir(gd)
        # media/<stem> 目录允许 boxFront 优先、cover.png 兜底
        if c_main:
            return c_main
    # 2) SaveDeck / 整合包子目录封面：先精确 media/<子目录> · <stem>/，再回退共享卷封面 media/<子目录>/
    stem_low = stem.lower()
    rel_norm = _norm_rel(rom_rel)
    rel_dir = rel_norm.rsplit("/", 1)[0] if "/" in rel_norm else ""
    for gn in subdirs:
        gl = gn.lower()
        if gl.endswith(" · " + stem_low) or gl.endswith("·" + stem_low):
            if rel_dir and not gl.startswith(rel_dir.lower() + " ·") and not gl.startswith(rel_dir.lower() + "·"):
                continue
            c1 = _cover_file_in_dir(os.path.join(mroot, gn))
            if c1:
                return c1
    if rel_dir:
        for gn in subdirs:
            if gn.lower() == rel_dir.lower():
                c1 = _cover_file_in_dir(os.path.join(mroot, gn))
                if c1:
                    return c1
    # 3) metadata.pegasus.txt assets.box_front（先精确相对路径，再文件名/stem）
    peg = pegasus_existing_map(platform_dir)
    rec = (peg.get(rel_norm.lower()) if rel_norm else None) or peg.get(stem_low) or (
        peg.get(os.path.basename(rom_rel).lower()) if rom_rel else None)
    if rec and rec.get("box_front"):
        ok = _safe_rel_existing(platform_dir, rec["box_front"])
        if ok:
            return ok
    if folder.lower() == "ports":
        low = stem.lower()
        for iname in ("images", "Imgs", "imgs"):
            idir = os.path.join(platform_dir, iname)
            if not os.path.isdir(idir):
                continue
            for fn in _listdir_safe(idir):
                if is_image_file(fn) and os.path.splitext(fn)[0].lower() == low:
                    return "%s/%s" % (os.path.basename(idir) if iname in ("Imgs", "imgs") else "images", fn)
    return ""


def _game_list_image_rel(folder, rom_rel, stem):
    db = _loong_db_path()
    if not os.path.isfile(db):
        return ""
    now = time.time()
    rows = None
    cached = _CACHE.get(("db_rows", db))
    if cached and now - cached[0] < 5.0:
        rows = cached[1]
    if rows is None:
        con = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True, timeout=3)
        try:
            rows = con.execute("SELECT dir, file, image FROM game_list WHERE image IS NOT NULL AND image != ''").fetchall()
        finally:
            con.close()
        _CACHE[("db_rows", db)] = (now, rows)
    bn = os.path.basename((rom_rel or stem).replace("\\", "/")).lower()
    low_stem = stem.lower()
    cand_dir_pref = ("roms/" + folder).lower()
    for d, f, im in rows:
        if str(d).lower() != cand_dir_pref:
            continue
        fl = str(f or "").replace("\\", "/").lower()
        if (rom_rel and (fl == rom_rel.replace("\\", "/").lower() or fl.endswith("/" + rom_rel.replace("\\", "/").lower()))) or fl == bn:
            im = _norm_rel(im)
            if im and not im.startswith("/"):
                return im
    # fallback：file 去扩展名 stem 匹配
    for d, f, im in rows:
        if str(d).lower() != cand_dir_pref:
            continue
        fl = os.path.splitext(os.path.basename(str(f).replace("\\", "/")))[0].lower()
        if fl == low_stem:
            im = _norm_rel(im)
            if im and not im.startswith("/"):
                return im
    return ""


# ---------- metadata.pegasus.txt 规范化（files: 拆单数 file: + 登记 assets.box_front） ----------
def _split_pegasus_blocks(lines):
    header, blocks, cur = [], [], None
    for ln in lines:
        if ln.startswith("game: ") or ln.strip() == "game:":
            if cur is not None:
                blocks.append(cur)
            cur = [ln]
        elif cur is None:
            header.append(ln)
        else:
            cur.append(ln)
    if cur is not None:
        blocks.append(cur)
    # 去掉尾部多余空行
    while header and header[-1] == "":
        header.pop()
    return header, blocks


def _parse_files_block(blk):
    """解析 game 块，返回 (has_files, game_title, fnames, meta_lines_without_bf_and_files, orig_bf)。"""
    game_title = ""
    has_files = False
    fnames = []
    meta = []
    orig_bf = ""
    in_files, in_assets = False, False
    for idx, ln in enumerate(blk):
        if idx == 0 and (ln.startswith("game:")):
            game_title = ln.partition(":")[2].strip()
            continue
        if ln.startswith("files:"):
            has_files = True
            in_files, in_assets = True, False
            continue
        if in_files:
            s = ln.strip()
            if ln[:1] in (" ", "\t") and s and not s.endswith(":"):
                fnames.append(s[2:].strip() if s.startswith("- ") else s)
                continue
            if not s:
                continue
            in_files = False
        if ":" not in ln:
            if ln.strip():
                meta.append(ln)
            continue
        k, _, v = ln.partition(":")
        kl = k.strip().lower()
        if ln[:1] in (" ", "\t") and in_assets:
            if kl in ("box_front", "boxfront"):
                orig_bf = v.strip()
            elif v.strip():
                meta.append("assets.%s: %s" % (kl, v.strip()))
            continue
        in_assets = False
        if kl == "assets":
            in_assets = True
        elif kl == "file":
            if v.strip():
                fnames.append(v.strip())
        elif kl in ("assets.box_front", "assets.boxfront"):
            orig_bf = v.strip()
        else:
            meta.append(ln)
    return has_files, game_title, fnames, meta, orig_bf


def _replace_bf_in_block(blk, rel_cover):
    """单数 file 块：清理旧的 assets.box_front（含嵌套 assets:/box_front 写法），在 file 后写入新路径。"""
    out, done, in_assets = [], False, False
    for ln in blk:
        s = ln.strip()
        if in_assets:
            if ln[:1] in (" ", "\t"):
                kl = s.partition(":")[0].lower() if ":" in s else ""
                if kl in ("box_front", "boxfront"):
                    continue
                in_assets = False
            else:
                in_assets = False
        kl = s.partition(":")[0].lower() if (":" in s and ln[:1] not in (" ", "\t")) else ""
        if kl in ("assets.box_front", "assets.boxfront"):
            continue
        if kl == "assets" and not s.partition(":")[2].strip():
            in_assets = True
            continue
        out.append(ln)
        if not done and kl == "file":
            if rel_cover:
                out.append("assets.box_front: " + rel_cover)
            done = True
    if rel_cover and not done:
        out.append("assets.box_front: " + rel_cover)
    return out


def scan_platform_roms(base, folder):
    """扫描平台目录下的 ROM（最多两层子目录，跳过 media 等），返回 [{stem, name, rel, ext}]。"""
    info = folder_sys_exts(folder)
    exts = info[1] if info else (".gba", ".gb", ".gbc", ".nds", ".zip", ".7z", ".sh")
    pdir = os.path.join(base, "roms", folder)
    out = []
    for cur, dirs, files in os.walk(pdir):
        rel = os.path.relpath(cur, pdir)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        if depth >= 2:
            dirs[:] = []
        dirs[:] = [d for d in dirs if d.lower() not in _SKIP_SUBDIRS and not d.startswith(".")]
        for fn in sorted(files):
            low = fn.lower()
            matched_ext = ""
            for e in exts:
                if low.endswith(e) and len(low) > len(e):
                    matched_ext = e
                    break
            if not matched_ext:
                continue
            stem = fn[:-len(matched_ext)]
            if not stem:
                continue
            full = os.path.join(cur, fn)
            out.append({"stem": stem, "name": fn,
                        "rel": os.path.relpath(full, pdir).replace(os.sep, "/"),
                        "ext": matched_ext.lstrip(".")})
    out.sort(key=lambda r: r["rel"].lower())
    return out


def sync_platform_metadata(base, folder, log=None):
    """同步一个 LoongOS 平台目录的 metadata.pegasus.txt（有封面才写 assets.box_front）。

    - files: 复数块拆成单数 file:（拆分所有列出的文件，使每个多版本 ROM 都能被原生扫描识别）；
    - 有封面文件的 ROM：确保对应单数块里有指向该封面的 assets.box_front；
    - 未收录在 metadata 中但卡上已有封面文件的 ROM：追加单数 game 块（避免原生目录扫描无封面）。
    """
    info = folder_sys_exts(folder)
    if info is None or folder.lower() == "ports":
        return {"folder": folder, "skipped": True}
    pdir = os.path.join(base, "roms", folder)
    if not os.path.isdir(pdir):
        return {"folder": folder, "skipped": True}
    roms = scan_platform_roms(base, folder)
    cover_by_bn = {}
    for r in roms:
        rel_c = find_existing_cover_rel(pdir, r["stem"], folder, r["rel"], include_db=False)
        if rel_c:
            cover_by_bn[r["rel"].lower()] = rel_c
            # 仅根目录文件以裸文件名建键，避免子目录同名文件跨卷错配封面
            if "/" not in r["rel"]:
                cover_by_bn[r["name"].lower()] = rel_c

    meta_path = os.path.join(pdir, "metadata.pegasus.txt")
    old_bytes = b""
    if os.path.isfile(meta_path):
        try:
            old_bytes = open(meta_path, "rb").read()
        except OSError:
            old_bytes = b""
    old_text = old_bytes.decode("utf-8", errors="replace").replace("\r\n", "\n")
    lines = old_text.split("\n")
    header, blocks = _split_pegasus_blocks(lines)

    out_blocks = []
    seen_keys = set()
    used_titles = set()
    split_blocks = 0
    updated_blocks = 0

    for blk in blocks:
        has_files, game_title, fnames, meta, orig_bf = _parse_files_block(blk)
        if has_files and fnames:
            split_blocks += 1
            for fn in fnames:
                fn_clean = _norm_rel(fn)
                bn = os.path.basename(fn_clean).lower()
                seen_keys.add(fn_clean.lower())
                stem = os.path.splitext(os.path.basename(fn_clean))[0]
                rel_c = (cover_by_bn.get(fn_clean.lower())
                         or _find_cover_rel(pdir, stem, folder, orig_bf, fn_clean))
                if "/" in fn_clean:
                    title = os.path.dirname(fn_clean) + " · " + (stem or game_title)
                else:
                    title = stem or game_title
                base_title, t_i = title, 2
                while title in used_titles:
                    title = "%s (%d)" % (base_title, t_i)
                    t_i += 1
                used_titles.add(title)
                nb = ["game: " + title, "file: " + fn_clean]
                nb.extend(meta)
                if rel_c:
                    nb.append("assets.box_front: " + rel_c)
                out_blocks.append(nb)
            continue
        # 单数 file 块：保持原结构，仅更新/补充 assets.box_front
        fn0 = _norm_rel(fnames[0]) if fnames else ""
        bn0 = os.path.basename(fn0).lower() if fn0 else ""
        if fn0:
            seen_keys.add(fn0.lower())
        rel_c = (cover_by_bn.get(fn0.lower()) or (cover_by_bn.get(bn0) if bn0 and "/" not in fn0 else "")) if fn0 else ""
        nb = _replace_bf_in_block(blk, rel_c)
        if nb != blk:
            updated_blocks += 1
        out_blocks.append(nb)

    added_blocks = 0
    for r in roms:
        if r["rel"].lower() in seen_keys:
            continue
        bn = r["name"].lower()
        rel_c = cover_by_bn.get(r["rel"].lower()) or ""
        if not rel_c:
            continue
        title = (os.path.dirname(r["rel"]) + " · " + r["stem"]) if "/" in r["rel"] else r["stem"]
        base_title, t_i = title, 2
        while title in used_titles:
            title = "%s (%d)" % (base_title, t_i)
            t_i += 1
        used_titles.add(title)
        out_blocks.append(["game: " + title, "file: " + r["rel"],
                           "assets.box_front: " + rel_c])
        seen_keys.add(r["rel"].lower())
        added_blocks += 1

    if header:
        new_text = "\n".join(header) + "\n\n" + "\n\n".join("\n".join(b).strip("\n") for b in out_blocks) + "\n"
    else:
        new_text = "\n\n".join("\n".join(b).strip("\n") for b in out_blocks) + "\n"

    changed = False
    if new_text != old_text:
        # 备份原始文件到 CFM_DIR 下（首次保留未改前的原件；.last 存上一次版本），不往 ROM 目录塞备份文件
        bdir = os.path.join(STATE_DIR, "metadata_backup", folder)
        try:
            orig_bak = os.path.join(bdir, "metadata.pegasus.original.txt")
            if old_bytes and not os.path.exists(orig_bak):
                _write_atomic(orig_bak, old_bytes)
            if old_bytes and os.path.exists(orig_bak):
                _write_atomic(os.path.join(bdir, "metadata.pegasus.last.txt"), old_bytes)
        except OSError:
            pass
        _write_atomic(meta_path, new_text.encode("utf-8"))
        changed = True
    res = {"ok": True, "folder": folder, "roms": len(roms), "covers_mapped": len(cover_by_bn),
           "split_files_blocks": split_blocks, "updated_blocks": updated_blocks,
           "added_blocks": added_blocks, "changed": changed}
    if log:
        log("LoongOS 元数据同步 [%s]：ROM %d，拆分 files 块 %d，更新封面字段 %d，新增条目 %d%s" % (
            folder, len(roms), split_blocks, updated_blocks, added_blocks, "（已写入）" if changed else "（无需变更）"))
    return res


def _find_cover_rel(platform_dir, stem, folder, orig_bf="", rom_rel=""):
    """轻量封面探测（不查 DB）：media/<stem>/boxFront → <卷 · stem>/cover|boxFront → 原 assets.box_front。"""
    c = find_existing_cover_rel(platform_dir, stem, folder, rom_rel=rom_rel, include_db=False)
    if c:
        return c
    return _safe_rel_existing(platform_dir, orig_bf)


def ensure_scanner_dir_registered(folder, log=None):
    """若平台目录（如 GBA hack）不在 GAME_SCANNER_DIR_MAPS 中，则注册到 system_config 让原生扫描器收录。

    只更新 system_config 配置表 value 字段（与 HOME_THEME 同级），不直写 game_list；写前自动备份原 JSON。
    返回 True 表示本次新增了目录注册。
    """
    if not is_loongos() or folder.lower() == "ports":
        return False
    if folder.lower() in scanner_dir_map():
        return False
    info = folder_sys_exts(folder)
    if info is None:
        return False
    _sid, exts, tag = info
    entry = {"extNames": [e.lstrip(".") for e in exts], "tagEmu": tag or _sid.upper()}
    db = _loong_db_path()
    con = sqlite3.connect(db, timeout=8)
    try:
        row = con.execute("SELECT value FROM system_config WHERE param='GAME_SCANNER_DIR_MAPS'").fetchone()
        if not row or not row[0]:
            return False
        obj = json.loads(row[0])
        if not isinstance(obj, dict) or folder.lower() in obj:
            return False
        bdir = os.path.join(STATE_DIR, "metadata_backup")
        orig_bak = os.path.join(bdir, "scanner_dir_maps.original.json")
        if not os.path.exists(orig_bak):
            _write_atomic(orig_bak, row[0].encode("utf-8"))
        _write_atomic(os.path.join(bdir, "scanner_dir_maps.last.json"), row[0].encode("utf-8"))
        obj[folder.lower()] = entry
        new_val = json.dumps(obj, ensure_ascii=False)
        con.execute("UPDATE system_config SET value=? WHERE param='GAME_SCANNER_DIR_MAPS'", (new_val,))
        con.commit()
        _CACHE.clear()
        if log:
            log("已将平台目录「%s」注册到 LoongOS 扫描目录表（%s）" % (folder, entry))
        return True
    finally:
        con.close()


def sync_card_covers(base, restart=True, folders=None, log=None):
    """同步整张卡（或指定平台目录）的 LoongOS 封面元数据；可选安全重启 LoongOS 界面刷新显示。"""
    if not is_loongos():
        return {"ok": True, "loongos": False, "msg": "当前不是 LoongOS 系统，跳过 LoongOS 封面同步"}
    if not folders:
        roms_root = os.path.join(base, "roms")
        folders = []
        for name in _listdir_safe(roms_root):
            p = os.path.join(roms_root, name)
            if not os.path.isdir(p):
                continue
            info = folder_sys_exts(name)
            if info is not None and name.lower() != "ports":
                folders.append(name)
    registered = []
    for folder in folders:
        try:
            if ensure_scanner_dir_registered(folder, log=log):
                registered.append(folder)
        except Exception as e:
            if log:
                log("注册扫描目录 %s 失败（继续同步 metadata）：%s" % (folder, str(e)[:120]))
    stats = []
    for folder in folders:
        try:
            stats.append(sync_platform_metadata(base, folder, log=log))
        except Exception as e:
            stats.append({"folder": folder, "error": str(e)[:200]})
    try:
        os.sync()
    except Exception:
        pass
    refresh = None
    if restart:
        refresh = refresh_loongos_ui(log=log)
    return {"ok": True, "loongos": True, "folders": len(folders), "stats": stats,
            "registered_dirs": registered,
            "refresh": refresh,
            "msg": "已同步 %d 个平台目录的 LoongOS 封面元数据%s%s" % (
                len(folders),
                ("（新注册目录：" + "、".join(registered) + "）") if registered else "",
                "，并已刷新掌机游戏列表" if restart and refresh and refresh.get("ok") else (
                    "（新目录需刷新游戏库后显示）" if registered else ""))}


# ---------- 安全联动重启 LoongOS 前端（保持 input ↔ pangu 通道配对） ----------
def _find_proc(cmd_name, prefix=False):
    pids = []
    for pid in os.listdir("/proc"):
        if pid.isdigit():
            try:
                cmd = open("/proc/%s/cmdline" % pid, "rb").read().replace(b"\0", b" ").decode().strip()
                if (cmd.startswith(cmd_name) if prefix else cmd == cmd_name):
                    pids.append(int(pid))
            except Exception:
                pass
    return sorted(pids)


def _get_full_env(pid):
    raw = open("/proc/%d/environ" % pid, "rb").read().split(b"\0")
    env = {}
    for e in raw:
        if b"=" in e:
            k, v = e.split(b"=", 1)
            env[k.decode("utf-8", "replace")] = v.decode("utf-8", "replace")
    return env


def _get_argv_cwd(pid, fallback_argv):
    try:
        argv = [a.decode("utf-8", "replace") for a in open("/proc/%d/cmdline" % pid, "rb").read().split(b"\0") if a]
        cwd = os.readlink("/proc/%d/cwd" % pid)
        return (argv or fallback_argv), cwd
    except Exception:
        return fallback_argv, "/loong"


def _get_ino(pid, name):
    try:
        for fd in os.listdir("/proc/%d/fd" % pid):
            try:
                t = os.readlink("/proc/%d/fd/%s" % (pid, fd))
                if os.path.basename(t) == name:
                    return os.stat("/proc/%d/fd/%s" % (pid, fd)).st_ino
            except Exception:
                pass
    except Exception:
        pass
    return None


def refresh_loongos_ui(log=None):
    """联动重启 loong_input → loong_service → loong_pangu，让原生扫描器入库封面并重载前端缓存。

    安全约束：
    - 不改 loong.db 任何 SQL 数据、不改 HOME_THEME；
    - loong_input 先 SIGTERM 优雅退出（失败再 SIGKILL），先拉起并等它就绪，再拉 service，最后拉 pangu；
    - 记录并返回 lpcomm 共享内存通道 inode 是否一致。
    """
    def _log(m):
        if log:
            try:
                log(m)
            except Exception:
                pass

    if not _UI_RESTART_LOCK.acquire(blocking=False):
        return {"ok": True, "already_running": True, "msg": "LoongOS 封面刷新已在进行中"}
    try:
        if not is_loongos():
            return {"ok": True, "loongos": False, "msg": "非 LoongOS 系统，跳过界面刷新"}
        svc_pids = _find_proc("./loong_service")
        pan_pids = _find_proc("./loong_pangu")
        in_pids = _find_proc("./loong_input", prefix=True)
        if not (svc_pids and pan_pids and in_pids):
            return {"ok": False, "error": "LoongOS 界面进程未在运行（loong_input / loong_service / loong_pangu），封面文件与元数据已写入，下次进入桌面自动生效"}

        _log("正在刷新 LoongOS 游戏库封面（界面将短暂黑屏重启，约 20 秒恢复，请勿断电）…")
        svc_env = _get_full_env(svc_pids[0]) or dict(os.environ)
        pan_env = _get_full_env(pan_pids[0]) or svc_env
        in_env = _get_full_env(in_pids[0]) or svc_env
        in_argv, in_cwd = _get_argv_cwd(in_pids[0], ["./loong_input", "/oem/loong/record/config/loong_input.cfg"])
        svc_argv, _ = _get_argv_cwd(svc_pids[0], ["./loong_service"])
        _pan_argv = [a.decode("utf-8", "replace") for a in open("/proc/%d/cmdline" % pan_pids[0], "rb").read().split(b"\0") if a] if os.path.isfile("/proc/%d/cmdline" % pan_pids[0]) else []
        pan_argv = _pan_argv or ["./loong_pangu"]

        logdir = os.path.join(STATE_DIR, "run")
        try:
            os.makedirs(logdir, exist_ok=True)
        except OSError:
            logdir = STATE_DIR

        # 关闭可能残留在后台/前台的 CFM 掌机菜单 menu.py（不碰 CFM HTTP 后台守护进程），
        # 否则 menu.py 会继续抢手柄输入并把窗口盖在重启后的桌面/游戏列表上。
        self_pid = os.getpid()
        menu_pids = []
        for pid in os.listdir("/proc"):
            if not pid.isdigit() or int(pid) == self_pid:
                continue
            try:
                raw_cmd = open("/proc/%s/cmdline" % pid, "rb").read().split(b"\0")
                argv_s = [a.decode("utf-8", "replace") for a in raw_cmd if a]
                if len(argv_s) >= 2 and "--daemon" not in argv_s and any(
                    a.endswith("menu.py") and "cfm_app" in a for a in argv_s
                ):
                    menu_pids.append(int(pid))
            except Exception:
                continue
        for p in menu_pids:
            try:
                os.kill(p, signal.SIGTERM)
            except OSError:
                pass
        if menu_pids:
            _log("已关闭残留的掌机端 CFM 菜单进程，避免遮挡桌面与抢占手柄")
            time.sleep(2)
            for p in menu_pids:
                try:
                    os.kill(p, 0)
                    os.kill(p, signal.SIGKILL)
                except Exception:
                    pass

        for p in pan_pids:
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.5)
        for p in svc_pids:
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
        for p in in_pids:
            try:
                os.kill(p, signal.SIGTERM)
            except OSError:
                pass
        for _ in range(20):
            if not _find_proc("./loong_input", prefix=True):
                break
            time.sleep(0.2)
        for p in _find_proc("./loong_input", prefix=True):
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(1.0)

        lf_i = open(os.path.join(logdir, "loong_input_stdout.log"), "ab")
        subprocess.Popen(in_argv, cwd=in_cwd, env=in_env, stdin=subprocess.DEVNULL,
                         stdout=lf_i, stderr=subprocess.STDOUT, start_new_session=True)
        alive_in = []
        for _ in range(20):
            alive_in = _find_proc("./loong_input", prefix=True)
            if alive_in:
                break
            time.sleep(0.5)
        time.sleep(4)
        alive_in = _find_proc("./loong_input", prefix=True)
        if not alive_in:
            _log("loong_input 未能正常拉起，请手动重启掌机恢复")
            return {"ok": False, "error": "loong_input failed to start"}

        lf_s = open(os.path.join(logdir, "loong_service_stdout.log"), "ab")
        subprocess.Popen(svc_argv, cwd="/loong", env=svc_env, stdin=subprocess.DEVNULL,
                         stdout=lf_s, stderr=subprocess.STDOUT, start_new_session=True)
        for _ in range(40):
            if _find_proc("./loong_service"):
                break
            time.sleep(0.5)
        time.sleep(6)
        alive_svc = _find_proc("./loong_service")
        if not alive_svc:
            _log("loong_service 未能正常拉起")
            return {"ok": False, "error": "loong_service failed to start"}

        # 与已验证 restart_pangu 一致：service 拉起后直接启动 pangu 并等待 10 秒完成扫描与建通道
        lf_p = open(os.path.join(logdir, "loong_pangu_stdout.log"), "ab")
        subprocess.Popen(pan_argv, cwd="/loong", env=pan_env, stdin=subprocess.DEVNULL,
                         stdout=lf_p, stderr=subprocess.STDOUT, start_new_session=True)
        time.sleep(10)
        alive_pan = _find_proc("./loong_pangu")
        alive_in = _find_proc("./loong_input", prefix=True)
        ch = "lpcomm.loong_input-lpcomm.loong_pangu"
        ino_i = _get_ino(alive_in[0], ch) if alive_in else None
        ino_p = _get_ino(alive_pan[0], ch) if alive_pan else None
        match = ino_i is not None and ino_i == ino_p
        ok = bool(alive_pan and match)
        _log("LoongOS 游戏库刷新完成（input↔pangu 通道配对：%s）" % ("正常" if match else "异常"))
        return {"ok": ok, "input_pids": alive_in, "service_pids": alive_svc,
                "pangu_pids": alive_pan, "inode_match": match}
    except Exception as e:
        _log("刷新 LoongOS 界面时出错：%s" % e)
        return {"ok": False, "error": str(e)[:200]}
    finally:
        _UI_RESTART_LOCK.release()
