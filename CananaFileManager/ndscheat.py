"""NDS 金手指管理（BananaDS / melonDS）——扫描掌机 NDS ROM，匹配并下载 .cht 到 BananaDS 实际读取的目录。

BananaOS / BananaDS 的金手指规则（SuperDrastic/bananads/src/cheats.cpp）：
  1. 先读卡上 /data/bananads/cheats/<游戏名>.mch（melonDS 格式，保存每个代码的开关）；
     只要这个文件存在且可读，就不再读 .cht。
  2. 没有 .mch 时，依次在
       /data/retroarch/retroarch/cheats/Nintendo - Nintendo DS/
       /usr/share/libretro/cheats/Nintendo - Nintendo DS/
     里找 <游戏名>.cht（libretro-database 的 Action Replay 格式）。
  3. 文件名匹配：优先完全同名；否则去掉 (...) / [...] 标签与非字母数字字符后比较，
     并按地区标签（USA / Europe / Japan / Korea / China …）筛选。

本模块的做法：
  - 扫描卡1 / 卡2 的 roms/nds（及别名目录）下的 .nds/.dsi/.cia/.zip/.7z；
  - 优先匹配本地 usrcheat.dat（R4 CheatCode / DraStic 金手指库，随包附带 CananaFileManager/usrcheat.dat，
    卡上 /data/banana/usrcheat.dat 优先，回退 /data/drastic/usrcheat.dat）：按 ROM 头部游戏编号 + 标题/地区/版本选择条目，直接转换成 BananaDS 的
    .cht 格式（含文件夹分组前缀与备注），没有编号时按标题匹配；
  - 用系统镜像自带的 4204 个 .cht（离线）或随包的 nds_cheats_index.json.gz（在线下载索引）匹配；
  - 中文 ROM 名通过随包 media_index.json.gz 的 NDS 中英对照表转成英文名再匹配；
  - 写入时直接命名为 <ROM文件名去扩展名>.cht 放到卡上 RetroArch 金手指目录，BananaDS 必然精确命中；
  - 同时检查 .mch 冲突与当前 DS 模拟器（默认 SuperDrastic 不读 .cht，需要 BananaDS）。
"""
import difflib
import gzip
import html
import json
import os
import re
import shutil
import struct
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
import uuid

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INDEX_PATH = os.path.join(BASE_DIR, "nds_cheats_index.json.gz")
MEDIA_INDEX_PATH = os.path.join(BASE_DIR, "media_index.json.gz")

# 卡1（/data）下的相对路径：BananaDS 读取的金手指目录与 .mch 目录
CHEAT_SUBDIR = "retroarch/retroarch/cheats/Nintendo - Nintendo DS"
MCH_SUBDIR = "bananads/cheats"
DEFAULT_SYSTEM_DIR = "/usr/share/libretro/cheats/Nintendo - Nintendo DS"
DEFAULT_DATA_ROOT = "/data"

# 与 BananaLinux buildroot/package/libretro-cheats-nds 保持同一提交
LIBRETRO_COMMIT = "12c21cf79f1e"
RAW_BASE = ("https://raw.githubusercontent.com/libretro/libretro-database/%s/cht/%s/"
            % (LIBRETRO_COMMIT, urllib.parse.quote("Nintendo - Nintendo DS")))
JSDELIVR_BASE = ("https://cdn.jsdelivr.net/gh/libretro/libretro-database@%s/cht/%s/"
                 % (LIBRETRO_COMMIT, urllib.parse.quote("Nintendo - Nintendo DS")))
MIRROR_PREFIXES = ("https://gh-proxy.com/", "https://ghfast.top/", "")

ROM_EXTS_NDS = (".nds", ".dsi", ".cia", ".zip", ".7z")
MAX_DOWNLOAD = 4 * 1024 * 1024
MAX_LOCAL_READ = 8 * 1024 * 1024
MAX_USRCHEAT_UPLOAD = 128 * 1024 * 1024   # 网页端导入 usrcheat.dat 上限 128 MB

REGION_KEYS = (
    "USA", "Europe", "Japan", "Korea", "Germany", "France", "Spain", "Italy",
    "Netherlands", "China", "Australia", "Taiwan", "Canada", "Brazil", "World",
    "Asia", "Russia",
)
_REGION_INDEX = {k: (1 << i) for i, k in enumerate(REGION_KEYS)}
_CN_REGION = {
    "美": "USA", "美版": "USA", "欧": "Europe", "欧版": "Europe",
    "日": "Japan", "日版": "Japan", "韩": "Korea", "韩版": "Korea",
    "中": "China", "中国": "China", "台": "Taiwan", "港": "China",
}
_ALT = {
    "寶": "宝", "龍": "龙", "戰": "战", "傳": "传", "說": "说", "記": "记", "鬥": "斗",
    "獸": "兽", "夢": "梦", "國": "国", "愛": "爱", "機": "机", "動": "动", "薩": "萨",
    "爾": "尔", "達": "达", "賽": "赛", "亞": "亚", "麗": "丽", "銀": "银", "劍": "剑",
    "聖": "圣", "詩": "诗", "編": "编", "號": "号", "惡": "恶", "靈": "灵", "時": "时",
    "間": "间", "飛": "飞", "車": "车", "獸": "兽", "魚": "鱼", "鳥": "鸟", "於": "于",
    "與": "与", "為": "为", "這": "这", "個": "个", "們": "们", "來": "来", "對": "对",
    "開": "开", "關": "关", "門": "门", "學": "学", "園": "园", "區": "区", "無": "无",
    "雙": "双", "擊": "击", "極": "极", "終": "终", "結": "结", "線": "线", "緣": "缘",
    "異": "异", "術": "术", "師": "师", "軍": "军", "團": "团", "長": "长", "會": "会",
    "員": "员", "體": "体", "實": "实", "現": "现", "發": "发", "變": "变", "進": "进",
    "週": "周", "處": "处", "間": "间", "陽": "阳", "陰": "阴", "風": "风", "電": "电",
    "圖": "图", "書": "书", "畫": "画", "語": "语", "讀": "读", "寫": "写", "聲": "声",
    "點": "点", "兒": "儿", "隱": "隐", "藏": "藏", "屬": "属", "貓": "猫", "頭": "头",
    "麵": "面", "飯": "饭", "麵包": "面包", "汽": "汽", "車": "车", "馬": "马", "騎": "骑",
    "士": "士", "殺": "杀", "惡": "恶", "鬼": "鬼", "魂": "魂", "熱": "热", "血": "血",
    "戰": "战", "神": "神", "話": "话", "說": "说", "談": "谈", "論": "论", "證": "证",
    "護": "护", "衛": "卫", "隊": "队", "營": "营", "陣": "阵", "勢": "势", "力": "力",
    "體": "体", "技": "技", "藝": "艺", "創": "创", "造": "造", "者": "者", "家": "家",
    "館": "馆", "店": "店", "鎮": "镇", "村": "村", "島": "岛", "海": "海", "陸": "陆",
    "空": "空", "天": "天", "地": "地", "獄": "狱", "界": "界", "世": "世", "紀": "纪",
    "錄": "录", "編": "编", "號": "号", "篇": "篇", "章": "章", "節": "节", "目": "目",
}
_TRANSLATION_SUFFIX = re.compile(
    r"(?:汉化版?|中文版?|简中|繁中|简体|繁体|简体中文|繁体中文|官译|民间汉化|完美版?|修正版?|"
    r"最终版|重制版|复刻版|完全版|特别版|豪华版|整合版|汉化|中文|demo|beta|v\d+(?:\.\d+)*)+$",
    re.I,
)
_BRACKET_RE = re.compile(r"\([^()]*\)|\[[^\[\]]*\]|（[^（）]*）|【[^【】]*】")


# ---------- 基础归一化 ----------
def plain_ascii(name):
    """与 BananaDS cheats.cpp 的 plain() 一致：去掉括号/方括号内内容，仅保留 ASCII 字母数字并小写。"""
    out = []
    depth = 0
    for ch in name or "":
        if ch in "([":
            depth += 1
        elif ch in ")]" and depth > 0:
            depth -= 1
        elif not depth and ch.isascii() and ch.isalnum():
            out.append(ch.lower())
    return "".join(out)


def plain_key(name):
    """本模块的匹配键：去掉括号标签，保留中英文/数字并小写。"""
    out = []
    depth = 0
    for ch in name or "":
        if ch in "([（【":
            depth += 1
        elif ch in ")]）】" and depth > 0:
            depth -= 1
        elif not depth and ch.isalnum():
            out.append(ch.lower())
    return "".join(out)


def strip_brackets(name):
    return _BRACKET_RE.sub(" ", name or "").strip()


def title_norm(name):
    s = unicodedata.normalize("NFKC", name or "")
    s = strip_brackets(s).lower()
    s = s.replace("&", "and")
    s = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", s)
    for pref in ("welcometo", "the"):
        if s.startswith(pref) and len(s) > len(pref) + 2:
            s = s[len(pref):]
    return s


