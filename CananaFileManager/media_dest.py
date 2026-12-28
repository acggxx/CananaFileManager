#!/usr/bin/env python3
"""封面写入目的地格式（CFM-LOONGOS）。

所有把封面写进卡里的模块（media.py 本地素材包、media_online.py 自动刮削、
library.py 游戏管理封面匹配）统一通过这里解析目标目录与文件名，避免各处写死
香蕉引擎的 ``roms/<平台>/media/<槽位>/<ROM名>`` 布局。

支持的格式（刮削页 / 自动刮削弹窗可下拉切换，保存在 STATE_DIR/cfm_media_dest.json）：
  loongos  天马 / LoongOS（默认） roms/<平台>/media/<ROM完整stem>/boxFront.<png|jpg>
           与 LoongOS 原生扫描器兜底规则一致；刮削后通过 loongos_media 登记
           metadata.pegasus.txt（拆分 files: 为单数 file: 并写 assets.box_front）入库
  banana   香蕉引擎格式          roms/<平台>/media/<槽位>/<ROM名>.<png|jpg>
  savedeck SaveDeck 格式         roms/<平台>/media/<游戏名>/cover.<png|jpg>
           优先按 savedeck.toml 里该 ROM 对应的 cover 路径定位
  esde     ES-DE 格式            ES-DE/downloaded_media/<系统>/covers/<ROM名>.<png|jpg>
  custom   自选目录              <自选目录>/<ROM名>.<png|jpg>
           目录相对卡根，支持 {sys} {folder} {slot} 占位符
"""
import json
import os
import re
import threading

try:
    import loongos_media
except Exception:           # pragma: no cover
    loongos_media = None

STATE_DIR = os.environ.get("CFM_DIR") or os.path.dirname(os.path.abspath(__file__))
CONF_PATH = os.environ.get("CFM_MEDIA_DEST_CONF") or os.path.join(STATE_DIR, "cfm_media_dest.json")

DEFAULT_FMT = "loongos"
DEFAULT_CUSTOM = "covers/{folder}"

FORMATS = [
    {"id": "loongos", "label": "LoongOS / 天马格式", "pattern": "roms/<平台>/media/<ROM名>/boxFront.<png|jpg>"},
    {"id": "banana", "label": "香蕉引擎格式", "pattern": "roms/<平台>/media/<槽位>/<ROM名>.<png|jpg>"},
    {"id": "savedeck", "label": "SaveDeck 格式", "pattern": "roms/<平台>/media/<游戏名>/cover.<png|jpg>"},
    {"id": "esde", "label": "ES-DE 格式", "pattern": "ES-DE/downloaded_media/<系统>/covers/<ROM名>.<png|jpg>"},
    {"id": "custom", "label": "自选目录", "pattern": "<自选目录>/<ROM名>.<png|jpg>"},
]
FORMAT_IDS = [f["id"] for f in FORMATS]
_IMG_EXTS = (".png", ".jpg", ".jpeg")

_LOCK = threading.RLock()
_CACHE = {}


def public_formats():
    return [dict(f) for f in FORMATS]


def format_label(fmt):
    for f in FORMATS:
        if f["id"] == fmt:
            return f["label"]
    return fmt or ""


def _clean_custom(s):
    """清洗自选目录：相对卡根、禁止 .. / 绝对路径，保留 {sys} {folder} {slot} 占位符。"""
    t = str(s or "").strip().replace("\\", "/")
    parts = []
    for seg in t.split("/"):
        seg = seg.strip()
        if not seg or seg in (".", ".."):
            continue
        parts.append(seg)
    return "/".join(parts)[:200] or DEFAULT_CUSTOM


def _valid_fmt(fmt):
    return fmt if fmt in FORMAT_IDS else DEFAULT_FMT


def load():
    d = {"fmt": DEFAULT_FMT, "custom": DEFAULT_CUSTOM}
    try:
        with open(CONF_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            if raw.get("fmt") in FORMAT_IDS:
                d["fmt"] = raw["fmt"]
            if isinstance(raw.get("custom"), str) and raw.get("custom").strip():
                d["custom"] = _clean_custom(raw["custom"])
    except Exception:
        pass
    return d


def save(fmt=None, custom=None):
    with _LOCK:
        cur = load()
        if fmt is not None:
            cur["fmt"] = _valid_fmt(str(fmt))
        if custom is not None:
            cur["custom"] = _clean_custom(custom)
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            tmp = CONF_PATH + ".part"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cur, f, ensure_ascii=False, indent=2)
            os.replace(tmp, CONF_PATH)
        except OSError:
            pass
        return cur


