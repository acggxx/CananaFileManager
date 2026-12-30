"""自动刮削后端模块（供游戏管理页内置「⚡ 自动刮削」调用）。

独立的「🖼 素材刮削」网页页面已剥离移除：不再提供 /media 页面 HTML、页面模板与手动素材包勾选接口，
仅保留游戏管理页自动刮削所需的本地/在线刮削后端能力与 4 个内部 API：
/api/media/state、/api/media/games、/api/media/scrape、/api/media/stop。

安全约束：在线接口地址与 API 密钥只从卡上 banana/cfm_media_online.json 或环境变量读取，
不写入源码、不在页面展示，状态接口只返回「已配置 / 未配置」布尔与文案，不回显密钥或服务器地址。
"""
import gzip
import html
import json
import os
import re
import sys
import unicodedata
import urllib.parse
import zipfile

try:                      # 在线刮削（掌机 banana-scrape 优先 → 在线素材库 API 兜底）与主题显示能力检测
    import media_online as _online
except Exception:         # pragma: no cover
    _online = None

SYSTEMS = [("gb", "GB"), ("gbc", "GBC"), ("gba", "GBA"), ("nds", "NDS")]
SYSTEM_IDS = [s for s, _ in SYSTEMS]
SYS_LABEL = dict(SYSTEMS)
SLOTS = [("box", "封面"), ("cart", "实体卡带"), ("label", "卡带标签")]
SLOT_IDS = [s for s, _ in SLOTS]
SLOT_LABEL = dict(SLOTS)
SRC_FOLDERS = {s: s.upper() + "媒体资源" for s in SYSTEM_IDS}
ZIP_NAMES = {"box": "封面.zip", "cart": "实体卡带.zip", "label": "卡带标签.zip"}
ROM_EXTS = {"gb": (".gb", ".zip", ".7z"), "gbc": (".gbc", ".gb", ".zip", ".7z"),
            "gba": (".gba", ".zip", ".7z"), "nds": (".nds", ".zip", ".7z")}
IMAGE_EXTS = (".png", ".jpg")
INDEX_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "media_index.json.gz")

_PUNC = re.compile(r"[\s\-_·・:：!！?？,，.。'\"“”‘’()（）\[\]【】~～+＋&＆]")
_ALT = {"寶": "宝", "龍": "龙", "戰": "战", "傳": "传", "說": "说", "記": "记", "鬥": "斗",
        "獸": "兽", "夢": "梦", "國": "国", "愛": "爱", "機": "机", "動": "动", "薩": "萨",
        "爾": "尔", "達": "达", "賽": "赛", "亞": "亚", "麗": "丽", "銀": "银", "劍": "剑",
        "聖": "圣", "詩": "诗", "編": "编", "號": "号", "惡": "恶", "靈": "灵", "時": "时",
        "間": "间", "飛": "飞", "車": "车", "馬": "马", "魚": "鱼", "鳥": "鸟"}


def norm(s):
    """归一化：NFKC + 小写 + 去空格与常见标点。"""
    s = unicodedata.normalize("NFKC", s or "").lower()
    return _PUNC.sub("", s)


def norm_variants(s):
    base = norm(s)
    out = {base}
    simp = "".join(_ALT.get(c, c) for c in unicodedata.normalize("NFKC", s or ""))
    out.add(norm(simp))
    return out


# ---------- 索引（随包 media_index.json.gz） ----------
_IDX = None