def title_variants(name):
    t = title_norm(name)
    out = set()
    if t:
        out.add(t)
        if t.startswith("the") and len(t) > 3:
            out.add(t[3:])
        # 罗马数字与阿拉伯数字互换（部分媒体库与 cheat 命名不一致）
        roman = {"ii": "2", "iii": "3", "iv": "4", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10"}
        for a, b in roman.items():
            if t.endswith(a):
                out.add(t[:-len(a)] + b)
            if t.endswith(b):
                out.add(t[:-len(b)] + a)
    return out


def _simp(s):
    return "".join(_ALT.get(ch, ch) for ch in (s or ""))


def norm_alias(name):
    s = _simp(unicodedata.normalize("NFKC", strip_brackets(name or "")).lower())
    s = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", s)
    return s


def _clean_suffix(key):
    prev = None
    cur = key or ""
    for _ in range(4):
        if cur == prev:
            break
        prev = cur
        cur = _TRANSLATION_SUFFIX.sub("", cur)
    return cur


def parse_regions(name):
    """解析英文 (USA, Europe) 地区标签，与 BananaDS 0012 补丁一致：整段标签可识别才算。"""
    out = set()
    for m in re.finditer(r"\(([^()]*)\)", name or ""):
        tag = m.group(1)
        parts = [p.strip() for p in tag.split(",")]
        if not parts or any(not p for p in parts):
            continue
        keys = []
        ok = True
        for p in parts:
            if p in _REGION_INDEX:
                keys.append(p)
            else:
                ok = False
                break
        if ok:
            out.update(keys)
    return frozenset(out)


def rom_region_hints(stem):
    regs = set(parse_regions(stem))
    for m in re.finditer(r"[\(\[（【]([^)\]）】]*)[\)\]）】]", stem or ""):
        tag = m.group(1).strip()
        for part in re.split(r"[,，/、\s]+", tag):
            part = part.strip()
            if not part:
                continue
            if part in _CN_REGION:
                regs.add(_CN_REGION[part])
            elif part.rstrip("版") in _CN_REGION:
                regs.add(_CN_REGION[part.rstrip("版")])
    return frozenset(regs)


_LANG_CODES = {
    "En", "Fr", "De", "Es", "It", "Ja", "Ko", "Zh", "Nl", "Ru", "Pt", "Sv",
    "No", "Da", "Fi", "Pl", "Cs", "Hu", "El", "Tr", "Ar", "He", "Ca", "Gl",
    "Eu", "Id", "Ms", "Th", "Vi",
}


def _top_level_tags(text):
    out = []
    i = 0
    n = len(text or "")
    while i < n:
        if text[i] == "(":
            depth = 1
            j = i + 1
            while j < n and depth:
                if text[j] == "(":
                    depth += 1
                elif text[j] == ")":
                    depth -= 1
                j += 1
            if depth == 0:
                out.append(text[i + 1:j - 1])
            i = j
        else:
            i += 1
    return out


def _tag_penalty(stem):
    """给带改版/试玩/内嵌子标签的 .cht 降权，避免 plain 匹配把改版金手指当成正作。"""
    pen = 0.0
    for tag in _top_level_tags(stem):
        if "(" in tag or ")" in tag:
            pen += 8.0
            continue
        parts = [p.strip() for p in tag.split(",") if p.strip()]
        if not parts:
            continue
        if all(p in _REGION_INDEX or p in _LANG_CODES for p in parts):
            continue
        low = tag.lower()
        if re.match(r"^rev\s*\d+$", low):
            pen += 2.0
        elif any(k in low for k in ("demo", "beta", "kiosk", "hack", "alpha", "sample",
                                     "proto", "preview", "trial", "unreleased", "rc")):
            pen += 8.0
        elif re.search(r"\bv\d+(?:\.\d+)*", low):
            pen += 6.0
        else:
            pen += 4.0
    return pen


def _fmt_regions(regions):
    return ", ".join(sorted(regions)) if regions else "未标注"


# ---------- 索引：随包文件名 + 系统库 + 卡上目录 ----------
_BUNDLED_CACHE = None


def _bundled_files():
    global _BUNDLED_CACHE
    if _BUNDLED_CACHE is not None:
        return _BUNDLED_CACHE
    try:
        with gzip.open(INDEX_PATH, "rt", encoding="utf-8") as f:
            raw = json.load(f)
        files = [str(x) for x in (raw.get("files") or []) if str(x).lower().endswith(".cht")]
    except Exception:
        files = []
    _BUNDLED_CACHE = files
    return files


def _list_cht(dir_path):
    try:
        return sorted(n for n in os.listdir(dir_path)
                      if n.lower().endswith(".cht") and not n.startswith(".")
                      and os.path.isfile(os.path.join(dir_path, n)))
    except OSError:
        return []


def _system_dir():
    return os.environ.get("CFM_NDS_SYSTEM_CHEAT_DIR") or DEFAULT_SYSTEM_DIR


def _norm_roots(roots):
    out = []
    for r in roots or []:
        if isinstance(r, dict):
            out.append({"key": r.get("key") or "card1",
                        "label": r.get("label") or r.get("label_zh") or r.get("key") or "",
                        "path": r.get("path") or ""})
        else:
            try:
                key, lz, le, path = r
            except Exception:
                continue
            out.append({"key": key, "label": lz, "path": path})
    return out


def _data_root(roots=None, override=None):
    if override:
        return override
    env = os.environ.get("CFM_NDS_DATA_ROOT")
    if env:
        return env
    for r in _norm_roots(roots):
        if r["key"] == "card1" and r["path"]:
            return r["path"]
    return DEFAULT_DATA_ROOT


def _paths(data_root, roots=None):
    data_root = _data_root(roots, data_root)
    cheat_dir = os.path.join(data_root, *CHEAT_SUBDIR.split("/"))
    mch_dir = os.path.join(data_root, *MCH_SUBDIR.split("/"))
    return data_root, cheat_dir, mch_dir, _system_dir()


_IDX_CACHE = {"key": None, "idx": None}


def _build_index(card_dir, system_dir):
    card_files = _list_cht(card_dir)
    sys_files = _list_cht(system_dir)
    key = (card_dir, tuple(card_files), system_dir, tuple(sys_files), tuple(_bundled_files()))
    if _IDX_CACHE["key"] == key:
        return _IDX_CACHE["idx"]
    bundled = set(_bundled_files())
    card_set = set(card_files)
    sys_set = set(sys_files)
    all_files = sorted(set(bundled) | card_set | sys_set)

    entries = []
    by_stem = {}
    by_plain = {}
    by_title = {}
    for fn in all_files:
        if not fn.lower().endswith(".cht"):
            continue
        stem = fn[:-4]
        if fn in card_set:
            source = "card"
        elif fn in sys_set:
            source = "system"
        else:
            source = "online"
        e = {
            "file": fn,
            "stem": stem,
            "stem_lower": stem.lower(),
            "plain": plain_key(stem),
            "ascii_plain": plain_ascii(stem),
            "title": title_norm(stem),
            "regions": parse_regions(stem),
            "penalty": _tag_penalty(stem),
            "source": source,
            "local": fn in card_set or fn in sys_set,
        }
        entries.append(e)
        if not stem.startswith("_"):
            by_stem.setdefault(e["stem_lower"], e)
            if e["plain"]:
                by_plain.setdefault(e["plain"], []).append(e)
            for tv in title_variants(stem):
                by_title.setdefault(tv, []).append(e)

    clean = [e for e in entries if not e["stem"].startswith("_") and e["title"]]
    # 按目录归属，用于模拟 BananaDS 原生查找
    card_entries = [e for e in entries if e["file"] in card_set]
    sys_entries = [e for e in entries if e["file"] in sys_set]
    idx = {
        "key": key,
        "entries": entries,
        "clean": clean,
        "by_stem": by_stem,
        "by_plain": by_plain,
        "by_title": by_title,
        "files": set(all_files),
        "bundled": bundled,
        "card_files": set(card_files),
        "sys_files": set(sys_files),
        "card_entries": card_entries,
        "sys_entries": sys_entries,
        "card_dir": card_dir,
        "system_dir": system_dir,
        "match_cache": {},
    }
    _IDX_CACHE["key"] = key
    _IDX_CACHE["idx"] = idx
    return idx


# ---------- media_index 中英对照 ----------
_ALIAS_CACHE = None


def _alias_variants(name):
    out = set()
    base = unicodedata.normalize("NFKC", strip_brackets(name or "")).lower()
    for s in (base, _simp(base)):
        k = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", s)
        if not k:
            continue
        out.add(k)
        out.add(_clean_suffix(k))
    return {x for x in out if x}


def _aliases():
    global _ALIAS_CACHE
    if _ALIAS_CACHE is not None:
        return _ALIAS_CACHE
    zh = {}
    en = {}
    try:
        with gzip.open(MEDIA_INDEX_PATH, "rt", encoding="utf-8") as f:
            raw = json.load(f)
        ents = (raw.get("systems") or {}).get("nds") or []
        for e in ents:
            if not isinstance(e, (list, tuple)) or not e:
                continue
            zhname = str(e[0] or "")
            enname = str(e[1] or "") if len(e) > 1 else ""
            if zhname and enname:
                for k in _alias_variants(zhname):
                    zh.setdefault(k, set()).add(enname)
            if enname:
                for k in _alias_variants(enname):
                    en.setdefault(k, set()).add(enname)
    except Exception:
        pass
    zh_list = sorted(((k, v) for k, v in zh.items() if len(k) >= 2),
                     key=lambda kv: (-len(kv[0]), kv[0]))
    _ALIAS_CACHE = {"zh": zh, "zh_list": zh_list, "en": en}
    return _ALIAS_CACHE


def resolve_alias_titles(stem):
    """把中文（或带汉化后缀的）ROM 名解析成 media_index 里的英文正式名集合。"""
    A = _aliases()
    titles = set()
    keys = _alias_variants(stem)
    for k in list(keys):
        for v in A["zh"].get(k, ()): 
            titles.add(v)
        for v in A["en"].get(k, ()):
            titles.add(v)
    if titles:
        return titles
    # 去掉汉化/版本后缀后仍匹配不到：尝试在已知中文别名里找最长的包含项
    raw = unicodedata.normalize("NFKC", strip_brackets(stem or "")).lower()
    nk = _clean_suffix(re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", _simp(raw)))
    if not nk:
        return titles
    best_len = 0
    hits = []
    for k, ens in A["zh_list"]:
        if len(k) > len(nk) or k not in nk:
            continue
        if len(k) > best_len:
            best_len = len(k)
            hits = [ens]
        elif len(k) == best_len:
            hits.append(ens)
    for ens in hits[:12]:
        titles.update(ens)
    return titles


# ---------- 匹配 ----------
def _region_score(entry_regions, rom_regions, strict=True):
    if rom_regions:
        if not entry_regions:
            return 0 if not strict else None
        if not (entry_regions & rom_regions):
            return None
        if strict and (entry_regions & rom_regions) != rom_regions:
            return 2
        return 6 if entry_regions == rom_regions else 3
    for key, bonus in (("USA", 5), ("World", 4), ("Europe", 3), ("Asia", 2), ("Japan", 1)):
        if key in entry_regions:
            return bonus
    return 0


def _find_native(game, entries):
    """模拟 BananaDS 0012 补丁后的 find_cht：返回命中的条目或 None。"""
    want = plain_ascii(game)
    wanted = parse_regions(game)
    best = None
    best_rank = 99
    for e in entries:
        base = e["stem"]
        rank = 99
        if base == game:
            rank = 0
        elif want and e["ascii_plain"] == want:
            if wanted:
                have = e["regions"]
                if (have & wanted) != wanted:
                    continue
                rank = 1 if have == wanted else 2
            else:
                rank = 1 if "(USA" in base else 2 if "(Europe" in base else 3
        if rank < best_rank or (rank == best_rank and best is not None and e["file"] < best["file"]):
            best = e
            best_rank = rank
    return best if best_rank < 99 else None


def match_cheat(stem, idx, rom_regions=None):
    """为 ROM 匹配金手指，返回最佳候选与候选列表。"""
    cache = idx["match_cache"]
    ck = (stem, tuple(sorted(rom_regions or ())))
    if ck in cache:
        return cache[ck]
    if rom_regions is None:
        rom_regions = rom_region_hints(stem)
    cands = {}

    def add(entry, score, method, detail=""):
        if entry["file"].startswith("_"):
            return
        strict = method in ("exact", "plain", "alias")
        rs = _region_score(entry["regions"], rom_regions, strict=strict)
        if rs is None:
            # 别名/中文 ROM 名可能带 (汉化) 等非地区信息：严格地区不兼容时允许降权保留
            if method == "alias" or method == "exact":
                rs = -8
            else:
                return
        # 改版/试玩/带子标签的 .cht 降权（完全同名时不降权：ROM 本身就是那个改版）
        pen = 0.0 if method == "exact" else entry.get("penalty", 0.0)
        total = float(score + rs - pen)
        cur = cands.get(entry["file"])
        if cur is None or total > cur["score"]:
            cands[entry["file"]] = {
                "cheat": entry["file"],
                "method": method,
                "score": round(total, 1),
                "detail": detail,
                "regions": sorted(entry["regions"]),
                "source": entry["source"],
                "entry": entry,
            }

    # 1) 完全同名
    e = idx["by_stem"].get(stem.lower())
    if e:
        add(e, 100, "exact")

    # 2) BananaDS 风格：去标签 + 去地区后同名
    raw = strip_brackets(stem)
    pkeys = []
    for txt in (stem, raw):
        pk = plain_key(txt)
        if pk and pk not in pkeys:
            pkeys.append(pk)
    for pk in pkeys:
        for e in idx["by_plain"].get(pk, ()):
            add(e, 90, "plain")
    for tv in title_variants(stem):
        for e in idx["by_title"].get(tv, ()):
            add(e, 88, "plain")

    # 3) 中文名 → media_index 英文别名 → 匹配
    aliases = resolve_alias_titles(stem)
    for en in aliases:
        pk = plain_key(en)
        if pk:
            for e in idx["by_plain"].get(pk, ()):
                add(e, 87, "alias", "别名：" + en)
        for tv in title_variants(en):
            for e in idx["by_title"].get(tv, ()):
                add(e, 86, "alias", "别名：" + en)

    # 4) 模糊匹配（仅在前面没有可靠命中时做，控制开销）
    best_score = max((c["score"] for c in cands.values()), default=-1)
    if best_score < 86:
        qkeys = set()
        for txt in (raw, stem):
            qkeys.update(title_variants(txt))
        for en in aliases:
            qkeys.update(title_variants(en))
        pool = idx["clean"]
        for q in qkeys:
            if len(q) < 3:
                continue
            for e in pool:
                et = e["title"]
                if not et:
                    continue
                if abs(len(et) - len(q)) > max(6, int(len(q) * 0.4)):
                    continue
                if not (et[:1] == q[:1] or (len(et) >= 3 and et[:3] in q) or (len(q) >= 3 and q[:3] in et)):
                    continue
                short, lng = (q, et) if len(q) <= len(et) else (et, q)
                if len(short) >= 6 and short in lng:
                    ratio = len(short) / float(len(lng))
                    add(e, 72 + 18 * ratio, "fuzzy", "包含 %d%%" % int(ratio * 100))
                else:
                    r = difflib.SequenceMatcher(None, q, et).ratio()
                    if r >= 0.88:
                        add(e, 68 + (r - 0.88) / 0.12 * 22, "fuzzy", "相似 %d%%" % int(r * 100))

    vals = sorted(cands.values(), key=lambda c: (-c["score"], c["cheat"]))
    # 去掉内部 entry 对象后再缓存
    clean_vals = []
    for c in vals[:12]:
        c2 = {k: v for k, v in c.items() if k != "entry"}
        c2["auto"] = bool(
            c2["method"] in ("exact", "plain", "alias")
            or (c2["method"] == "fuzzy" and c2["score"] >= 84
                and (len(vals) == 1 or c["score"] - vals[1]["score"] >= 1.5))
        )
        clean_vals.append(c2)
    if not clean_vals:
        res = {"cheat": "", "method": "", "score": 0, "auto": False,
               "detail": "", "regions": [], "source": "", "candidates": []}
    else:
        best = clean_vals[0]
        if best["method"] == "fuzzy" and len(vals) > 1 and (vals[0]["score"] - vals[1]["score"]) < 1.5:
            best["auto"] = False
        res = {
            "cheat": best["cheat"],
            "method": best["method"],
            "score": best["score"],
            "auto": best["auto"],
            "detail": best.get("detail", ""),
            "regions": best["regions"],
            "source": best["source"],
            "candidates": clean_vals,
        }
    cache[ck] = res
    return res


# ---------- 金手指内容读取 / 下载 ----------
_COUNT_CACHE = {}


def _valid_cht(data):
    if not data or len(data) > MAX_DOWNLOAD:
        return False
    head = data[:4096].lower()
    if b"<html" in head or b"<!doctype" in head or b"404 not found" in head:
        return False
    return re.search(rb"cheat\s*\d+\s*_", data) is not None


def _count_codes(data):
    text = data.decode("utf-8", "ignore")
    n = len(re.findall(r"(?m)^\s*cheat\d+_code\s*=", text))
    if not n:
        m = re.search(r"(?m)^\s*cheats\s*=\s*(\d+)", text)
        if m:
            try:
                n = int(m.group(1))
            except ValueError:
                n = 0
    return n


def _local_cheat_path(filename, card_dir, system_dir):
    for d, src in ((card_dir, "card"), (system_dir, "system")):
        p = os.path.join(d, filename)
        if os.path.isfile(p):
            return p, src
    return None, None


def read_cheat_bytes(filename, card_dir, system_dir, allow_download=True):
    """读取指定 .cht 的内容，返回 (bytes, source)。本地没有时按 BananaLinux 固定提交在线下载。"""
    p, src = _local_cheat_path(filename, card_dir, system_dir)
    if p:
        try:
            if os.path.getsize(p) > MAX_LOCAL_READ:
                raise RuntimeError("文件太大")
            with open(p, "rb") as f:
                data = f.read()
            return data, src
        except OSError as e:
            raise RuntimeError("读取本地金手指失败：%s" % e)
    if not allow_download:
        raise RuntimeError("本地没有该金手指文件")
    return download_cheat(filename)


def cheat_code_count(filename, card_dir, system_dir):
    p, _src = _local_cheat_path(filename, card_dir, system_dir)
    if not p:
        return None
    try:
        st = os.stat(p)
        key = (p, getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)), st.st_size)
    except OSError:
        return None
    hit = _COUNT_CACHE.get(key)
    if hit is not None:
        return hit
    try:
        if st.st_size > MAX_LOCAL_READ:
            n = 0
        else:
            # 只需读文件头：先看开头的 cheats = N，没有再在最多 64 KB 里数 cheatN_code
            with open(p, "rb") as f:
                head = f.read(65536)
            m = re.search(rb"(?m)^\s*cheats\s*=\s*(\d+)", head)
            if m:
                n = int(m.group(1))
            elif st.st_size <= 65536:
                n = _count_codes(head)
            else:
                n = len(re.findall(rb"(?m)^\s*cheat\d+_code\s*=", head))
    except OSError:
        return None
    if len(_COUNT_CACHE) > 8192:
        _COUNT_CACHE.clear()
    _COUNT_CACHE[key] = n
    return n


def _download_urls(filename):
    safe = urllib.parse.quote(filename, safe="")
    urls = [pre + RAW_BASE + safe for pre in MIRROR_PREFIXES]
    urls.append(JSDELIVR_BASE + safe)
    return urls