def apply_body(body):
    """从请求体 / 查询参数里提取并保存目的地设置；没带就返回当前配置。"""
    if isinstance(body, dict):
        fmt = body.get("fmt") if "fmt" in body else (body.get("dest") or {}).get("fmt") if isinstance(body.get("dest"), dict) else None
        custom = body.get("custom") if "custom" in body else (body.get("dest") or {}).get("custom") if isinstance(body.get("dest"), dict) else None
        if fmt is not None or custom is not None:
            return save(fmt, custom)
    return load()


def api_payload():
    return {"ok": True, "dest": load(), "formats": public_formats()}


# ---------- 平台元数据（metadata.pegasus.txt / savedeck.toml） ----------
def _file_sig(p):
    try:
        st = os.stat(p)
        return (p, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _pegasus_map(platform_dir):
    p = os.path.join(platform_dir, "metadata.pegasus.txt")
    sig = _file_sig(p)
    if not sig:
        return {}
    key = ("peg",) + sig
    if key in _CACHE:
        return _CACHE[key]
    mp = {}
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return {}
    cur = None
    in_files = False
    for ln in lines:
        if not ln.strip():
            in_files = False
            continue
        if ln[:1] in (" ", "\t"):
            if in_files and ln.strip():
                cur["files"].append(ln.strip())
            continue
        in_files = False
        if ":" not in ln:
            continue
        k, _, v = ln.partition(":")
        k = k.strip().lower()
        v = v.strip()
        if k == "game":
            if cur and cur.get("game"):
                mp.setdefault(cur["game"].lower(), cur)
                for fn in cur["files"]:
                    mp.setdefault(os.path.splitext(os.path.basename(fn))[0].lower(), cur)
            cur = {"game": v, "box_front": "", "files": []}
        elif cur is None:
            continue
        elif k == "file":
            cur["files"].append(v)
        elif k == "files":
            in_files = True
        elif k in ("assets.box_front", "assets.boxfront"):
            cur["box_front"] = v
    if cur and cur.get("game"):
        mp.setdefault(cur["game"].lower(), cur)
        for fn in cur["files"]:
            mp.setdefault(os.path.splitext(os.path.basename(fn))[0].lower(), cur)
    _CACHE[key] = mp
    return mp


def _savedeck_map(platform_dir):
    p = os.path.join(platform_dir, "savedeck.toml")
    sig = _file_sig(p)
    if not sig:
        return {}
    key = ("sd",) + sig
    if key in _CACHE:
        return _CACHE[key]
    mp = {}
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return {}
    for blk in text.split("[[games]]")[1:]:
        mf = re.search(r"^\s*file\s*=\s*['\"](.+?)['\"]", blk, re.M)
        mc = re.search(r"^\s*cover\s*=\s*['\"](.+?)['\"]", blk, re.M)
        mn = re.search(r"^\s*name\s*=\s*['\"](.+?)['\"]", blk, re.M)
        if not mf:
            continue
        stem = os.path.splitext(os.path.basename(mf.group(1).strip()))[0].lower()
        mp[stem] = {"name": mn.group(1).strip() if mn else "",
                    "cover": mc.group(1).strip() if mc else ""}
    _CACHE[key] = mp
    return mp


def _lookup(platform_dir, rom_rel, stem):
    keys = []
    for s in (rom_rel, stem):
        if s:
            k = os.path.splitext(os.path.basename(s.replace("\\", "/")))[0].lower()
            if k and k not in keys:
                keys.append(k)
    peg = _pegasus_map(platform_dir)
    for k in keys:
        if k in peg:
            return peg[k], _savedeck_map(platform_dir).get(k)
    return None, _savedeck_map(platform_dir).get((keys[0] if keys else ""), None)


# ---------- 路径解析 ----------
def _safe_seg(s):
    s = str(s or "").strip().replace("\\", "/")
    s = s.strip("/")
    if not s or s in (".", "..") or "/" in s or "\x00" in s:
        return ""
    return s


def _safe_rel(p):
    """相对路径：禁止绝对路径与 ..。"""
    p = str(p or "").strip().replace("\\", "/")
    out = []
    for seg in p.split("/"):
        seg = seg.strip()
        if not seg or seg == ".":
            continue
        if seg == ".." or "\x00" in seg:
            return ""
        out.append(seg)
    return "/".join(out)


def _resolve(base, roms_root, folder, sys_id, slot, stem, ext, rom_rel, cfg):
    """返回 (目的目录绝对路径, 文件名)。路径都在 base 之下。"""
    fmt = cfg.get("fmt") or DEFAULT_FMT
    folder = _safe_seg(folder) or sys_id
    sys_id = _safe_seg(sys_id) or folder
    stem = str(stem or "")
    ext = str(ext or "").lower()
    if ext == ".jpeg":
        ext = ".jpg"
    if ext not in (".png", ".jpg"):
        ext = ".png"
    platform_dir = os.path.join(roms_root, folder)
    if fmt == "banana":
        return os.path.join(platform_dir, "media", slot if slot in ("box", "cart", "label") else "box"), stem + ext
    if fmt == "loongos":
        # LoongOS 原生规则：按 ROM 完整 stem（保留大小写与 [1] 等版本后缀）写 media/<stem>/boxFront.<ext>；
        # 不共享 game 名目录，避免多版本 ROM 互相覆盖封面；png/jpg 均可由 assets.box_front 登记入库。
        sub = "boxFront" if slot == "box" else ("logo" if slot == "label" else "cart")
        safe_stem = _safe_seg(stem) or stem
        return os.path.join(platform_dir, "media", safe_stem), sub + ext
    if fmt == "savedeck":
        _pinfo, sinfo = _lookup(platform_dir, rom_rel, stem)
        if sinfo:
            cv = _safe_rel(sinfo.get("cover") or "")
            if cv and os.path.splitext(cv)[1].lower() in _IMG_EXTS:
                full = os.path.join(platform_dir, cv)
                return os.path.dirname(full), os.path.basename(full)
            game = _safe_seg(sinfo.get("name") or "")
            if game:
                return os.path.join(platform_dir, "media", game), "cover" + ext
        return os.path.join(platform_dir, "media", stem), "cover" + ext
    if fmt == "esde":
        kind = "covers" if slot != "label" else "marquees"
        return os.path.join(base, "ES-DE", "downloaded_media", sys_id, kind), stem + ext
    # custom
    tpl = cfg.get("custom") or DEFAULT_CUSTOM
    rel = tpl.replace("{sys}", sys_id).replace("{folder}", folder).replace("{slot}", slot or "box")
    rel = _safe_rel(rel) or "covers"
    return os.path.join(base, *rel.split("/")), stem + ext


def _safe_target(base_real, d):
    try:
        rp = os.path.realpath(d)
    except OSError:
        return False
    return rp == base_real or rp.startswith(base_real + os.sep)


def target(base, roms_root, folder, sys_id, slot, stem, ext, rom_rel=""):
    """解析最终写入位置；目录越出卡根时返回 (None, None)。"""
    base_real = os.path.realpath(base)
    cfg = load()
    d, n = _resolve(base_real, os.path.realpath(roms_root), folder, sys_id, slot, stem, ext, rom_rel, cfg)
    if not _safe_target(base_real, d):
        return None, None
    return d, n


def exists(base, roms_root, folder, sys_id, slot, stem, rom_rel="", include_imgs=True):
    """按当前格式判断某 ROM 的这个槽位是否已有图。"""
    base_real = os.path.realpath(base)
    cfg = load()
    d, n = _resolve(base_real, os.path.realpath(roms_root), folder, sys_id, slot, stem, ".png", rom_rel, cfg)
    if not _safe_target(base_real, d):
        return False
    want = os.path.splitext(n)[0].lower()
    if want:
        for f in _listdir(d):
            st, ex = os.path.splitext(f)
            if st.lower() == want and ex.lower() in _IMG_EXTS and os.path.isfile(os.path.join(d, f)):
                return True
    if cfg.get("fmt") == "loongos" and slot == "box" and loongos_media is not None:
        try:
            platform_dir = os.path.join(roms_root, _safe_seg(folder) or sys_id)
            if loongos_media.find_existing_cover_rel(platform_dir, stem, _safe_seg(folder) or sys_id,
                                                    rom_rel, include_db=False):
                return True
        except Exception:
            pass
    if cfg.get("fmt") == "banana" and include_imgs and slot == "box":
        platform_dir = os.path.join(roms_root, _safe_seg(folder) or sys_id)
        idir = ""
        for nm in _listdir(platform_dir):
            if nm.lower() == "imgs" and os.path.isdir(os.path.join(platform_dir, nm)):
                idir = os.path.join(platform_dir, nm)
                break
        if idir:
            s = str(stem).lower()
            for f in _listdir(idir):
                st, ex = os.path.splitext(f)
                if st.lower() == s and ex.lower() in _IMG_EXTS and os.path.isfile(os.path.join(idir, f)):
                    return True
    return False


def _listdir(d):
    try:
        return os.listdir(d)
    except OSError:
        return []