def _index():
    global _IDX
    if _IDX is not None:
        return _IDX
    out = {}
    try:
        with gzip.open(INDEX_PATH, "rt", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        raw = {}
    for sysn, entries in (raw.get("systems") or {}).items():
        if sysn not in SYSTEM_IDS:
            continue
        zh, en, norms = {}, {}, []
        for i, e in enumerate(entries):
            nz = norm(e[0] if len(e) > 0 else "")
            if nz:
                zh.setdefault(nz, []).append(i)
                norms.append((nz, i))
            ne = norm(e[1] if len(e) > 1 else "")
            if ne:
                en.setdefault(ne, []).append(i)
        out[sysn] = {"entries": entries, "zh": zh, "en": en, "norms": norms}
    _IDX = out
    return out


def _hits(mapping, s):
    seen = []
    for k in norm_variants(s):
        for i in mapping.get(k, []):
            if i not in seen:
                seen.append(i)
    return seen


def _mk_hits(pairs):
    seen, out = set(), []
    for i, ev in pairs:
        if i in seen:
            continue
        seen.add(i)
        out.append((i, ev))
    return out


def _match(sysn, stem):
    """返回 (tier, [(entry_idx, evidence), ...])；tier 为 T1/T2/T3/none。"""
    S = _index().get(sysn)
    if not S:
        return "none", []
    k = norm(stem)
    pairs = [(i, "中文名") for i in _hits(S["zh"], stem)]
    if not pairs:
        pairs = [(i, "英文名") for i in _hits(S["en"], stem)]
    if pairs:
        return "T1", _mk_hits(pairs)[:8]
    base = re.sub(r"(v\d+(?:\.\d+)*|汉化版?|中文版?|完美版?|修正版?|简体|繁体|简中|繁中|汉化|beta\d*|正式版)$", "", k)
    cand = []
    for v in (base, re.sub(r"\d+$", "", base)):
        if v and v != k:
            for i in S["zh"].get(v, []):
                if i not in cand:
                    cand.append(i)
    if cand:
        return "T2", _mk_hits([(i, "去尾数:" + v) for i in cand[:6]])
    L = len(k)
    pool = []
    if L >= 2:
        for a, i in S["norms"]:
            if len(a) >= 2 and (a in k or k in a) and abs(len(a) - L) <= max(2, L // 2):
                pool.append((abs(len(a) - L), i, a))
    if pool:
        pool.sort(key=lambda t: t[0])
        hits = []
        seen = set()
        for _, i, a in pool:
            if i in seen:
                continue
            seen.add(i)
            hits.append((i, "包含:" + a))
            if len(hits) >= 4:
                break
        return "T3", hits
    return "none", []


# ---------- 素材源探测 ----------
def _resolve_in_base(base, rel):
    b = os.path.realpath(base)
    rel = (rel or "").strip().strip("/\\")
    p = b if rel in ("", ".") else os.path.realpath(os.path.join(b, rel))
    if p != b and not p.startswith(b + os.sep):
        return None
    return p


def _probe_slots(sys_dir):
    res = {}
    for slot in SLOT_IDS:
        zp = os.path.join(sys_dir, ZIP_NAMES[slot])
        if os.path.isfile(zp):
            try:
                with zipfile.ZipFile(zp) as z:
                    n = sum(1 for i in z.infolist()
                            if not i.is_dir() and i.filename.lower().endswith(IMAGE_EXTS + (".webp",)))
                res[slot] = {"type": "zip", "path": zp, "count": n, "size": os.path.getsize(zp)}
            except Exception as e:
                res[slot] = {"type": "error", "path": zp, "count": 0, "size": 0, "error": str(e)[:80]}
            continue
        dp = os.path.join(sys_dir, SLOT_LABEL[slot])
        if os.path.isdir(dp):
            try:
                fs = [x for x in os.listdir(dp)
                      if x.lower().endswith(IMAGE_EXTS + (".webp",)) and os.path.isfile(os.path.join(dp, x))]
            except OSError:
                fs = []
            if fs:
                res[slot] = {"type": "dir", "path": dp, "count": len(fs), "size": 0}
    return res


def find_source(base, rel=None):
    rel0 = (rel or "").strip().strip("/\\")
    p = _resolve_in_base(base, rel0)
    if not p or not os.path.isdir(p):
        return {"ok": False, "dir": rel0, "abs": p or "", "systems": {},
                "error": "素材目录不存在：%s" % ("/data/" + rel0 if rel0 else "/data/")}
    systems = {}
    for sysn in SYSTEM_IDS:
        sd = os.path.join(p, SRC_FOLDERS[sysn])
        if os.path.isdir(sd):
            slots = _probe_slots(sd)
            if slots:
                systems[sysn] = slots
    if not systems:
        bn = os.path.basename(p)
        for sysn in SYSTEM_IDS:
            if bn == SRC_FOLDERS[sysn]:
                slots = _probe_slots(p)
                if slots:
                    systems[sysn] = slots
                break
    if not systems:
        return {"ok": False, "dir": rel0, "abs": p, "systems": {},
                "error": "没有在 %s 找到 GB/GBC/GBA/NDS媒体资源（或里面的 封面.zip / 实体卡带.zip / 卡带标签.zip）" % ("/data/" + rel0 if rel0 else "/data")}
    return {"ok": True, "dir": rel0, "abs": p, "systems": systems, "error": ""}


def _has_layout(p):
    for sysn in SYSTEM_IDS:
        sd = os.path.join(p, SRC_FOLDERS[sysn])
        if os.path.isdir(sd) and any(os.path.isfile(os.path.join(sd, ZIP_NAMES[s]))
                                    or os.path.isdir(os.path.join(sd, SLOT_LABEL[s])) for s in SLOT_IDS):
            return True
    return False


def autodetect(base):
    cands = ["media_src", "素材库", "素材", "media_sources", "GB GBC GBA NDS封面+实体卡带+卡带贴纸"]
    try:
        for n in sorted(os.listdir(base)):
            fp = os.path.join(base, n)
            if not os.path.isdir(fp) or n in cands:
                continue
            if n.lower() in ("media", "media_pack", "scrape", "roms_src") or "素材" in n:
                cands.append(n)
    except OSError:
        pass
    for c in cands:
        fs = find_source(base, c)
        if fs.get("ok"):
            return c, fs
    # 兜底：浅扫一层，看谁下面有 *媒体资源 目录
    try:
        for n in sorted(os.listdir(base))[:80]:
            fp = os.path.join(base, n)
            if os.path.isdir(fp) and _has_layout(fp):
                return n, find_source(base, n)
    except OSError:
        pass
    return "", {"ok": False, "dir": "", "abs": "", "systems": {}, "error": "没有自动找到素材目录"}


def _src_public(fs):
    systems = {}
    for sysn, slots in (fs.get("systems") or {}).items():
        systems[sysn] = {s: {"type": v.get("type"), "count": v.get("count", 0),
                            "size": v.get("size", 0), "error": v.get("error", "")}
                         for s, v in slots.items()}
    return {"ok": bool(fs.get("ok")), "dir": fs.get("dir", ""), "systems": systems,
            "error": fs.get("error", "")}


# ---------- 扫描卡上 ROM ----------
def _scan_roms(base):
    out = {}
    roms_root = os.path.join(base, "roms")
    for sysn in SYSTEM_IDS:
        d = os.path.join(roms_root, sysn)
        if not os.path.isdir(d):
            continue
        exts = ROM_EXTS[sysn]
        items, seen = [], set()
        for cur, dirs, files in os.walk(d):
            rel = os.path.relpath(cur, d)
            depth = 0 if rel == "." else rel.count(os.sep) + 1
            if depth >= 2:
                dirs[:] = []
            dirs[:] = [x for x in dirs if x.lower() != "media"]
            for f in sorted(files):
                low = f.lower()
                for e in exts:
                    if low.endswith(e) and len(low) > len(e):
                        stem = f[:-len(e)]
                        key = stem.lower()
                        if key in seen:
                            break
                        seen.add(key)
                        fp = os.path.join(cur, f)
                        try:
                            size = os.path.getsize(fp)
                        except OSError:
                            size = 0
                        items.append({"sys": sysn, "stem": stem, "name": f,
                                      "rel": os.path.relpath(fp, d).replace(os.sep, "/"), "size": size})
                        break
        items.sort(key=lambda it: it["rel"].lower())
        out[sysn] = items
    return out


def _scan_have(base, sysn):
    out = {}
    for slot in SLOT_IDS:
        d = os.path.join(base, "roms", sysn, "media", slot)
        m = {}
        if os.path.isdir(d):
            try:
                for n in os.listdir(d):
                    stem, ext = os.path.splitext(n)
                    if stem and ext.lower() in IMAGE_EXTS and os.path.isfile(os.path.join(d, n)):
                        m.setdefault(stem.lower(), n)
            except OSError:
                pass
        out[slot] = m
    # roms/<平台>/Imgs/ 也是封面（大小写不敏感）：有图就算已有封面，不重复刮削/写入
    sys_dir = os.path.join(base, "roms", sysn)
    idir = ""
    if _online is not None and hasattr(_online, "_imgs_dir"):
        idir = _online._imgs_dir(sys_dir)
    elif os.path.isdir(sys_dir):
        for n in os.listdir(sys_dir):
            if n.lower() == "imgs" and os.path.isdir(os.path.join(sys_dir, n)):
                idir = os.path.join(sys_dir, n)
                break
    if idir:
        try:
            for n in os.listdir(idir):
                stem, ext = os.path.splitext(n)
                if stem and ext.lower() in (".png", ".jpg", ".jpeg") and os.path.isfile(os.path.join(idir, n)):
                    out["box"].setdefault(stem.lower(), n)
        except OSError:
            pass
    return out


# ---------- 匹配计划（只读） ----------
def plan(base, src_rel=""):
    ib = _index()
    src_rel = (src_rel or "").strip().strip("/\\")
    if not src_rel:
        guess, fs = autodetect(base)
        if fs.get("ok"):
            src_rel = guess
        else:
            fs = find_source(base, src_rel)
    else:
        fs = find_source(base, src_rel)
    src_systems = fs.get("systems") or {}
    th = _online.theme_info(base) if _online is not None else {"theme": "", "entry": "", "fathead": False}
    allowed = list(SLOT_IDS)
    romsets = _scan_roms(base)
    items = []
    syssum = {}
    for sysn in SYSTEM_IDS:
        roms = romsets.get(sysn, [])
        if not roms:
            continue
        have_map = _scan_have(base, sysn)
        S = ib.get(sysn)
        avail_slots = [s for s in SLOT_IDS if s in allowed and s in src_systems.get(sysn, {})
                       and src_systems[sysn][s].get("type") in ("zip", "dir")]
        cnt = {"roms": 0, "T1": 0, "T2": 0, "T3": 0, "none": 0, "can_slots": 0, "can_roms": 0}
        for rom in roms:
            stem = rom["stem"]
            low = stem.lower()
            have = {s: low in have_map[s] for s in SLOT_IDS}
            tier, hits = _match(sysn, stem)
            cands = []
            if S is not None:
                for idx, ev in hits:
                    e = S["entries"][idx]
                    can = [s for s in avail_slots if (not have[s]) and e[2 + SLOT_IDS.index(s)]]
                    cands.append({"zh": e[0], "en": e[1] if len(e) > 1 else "", "tier": tier,
                                  "can": can, "ev": ev})
            primary = cands[0] if cands else None
            can = primary["can"] if primary else []
            sel = can if (primary and primary["tier"] == "T1") else []
            items.append({"sys": sysn, "stem": stem, "name": rom["name"], "rel": rom["rel"],
                          "size": rom["size"], "tier": tier,
                          "zh": primary["zh"] if primary else "",
                          "en": primary["en"] if primary else "",
                          "have": have, "can": can, "sel": sel, "cands": cands})
            cnt["roms"] += 1
            cnt[tier] = cnt.get(tier, 0) + 1
            if can:
                cnt["can_roms"] += 1
                cnt["can_slots"] += len(can)
        syssum[sysn] = cnt
    total = {k: sum(v.get(k, 0) for v in syssum.values())
             for k in ("roms", "T1", "T2", "T3", "none", "can_slots", "can_roms")}
    pub = _src_public(fs)
    return {"ok": True, "src": src_rel, "src_ok": pub["ok"],
            "src_error": "" if pub["ok"] else pub["error"],
            "sources": pub["systems"], "labels": SYS_LABEL, "slotLabels": SLOT_LABEL,
            "theme": th, "allowed_slots": allowed,
            "items": items, "systems": syssum, "total": total}


# ---------- 写入 ----------
def _sniff(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    return ""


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


def _write_atomic(dest_dir, fname, data):
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, fname)
    tmp = dest + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, dest)
    _fsync_dir(dest_dir)


def _read_source(srcslot, filename, handles):
    if srcslot.get("type") == "zip":
        zp = srcslot["path"]
        z = handles.get(zp)
        if z is None:
            z = zipfile.ZipFile(zp)
            handles[zp] = z
        try:
            return z.read(filename)
        except KeyError:
            base = os.path.basename(filename)
            cand = [n for n in z.namelist() if os.path.basename(n) == base]
            if not cand:
                raise
            return z.read(cand[0])
    p = os.path.join(srcslot["path"], os.path.basename(filename))
    with open(p, "rb") as f:
        return f.read()


def apply_items(base, src_rel, body):
    ib = _index()
    body = body if isinstance(body, dict) else {}
    items = body.get("items") or []
    if not isinstance(items, list) or not items:
        return {"ok": False, "error": "没有要写入的项目"}
    if len(items) > 200:
        return {"ok": False, "error": "一次最多 200 个"}
    src_rel = (src_rel or "").strip().strip("/\\") or str(body.get("src") or "").strip().strip("/\\")
    fs = find_source(base, src_rel)
    if not fs.get("ok"):
        return {"ok": False, "error": fs.get("error") or "未找到素材源"}
    base_real = os.path.realpath(base)
    src_systems = fs.get("systems") or {}
    handles = {}
    results = []
    written = skipped = failed = 0
    try:
        for it in items:
            if not isinstance(it, dict):
                failed += 1
                continue
            sysn = str(it.get("sys", "")).lower()
            stem = str(it.get("stem", ""))
            zh = str(it.get("zh", ""))
            slots = it.get("slots") or []
            if not isinstance(slots, list):
                slots = []
            if sysn not in SYSTEM_IDS:
                failed += len(slots) or 1
                results.append({"sys": sysn, "stem": stem, "slot": "", "ok": False, "msg": "未知平台"})
                continue
            if (not stem or "/" in stem or "\\" in stem or stem in (".", "..")
                    or any(ord(c) < 32 for c in stem) or len(stem) > 200):
                failed += 1
                results.append({"sys": sysn, "stem": stem, "slot": "", "ok": False, "msg": "ROM 名非法"})
                continue
            S = ib.get(sysn)
            ent = None
            if S:
                for e in S["entries"]:
                    if e and e[0] == zh:
                        ent = e
                        break
            if ent is None:
                failed += len(slots) or 1
                results.append({"sys": sysn, "stem": stem, "slot": "", "ok": False,
                                "msg": "素材库条目不存在：%s" % zh[:60]})
                continue
            for slot in slots:
                if slot not in SLOT_IDS:
                    failed += 1
                    results.append({"sys": sysn, "stem": stem, "slot": str(slot), "ok": False, "msg": "未知槽位"})
                    continue
                fn = ent[2 + SLOT_IDS.index(slot)] if len(ent) > 2 + SLOT_IDS.index(slot) else ""
                srcslot = (src_systems.get(sysn) or {}).get(slot)
                if not fn:
                    skipped += 1
                    results.append({"sys": sysn, "stem": stem, "slot": slot, "ok": False, "skip": True,
                                    "msg": "素材库缺这张图"})
                    continue
                if not srcslot or srcslot.get("type") not in ("zip", "dir"):
                    skipped += 1
                    results.append({"sys": sysn, "stem": stem, "slot": slot, "ok": False, "skip": True,
                                    "msg": "素材源缺该平台/槽位"})
                    continue
                try:
                    data = _read_source(srcslot, fn, handles)
                except Exception as e:
                    failed += 1
                    results.append({"sys": sysn, "stem": stem, "slot": slot, "ok": False,
                                    "msg": "读取失败：%s" % str(e)[:80]})
                    continue
                ext = _sniff(data)
                if not ext:
                    failed += 1
                    extra = "（WebP 需先在电脑转成 PNG/JPG）" if data[:4] == b"RIFF" else ""
                    results.append({"sys": sysn, "stem": stem, "slot": slot, "ok": False,
                                    "msg": "不是 PNG/JPG" + extra})
                    continue
                dest_dir = os.path.realpath(os.path.join(base_real, "roms", sysn, "media", slot))
                if not dest_dir.startswith(base_real + os.sep) or ".." in dest_dir.split(os.sep):
                    failed += 1
                    results.append({"sys": sysn, "stem": stem, "slot": slot, "ok": False, "msg": "路径非法"})
                    continue
                try:
                    _write_atomic(dest_dir, stem + ext, data)
                    written += 1
                    results.append({"sys": sysn, "stem": stem, "slot": slot, "ok": True, "bytes": len(data)})
                except OSError as e:
                    failed += 1
                    results.append({"sys": sysn, "stem": stem, "slot": slot, "ok": False,
                                    "msg": "写入失败：%s" % str(e)[:80]})
    finally:
        for z in handles.values():
            try:
                z.close()
            except Exception:
                pass
    try:
        os.sync()
    except Exception:
        pass
    return {"ok": True, "written": written, "skipped": skipped, "failed": failed, "results": results}


def api(path, q, body=None, base=None):
    """路由入口（仅游戏管理页内置自动刮削使用）：state / games / scrape / stop。"""
    if not base:
        return {"ok": False, "error": "这张卡没有插入或目录不存在"}
    if path == "/api/media/state":
        if _online is None:
            return {"ok": False, "error": "media_online module missing"}
        return _online.state(base)
    if path == "/api/media/games":
        if _online is None:
            return {"ok": False, "error": "media_online module missing"}
        return _online.list_games(base)
    if path == "/api/media/scrape":
        if _online is None:
            return {"ok": False, "error": "media_online module missing"}
        return _online.start_scrape(base, body, sys.modules[__name__])
    if path == "/api/media/stop":
        if _online is None:
            return {"ok": False, "error": "media_online module missing"}
        return _online.stop_scrape()
    return {"ok": False, "error": "unknown media api"}