def download_cheat(filename):
    """从 libretro-database（镜像优先）下载 .cht，返回 (bytes, 使用的地址)。"""
    if not filename or "/" in filename or "\\" in filename or not filename.lower().endswith(".cht"):
        raise RuntimeError("金手指文件名非法")
    errors = []
    for url in _download_urls(filename):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "CananaFileManager/nds-cheat"})
            with urllib.request.urlopen(req, timeout=15) as r:
                if getattr(r, "status", 200) != 200:
                    raise RuntimeError("HTTP %s" % getattr(r, "status", "?"))
                data = r.read(MAX_DOWNLOAD + 1)
            if len(data) > MAX_DOWNLOAD:
                raise RuntimeError("文件超过 %d MB" % (MAX_DOWNLOAD // (1024 * 1024)))
            if not _valid_cht(data):
                raise RuntimeError("返回内容不是 .cht 金手指")
            return data, url
        except Exception as e:
            host = urllib.parse.urlparse(url).netloc or "raw"
            errors.append("%s: %s" % (host, str(e)[:80]))
    raise RuntimeError("下载失败（%s）" % "；".join(errors[:4]))


# ---------- 扫描 ROM ----------
def _is_nds_folder(name):
    low = (name or "").strip().lower()
    if low in ("nds", "nintendo ds", "nintendods", "ds"):
        return True
    if re.match(r"^nds(?:$|[^a-z0-9]|游戏|官方|非官方|汉化|中文|rom|hack|改版|vib|中文版|汉化版)", low):
        return True
    if re.match(r"^nintendo[\s_-]*ds(?:$|[^a-z0-9])", low):
        return True
    return False


def scan_root_roms(root_path, root_key, card_label, max_depth=3):
    out = []
    roms_root = os.path.join(root_path, "roms")
    if not os.path.isdir(roms_root):
        return out
    try:
        tops = sorted(os.listdir(roms_root))
    except OSError:
        return out
    for folder in tops:
        base = os.path.join(roms_root, folder)
        if not os.path.isdir(base) or folder.startswith("."):
            continue
        nds_named = _is_nds_folder(folder)
        # 名字不是 NDS 的目录也看看：直接放在里面的 .nds/.dsi 仍算 NDS ROM
        exts = ROM_EXTS_NDS if nds_named else (".nds", ".dsi")
        try:
            for cur, dirs, files in os.walk(base):
                depth = os.path.relpath(cur, base).count(os.sep)
                if depth >= max_depth:
                    dirs[:] = []
                dirs[:] = [d for d in sorted(dirs)
                           if not d.startswith(".") and d.lower() not in
                           ("media", "imgs", "images", "saves", "states", "cheats", "screenshots", "data")]
                for f in sorted(files):
                    if f.startswith("."):
                        continue
                    low = f.lower()
                    ext = ""
                    for e in exts:
                        if low.endswith(e) and len(low) > len(e):
                            ext = e
                            break
                    if not ext:
                        continue
                    stem = f[:-len(ext)]
                    if not stem:
                        continue
                    fp = os.path.join(cur, f)
                    rel = os.path.relpath(fp, root_path).replace(os.sep, "/")
                    try:
                        size = os.path.getsize(fp)
                    except OSError:
                        size = 0
                    out.append({
                        "root": root_key,
                        "card_label": card_label,
                        "card_path": root_path,
                        "folder": folder,
                        "rel": rel,
                        "path": fp,
                        "name": f,
                        "stem": stem,
                        "ext": ext.lstrip("."),
                        "size": size,
                    })
        except OSError:
            continue
    return out


def _count_file_bytes(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


# ---------- 模拟器 / .mch 配置 ----------
def _read_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _write_text_atomic(path, text):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    os.replace(tmp, path)


def read_per_game_emulators(data_root):
    path = os.path.join(data_root, "banana", "nds-per-game.conf")
    out = {}
    for ln in _read_text(path).splitlines():
        s = ln.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k = k.strip()
        v = v.strip().lower()
        if k and v:
            out[k] = v
    return out


def emulator_status(data_root):
    settings = os.path.join(data_root, "banana", "settings.conf")
    global_emu = ""
    for ln in _read_text(settings).splitlines():
        m = re.match(r"^\s*nds_emulator\s*=\s*([A-Za-z]+)", ln)
        if m:
            global_emu = m.group(1).lower()
            break
    if not global_emu:
        global_emu = "superdrastic"
    per = read_per_game_emulators(data_root)
    return {
        "global": global_emu,
        "default": global_emu,
        "bananads_default": global_emu == "bananads",
        "per_game": per,
        "settings_path": settings,
        "per_game_path": os.path.join(data_root, "banana", "nds-per-game.conf"),
    }


def write_global_emulator(data_root, value):
    value = str(value or "").strip().lower()
    if value not in ("bananads", "superdrastic"):
        raise ValueError("模拟器只能是 bananads 或 superdrastic")
    settings = os.path.join(data_root, "banana", "settings.conf")
    text = _read_text(settings)
    lines = text.splitlines()
    out = []
    done = False
    for ln in lines:
        if re.match(r"^\s*nds_emulator\s*=", ln):
            if not done:
                out.append("nds_emulator = " + value)
                done = True
            continue
        out.append(ln)
    if not done:
        out.append("nds_emulator = " + value)
    _write_text_atomic(settings, "\n".join(out) + "\n")
    return emulator_status(data_root)


def _safe_rom_name(name):
    name = str(name or "").strip()
    if not name or len(name) > 240:
        return ""
    if "/" in name or "\\" in name or "\n" in name or "\r" in name or "\x00" in name:
        return ""
    if name in (".", "..") or name != os.path.basename(name):
        return ""
    return name


def write_rom_emulator(data_root, rom_name, value):
    rom_name = _safe_rom_name(rom_name)
    if not rom_name:
        raise ValueError("ROM 文件名非法")
    value = str(value or "").strip().lower()
    if value not in ("bananads", "superdrastic", "remove"):
        raise ValueError("值只能是 bananads / superdrastic / remove")
    path = os.path.join(data_root, "banana", "nds-per-game.conf")
    lines = _read_text(path).splitlines()
    out = []
    removed = False
    for ln in lines:
        s = ln.strip()
        m = re.match(r"^(.*?)\s*=\s*([a-z]+)\s*$", s)
        if m and m.group(1).strip() == rom_name and not s.startswith("#"):
            if value != "remove":
                out.append("%s = %s" % (rom_name, value))
            else:
                removed = True
            continue
        out.append(ln)
    if value != "remove":
        if not any(re.match(r"^%s\s*=\s*%s\s*$" % (re.escape(rom_name), value), x) for x in out):
            out.append("%s = %s" % (rom_name, value))
    _write_text_atomic(path, ("\n".join(out) + "\n") if out else "")
    return emulator_status(data_root)


# ---------- 本地 usrcheat.dat（R4 CheatCode）数据库：解析 / 匹配 / 转 .cht ----------
# 格式：0x100 字节文件头（"R4 CheatCode"），随后每 16 字节一条游戏记录：
#   char code[4] + u32 crc + u32 数据偏移 + u32 0
# 游戏数据：标题 C 字符串（4 字节对齐）→ u32 条目数 → 32 字节头 → 条目序列：
#   u32 长度或标志（>=0x10000000 为文件夹/分组，低 16 位为子条目数）
#   C 字符串描述 → C 字符串备注（可为空）→ 4 字节对齐
#   普通条目再接：u32 代码字数 → N 个 u32 Action Replay 代码字
USRCHEAT_MAGIC = b"R4 CheatCode"
_USR_CACHE = {"key": None, "db": None}
_ROM_CODE_CACHE = {}

_USR_REGION_CH = {
    "美": "USA", "中": "China", "简": "China", "繁": "Taiwan", "日": "Japan",
    "欧": "Europe", "韩": "Korea", "台": "Taiwan", "港": "China", "汉": "China",
    "英": "USA",
}
_USR_REGION_CODE = {
    "U": "USA", "E": "Europe", "J": "Japan", "K": "Korea", "C": "China",
    "T": "Taiwan", "D": "Germany", "F": "France", "S": "Spain", "I": "Italy",
    "N": "Netherlands", "A": "Australia", "B": "Brazil", "R": "Russia",
}


def _usr_candidates(data_root):
    out = []
    env = os.environ.get("CFM_NDS_USRCHEAT")
    if env:
        out.append(env)
    cdir = os.environ.get("CFM_DIR")
    if cdir:
        out.append(os.path.join(cdir, "usrcheat.dat"))
    if data_root:
        out.append(os.path.join(data_root, "banana", "usrcheat.dat"))
    # 随包附带的本地金手指库（仓库内 CananaFileManager/usrcheat.dat）
    out.append(os.path.join(BASE_DIR, "usrcheat.dat"))
    if data_root:
        out.extend([
            os.path.join(data_root, "drastic", "usrcheat.dat"),
            os.path.join(data_root, "drastic", "cheats", "usrcheat.dat"),
            os.path.join(data_root, "banana", "nds-usrcheat.dat"),
        ])
    seen = set()
    res = []
    for p in out:
        p = os.path.abspath(p)
        if p not in seen:
            seen.add(p)
            res.append(p)
    return res


def find_usrcheat_path(data_root):
    for p in _usr_candidates(data_root):
        try:
            if os.path.isfile(p) and os.path.getsize(p) >= 0x110:
                return p
        except OSError:
            continue
    return ""


def _cn_norm(s):
    s = _simp(unicodedata.normalize("NFKC", s or "").lower())
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", s)


def _usr_core_title(full):
    s = re.sub(r"^\s*\d+\s*[A-Za-z]\s*-\s*", "", full or "").strip()
    s = re.sub(r"【[^】]*】|［[^］]*］|（[^）]*）|\([^)]*\)", "", s).strip()
    return s


def _usr_region(full, code):
    for tag in re.findall(r"【([^】]*)】", full or ""):
        for ch in tag:
            if ch in _USR_REGION_CH:
                return _USR_REGION_CH[ch]
    if code and len(code) >= 4:
        return _USR_REGION_CODE.get(code[-1].upper(), "Unknown")
    return "Unknown"


def _truncate_utf8(s, max_bytes):
    out = []
    n = 0
    for ch in s:
        b = len(ch.encode("utf-8"))
        if n + b > max_bytes:
            break
        out.append(ch)
        n += b
    return "".join(out)


def _usr_cstr(data, pos, maxlen=1024):
    end = data.find(b"\0", pos, pos + maxlen)
    if end < 0:
        end = min(len(data), pos + maxlen)
    return data[pos:end].decode("utf-8", "replace"), end + 1


def _usr_parse_game(db, idx):
    """解析单条游戏记录的全部金手指条目；结果缓存在 db['parsed']。"""
    cached = db["parsed"].get(idx)
    if cached is not None:
        return cached
    rec = db["records"][idx]
    data = db["data"]
    n = len(data)
    try:
        pos = rec["ptr"]
        _title, e = _usr_cstr(data, pos)
        o = (e + 3) & ~3
        if o + 36 > n:
            raise ValueError("short game header")
        count = struct.unpack_from("<I", data, o)[0]
        if count > 60000:
            raise ValueError("bad count")
        pos = o + 36
        cheats = []
        stack = []  # [[剩余子条目数, 文件夹名]]
        for _ in range(count):
            if pos + 4 > n:
                break
            v = struct.unpack_from("<I", data, pos)[0]
            desc, e1 = _usr_cstr(data, pos + 4)
            note, e2 = _usr_cstr(data, e1)
            np = (e2 + 3) & ~3
            if np > n:
                break
            if v >= 0x10000000:
                child_n = v & 0xFFFF
                pos = np
                if stack:
                    stack[-1][0] -= 1
                    while stack and stack[-1][0] <= 0:
                        stack.pop()
                if child_n > 0:
                    stack.append([child_n, desc])
            else:
                if np + 4 > n:
                    break
                cc = struct.unpack_from("<I", data, np)[0]
                if cc > 200000 or np + 4 + cc * 4 > n:
                    raise ValueError("bad code count")
                words = list(struct.unpack_from("<%dI" % cc, data, np + 4)) if cc else []
                pos = np + 4 + cc * 4
                cheats.append({
                    "desc": desc,
                    "note": note,
                    "words": words,
                    "folders": [x[1] for x in stack if x[1]],
                })
                if stack:
                    stack[-1][0] -= 1
                    while stack and stack[-1][0] <= 0:
                        stack.pop()
    except Exception:
        cheats = []
    game = {"idx": idx, "title": rec["title"], "core": rec["core"],
            "region": rec["region"], "cheats": cheats}
    db["parsed"][idx] = game
    # 批量转换 700+ 游戏时限制缓存，避免大量条目对象占满掌机内存
    if len(db["parsed"]) > 128:
        try:
            db["parsed"].pop(next(iter(db["parsed"])))
        except Exception:
            pass
    return game


def _usr_valid_cheats(game):
    out = []
    for e in game.get("cheats") or []:
        w = e.get("words") or []
        if len(w) >= 2 and len(w) % 2 == 0:
            out.append(e)
    return out


def usrcheat_to_cht(game):
    """把 usrcheat 游戏条目转成 BananaDS / RetroArch 的 .cht 文本字节。"""
    valid = _usr_valid_cheats(game)
    if not valid:
        return b""
    lines = ["cheats = %d" % len(valid), ""]
    for i, e in enumerate(valid):
        desc = (e.get("desc") or "").strip()
        note = (e.get("note") or "").strip()
        folders = [x for x in (e.get("folders") or []) if x]
        d = desc
        if note:
            d = (d + " " + note).strip() if d else note
        if folders:
            d = " / ".join(folders) + (": " + d if d else "")
        d = re.sub(r"[\r\n\t]+", " ", d).replace('"', "'").strip()
        d = _truncate_utf8(d or ("Code %d" % (i + 1)), 110)
        w = e["words"]
        code = "+".join("%08X+%08X" % (w[j], w[j + 1]) for j in range(0, len(w), 2))
        lines.append('cheat%d_desc = "%s"' % (i, d))
        lines.append('cheat%d_code = "%s"' % (i, code))
        lines.append('cheat%d_enable = false' % i)
        lines.append("")
    return ("\n".join(lines) + "\n").encode("utf-8")


def load_usrcheat(data_root=None):
    path = find_usrcheat_path(data_root)
    if not path:
        return None
    try:
        st = os.stat(path)
        key = (path, getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)), st.st_size)
    except OSError:
        return None
    if _USR_CACHE["key"] == key and _USR_CACHE["db"] is not None:
        return _USR_CACHE["db"]
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    if not data.startswith(USRCHEAT_MAGIC):
        return None
    records = []
    off = 0x100
    n = len(data)
    while off + 16 <= n and len(records) < 20000:
        cb = data[off:off + 4]
        if not all(32 <= c < 127 for c in cb):
            break
        crc, ptr, _zero = struct.unpack_from("<III", data, off + 4)
        if ptr < 0x100 or ptr + 4 > n:
            break
        try:
            title, _ = _usr_cstr(data, ptr, 400)
        except Exception:
            break
        code = cb.decode("latin1")
        core = _usr_core_title(title)
        records.append({
            "idx": len(records), "code": code, "crc": crc, "ptr": ptr,
            "title": title, "core": core, "core_norm": _cn_norm(core),
            "title_norm": _cn_norm(title), "region": _usr_region(title, code),
        })
        off += 16
    if not records:
        return None
    by_code = {}
    by_core = {}
    core_list = []
    for r in records:
        by_code.setdefault(r["code"], []).append(r["idx"])
        cn = r["core_norm"]
        if cn:
            by_core.setdefault(cn, []).append(r["idx"])
            if len(cn) >= 2:
                core_list.append((cn, r["idx"]))
    db = {
        "key": key, "path": path, "size": st.st_size,
        "mtime": getattr(st, "st_mtime", 0),
        "data": data, "records": records, "by_code": by_code,
        "by_core": by_core, "core_list": core_list,
        "parsed": {}, "conv": {}, "match_cache": {},
    }
    _USR_CACHE["key"] = key
    _USR_CACHE["db"] = db
    return db


def usrcheat_meta(data_root):
    db = load_usrcheat(data_root)
    hint = os.path.join(data_root or DEFAULT_DATA_ROOT, "banana", "usrcheat.dat")
    if not db:
        return {"found": False, "path": "", "games": 0, "size": 0,
                "hint": hint, "candidates": _usr_candidates(data_root)}
    return {"found": True, "path": db["path"], "games": len(db["records"]),
            "codes": len(db["by_code"]), "size": db["size"],
            "mtime": db["mtime"], "hint": hint}


def import_usrcheat_stream(rfile, length, roots=None, data_root=None):
    """把网页端上传的 usrcheat.dat 流式写入 <data_root>/banana/usrcheat.dat。

    先落到同目录临时文件并校验 R4 CheatCode 文件头，解析成功后才原子替换；
    旧库会保留为 usrcheat.dat.bak，解析失败时自动回滚，不影响原有金手指库。
    """
    data_root = _data_root(roots, data_root)
    try:
        length = int(length or 0)
    except (TypeError, ValueError):
        length = 0
    if length <= 0:
        return {"ok": False, "error": "没有收到文件内容"}
    if length > MAX_USRCHEAT_UPLOAD:
        return {"ok": False, "error": "文件太大（上限 %d MB）" % (MAX_USRCHEAT_UPLOAD >> 20)}
    dst_dir = os.path.join(data_root, "banana")
    try:
        os.makedirs(dst_dir, exist_ok=True)
    except OSError as e:
        return {"ok": False, "error": "无法创建目标目录：%s" % e}
    dst = os.path.join(dst_dir, "usrcheat.dat")
    backup = dst + ".bak"
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(dir=dst_dir, prefix=".usrcheat-import-", suffix=".tmp")
        head = b""
        got = 0
        with os.fdopen(fd, "wb") as f:
            while got < length:
                b = rfile.read(min(256 * 1024, length - got))
                if not b:
                    break
                if len(head) < len(USRCHEAT_MAGIC):
                    head += b[:len(USRCHEAT_MAGIC) - len(head)]
                f.write(b)
                got += len(b)
            try:
                f.flush()
                os.fsync(f.fileno())
            except OSError:
                pass
        if got < length:
            return {"ok": False, "error": "上传中断，请重试"}
        if got < 0x110 or not head.startswith(USRCHEAT_MAGIC):
            return {"ok": False, "error": "不是有效的 usrcheat.dat（缺少 R4 CheatCode 文件头）"}
        had_old = os.path.isfile(dst)
        backup_ok = False
        if had_old:
            try:
                shutil.copyfile(dst, backup)
                backup_ok = True
            except OSError:
                backup_ok = False
        try:
            os.replace(tmp, dst)
            tmp = None
        except OSError as e:
            return {"ok": False, "error": "写入失败：%s" % e}
        _USR_CACHE["key"] = None
        _USR_CACHE["db"] = None
        db = load_usrcheat(data_root)
        if not db:
            # 解析失败：回滚旧库（没有旧库就删除半成品，避免留下坏文件）
            try:
                if had_old and backup_ok and os.path.isfile(backup):
                    shutil.copyfile(backup, dst)
                elif not had_old:
                    os.remove(dst)
            except OSError:
                pass
            _USR_CACHE["key"] = None
            _USR_CACHE["db"] = None
            return {"ok": False, "error": "usrcheat.dat 里没有可识别的游戏金手指条目"}
        meta = usrcheat_meta(data_root)
        return {
            "ok": True,
            "path": dst,
            "games": len(db["records"]),
            "codes": len(db["by_code"]),
            "size": meta.get("size", got),
            "mtime": meta.get("mtime", 0),
            "backup": backup if backup_ok else "",
        }
    except OSError as e:
        return {"ok": False, "error": "导入失败：%s" % e}
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass


def read_rom_game_code(rom):
    """读 NDS ROM 头部 0x0C..0x0F 的 4 位游戏编号（zip 读包内第一个 .nds/.dsi）。"""
    path = rom.get("path") or ""
    ext = (rom.get("ext") or "").lower()
    try:
        st = os.stat(path)
        key = (path, getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)), st.st_size)
    except OSError:
        return ""
    hit = _ROM_CODE_CACHE.get(key)
    if hit is not None:
        return hit
    code = ""
    try:
        head = b""
        if ext in ("nds", "dsi"):
            with open(path, "rb") as f:
                head = f.read(0x10)
        elif ext == "zip":
            import zipfile as _zf
            with _zf.ZipFile(path) as z:
                for name in z.namelist():
                    if name.lower().endswith((".nds", ".dsi")):
                        with z.open(name) as f:
                            head = f.read(0x10)
                        break
        if len(head) >= 16:
            raw = head[12:16].decode("latin1")
            if re.fullmatch(r"[A-Za-z0-9]{4}", raw or ""):
                code = raw.upper()
    except Exception:
        code = ""
    if len(_ROM_CODE_CACHE) > 4096:
        _ROM_CODE_CACHE.clear()
    _ROM_CODE_CACHE[key] = code
    return code


def _usr_title_sim(rom_stem, rec_core):
    raw = strip_brackets(rom_stem or "")
    raw = re.sub(r"^[A-Za-z]{1,2}\s+", "", raw).strip()
    a = _cn_norm(raw)
    b = _cn_norm(rec_core)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ratio = difflib.SequenceMatcher(None, a, b).ratio()
    if len(a) >= 4 and len(b) >= 4:
        if a in b:
            ratio = max(ratio, 0.80 * len(a) / float(len(b)) + 0.12)
        elif b in a:
            ratio = max(ratio, 0.80 * len(b) / float(len(a)) + 0.12)
    return ratio


def _rom_usr_region_score(rom_stem, rec_region):
    if not rec_region or rec_region == "Unknown":
        return 0.0
    s = rom_stem or ""
    regs = rom_region_hints(s)
    cn = bool(re.search(
        r"汉化|中文|简中|繁中|简体|繁体|官译|配音|汉化组|巴士|兔友|ACG|扑家|猫星|"
        r"测试版|修正版|\(简\)|（简）|\[简\]|\(繁\)|（繁）|\[繁\]|汉\]|简\]|繁\]", s, re.I))
    jp = bool(re.search(r"\(日\)|（日）|\[日\]|\(JP\)|（JP）|\[JP\]|日版|日文|Japan", s, re.I))
    en = bool(re.search(r"\(英\)|（英）|\[英\]|\(US|（US|\(USA|（USA|英文|Europe|USA", s, re.I))
    if cn:
        if rec_region in ("China", "Taiwan"):
            return 9.0
        return -3.0
    if regs and rec_region in regs:
        return 8.0
    if jp:
        return 6.0 if rec_region == "Japan" else -2.0
    if en:
        return 5.0 if rec_region in ("USA", "Europe") else -2.0
    if rec_region in ("China", "Taiwan"):
        return 6.0
    if rec_region == "USA":
        return 1.0
    return 0.0


def _usr_title_candidates(db, rom_stem):
    """无游戏编号命中时，按标题在本地库里找候选。"""
    keys = set()
    raw_variants = [rom_stem, strip_brackets(rom_stem or ""),
                    re.sub(r"^[A-Za-z]{1,2}\s+", "", strip_brackets(rom_stem or ""))]
    for txt in raw_variants:
        k = _cn_norm(txt)
        if k:
            keys.add(k)
            k2 = _clean_suffix(k)
            if k2:
                keys.add(k2)
    results = {}
    for k in keys:
        for idx in db["by_core"].get(k, ()):
            results[idx] = 1.0
    if not results:
        for k in keys:
            if len(k) < 3:
                continue
            for cn, idx in db["core_list"]:
                if len(cn) < 3:
                    continue
                if cn in k:
                    sc = 0.78 + 0.18 * len(cn) / float(len(k))
                elif k in cn:
                    sc = 0.78 + 0.18 * len(k) / float(len(cn))
                else:
                    continue
                if sc > results.get(idx, 0):
                    results[idx] = sc
    if not results:
        for k in keys:
            if len(k) < 4:
                continue
            for cn, idx in db["core_list"]:
                if abs(len(cn) - len(k)) > max(4, int(len(k) * 0.4)):
                    continue
                if not (cn[:1] == k[:1] or cn[:2] == k[:2] or cn[-2:] == k[-2:]):
                    continue
                r = difflib.SequenceMatcher(None, k, cn).ratio()
                if r >= 0.75 and r > results.get(idx, 0):
                    results[idx] = r
    return sorted(((sc, idx) for idx, sc in results.items()), key=lambda x: (-x[0], x[1]))[:8]


def match_usrcheat(rom_stem, rom_code, db):
    """按 ROM 游戏编号 + 标题/地区在 usrcheat.dat 里匹配，返回候选列表。"""
    if not db:
        return None
    key = (rom_stem, rom_code or "")
    cache = db["match_cache"]
    if key in cache:
        return cache[key]
    scored = []
    code = (rom_code or "").upper()
    if code and code in db["by_code"]:
        for idx in db["by_code"][code]:
            rec = db["records"][idx]
            sim = _usr_title_sim(rom_stem, rec["core"])
            rs = _rom_usr_region_score(rom_stem, rec["region"])
            scored.append((70.0 + sim * 24.0 + rs, idx, "usrcheat", True, "游戏编号 " + code))
        scored.sort(key=lambda x: (-x[0], x[1]))
    else:
        for sim, idx in _usr_title_candidates(db, rom_stem):
            rec = db["records"][idx]
            rs = _rom_usr_region_score(rom_stem, rec["region"])
            scored.append((52.0 + sim * 28.0 + rs, idx, "usrcheat-title", sim >= 0.90, "本地库标题匹配"))
        scored.sort(key=lambda x: (-x[0], x[1]))
    out = []
    for score, idx, method, auto, detail in scored:
        if len(out) >= 8:
            break
        # 扫描阶段不解析整份条目（批量解析 700+ 游戏太慢）；真正安装/看候选时再解析
        rec = db["records"][idx]
        out.append({
            "cheat": "usrcheat:%d" % idx,
            "label": rec["title"],
            "method": method,
            "score": round(min(score, 100.0), 1),
            "auto": bool(auto),
            "detail": detail,
            "regions": [rec["region"]] if rec["region"] != "Unknown" else [],
            "source": "usrcheat",
            "code_count": None,
        })
    res = {"cheat": out[0]["cheat"] if out else "",
           "method": out[0]["method"] if out else "",
           "score": out[0]["score"] if out else 0,
           "auto": out[0]["auto"] if out else False,
           "detail": out[0]["detail"] if out else "",
           "regions": out[0]["regions"] if out else [],
           "source": "usrcheat" if out else "",
           "label": out[0]["label"] if out else "",
           "code_count": out[0]["code_count"] if out else 0,
           "candidates": out}
    cache[key] = res
    return res


def read_usrcheat_cht_file(db, cheat_id):
    if not db:
        raise RuntimeError("未找到本地 usrcheat.dat（请放到 /data/banana/usrcheat.dat）")
    if not str(cheat_id).startswith("usrcheat:"):
        raise RuntimeError("uscheat 标识非法")
    try:
        idx = int(str(cheat_id).split(":", 1)[1])
    except (TypeError, ValueError):
        raise RuntimeError("uscheat 标识非法")
    if idx < 0 or idx >= len(db["records"]):
        raise RuntimeError("本地库条目序号超出范围")
    if idx in db["conv"]:
        return db["conv"][idx], "usrcheat"
    game = _usr_parse_game(db, idx)
    data = usrcheat_to_cht(game)
    if not data:
        raise RuntimeError("本地库该游戏没有可用金手指代码")
    db["conv"][idx] = data
    if len(db["conv"]) > 64:
        try:
            db["conv"].pop(next(iter(db["conv"])))
        except Exception:
            pass
    return data, "usrcheat"


def search_usrcheat(data_root, query, limit=80):
    db = load_usrcheat(data_root)
    if not db:
        hint = os.path.join(data_root or DEFAULT_DATA_ROOT, "banana", "usrcheat.dat")
        return {"ok": False, "error": "未找到本地 usrcheat.dat（请放到 %s）" % hint}
    qn = _cn_norm(query)
    if not qn:
        return {"ok": True, "query": query, "total": 0, "results": []}
    hits = []
    for rec in db["records"]:
        cn = rec["core_norm"]
        tn = rec["title_norm"]
        if not cn and not tn:
            continue
        if cn == qn:
            sc = 100
        elif cn.startswith(qn):
            sc = 85
        elif qn in cn or qn in tn:
            sc = 70
        else:
            continue
        hits.append((sc, rec["idx"]))
    hits.sort(key=lambda x: (-x[0], x[1]))
    results = []
    for sc, idx in hits[:max(1, min(limit, 80))]:
        rec = db["records"][idx]
        # 搜索本身不解析整份条目（大游戏条目在掌机上解析较慢），点「转换并写入」时再解析
        results.append({
            "id": "usrcheat:%d" % idx, "code": rec["code"],
            "title": rec["title"], "core": rec["core"],
            "region": rec["region"], "score": sc,
            "cheat_count": None, "sample": [],
        })
    return {"ok": True, "query": query, "total": len(hits), "results": results,
            "db": usrcheat_meta(data_root)}


# ---------- 扫描 / 计划 ----------
def scan_payload(data_root=None, roots=None):
    data_root, cheat_dir, mch_dir, system_dir = _paths(data_root, roots)
    try:
        os.makedirs(cheat_dir, exist_ok=True)
    except OSError:
        pass
    idx = _build_index(cheat_dir, system_dir)
    usr_db = load_usrcheat(data_root)
    emu = emulator_status(data_root)
    per_lower = {k.lower(): v for k, v in emu["per_game"].items()}

    # 目标目录与 .mch 目录的现有文件（大小写不敏感查找，兼容 exFAT 卡）
    try:
        dest_lower = {n.lower(): n for n in os.listdir(cheat_dir)}
    except OSError:
        dest_lower = {}
    try:
        mch_lower = {n.lower(): n for n in os.listdir(mch_dir)}
    except OSError:
        mch_lower = {}

    roms = []
    cards = []
    for r in _norm_roots(roots):
        exists = bool(r["path"]) and os.path.isdir(r["path"])
        card_roms = scan_root_roms(r["path"], r["key"], r["label"]) if exists else []
        cards.append({"key": r["key"], "label": r["label"], "path": r["path"],
                      "exists": exists, "rom_count": len(card_roms)})
        roms.extend(card_roms)

    items = []
    counts = {"total": 0, "matched": 0, "installed": 0, "installable": 0,
              "needs_confirm": 0, "nomatch": 0, "mch_conflict": 0,
              "emulator_warning": 0, "auto_ready": 0}
    for rom in roms:
        stem = rom["stem"]
        regions = rom_region_hints(stem)
        lib_m = match_cheat(stem, idx, regions)
        rom_code = read_rom_game_code(rom)
        usr_m = match_usrcheat(stem, rom_code, usr_db) if usr_db else None
        usr_top = (usr_m.get("candidates") or [None])[0] if usr_m else None
        chosen = None
        # 本地 usrcheat.dat 优先（自动置信的本地匹配优先于 libretro；未匹配到本地时再用 libretro/网络）
        if usr_top and usr_top.get("auto"):
            chosen = usr_top
        elif lib_m.get("cheat") and lib_m.get("auto"):
            chosen = {
                "cheat": lib_m["cheat"], "method": lib_m["method"],
                "score": lib_m["score"], "auto": lib_m["auto"],
                "detail": lib_m.get("detail", ""), "regions": lib_m.get("regions", []),
                "source": lib_m.get("source", ""),
                "code_count": cheat_code_count(lib_m["cheat"], cheat_dir, system_dir),
            }
        elif usr_top:
            chosen = usr_top
        elif lib_m.get("cheat"):
            chosen = {
                "cheat": lib_m["cheat"], "method": lib_m["method"],
                "score": lib_m["score"], "auto": lib_m["auto"],
                "detail": lib_m.get("detail", ""), "regions": lib_m.get("regions", []),
                "source": lib_m.get("source", ""),
                "code_count": cheat_code_count(lib_m["cheat"], cheat_dir, system_dir),
            }
        dest_name = stem + ".cht"
        installed = dest_name.lower() in dest_lower
        mch_name = (stem + ".mch").lower()
        mch_exists = mch_name in mch_lower
        mch_actual = mch_lower.get(mch_name, stem + ".mch")
        # 有效模拟器：单游戏配置优先；.dsi / .cia 会被 run-nds 强制 BananaDS
        override = per_lower.get(rom["name"].lower())
        if rom["ext"] in ("dsi", "cia"):
            effective = "bananads"
            forced = True
        else:
            effective = override or emu["global"]
            forced = False
        is_bananads = effective == "bananads"
        native = _find_native(stem, idx["card_entries"]) or _find_native(stem, idx["sys_entries"])
        match_info = None
        if chosen:
            match_info = {
                "cheat": chosen["cheat"],
                "method": chosen["method"],
                "score": chosen["score"],
                "auto": chosen["auto"],
                "detail": chosen.get("detail", ""),
                "regions": chosen.get("regions", []),
                "source": chosen.get("source", ""),
                "code_count": chosen.get("code_count"),
            }
            if chosen.get("label"):
                match_info["label"] = chosen["label"]
        warnings = []
        if mch_exists:
            warnings.append("mch")
        if not is_bananads:
            warnings.append("emulator")
        if chosen and not chosen["auto"]:
            warnings.append("low_confidence")
        it = {
            "key": rom["root"] + "|" + rom["rel"],
            "root": rom["root"],
            "card_label": rom["card_label"],
            "folder": rom["folder"],
            "rel": rom["rel"],
            "name": rom["name"],
            "stem": stem,
            "ext": rom["ext"],
            "size": rom["size"],
            "rom_code": rom_code,
            "match": match_info,
            "match_auto": bool(chosen and chosen["auto"]),
            "dest": dest_name,
            "dest_exists": installed,
            "installed": installed,
            "mch_exists": mch_exists,
            "mch_name": mch_actual,
            "native_cheat": bool(native),
            "native_source": ("card" if native and native["source"] == "card"
                              else ("system" if native else "")),
            "emulator": effective,
            "emulator_override": override or "",
            "emulator_forced": forced,
            "is_bananads": is_bananads,
            "warnings": warnings,
        }
        items.append(it)
        counts["total"] += 1
        if match_info:
            counts["matched"] += 1
            if installed:
                counts["installed"] += 1
            elif match_info["auto"]:
                counts["installable"] += 1
                counts["auto_ready"] += 1
            else:
                counts["needs_confirm"] += 1
        else:
            counts["nomatch"] += 1
        if mch_exists:
            counts["mch_conflict"] += 1
        if not is_bananads:
            counts["emulator_warning"] += 1

    return {
        "ok": True,
        "data_root": data_root,
        "cheat_dir": cheat_dir,
        "cheat_dir_rel": CHEAT_SUBDIR,
        "mch_dir": mch_dir,
        "system_dir": system_dir,
        "system_dir_found": os.path.isdir(system_dir),
        "system_files": len(idx["sys_files"]),
        "card_cheat_files": len(idx["card_files"]),
        "index_files": len(idx["bundled"]),
        "libretro_commit": LIBRETRO_COMMIT,
        "usrcheat": usrcheat_meta(data_root),
        "emulator": emu,
        "cards": cards,
        "counts": counts,
        "items": items,
    }


def _resolve_item(data_root, roots, root_key, rel):
    """校验 (root_key, rel) 是扫描范围内的真实 ROM，返回 (rom, root_path)。"""
    rel = str(rel or "").replace("\\", "/").lstrip("/")
    if not rel or ".." in rel.split("/") or not rel.startswith("roms/"):
        return None, None
    for r in _norm_roots(roots):
        if r["key"] != root_key or not r["path"]:
            continue
        root_real = os.path.realpath(r["path"])
        fp = os.path.realpath(os.path.join(root_real, *rel.split("/")))
        if not fp.startswith(root_real + os.sep):
            continue
        if not os.path.isfile(fp):
            continue
        name = os.path.basename(fp)
        low = name.lower()
        exts = ROM_EXTS_NDS if _is_nds_folder(rel.split("/")[1] if len(rel.split("/")) > 1 else "") else (".nds", ".dsi")
        ext = ""
        for e in exts:
            if low.endswith(e) and len(low) > len(e):
                ext = e
                break
        if not ext:
            continue
        stem = name[:-len(ext)]
        return {
            "root": root_key,
            "card_label": r["label"],
            "card_path": root_real,
            "folder": rel.split("/")[1] if "/" in rel else "",
            "rel": rel,
            "path": fp,
            "name": name,
            "stem": stem,
            "ext": ext.lstrip("."),
            "size": _count_file_bytes(fp),
        }, r["path"]
    return None, None


def candidates_payload(data_root=None, roots=None, root_key="card1", rel=""):
    data_root, cheat_dir, _mch_dir, system_dir = _paths(data_root, roots)
    rom, _rp = _resolve_item(data_root, roots, root_key, rel)
    if not rom:
        return {"ok": False, "error": "找不到该 ROM（可能已被移动或删除）"}
    idx = _build_index(cheat_dir, system_dir)
    m = match_cheat(rom["stem"], idx, rom_region_hints(rom["stem"]))
    code = read_rom_game_code(rom)
    usr_db = load_usrcheat(data_root)
    usr_m = match_usrcheat(rom["stem"], code, usr_db) if usr_db else None
    cands = []
    if usr_m:
        for ui, c in enumerate(usr_m.get("candidates") or []):
            c2 = dict(c)
            if ui < 3 and usr_db and str(c2.get("cheat") or "").startswith("usrcheat:"):
                try:
                    uidx = int(c2["cheat"].split(":", 1)[1])
                    game = _usr_parse_game(usr_db, uidx)
                    cnt = len(_usr_valid_cheats(game))
                    c2["code_count"] = cnt
                    if cnt <= 0:
                        continue
                except Exception:
                    pass
            cands.append(c2)
    for c in m.get("candidates") or []:
        cc = cheat_code_count(c["cheat"], cheat_dir, system_dir)
        cands.append({
            "cheat": c["cheat"],
            "label": c["cheat"],
            "method": c["method"],
            "score": c["score"],
            "auto": c["auto"],
            "detail": c["detail"],
            "regions": c["regions"],
            "source": c["source"],
            "code_count": cc,
        })
    cands.sort(key=lambda x: (-float(x.get("score") or 0), str(x.get("cheat") or "")))
    # 去重（同一来源标识只留最高分）
    seen = set()
    uniq = []
    for c in cands:
        k = c.get("cheat")
        if k in seen:
            continue
        seen.add(k)
        uniq.append(c)
    return {"ok": True, "rom": rom["name"], "stem": rom["stem"], "code": code,
            "regions": sorted(rom_region_hints(rom["stem"])),
            "candidates": uniq[:16]}


def local_scan_payload(data_root=None, roots=None):
    """一键本地搜索：自动扫描两张卡 roms 下的 NDS ROM，并逐个匹配本地 usrcheat.dat。"""
    data_root, _cheat_dir, _mch_dir, _system_dir = _paths(data_root, roots)
    usr_db = load_usrcheat(data_root)
    if not usr_db:
        hint = os.path.join(data_root, "banana", "usrcheat.dat")
        return {"ok": False, "error": "未找到本地 usrcheat.dat（请放到 %s）" % hint}
    scan = scan_payload(data_root, roots)
    items = []
    installed = pending = 0
    for it in scan.get("items") or []:
        m = match_usrcheat(it.get("stem") or "", it.get("rom_code") or "", usr_db)
        if not m or not m.get("cheat"):
            continue
        lm = {
            "cheat": m["cheat"],
            "label": m.get("label", ""),
            "method": m["method"],
            "score": m["score"],
            "auto": m["auto"],
            "detail": m.get("detail", ""),
            "regions": m.get("regions", []),
            "source": "usrcheat",
            "code_count": None,
        }
        row = {}
        for k in ("key", "root", "card_label", "folder", "rel", "name", "stem", "ext",
                  "size", "rom_code", "installed", "mch_exists", "mch_name", "emulator",
                  "is_bananads", "warnings"):
            row[k] = it.get(k)
        row["match"] = lm
        row["installed"] = bool(it.get("installed"))
        row["pending"] = not row["installed"]
        if row["installed"]:
            installed += 1
        else:
            pending += 1
        items.append(row)
    items.sort(key=lambda x: (0 if x.get("pending") else 1, str(x.get("name") or "").lower()))
    total_roms = (scan.get("counts") or {}).get("total", 0)
    return {
        "ok": True,
        "data_root": data_root,
        "usrcheat": scan.get("usrcheat") or usrcheat_meta(data_root),
        "counts": {
            "total_roms": total_roms,
            "local_matched": len(items),
            "installed": installed,
            "pending": pending,
            "no_local_match": max(0, total_roms - len(items)),
        },
        "items": items,
    }


def local_auto_request(data_root=None, roots=None, body=None):
    """一键本地搜索并自动转换：扫描 NDS ROM → 匹配本地 usrcheat.dat → 自动写入待安装的 .cht。"""
    body = body if isinstance(body, dict) else {}
    data_root, cheat_dir, mch_dir, system_dir = _paths(data_root, roots)
    usr_db = load_usrcheat(data_root)
    if not usr_db:
        hint = os.path.join(data_root, "banana", "usrcheat.dat")
        return {"ok": False, "error": "未找到本地 usrcheat.dat（请放到 %s）" % hint}
    scan = scan_payload(data_root, roots)
    tasks = []
    confirm_items = []
    local_matched = installed = needs_confirm = 0
    for it in scan.get("items") or []:
        m = match_usrcheat(it.get("stem") or "", it.get("rom_code") or "", usr_db)
        if not m or not m.get("cheat"):
            continue
        local_matched += 1
        if it.get("installed"):
            installed += 1
            continue
        if not m.get("auto"):
            needs_confirm += 1
            confirm_items.append({
                "root": it.get("root"),
                "rel": it.get("rel"),
                "name": it.get("name") or it.get("stem") or "",
                "stem": it.get("stem") or "",
                "match": {
                    "cheat": m["cheat"],
                    "label": m.get("label", ""),
                    "method": m["method"],
                    "score": m.get("score", 0),
                    "auto": m.get("auto", False),
                    "detail": m.get("detail", ""),
                    "regions": m.get("regions", []),
                    "source": m.get("source", "usrcheat"),
                },
            })
            continue
        task = dict(it)
        task["cheat"] = m["cheat"]
        tasks.append(task)
    total_roms = (scan.get("counts") or {}).get("total", 0)
    counts = {
        "total_roms": total_roms,
        "local_matched": local_matched,
        "installed": installed,
        "pending": len(tasks),
        "needs_confirm": needs_confirm,
        "no_local_match": max(0, total_roms - local_matched),
    }
    if not tasks:
        msg = "自动扫描 %d 个 NDS ROM，本地库匹配 %d 个，已写入 %d 个" % (
            total_roms, local_matched, installed)
        if needs_confirm:
            msg += "，%d 个需人工确认" % needs_confirm
        return {"ok": True, "job": "", "total": 0, "counts": counts,
                "confirm_items": confirm_items, "message": msg}
    opts = {
        "fix_mch": bool(body.get("fix_mch", True)),
        "ensure_bananads": bool(body.get("ensure_bananads", True)),
        "overwrite": bool(body.get("overwrite", True)),
        "mch_only": False,
    }
    jid, _rec = _new_job_record(len(tasks), opts)
    th = threading.Thread(
        target=_job_worker,
        args=(jid, tasks, data_root, cheat_dir, mch_dir, system_dir, opts, usr_db),
        name="cfm-ndscheat-local-" + jid, daemon=True)
    th.start()
    return {"ok": True, "job": jid, "total": len(tasks), "counts": counts,
            "confirm_items": confirm_items}


# ---------- 应用任务（后台线程） ----------
JOB_LOCK = threading.Lock()
JOBS = {}
JOB_ORDER = []
JOB_CANCELLED = {}
JOB_KEEP = 8


def _path_exists_ci(dir_path, filename):
    p = os.path.join(dir_path, filename)
    if os.path.exists(p):
        return p
    low = filename.lower()
    try:
        for n in os.listdir(dir_path):
            if n.lower() == low:
                return os.path.join(dir_path, n)
    except OSError:
        pass
    return ""


def _backup_rename(path):
    """把文件改名成不冲突的 .bak 备份，返回备份路径；失败抛异常。"""
    ts = time.strftime("%Y%m%d_%H%M%S")
    base = path + ".bak"
    for cand in (base, base + "." + ts, base + "." + ts + "." + str(int(time.time() * 1000) % 1000)):
        if not os.path.exists(cand):
            os.replace(path, cand)
            return cand
    raise OSError("无法生成备份文件名")


def _write_atomic(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    os.replace(tmp, path)


def _apply_one(task, data_root, cheat_dir, mch_dir, system_dir, opts, usr_db=None):
    rom_stem = task["stem"]
    rom_name = task["name"]
    cheat_file = task.get("cheat") or ""
    res = {
        "key": task["key"], "root": task["root"], "rel": task["rel"],
        "name": rom_name, "cheat": cheat_file, "dest": "",
        "written": False, "skipped": False, "mch_fixed": False, "mch_backup": "",
        "emulator_set": False, "error": "",
    }
    # .mch 冲突：BananaDS 优先读 <game>.mch，只要它存在 .cht 就不会被读取
    mch_path = _path_exists_ci(mch_dir, rom_stem + ".mch")
    if opts.get("mch_only"):
        if not mch_path:
            res["skipped"] = True
            res["error"] = "没有 .mch 冲突"
            return res
        if opts.get("fix_mch", True):
            res["mch_backup"] = _backup_rename(mch_path)
            res["mch_fixed"] = True
        return res

    dest_path = os.path.join(cheat_dir, rom_stem + ".cht")
    res["dest"] = dest_path
    if not cheat_file:
        res["error"] = "没有匹配的金手指"
        return res
    try:
        if cheat_file.startswith("usrcheat:"):
            try:
                data, src = read_usrcheat_cht_file(usr_db, cheat_file)
            except Exception:
                # 该条目可能损坏/无有效代码（如 AKWJ 的首条记录）：换同一游戏的其它本地库候选
                data = None
                alt = match_usrcheat(rom_stem, task.get("rom_code") or "", usr_db) if usr_db else None
                for cand in (alt or {}).get("candidates") or []:
                    cid = str(cand.get("cheat") or "")
                    if not cid.startswith("usrcheat:") or cid == cheat_file:
                        continue
                    try:
                        data, src = read_usrcheat_cht_file(usr_db, cid)
                        cheat_file = cid
                        res["cheat"] = cid
                        break
                    except Exception:
                        data = None
                if data is None:
                    raise
        else:
            data, src = read_cheat_bytes(cheat_file, cheat_dir, system_dir, allow_download=True)
    except Exception as e:
        res["error"] = str(e)
        return res
    if not _valid_cht(data):
        res["error"] = "金手指文件内容无效：%s" % cheat_file
        return res

    existing = _path_exists_ci(cheat_dir, rom_stem + ".cht")
    if existing:
        try:
            with open(existing, "rb") as f:
                old = f.read()
        except OSError:
            old = None
        if old == data:
            res["skipped"] = True
        elif not opts.get("overwrite", True):
            res["error"] = "目标已存在同名 .cht 且未允许覆盖"
            return res
        else:
            try:
                res["dest_backup"] = _backup_rename(existing)
            except OSError as e:
                res["error"] = "备份旧 .cht 失败：%s" % e
                return res
            _write_atomic(dest_path, data)
            res["written"] = True
    else:
        _write_atomic(dest_path, data)
        res["written"] = True

    # .mch 仍会压住新的 .cht
    mch_path = _path_exists_ci(mch_dir, rom_stem + ".mch")
    if mch_path and opts.get("fix_mch", True):
        res["mch_backup"] = _backup_rename(mch_path)
        res["mch_fixed"] = True

    # 模拟器：默认 SuperDrastic（DraStic）不读 .cht；为这个游戏写入 BananaDS 单游戏设置
    if opts.get("ensure_bananads", True):
        emu = emulator_status(data_root)
        per_lower = {k.lower(): v for k, v in emu["per_game"].items()}
        eff = per_lower.get(rom_name.lower()) or emu["global"]
        if task.get("ext") in ("dsi", "cia"):
            eff = "bananads"
        if eff != "bananads":
            write_rom_emulator(data_root, rom_name, "bananads")
            res["emulator_set"] = True
    try:
        res["source"] = src
    except Exception:
        pass
    return res


def _prune_jobs():
    while len(JOB_ORDER) > JOB_KEEP:
        old = JOB_ORDER.pop(0)
        JOBS.pop(old, None)
        JOB_CANCELLED.pop(old, None)


def _new_job_record(total, opts):
    jid = uuid.uuid4().hex[:12]
    rec = {
        "id": jid,
        "status": "running",
        "total": total,
        "done": 0,
        "ok": 0,
        "skipped": 0,
        "failed": 0,
        "written": 0,
        "mch_fixed": 0,
        "emulator_set": 0,
        "started": time.time(),
        "finished": None,
        "opts": {k: bool(v) for k, v in opts.items() if k in ("fix_mch", "ensure_bananads", "overwrite", "mch_only")},
        "results": [],
        "log": [],
    }
    with JOB_LOCK:
        JOBS[jid] = rec
        JOB_ORDER.append(jid)
        JOB_CANCELLED[jid] = threading.Event()
        _prune_jobs()
    return jid, rec


def _job_worker(jid, tasks, data_root, cheat_dir, mch_dir, system_dir, opts, usr_db=None):
    cancel = JOB_CANCELLED.get(jid)
    rec = JOBS.get(jid)
    if rec is None:
        return
    for task in tasks:
        if cancel is not None and cancel.is_set():
            with JOB_LOCK:
                rec["status"] = "cancelled"
            break
        try:
            r = _apply_one(task, data_root, cheat_dir, mch_dir, system_dir, opts, usr_db=usr_db)
        except Exception as e:
            r = {"key": task.get("key", ""), "root": task.get("root", ""),
                 "rel": task.get("rel", ""), "name": task.get("name", ""),
                 "cheat": task.get("cheat", ""), "error": "%s: %s" % (type(e).__name__, str(e)[:120])}
        with JOB_LOCK:
            rec["done"] += 1
            if r.get("error"):
                rec["failed"] += 1
            elif r.get("skipped"):
                rec["skipped"] += 1
            else:
                rec["ok"] += 1
            if r.get("written"):
                rec["written"] += 1
            if r.get("mch_fixed"):
                rec["mch_fixed"] += 1
            if r.get("emulator_set"):
                rec["emulator_set"] += 1
            rec["results"].append(r)
            if len(rec["results"]) > 2000:
                rec["results"] = rec["results"][-2000:]
            line = ""
            if r.get("error"):
                line = "[失败] %s — %s" % (r.get("name", ""), r.get("error", ""))
            else:
                parts = []
                src = str(r.get("source") or "")
                if src == "usrcheat":
                    parts.append("本地库转换")
                elif src in ("system", "card"):
                    parts.append("本地 .cht")
                elif src.startswith("http"):
                    parts.append("网络下载")
                if r.get("written"):
                    parts.append("已写入 %s" % r.get("dest", ""))
                elif r.get("skipped"):
                    parts.append("已存在/跳过")
                if r.get("mch_fixed"):
                    parts.append("已备份移除 .mch → %s" % os.path.basename(r.get("mch_backup", "")))
                if r.get("emulator_set"):
                    parts.append("已设为 BananaDS")
                line = "%s — %s" % (r.get("name", ""), "，".join(parts) or "完成")
            rec["log"].append("[%d/%d] %s" % (rec["done"], rec["total"], line))
            if len(rec["log"]) > 400:
                rec["log"] = rec["log"][-400:]
    with JOB_LOCK:
        if rec["status"] == "running":
            rec["status"] = "done"
        rec["finished"] = time.time()
    try:
        os.sync()
    except Exception:
        pass


def job_payload(jid):
    with JOB_LOCK:
        rec = JOBS.get(jid or "")
        if not rec:
            return {"ok": False, "error": "任务不存在或已过期"}
        out = dict(rec)
        out["results"] = list(rec.get("results") or [])
        out["log"] = list(rec.get("log") or [])
    out["ok"] = True
    return out


def stop_job_request(body):
    jid = str((body or {}).get("id") or "")
    ev = JOB_CANCELLED.get(jid)
    if ev is None:
        return {"ok": False, "error": "任务不存在或已结束"}
    ev.set()
    return {"ok": True, "stopping": jid}


def start_apply_request(data_root=None, roots=None, body=None):
    body = body if isinstance(body, dict) else {}
    data_root, cheat_dir, mch_dir, system_dir = _paths(data_root, roots)
    scan = scan_payload(data_root, roots)
    by_key = {(it["root"], it["rel"]): it for it in scan["items"]}
    mch_only = bool(body.get("mch_only"))
    fix_mch = bool(body.get("fix_mch", True))
    ensure_bananads = bool(body.get("ensure_bananads", True))
    overwrite = bool(body.get("overwrite", True))
    idx = _build_index(cheat_dir, system_dir)
    usr_db = load_usrcheat(data_root)

    tasks = []
    errors = []
    if body.get("all"):
        if mch_only:
            for it in [x for x in scan["items"] if x["mch_exists"]]:
                tasks.append(dict(it))
        else:
            # 优先用本地 usrcheat.dat 的自动匹配转换；本地没有自动匹配的，再用 libretro / 系统库，
            # 仍没有本地 .cht 可用的会在后台任务里按在线索引连接网络下载。
            for it in scan["items"]:
                pick_cheat = ""
                if usr_db:
                    um = match_usrcheat(it.get("stem") or "", it.get("rom_code") or "", usr_db)
                    utop = (um.get("candidates") or [None])[0] if um else None
                    if utop and utop.get("auto"):
                        pick_cheat = utop.get("cheat") or ""
                if not pick_cheat:
                    m = it.get("match") or {}
                    if m.get("auto") and m.get("cheat"):
                        pick_cheat = m["cheat"]
                if pick_cheat:
                    task = dict(it)
                    task["cheat"] = pick_cheat
                    tasks.append(task)
        if not tasks:
            return {"ok": True, "job": "", "total": 0,
                    "message": "没有 .mch 冲突" if mch_only else "没有可自动安装的金手指（无匹配或需手动确认）"}
    else:
        req_items = body.get("items")
        if not isinstance(req_items, list) or not req_items:
            return {"ok": False, "error": "没有要处理的项目"}
        if len(req_items) > 5000:
            return {"ok": False, "error": "一次最多处理 5000 项"}
        for ri in req_items:
            if not isinstance(ri, dict):
                continue
            it = by_key.get((str(ri.get("root") or ""), str(ri.get("rel") or "")))
            if not it:
                errors.append("找不到 ROM：%s" % str(ri.get("rel") or "")[:80])
                continue
            cheat = str(ri.get("cheat") or "").strip()
            if not mch_only:
                if not cheat:
                    if it.get("match"):
                        cheat = it["match"]["cheat"]
                    else:
                        errors.append("%s 没有匹配的金手指" % it["name"])
                        continue
                # 允许：本地 usrcheat.dat 条目 usrcheat:<idx>，或索引/本地库里的真实 .cht 文件名
                if cheat.startswith("usrcheat:"):
                    if not usr_db:
                        errors.append("未找到本地 usrcheat.dat，无法使用本地库条目")
                        continue
                    try:
                        uidx = int(cheat.split(":", 1)[1])
                    except (TypeError, ValueError):
                        errors.append("本地库条目编号非法：%s" % cheat[:80])
                        continue
                    if uidx < 0 or uidx >= len(usr_db["records"]):
                        errors.append("本地库条目序号超出范围：%s" % cheat[:80])
                        continue
                else:
                    if "/" in cheat or "\\" in cheat or ".." in cheat or not cheat.lower().endswith(".cht"):
                        errors.append("金手指文件名非法：%s" % cheat[:80])
                        continue
                    if cheat not in idx["files"]:
                        errors.append("金手指不在数据库索引中：%s" % cheat[:80])
                        continue
            task = dict(it)
            task["cheat"] = cheat
            tasks.append(task)
        if not tasks:
            return {"ok": False, "error": "；".join(errors[:5]) or "没有可处理的项目"}

    opts = {"fix_mch": fix_mch, "ensure_bananads": ensure_bananads,
            "overwrite": overwrite, "mch_only": mch_only}
    jid, _rec = _new_job_record(len(tasks), opts)
    th = threading.Thread(target=_job_worker,
                          args=(jid, tasks, data_root, cheat_dir, mch_dir, system_dir, opts, usr_db),
                          name="cfm-ndscheat-" + jid, daemon=True)
    th.start()
    out = {"ok": True, "job": jid, "total": len(tasks)}
    if errors:
        out["warnings"] = errors[:10]
    return out


def set_emulator_request(data_root=None, roots=None, body=None):
    body = body if isinstance(body, dict) else {}
    data_root = _data_root(roots, data_root)
    scope = str(body.get("scope") or "").strip().lower()
    value = str(body.get("value") or "").strip().lower()
    if scope == "global":
        st = write_global_emulator(data_root, value)
        return {"ok": True, "emulator": st}
    if scope == "rom":
        rom = str(body.get("rom") or "")
        st = write_rom_emulator(data_root, rom, value)
        return {"ok": True, "emulator": st}
    return {"ok": False, "error": "scope 只能是 global 或 rom"}


# ---------- 路由辅助 ----------
def api_get(path, q, roots=None, data_root=None):
    data_root = _data_root(roots, data_root)
    if path == "/api/cheat/scan":
        return scan_payload(data_root, roots)
    if path == "/api/cheat/candidates":
        root_key = (q.get("root") or ["card1"])[0]
        rel = (q.get("rel") or [""])[0]
        return candidates_payload(data_root, roots, root_key, rel)
    if path == "/api/cheat/job":
        return job_payload((q.get("id") or [""])[0])
    if path == "/api/cheat/local_search":
        query = (q.get("q") or [""])[0]
        return search_usrcheat(data_root, query)
    if path == "/api/cheat/local_scan":
        return local_scan_payload(data_root, roots)
    if path == "/api/cheat/state":
        return {"ok": True, "emulator": emulator_status(data_root),
                "usrcheat": usrcheat_meta(data_root)}
    return {"ok": False, "error": "unknown cheat api"}


def api_post(path, body, roots=None, data_root=None):
    data_root = _data_root(roots, data_root)
    if path == "/api/cheat/apply":
        return start_apply_request(data_root, roots, body)
    if path == "/api/cheat/local_auto":
        return local_auto_request(data_root, roots, body)
    if path == "/api/cheat/stop":
        return stop_job_request(body)
    if path == "/api/cheat/emulator":
        return set_emulator_request(data_root, roots, body)
    return {"ok": False, "error": "unknown cheat api"}


# ---------- 页面 ----------
def render_page(root_key="card1", roots=None):
    out = PAGE_TPL
    out = out.replace("@@ROOTKEY@@", json.dumps(root_key))
    out = out.replace("@@CHEAT_PATH@@", html.escape("/data/" + CHEAT_SUBDIR))
    out = out.replace("@@SYSTEM_PATH@@", html.escape(_system_dir()))
    return out


PAGE_TPL = r"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>NDS 金手指 · 香蕉全能管理器</title>
<script>try{if(localStorage.getItem('bfm_theme')==='1')document.documentElement.className='dark'}catch(e){}</script>
<style>
*{box-sizing:border-box}
body{margin:0;font:14px -apple-system,system-ui,"Segoe UI",sans-serif;background:#f5f6f8;color:#222}
header{background:#1b1f24;color:#fff;padding:10px 16px;display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header h1{font-size:16px;margin:0 12px 0 0}
header .sp{flex:1}
.root{color:#9fb4c9;text-decoration:none;padding:5px 10px;border-radius:5px}
.root.active,.libtag{background:#3a7bd5;color:#fff;padding:5px 10px;border-radius:5px}
.wk{background:#2b333c;color:#cfe0f2;border:1px solid #3d4a58;border-radius:6px;padding:5px 10px;font-size:12px;cursor:pointer;text-decoration:none;font-family:inherit}
main{max-width:1180px;margin:16px auto;padding:0 14px 40px}
.card{background:#fff;border:1px solid #e3e8ef;border-radius:12px;padding:12px 14px;margin:12px 0;box-shadow:0 1px 3px #0000000d}
.card h2{font-size:14px;margin:0 0 9px;color:#1a4d80}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.hint{color:#7a8fa6;font-size:12px;line-height:1.6}
.btn{padding:7px 11px;border:1px solid #ccd2da;border-radius:8px;background:#fff;color:#1a4d80;cursor:pointer;font-size:13px;font-family:inherit}
.btn:hover{background:#eef5fd;border-color:#a9c6e5}
.btn.pri{background:#3a7bd5;border-color:#3a7bd5;color:#fff}
.btn.pri:hover{background:#2f6ac0}
.btn:disabled{opacity:.45;cursor:not-allowed}
select,input[type=text]{padding:6px 9px;border:1px solid #ccd2da;border-radius:8px;background:#fff;font:inherit}
.toolbar{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.toolbar input[type=text]{flex:1 1 190px;min-width:130px}
.chk{display:inline-flex;align-items:center;gap:4px;font-size:12px;color:#526579;cursor:pointer;white-space:nowrap}
.chips{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}
.chip{background:#eef3f9;border:1px solid #dbe5f0;color:#33516e;border-radius:999px;padding:3px 10px;font-size:12px}
.chip b{font-weight:600}
.chip.ok{background:#e9f7ee;border-color:#bfe3cd;color:#1d5c34}
.chip.warn{background:#fff4e0;border-color:#f3d9a4;color:#7a5312}
.chip.bad{background:#fdecec;border-color:#f2c5c5;color:#8c2b2b}
.g{display:flex;align-items:flex-start;gap:10px;padding:9px 10px;border-bottom:1px solid #eef0f3}
.g:last-child{border-bottom:0}
.g:hover{background:#f6f9fd}
.g input[type=checkbox]{width:17px;height:17px;flex:none;margin:3px 0 0}
.gmain{flex:1;min-width:0}
.gname{font-size:13.5px;color:#1b2a3a;word-break:break-all;line-height:1.35;font-weight:600}
.gsub{margin-top:4px;display:flex;gap:5px;flex-wrap:wrap;align-items:center;font-size:12px;color:#526579}
.gsub b{font-weight:600;color:#1a4d80}
.gwarn{margin-top:4px;font-size:12px;color:#8a5a12;line-height:1.5}
.gacts{display:flex;gap:4px;flex-wrap:wrap;flex:none;align-items:center;justify-content:flex-end}
.ract{border:1px solid #d5dce5;background:#fff;color:#33516e;border-radius:6px;padding:4px 7px;font-size:12px;cursor:pointer;line-height:1.2;font-family:inherit;white-space:nowrap}
.ract:hover{background:#eef5fd;border-color:#a9c6e5}
.tg{font-size:11px;padding:1px 6px;border-radius:4px;border:1px solid transparent;white-space:nowrap}
.tg.ok{background:#e9f7ee;color:#1d5c34;border-color:#bfe3cd}
.tg.need{background:#e8f1ff;color:#1a4d80;border-color:#b9d4f5}
.tg.bad{background:#fdecec;color:#8c2b2b;border-color:#f2c5c5}
.tg.warn{background:#fff4e0;color:#7a5312;border-color:#f3d9a4}
.tg.mute{background:#f1f4f8;color:#7a8fa6;border-color:#e0e7ef}
.tg.fuzzy{background:#f3ecff;color:#5b3b8c;border-color:#d9c8f5}
#jobbox{display:none;margin-top:10px;border:1px solid #dbe5f0;border-radius:9px;padding:9px 10px;background:#f8fbff}
.asbar{height:8px;border-radius:5px;background:#e9eef5;overflow:hidden}
.asbar>i{display:block;height:100%;width:0;background:#3a7bd5;transition:width .2s}
#jobLog{margin:6px 0 0;max-height:140px;overflow:auto;white-space:pre-wrap;background:#f4f7fa;border:1px solid #e2e8ef;border-radius:8px;padding:6px 8px;font:11.5px/1.5 ui-monospace,Consolas,monospace;color:#4a5a6a}
.mask{position:fixed;inset:0;background:#0008;display:none;align-items:center;justify-content:center;z-index:300;padding:16px}
.mask.on{display:flex}
.dlgbox{background:#fff;color:#222;border-radius:12px;width:100%;max-width:580px;max-height:84vh;display:flex;flex-direction:column;padding:14px 16px;box-shadow:0 12px 40px #0005}
.dlgbox h3{margin:0 0 8px;font-size:15px;color:#1a4d80}
.dlgbody{overflow:auto;font-size:13px;line-height:1.6;color:#334}
.dlgbtns{display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap;margin-top:12px}
.cand{display:flex;align-items:flex-start;gap:7px;padding:6px 4px;border-bottom:1px dashed #e3e8ef;cursor:pointer}
.cand:last-child{border-bottom:0}
.cand input{margin:4px 0 0}
.cand .cn{word-break:break-all;font-weight:600;color:#1b2a3a}
.cand .cs{font-size:12px;color:#6a7d92;margin-top:2px}
#tst{position:fixed;left:50%;bottom:26px;transform:translate(-50%,20px);background:#1b2430;color:#fff;padding:10px 16px;border-radius:10px;font-size:13px;opacity:0;pointer-events:none;transition:.2s;z-index:400;max-width:90vw;text-align:center}
#tst.on{opacity:.96;transform:translate(-50%,0)}
html.dark body{background:#11161c;color:#dfe6ee}
html.dark header{background:#0e1218}
html.dark .card{background:#1a212a;border-color:#2c3642;box-shadow:none}
html.dark .card h2{color:#8fbdf0}
html.dark .btn,html.dark select,html.dark input[type=text]{background:#232c37;border-color:#33404e;color:#dfe6ee}
html.dark .btn:hover{background:#2b3746}
html.dark .btn.pri{background:#3a7bd5;border-color:#3a7bd5;color:#fff}
html.dark .chk{color:#a9bbd0}
html.dark .hint{color:#8b9aab}
html.dark .g{border-bottom-color:#232c37}
html.dark .g:hover{background:#1f2a35}
html.dark .gname{color:#e6edf5}
html.dark .gsub{color:#a9bbd0}
html.dark .gsub b{color:#8fbdf0}
html.dark .gwarn{color:#f0d08a}
html.dark .chip{background:#223041;border-color:#2f4256;color:#a9c4df}
html.dark .chip.ok{background:#17331f;border-color:#255238;color:#8fe0a8}
html.dark .chip.warn{background:#3a2f14;border-color:#5c4a1f;color:#f0d08a}
html.dark .chip.bad{background:#3a1d1d;border-color:#5c2d2d;color:#f0a3a3}
html.dark .tg.ok{background:#17331f;border-color:#255238;color:#8fe0a8}
html.dark .tg.need{background:#1b2f47;border-color:#2d4d70;color:#9ec8f5}
html.dark .tg.bad{background:#3a1d1d;border-color:#5c2d2d;color:#f0a3a3}
html.dark .tg.warn{background:#3a2f14;border-color:#5c4a1f;color:#f0d08a}
html.dark .tg.mute{background:#232c37;border-color:#33404e;color:#8b9aab}
html.dark .tg.fuzzy{background:#2b2140;border-color:#463469;color:#c6a9f0}
html.dark .ract{background:#1a212a;border-color:#2c3642;color:#dfe6ee}
html.dark .ract:hover{background:#2b3746}
html.dark .dlgbox{background:#1a212a;color:#dfe6ee}
html.dark .dlgbox h3{color:#8fbdf0}
html.dark .dlgbody{color:#c7d3df}
html.dark .cand .cn{color:#e6edf5}
html.dark .cand .cs{color:#93a4b8}
html.dark #jobbox{background:#161d26;border-color:#2a3644}
html.dark .asbar{background:#232c37}
html.dark #jobLog{background:#121820;border-color:#2a3644;color:#9fb0c2}
@media (max-width:720px){
 main{padding:0 10px 30px}
 .card{padding:10px}
 .g{flex-wrap:wrap}
 .gacts{width:100%;justify-content:flex-start;padding-left:27px}
 .toolbar .btn{padding:7px 9px;font-size:12px}
 select,input[type=text]{font-size:12px}
}
</style></head><body>
<header><h1>🧪 NDS 金手指</h1><a class="root" href="/?root=card1">📁 文件管理</a></header>
<main>
<div class="card">
 <h2>🧪 NDS 金手指（BananaDS / melonDS）</h2>
 <div class="hint">自动扫描两张卡上的 NDS ROM，匹配本地 <code>usrcheat.dat</code>（R4 CheatCode 金手指库，按 ROM 头部游戏编号 + 标题/地区/版本选择条目，直接转成 BananaDS 的 .cht 格式）和 libretro-database 的 Action Replay 金手指，并把 .cht 写入 BananaDS 实际读取的目录：<code>@@CHEAT_PATH@@</code>（系统只读库：<code>@@SYSTEM_PATH@@</code>）。
 「⚡ 一键本地搜索并转换」会自动搜索两张卡 roms 目录内的全部 NDS ROM，用本地 usrcheat.dat 匹配后直接转换成 .cht 写入上面的相关文件夹，无需手动输入关键词或逐个确认。</div>
 本地库默认读取 <code>/data/banana/usrcheat.dat</code>（找不到时回退 <code>/data/drastic/usrcheat.dat</code>）。BananaDS 的加载顺序：先读 <code>/data/bananads/cheats/&lt;游戏名&gt;.mch</code>（存在就不再读 .cht），否则在卡上 RetroArch 目录和系统库找 <code>.cht</code>。默认模拟器 SuperDrastic（DraStic）不读取 .cht 金手指，需要切到 BananaDS 才能显示「金手指」菜单。</div>
</div>
<div class="card">
 <div class="row">
  <button class="btn pri" id="btnScan" onclick="doScan()">🔄 扫描掌机 NDS ROM</button>
  <span id="statusLine" class="hint">正在读取…</span>
 </div>
 <div id="chips" class="chips"></div>
 <div id="warn" class="hint" style="margin-top:6px"></div>
</div>
<div class="card">
 <div class="toolbar">
  <input id="q" type="text" placeholder="搜索 ROM / 金手指文件名…" oninput="renderList()" autocomplete="off">
  <select id="filter" onchange="renderList()">
   <option value="">全部 ROM</option>
   <option value="installable">可安装</option>
   <option value="installed">已安装</option>
   <option value="nomatch">无匹配</option>
   <option value="confirm">需确认</option>
   <option value="warn">有警告/冲突</option>
  </select>
 </div>
 <div class="toolbar" style="margin-top:8px">
  <label class="chk"><input id="optFix" type="checkbox" checked> 备份并移除 .mch 冲突</label>
  <label class="chk"><input id="optEmu" type="checkbox" checked> 同时把游戏设为 BananaDS 启动</label>
  <label class="chk"><input id="optOver" type="checkbox" checked> 覆盖已有同名 .cht（先备份 .bak）</label>
 </div>
 <div class="toolbar" style="margin-top:8px">
  <button class="btn pri" id="btnAll" onclick="applyAll()" title="优先用本地 usrcheat.dat 匹配并自动转换写入；本地没有匹配到的再用 libretro/系统库，缺失时连接网络下载">⬇ 一键安装全部匹配（本地优先）</button>
  <button class="btn" id="btnSel" onclick="applySelected()">安装勾选项</button>
  <button class="btn" id="btnFix" onclick="fixMchAll()">🔧 仅修复 .mch 冲突</button>
  <button class="btn" id="btnLocal" onclick="oneClickLocalAuto()" title="自动搜索两张卡 roms 内的 NDS ROM 并匹配本地 usrcheat.dat，直接转换成 .cht 写入相关文件夹">⚡ 一键本地搜索并转换</button>
  <button class="btn" id="btnStop" onclick="stopJob()" style="display:none">⏹ 停止</button>
 </div>
 <div id="jobbox">
  <div class="row"><span id="jobText" class="hint" style="flex:1"></span><span id="jobPct" class="hint"></span></div>
  <div class="asbar"><i id="jobBar"></i></div>
  <pre id="jobLog"></pre>
 </div>
 <div id="summary" class="chips"></div>
 <div id="list"></div>
</div>
</main>
<div id="dlg" class="mask" onclick="if(event.target===this)closeDlg()"><div class="dlgbox">
 <h3 id="dlgTitle">选择金手指候选</h3>
 <div id="dlgBody" class="dlgbody"></div>
 <div class="dlgbtns"><button class="btn" onclick="closeDlg()">关闭</button><button class="btn pri" id="dlgOk" onclick="installChosen()">安装所选</button></div>
</div></div>
<div id="tst"></div>
<script>
'use strict';
function e(x){return encodeURIComponent(String(x==null?'':x));}
function esc(s){return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');}
function jget(u){return fetch(u,{cache:'no-store'}).then(function(r){return r.json();});}
function jpost(u,b){return fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b||{})}).then(function(r){return r.json();});}
var R=@@ROOTKEY@@;
var D=null, ROWS=[], SEL={}, JOB_ID='', POLL=null, CAND_KEY='', CAND_LIST=[], LS_RESULTS=[];
function toast(msg){
 var t=document.getElementById('tst'); if(!t)return; t.textContent=msg; t.className='on';
 clearTimeout(t._tm); t._tm=setTimeout(function(){t.className='';},2600);
}
function fmtSize(n){
 n=Number(n||0);
 if(n>=1073741824)return (n/1073741824).toFixed(2)+' GB';
 if(n>=1048576)return (n/1048576).toFixed(1)+' MB';
 if(n>=1024)return Math.round(n/1024)+' KB';
 return n+' B';
}
function methodLabel(m){
 if(m==='exact')return '精确同名';
 if(m==='plain')return '去标签匹配';
 if(m==='alias')return '中文别名';
 if(m==='fuzzy')return '模糊匹配';
 if(m==='usrcheat')return '本地库编号';
 if(m==='usrcheat-title')return '本地库标题';
 return m||'';
}
function sourceLabel(s){
 if(s==='system')return '系统库';
 if(s==='card')return '卡上';
 if(s==='online')return '在线库';
 if(s==='usrcheat')return '本地库';
 return s||'';
}
function opts(){return {fix_mch:!!document.getElementById('optFix').checked,ensure_bananads:!!document.getElementById('optEmu').checked,overwrite:!!document.getElementById('optOver').checked};}
function initSel(){
 SEL={};
 ROWS.forEach(function(it){
  if(it.match && it.match.auto && !it.installed) SEL[it.key]=true;
 });
}
function doScan(){
 var b=document.getElementById('btnScan'); if(b)b.disabled=true;
 var sl=document.getElementById('statusLine'); if(sl)sl.textContent='扫描中…';
 jget('/api/cheat/scan?root='+e(R)).then(function(j){
  if(b)b.disabled=false;
  if(!j||!j.ok){toast('扫描失败：'+((j&&j.error)||'未知错误'));return;}
  D=j; ROWS=j.items||[]; initSel(); renderStatus(); renderList();
 }).catch(function(err){
  if(b)b.disabled=false;
  toast('扫描失败：'+((err&&err.message)||err));
 });
}
function renderStatus(){
 if(!D)return;
 var c=D.counts||{}, em=D.emulator||{}, u=D.usrcheat||{};
 var sl=document.getElementById('statusLine');
 if(sl)sl.textContent='共 '+c.total+' 个 NDS ROM，匹配 '+c.matched+' 个，已安装 '+c.installed+' 个';
 var h='';
 h+='<span class="chip">ROM <b>'+c.total+'</b></span>';
 h+='<span class="chip '+(c.matched?'ok':'')+'">有金手指 <b>'+c.matched+'</b></span>';
 h+='<span class="chip ok">已安装 <b>'+c.installed+'</b></span>';
 h+='<span class="chip need'+(c.installable?'':'')+'">可安装 <b>'+c.installable+'</b></span>';
 h+='<span class="chip '+(c.needs_confirm?'warn':'')+'">需确认 <b>'+c.needs_confirm+'</b></span>';
 h+='<span class="chip '+(c.nomatch?'':'')+'">无匹配 <b>'+c.nomatch+'</b></span>';
 if(c.mch_conflict)h+='<span class="chip bad">.mch 冲突 <b>'+c.mch_conflict+'</b></span>';
 if(c.emulator_warning)h+='<span class="chip warn">非 BananaDS <b>'+c.emulator_warning+'</b></span>';
 h+='<span class="chip '+(D.system_dir_found?'ok':'warn')+'">系统金手指库 <b>'+(D.system_dir_found?D.system_files:'未找到')+'</b></span>';
 h+='<span class="chip '+(u.found?'ok':'warn')+'">本地 usrcheat.dat <b>'+(u.found?u.games+' 游戏':'未找到')+'</b></span>';
 h+='<span class="chip '+(em.bananads_default?'ok':'warn')+'">默认模拟器 <b>'+(em.bananads_default?'BananaDS':esc(em.global||'superdrastic'))+'</b></span>';
 (D.cards||[]).forEach(function(cd){
  h+='<span class="chip '+(cd.exists?'':'bad')+'">'+esc(cd.label||cd.key)+' ROM <b>'+(cd.exists?cd.rom_count:'未插入')+'</b></span>';
 });
 document.getElementById('chips').innerHTML=h;
 var w='';
 w+='卡上金手指目录：<code>'+esc(D.cheat_dir)+'</code>（现有 '+D.card_cheat_files+' 个 .cht）；';
 w+='在线索引 '+D.index_files+' 个（libretro-database @ '+esc(D.libretro_commit)+'）';
 if(u.found){
  w+='；<br>本地库：<code>'+esc(u.path)+'</code>（'+fmtSize(u.size)+'，'+u.games+' 个游戏 / '+u.codes+' 个游戏编号）';
 }else{
  w+='<br>⚠ 未找到本地 <code>usrcheat.dat</code>：请放到 <code>'+esc(u.hint||'/data/banana/usrcheat.dat')+'</code>（找不到时会回退 <code>/data/drastic/usrcheat.dat</code>）';
 }
 if(!em.bananads_default){
  w+='<br>⚠ 当前默认 DS 模拟器是 <b>'+esc(em.global)+'</b>（SuperDrastic/DraStic 不读取 .cht 金手指）。'
   +' <button class="btn" onclick="setGlobalBananaDS()">设为默认 BananaDS</button>'
   +'（也可以勾选上面的「同时把游戏设为 BananaDS 启动」，只影响这些游戏）';
 }
 if(!D.system_dir_found){
  w+='<br>⚠ 未找到系统只读金手指库，安装时将通过 GitHub 镜像逐个下载匹配的 .cht。';
 }
 document.getElementById('warn').innerHTML=w;
}
function matchHtml(it){
 var m=it.match;
 if(!m)return '<span class="tg mute">无匹配</span>';
 var isFz=(m.method==='fuzzy'||m.method==='usrcheat-title');
 var cls=isFz?'fuzzy':(m.auto?'need':'warn');
 var s='<b>'+esc(m.label||m.cheat)+'</b> ';
 s+='<span class="tg '+cls+'">'+esc(methodLabel(m.method))+(isFz?' '+Math.round(m.score):'')+'</span> ';
 if(m.regions && m.regions.length)s+='<span class="tg mute">'+esc(m.regions.join(','))+'</span> ';
 if(m.code_count!=null)s+='<span class="tg">'+m.code_count+' 条</span> ';
 s+='<span class="tg '+(m.source==='system'?'ok':'')+'">'+esc(sourceLabel(m.source))+'</span>';
 return s;
}
function stateTags(it){
 var s='';
 if(it.installed)s+='<span class="tg ok">已安装</span> ';
 else if(it.match && it.match.auto)s+='<span class="tg need">可安装</span> ';
 else if(it.match)s+='<span class="tg warn">需确认</span> ';
 else s+='<span class="tg mute">无匹配</span> ';
 if(it.mch_exists)s+='<span class="tg bad">.mch 冲突</span> ';
 if(!it.is_bananads)s+='<span class="tg warn">非 BananaDS</span> ';
 if(it.native_cheat)s+='<span class="tg mute" title="BananaDS 不改名也能找到同名/去地区名的 .cht">原生可识别</span> ';
 return s;
}
function rowVisible(it,f,q){
 var m=it.match;
 if(f==='installable' && !(m&&m.auto&&!it.installed))return false;
 if(f==='installed' && !it.installed)return false;
 if(f==='nomatch' && m)return false;
 if(f==='confirm' && !(m&&!m.auto))return false;
 if(f==='warn' && !(it.warnings&&it.warnings.length))return false;
 if(q){
  var hay=(it.name+' '+(m?((m.label||'')+' '+m.cheat):'')+' '+(it.rom_code||'')+' '+it.folder+' '+it.rel).toLowerCase();
  if(hay.indexOf(q)<0)return false;
 }
 return true;
}
function renderList(){
 if(!D)return;
 var f=document.getElementById('filter').value;
 var q=document.getElementById('q').value.trim().toLowerCase();
 var shown=0;
 var h='';
 for(var i=0;i<ROWS.length;i++){
  var it=ROWS[i]; if(!rowVisible(it,f,q))continue; shown++;
  var ck='<input type="checkbox" data-k="'+e(it.key)+'" '+(SEL[it.key]?'checked':'')+' onchange="onSel(this)">';
  h+='<div class="g">'+ck+'<div class="gmain">';
  h+='<div class="gname">'+esc(it.name)+' <span class="tg mute">'+esc(it.card_label||it.root)+'</span> <span class="tg mute">'+fmtSize(it.size)+'</span></div>';
  h+='<div class="gsub">'+esc(it.rel)+' · '+matchHtml(it)+' · '+stateTags(it)+'</div>';
  var ws=[];
  if(it.mch_exists)ws.push('已有 .mch（BananaDS 会优先读取它而忽略 .cht），安装时勾选「备份并移除 .mch 冲突」即可修复');
  if(!it.is_bananads)ws.push('该游戏当前用 '+esc(it.emulator)+' 启动（不读 .cht）；点「设为 BananaDS」或安装时勾选同时切换');
  if(it.match && !it.match.auto)ws.push('模糊匹配置信度较低，请点「候选」人工确认后再安装');
  if(ws.length)h+='<div class="gwarn">⚠ '+ws.join('；')+'</div>';
  h+='</div><div class="gacts">';
  if(it.match)h+='<button class="ract" data-k="'+e(it.key)+'" onclick="installKey(this.getAttribute(\'data-k\'))">'+(it.installed?'重装':'安装')+'</button>';
  if(it.match)h+='<button class="ract" data-k="'+e(it.key)+'" onclick="showCands(this.getAttribute(\'data-k\'))">候选</button>';
  if(it.mch_exists)h+='<button class="ract" data-k="'+e(it.key)+'" onclick="fixMchKey(this.getAttribute(\'data-k\'))">修 .mch</button>';
  if(!it.is_bananads)h+='<button class="ract" data-k="'+e(it.key)+'" onclick="setRomBananaDS(this.getAttribute(\'data-k\'))">设为 BananaDS</button>';
  h+='</div></div>';
 }
 var sum=document.getElementById('summary');
 sum.innerHTML='<span class="chip">显示 <b>'+shown+'</b> / '+ROWS.length+' 个 ROM</span><span class="chip">已勾选 <b>'+Object.keys(SEL).filter(function(k){return SEL[k];}).length+'</b></span>';
 document.getElementById('list').innerHTML=h||'<div class="hint" style="padding:12px">'+(ROWS.length?'当前筛选下没有 ROM':'没有扫描到 NDS ROM（检查两张卡的 roms/nds 或 roms/NDS 目录）')+'</div>';
}
function onSel(el){
 var k=decodeURIComponent(el.getAttribute('data-k'));
 if(el.checked)SEL[k]=true; else delete SEL[k];
 renderList();
}
function findRow(key){for(var i=0;i<ROWS.length;i++)if(ROWS[i].key===key)return ROWS[i];return null;}
function showDlg(title,bodyHtml){document.getElementById('dlgTitle').textContent=title;document.getElementById('dlgBody').innerHTML=bodyHtml;document.getElementById('dlg').className='mask on';}
function closeDlg(){document.getElementById('dlg').className='mask';CAND_KEY='';CAND_LIST=[];}
function installKey(k){
 var it=findRow(k); if(!it||!it.match){toast('该 ROM 没有可安装的匹配');return;}
 applyPayload({items:[{root:it.root,rel:it.rel,cheat:it.match.cheat}],fix_mch:!!document.getElementById('optFix').checked,ensure_bananads:!!document.getElementById('optEmu').checked,overwrite:!!document.getElementById('optOver').checked});
}
function fixMchKey(k){
 var it=findRow(k); if(!it)return;
 applyPayload({items:[{root:it.root,rel:it.rel}],mch_only:true,fix_mch:true});
}
function applySelected(){
 var items=[];
 ROWS.forEach(function(it){if(SEL[it.key]&&it.match)items.push({root:it.root,rel:it.rel,cheat:it.match.cheat});});
 if(!items.length){toast('没有勾选可安装的项目');return;}
 applyPayload({items:items,fix_mch:!!document.getElementById('optFix').checked,ensure_bananads:!!document.getElementById('optEmu').checked,overwrite:!!document.getElementById('optOver').checked});
}
function applyAll(){
 var p=opts(); p.all=true;
 applyPayload(p);
}
function fixMchAll(){
 applyPayload({all:true,mch_only:true,fix_mch:true});
}
function setGlobalBananaDS(){
 jpost('/api/cheat/emulator?root='+e(R),{scope:'global',value:'bananads'}).then(function(j){
  if(!j||!j.ok){toast('设置失败：'+((j&&j.error)||'未知错误'));return;}
  toast('默认模拟器已设为 BananaDS'); doScan();
 }).catch(function(err){toast('设置失败：'+((err&&err.message)||err));});
}
function setRomBananaDS(k){
 var it=findRow(k); if(!it)return;
 jpost('/api/cheat/emulator?root='+e(R),{scope:'rom',value:'bananads',rom:it.name}).then(function(j){
  if(!j||!j.ok){toast('设置失败：'+((j&&j.error)||'未知错误'));return;}
  toast('已把 '+it.name+' 设为 BananaDS 启动'); doScan();
 }).catch(function(err){toast('设置失败：'+((err&&err.message)||err));});
}
function applyPayload(payload){
 var box=document.getElementById('jobbox');
 box.style.display='block';
 document.getElementById('jobText').textContent='正在准备…';
 document.getElementById('jobPct').textContent='';
 document.getElementById('jobBar').style.width='0%';
 document.getElementById('jobLog').textContent='';
 var stopBtn=document.getElementById('btnStop'); if(stopBtn)stopBtn.style.display='';
 jpost('/api/cheat/apply?root='+e(R),payload).then(function(j){
  if(!j||!j.ok){
   if(stopBtn)stopBtn.style.display='none';
   document.getElementById('jobText').textContent='';
   toast('启动失败：'+((j&&j.error)||'未知错误'));
   return;
  }
  if(typeof j.message==='string' && !j.job){
   if(stopBtn)stopBtn.style.display='none';
   box.style.display='none';
   toast(j.message); doScan(); return;
  }
  if(j.warnings && j.warnings.length)console.warn('cheat warnings',j.warnings);
  JOB_ID=j.job || ''; startPoll();
 }).catch(function(err){
  if(stopBtn)stopBtn.style.display='none';
  toast('启动失败：'+((err&&err.message)||err));
 });
}
function startPoll(){
 if(POLL){clearInterval(POLL);POLL=null;}
 pollJob();
 POLL=setInterval(pollJob,600);
}
function pollJob(){
 if(!JOB_ID)return;
 jget('/api/cheat/job?id='+e(JOB_ID)).then(function(j){
  if(!j||!j.ok)return;
  var total=j.total||0, done=j.done||0;
  var pct=total?Math.round(done*100/total):100;
  document.getElementById('jobText').textContent='进度 '+done+' / '+total+'：成功 '+(j.ok||0)+'，跳过 '+(j.skipped||0)+'，失败 '+(j.failed||0)+(j.written?'（写入 '+j.written+'）':'');
  document.getElementById('jobPct').textContent=pct+'%';
  document.getElementById('jobBar').style.width=pct+'%';
  var lg=document.getElementById('jobLog'); if(j.log){lg.textContent=j.log.join('\n'); lg.scrollTop=lg.scrollHeight;}
  if(j.status==='done'||j.status==='cancelled'||j.status==='error'){
   if(POLL){clearInterval(POLL);POLL=null;}
   JOB_ID='';
   var sb=document.getElementById('btnStop'); if(sb)sb.style.display='none';
   var msg=j.status==='cancelled'?'已停止：':'完成：';
   toast(msg+'成功 '+(j.ok||0)+'，跳过 '+(j.skipped||0)+'，失败 '+(j.failed||0));
   setTimeout(function(){doScan();},500);
  }
 }).catch(function(){});
}
function stopJob(){
 if(!JOB_ID)return;
 jpost('/api/cheat/stop?root='+e(R),{id:JOB_ID}).then(function(j){
  toast(j&&j.ok?'正在停止…':((j&&j.error)||'停止失败'));
 }).catch(function(){});
}
function showCands(k){
 var it=findRow(k); if(!it)return;
 CAND_KEY=k;
 showDlg('候选金手指：'+it.name,'<div class="hint">正在加载候选…</div>');
 jget('/api/cheat/candidates?root='+e(R)+'&rel='+e(it.rel)).then(function(j){
  if(!j||!j.ok){document.getElementById('dlgBody').innerHTML='<div class="hint">'+esc((j&&j.error)||'加载失败')+'</div>';return;}
  CAND_LIST=j.candidates||[];
  if(!CAND_LIST.length){document.getElementById('dlgBody').innerHTML='<div class="hint">没有找到任何候选金手指。</div>';document.getElementById('dlgOk').style.display='none';return;}
  document.getElementById('dlgOk').style.display='';
  var h='';
  CAND_LIST.forEach(function(c,idx){
   var checked=(it.match&&c.cheat===it.match.cheat)?'checked':'';
   h+='<label class="cand"><input type="radio" name="cand" value="'+idx+'" '+checked+'>';
   var isFz=(c.method==='fuzzy'||c.method==='usrcheat-title');
   h+='<span><div class="cn">'+esc(c.label||c.cheat)+'</div><div class="cs">'+esc(methodLabel(c.method))+(isFz?' '+Math.round(c.score):'')+' · 地区：'+esc((c.regions||[]).join(',')||'未标注')+' · '+(c.code_count!=null?c.code_count+' 条':'条数未知')+' · '+esc(sourceLabel(c.source))+(c.auto?'':' · 低置信')+'</div></span></label>';
  });
  document.getElementById('dlgBody').innerHTML=h;
 }).catch(function(err){
  document.getElementById('dlgBody').innerHTML='<div class="hint">加载失败：'+esc((err&&err.message)||err)+'</div>';
 });
}
function installChosen(){
 if(!CAND_KEY)return;
 var it=findRow(CAND_KEY); if(!it)return;
 var sel=document.querySelector('input[name="cand"]:checked');
 if(!sel){toast('请选择一个候选');return;}
 var c=CAND_LIST[parseInt(sel.value,10)];
 if(!c)return;
 closeDlg();
 applyPayload({items:[{root:it.root,rel:it.rel,cheat:c.cheat}],fix_mch:!!document.getElementById('optFix').checked,ensure_bananads:!!document.getElementById('optEmu').checked,overwrite:!!document.getElementById('optOver').checked});
}
function oneClickLocalAuto(){
 var b=document.getElementById('btnLocal'); if(b)b.disabled=true;
 showDlg('⚡ 一键本地搜索并转换','<div class="hint">正在自动搜索两张卡 roms 目录内的 NDS ROM，并匹配本地 usrcheat.dat…<br>首次扫描约 10~40 秒；匹配到的金手指会直接转换成 .cht 写入 BananaDS 金手指目录，无需手动确认。</div>');
 var ok=document.getElementById('dlgOk'); if(ok)ok.style.display='none';
 var payload=opts();
 jpost('/api/cheat/local_auto?root='+e(R),payload).then(function(j){
  if(b)b.disabled=false;
  if(!j||!j.ok){
   document.getElementById('dlgBody').innerHTML='<div class="gwarn">'+esc((j&&j.error)||'搜索失败')+'</div>';
   return;
  }
  var c=j.counts||{};
  if(!j.job){
   closeDlg();
   toast(j.message||('自动扫描 '+c.total_roms+' 个 NDS ROM，本地库匹配 '+c.local_matched+' 个，已写入 '+c.installed+' 个'));
   doScan();
   return;
  }
  closeDlg();
  var box=document.getElementById('jobbox'); box.style.display='block';
  document.getElementById('jobText').textContent='自动扫描 '+c.total_roms+' 个 NDS ROM，本地库匹配 '+c.local_matched+' 个，正在自动转换写入 '+j.total+' 个 .cht…';
  document.getElementById('jobPct').textContent='';
  document.getElementById('jobBar').style.width='0%';
  document.getElementById('jobLog').textContent='';
  var sb=document.getElementById('btnStop'); if(sb)sb.style.display='';
  JOB_ID=j.job; startPoll();
 }).catch(function(err){
  if(b)b.disabled=false;
  document.getElementById('dlgBody').innerHTML='<div class="gwarn">搜索失败：'+esc((err&&err.message)||err)+'</div>';
 });
}
document.addEventListener('keydown',function(ev){if(ev.key==='Escape')closeDlg();});
doScan();
</script>
</body></html>
"""
