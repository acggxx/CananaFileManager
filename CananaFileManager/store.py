#!/usr/bin/env python3
"""商店管理（BananaOS 商店应用管理）—— CananaFileManager 网页端模块。

在线目录来自 BananaLinux 仓库（zjz1012/BananaLinux）的 store/catalog.json，安装 / 更新 /
卸载与刷新目录交给 BananaOS 自带的商店管理器（/usr/share/banana/apps/store/rocknixds-store，
RNDS_STORE_PLATFORM=banana），所以下载地址、校验、布局与掌机菜单里的 Store 完全一致。

页面：
  /store?root=...            商店管理页（在线商店 + 本地应用）
接口（都返回 JSON，图标 / 截图返回图片字节）：
  /api/store/list            在线目录 + 本地应用列表
  /api/store/run?action=...  刷新目录 / 安装 / 更新 / 卸载（后台任务）
  /api/store/job             当前后台任务进度
  /api/store/local_remove?dir=...  删除未收录在商店目录里的本地应用目录
  /api/store/icon?id=...     应用图标（商店缓存或在线拉取）
  /api/store/shot?id=...&i=0 应用截图
"""
import html
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

SELF_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.environ.get("CFM_DIR") or SELF_DIR
CACHE_DIR = os.path.abspath(os.path.join(STATE_DIR, "store-cache"))
STORE_DIR = os.environ.get("CFM_STORE_DIR") or "/data/store"
APPS_DIR = os.path.join(STORE_DIR, "apps")
TILES_DIR = os.path.join(STORE_DIR, "tiles")
GAMELIST = os.path.join(TILES_DIR, "gamelist.xml")
STORE_DATA = os.path.join(STORE_DIR, "data")
MEDIA_DIR = os.path.join(STORE_DATA, "media")
CATALOG_CACHE = os.path.join(STORE_DATA, "catalog.json")
LATEST_CACHE = os.path.join(STORE_DATA, "latest.json")
PACKAGED_CATALOG = "/usr/share/banana/apps/store/catalog.json"
DEFAULT_CATALOG_URL = "https://raw.githubusercontent.com/Bananalinux/BananaLinux/main/store/catalog.json"
RAW_BASE = os.environ.get("CFM_STORE_RAW") or DEFAULT_CATALOG_URL.rsplit("/", 1)[0]
CLI_CANDIDATES = [
    os.environ.get("CFM_STORE_CLI", ""),
    "/usr/share/banana/apps/store/rocknixds-store",
    "/usr/bin/rocknixds-store",
]
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

_STEP_RULES = [
    (r"^Looking for it$", "查找最新版本…"),
    (r"^Downloading (.+)$", "正在下载 %s…"),
    (r"^Checking it$", "校验安装包…"),
    (r"^Installing (.+)$", "正在安装 %s…"),
    (r"^Setting it up$", "运行安装后配置…"),
    (r"^Adding it to the menu$", "写入掌机菜单…"),
    (r"^Putting it back on the menu$", "恢复到掌机菜单…"),
    (r"^Taking it off the menu$", "从掌机菜单移除…"),
    (r"^Running its installer$", "运行应用自带的安装程序…"),
    (r"^Its setup script failed \((\d+)\)$", "应用的安装后脚本失败（退出码 %s）"),
]

_FAIL_RULES = [
    (r"^Store is busy with another job$", "商店正忙：另一个商店任务正在进行，请稍后再试"),
    (r"^The Store is busy with another job$", "商店正忙：另一个商店任务正在进行，请稍后再试"),
    (r"^Download failed$", "下载失败：网络不通，或 GitHub 访问受限"),
    (r"^No network$", "无法联网获取版本信息"),
    (r"^No release yet$", "这个应用还没有可下载的发布版本"),
    (r"^Download damaged$", "安装包校验失败（sha256 不匹配），可能下载不完整"),
    (r"^Package damaged$", "安装包已损坏，无法解压"),
    (r"^Package incomplete$", "安装包内容不完整"),
    (r"^Wrong version inside$", "安装包里的版本与发布版本不一致"),
    (r"^Wrong app inside$", "安装包里的应用与目录条目不一致"),
    (r"^No checksum published for it$", "发布页没有提供校验值，无法校验安装包"),
    (r"^Not enough space$", "存储卡空间不足"),
    (r"^Not made for this handheld$", "这个应用不支持当前掌机机型"),
    (r"^Needs BananaOS (.+)$", "需要 BananaOS %s 或更高版本"),
    (r"^Needs a newer BananaOS$", "需要更新的 BananaOS 系统"),
    (r"^It's running: quit it first$", "应用正在运行，请先退出它再操作"),
    (r"^Its installer failed \((\d+)\)$", "应用自带的安装程序失败（退出码 %s）"),
    (r"^Not in this BananaOS$", "当前系统里没有这个内置应用"),
    (r"^The Store doesn't remove itself.*$", "商店本体不能从这里卸载"),
]


def _q1(q, name, default=""):
    v = (q or {}).get(name)
    if isinstance(v, list):
        return v[0] if v else default
    return v if isinstance(v, str) else default


def _find_cli():
    for c in CLI_CANDIDATES:
        if c and os.path.isfile(c):
            return c
    return None


def _cli_env():
    e = dict(os.environ)
    e["RNDS_STORE_PLATFORM"] = "banana"
    e["PYTHONIOENCODING"] = "utf-8"
    e["PYTHONUNBUFFERED"] = "1"
    return e


def _json(obj, code=200):
    b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return code, "application/json; charset=utf-8", b


def _img_type(b):
    if not b:
        return ""
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if b[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"
    if b[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return ""


def _human(n):
    try:
        n = float(n)
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return ("%d %s" % (n, u)) if u in ("B", "KB") else ("%.1f %s" % (n, u))
        n /= 1024.0
    return ""


def _step_zh(msg):
    msg = (msg or "").strip()
    for pat, rep in _STEP_RULES:
        m = re.match(pat, msg)
        if m:
            try:
                return rep % m.groups() if m.groups() else rep
            except TypeError:
                return rep
    return msg


def _fail_zh(msg):
    msg = (msg or "").strip()
    for pat, rep in _FAIL_RULES:
        m = re.match(pat, msg)
        if m:
            try:
                return rep % m.groups() if m.groups() else rep
            except TypeError:
                return rep
    return msg


def _load_catalog():
    for p in (CATALOG_CACHE, PACKAGED_CATALOG):
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and isinstance(d.get("apps"), list):
                return d
        except Exception:
            pass
    return {"apps": []}


def _catalog_map():
    return {a.get("id"): a for a in _load_catalog().get("apps", []) if isinstance(a, dict) and a.get("id")}


def _raw_url(ref):
    ref = (ref or "").strip()
    if ref.startswith("http://") or ref.startswith("https://") or ref.startswith("file://"):
        return ref
    return RAW_BASE + "/" + ref.lstrip("/")


def _fetch(url, timeout=15, limit=8 << 20):
    """拉取在线资源：优先用 curl（掌机上比 Python 的 TLS 更稳，先 IPv4 再默认），失败退回 urllib。"""
    if not url:
        return None
    if url.startswith("file://"):
        try:
            p = urllib.request.url2pathname(urllib.parse.urlparse(url).path)
            if os.path.isfile(p) and os.path.getsize(p) <= limit:
                with open(p, "rb") as f:
                    return f.read()
        except Exception:
            pass
        return None
    if not (url.startswith("http://") or url.startswith("https://")):
        return None
    for extra in (["-4"], []):
        try:
            r = subprocess.run(
                ["curl", "-fsSL", "--max-time", str(timeout), "-A", "CananaFileManager/1.0.1"] + extra + [url],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout + 6,
            )
            if r.returncode == 0 and r.stdout:
                if len(r.stdout) <= limit:
                    return r.stdout
                return None
        except Exception:
            pass
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "CananaFileManager/1.0.1"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(limit + 1)
            return data if len(data) <= limit else None
    except Exception:
        return None


def _cache_read(path):
    try:
        if os.path.isfile(path) and os.path.getsize(path) <= (8 << 20):
            with open(path, "rb") as f:
                return f.read()
    except OSError:
        pass
    return None


def _cache_write(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp-%d" % os.getpid()
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except OSError:
        pass


# ---------- 商店管理器（rocknixds-store）调用 ----------
def _cli_list():
    """跑一次 `rocknixds-store list` 并解析。返回 (apps, descs, notes, stamp, err)。"""
    cli = _find_cli()
    if not cli:
        return None, {}, {}, 0, "没有找到 BananaOS 商店管理器（rocknixds-store）"
    try:
        r = subprocess.run([sys.executable or "python3", cli, "list"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=25, env=_cli_env())
    except subprocess.TimeoutExpired:
        return None, {}, {}, 0, "商店管理器响应超时"
    except Exception as e:
        return None, {}, {}, 0, "商店管理器无法运行：%s" % e
    if r.returncode != 0:
        tail = (r.stderr or r.stdout or b"").decode("utf-8", "replace").strip().splitlines()
        return None, {}, {}, 0, "商店管理器返回错误：%s" % (tail[-1] if tail else ("代码 %d" % r.returncode))
    text = (r.stdout or b"").decode("utf-8", "replace")
    apps, descs, notes, stamp = [], {}, {}, 0
    for line in text.splitlines():
        parts = line.split("\t")
        if not parts:
            continue
        k = parts[0]
        try:
            if k == "CATALOG" and len(parts) >= 3:
                stamp = int(parts[2])
            elif k == "APP" and len(parts) >= 13:
                try:
                    size = int(parts[8])
                except ValueError:
                    size = 0
                apps.append({
                    "id": parts[1], "kind": parts[2], "name": parts[3], "developer": parts[4],
                    "have": parts[5], "new": parts[6], "state": parts[7], "size": size,
                    "summary": parts[9], "accent": parts[10], "genre": parts[11], "players": parts[12],
                })
            elif k == "DESC" and len(parts) >= 3:
                descs[parts[1]] = parts[2]
            elif k == "NOTES" and len(parts) >= 3:
                notes[parts[1]] = parts[2]
        except Exception:
            continue
    return apps, descs, notes, stamp, ""


def _state_zh(a):
    st = a.get("state") or ""
    if st == "install":
        return "可安装"
    if st == "update":
        return "可更新"
    if st == "installed":
        return "已安装"
    if st == "unsupported":
        return "本机不支持"
    if st == "unavailable":
        return "暂无安装包"
    if st.startswith("needs-"):
        return "需要系统 %s" % st[6:]
    return st or "未知"


# ---------- 本地目录（/data/store/apps 与磁贴） ----------
def _read_gamelist():
    entries = []
    try:
        root = ET.parse(GAMELIST).getroot()
    except Exception:
        return entries
    for g in root.findall("game"):
        def gv(tag):
            e = g.find(tag)
            return (e.text or "") if e is not None else ""
        pth = gv("path")
        tile = pth[2:] if pth.startswith("./") else pth.lstrip("./")
        entries.append({"tile": tile, "name": gv("name"), "desc": gv("desc"),
                        "image": gv("image"), "developer": gv("developer")})
    return entries


def _tile_targets():
    """磁贴脚本名 -> 它启动的 /data/store/apps/<目录名>"""
    res = {}
    try:
        names = os.listdir(TILES_DIR)
    except OSError:
        return res
    for fn in names:
        if not fn.endswith(".sh"):
            continue
        try:
            with open(os.path.join(TILES_DIR, fn), encoding="utf-8", errors="replace") as f:
                txt = f.read(4096)
        except OSError:
            continue
        m = re.search(r"/data/store/apps/([A-Za-z0-9._-]+)/", txt)
        if m:
            res[fn] = m.group(1)
    return res


def _safe_tiles_path(rel):
    rel = (rel or "").strip()
    while rel.startswith("./"):
        rel = rel[2:]
    if not rel:
        return None
    p = rel if os.path.isabs(rel) else os.path.join(TILES_DIR, rel)
    try:
        rp = os.path.realpath(p)
        root = os.path.realpath(TILES_DIR)
    except OSError:
        return None
    if rp.startswith(root + os.sep) and os.path.isfile(rp):
        return rp
    return None


def _dir_size(path):
    total = 0
    try:
        stack = [path]
        while stack:
            d = stack.pop()
            try:
                with os.scandir(d) as it:
                    for e in it:
                        try:
                            if e.is_symlink():
                                continue
                            if e.is_dir(follow_symlinks=False):
                                stack.append(e.path)
                            elif e.is_file(follow_symlinks=False):
                                total += e.stat(follow_symlinks=False).st_size
                        except OSError:
                            continue
            except OSError:
                continue
    except Exception:
        pass
    return total


def _extras(cat_ids):
    """本地 /data/store/apps 里不在商店目录中的目录。"""
    try:
        dirs = sorted(os.listdir(APPS_DIR))
    except OSError:
        return []
    entries = {e["tile"]: e for e in _read_gamelist()}
    tiles = _tile_targets()
    out = []
    for name in dirs:
        if name in cat_ids or name.startswith("."):
            continue
        p = os.path.join(APPS_DIR, name)
        if not os.path.isdir(p):
            continue
        tile_fn = next((fn for fn, d in tiles.items() if d == name), "")
        ent = entries.get(tile_fn, {}) if tile_fn else {}
        ver = ""
        for vf in ("VERSION", "version"):
            try:
                with open(os.path.join(p, vf), encoding="utf-8", errors="replace") as f:
                    t = f.read().strip()
                if 0 < len(t) <= 40 and "\n" not in t:
                    ver = t
                    break
            except OSError:
                pass
        size = _dir_size(p)
        out.append({
            "id": name,
            "name": ent.get("name") or name,
            "desc": ent.get("desc") or "",
            "version": ver,
            "size": size,
            "size_text": _human(size),
            "tile": tile_fn,
            "self": os.path.realpath(p) == os.path.realpath(SELF_DIR),
            "icon": "/api/store/icon?id=" + urllib.parse.quote(name, safe=""),
        })
    return out


def _extra_image(ident):
    """未收录应用的图标：从磁贴的 gamelist 条目找图片，找不到再看 images/<dir>-icon-256.png。"""
    entries = {e["tile"]: e for e in _read_gamelist()}
    tiles = _tile_targets()
    tile_fn = next((fn for fn, d in tiles.items() if d == ident), "")
    if tile_fn and entries.get(tile_fn, {}).get("image"):
        p = _safe_tiles_path(entries[tile_fn]["image"])
        if p:
            b = _cache_read(p)
            if b and _img_type(b):
                return b
    for cand in ("%s-icon-256.png" % ident, "%s-icon.png" % ident, "%s-image.png" % ident):
        p = _safe_tiles_path(os.path.join("images", cand))
        if p:
            b = _cache_read(p)
            if b and _img_type(b):
                return b
    return None


# ---------- 后台任务（安装 / 更新 / 卸载 / 刷新） ----------
_JOB_LOCK = threading.Lock()
_JOB = {
    "id": 0, "action": "", "app": "", "name": "", "state": "idle",
    "steps": [], "result": "", "error": "", "t0": 0.0, "t1": 0.0,
}


def _job_snapshot():
    with _JOB_LOCK:
        j = dict(_JOB)
        j["steps"] = [dict(s) for s in _JOB["steps"]]
        t_end = j["t1"] or time.time()
        j["elapsed"] = round(max(0.0, t_end - j["t0"]), 1) if j["t0"] else 0.0
        return j


_JOB_ACTIONS = {
    "refresh": "刷新商店目录",
    "install": "安装应用",
    "update": "更新应用",
    "remove": "卸载应用",
}


def _start_job(action, ident, name, cmd):
    global _JOB_ID
    with _JOB_LOCK:
        if _JOB["state"] == "running":
            return False, "已有商店任务正在进行，请等它结束"
        _JOB_ID = _JOB.get("id", 0) + 1
        _JOB.update({
            "id": _JOB_ID, "action": action, "app": ident, "name": name, "state": "running",
            "steps": [], "result": "", "error": "", "t0": time.time(), "t1": 0.0,
        })
        th = threading.Thread(target=_job_worker, args=(action, cmd), daemon=True)
        th.start()
    return True, ""


def _snapshot_latest():
    """刷新前记下 latest.json 里各应用已知的最新版本，刷新后用来补回 GitHub 连不上时丢掉的条目。"""
    try:
        with open(LATEST_CACHE, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return {}
    apps = d.get("apps") if isinstance(d, dict) else None
    return dict(apps) if isinstance(apps, dict) else {}


def _restore_latest(old_apps):
    """把刷新前已知、刷新后消失的版本条目补回 latest.json；返回补回的条数。"""
    if not old_apps:
        return 0
    try:
        with open(LATEST_CACHE, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return 0
    apps = d.get("apps") if isinstance(d, dict) else None
    if not isinstance(apps, dict):
        return 0
    added = 0
    for k, v in old_apps.items():
        if k not in apps and isinstance(v, dict) and v.get("version"):
            apps[k] = v
            added += 1
    if not added:
        return 0
    tmp = LATEST_CACHE + ".cfm-tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, LATEST_CACHE)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return 0
    return added


def _job_add_step(kind, text):
    with _JOB_LOCK:
        _JOB["steps"].append({"kind": kind, "text": text})


def _job_finish(state, result="", error=""):
    with _JOB_LOCK:
        _JOB["state"] = state
        _JOB["result"] = result
        _JOB["error"] = error
        _JOB["t1"] = time.time()


def _job_worker(action, cmd):
    saw_done = False
    done_val = ""
    fail_msg = ""
    saw_ok = False
    saw_offline = False
    err = ""
    old_latest = {}
    if action == "refresh":
        old_latest = _snapshot_latest()
        _job_add_step("info", "正在连接 GitHub 检查各应用版本…（网络慢时可能要等一两分钟）")
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, env=_cli_env())
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            if line.startswith("STEP "):
                _job_add_step("step", _step_zh(line[5:]))
            elif line == "DONE" or line.startswith("DONE "):
                saw_done = True
                done_val = line[5:].strip()
            elif line.startswith("FAIL "):
                fail_msg = line[5:].strip()
            elif line == "OK":
                saw_ok = True
            elif line == "OFFLINE":
                saw_offline = True
        rc = proc.wait()
    except Exception as e:
        err = str(e)
        rc = -1

    if action == "refresh":
        if saw_ok and rc == 0:
            kept = _restore_latest(old_latest)
            if kept:
                _job_add_step("info", "已保留 %d 个应用的本地缓存版本（这次没能连上 GitHub 检查它们）" % kept)
            _job_finish("done", "商店目录已刷新")
        elif saw_offline:
            _job_finish("fail", error="无法连接商店目录（网络离线或 GitHub 访问超时），已保留本地缓存")
        elif fail_msg:
            _job_finish("fail", error=_fail_zh(fail_msg))
        else:
            _job_finish("fail", error=err or "刷新失败（退出码 %s）" % rc)
        return

    if saw_done:
        if action == "remove":
            _job_finish("done", "已卸载")
        elif action == "update":
            _job_finish("done", "已更新到 %s" % done_val)
        else:
            _job_finish("done", "已安装 %s" % done_val)
        return
    if fail_msg:
        _job_finish("fail", error=_fail_zh(fail_msg))
        return
    _job_finish("fail", error=err or ("商店管理器没有返回结果（退出码 %s）" % rc))


def _run(q):
    action = _q1(q, "action")
    ident = _q1(q, "id").strip()
    cli = _find_cli()
    if not cli:
        return _json({"ok": False, "error": "没有找到 BananaOS 商店管理器（rocknixds-store）"}, 400)
    cmap = _catalog_map()
    if action == "refresh":
        cmd = [sys.executable or "python3", cli, "refresh"]
        ask = _JOB_ACTIONS["refresh"]
        ok, err = _start_job("refresh", "", "", cmd)
        if not ok:
            return _json({"ok": False, "error": err}, 409)
        return _json({"ok": True, "job": _job_snapshot()})
    if action not in ("install", "update", "remove"):
        return _json({"ok": False, "error": "未知操作"}, 400)
    if not ID_RE.match(ident):
        return _json({"ok": False, "error": "应用 ID 无效"}, 400)
    if cmap and ident not in cmap:
        return _json({"ok": False, "error": "商店目录里没有这个应用"}, 404)
    if action == "remove":
        cmd = [sys.executable or "python3", cli, "remove", ident]
    else:
        cmd = [sys.executable or "python3", cli, "install", ident]
    c = cmap.get(ident, {})
    name = c.get("name") or ident
    ok, err = _start_job(action, ident, name, cmd)
    if not ok:
        return _json({"ok": False, "error": err}, 409)
    return _json({"ok": True, "job": _job_snapshot()})


# ---------- 删除未收录在商店目录里的本地目录 ----------
def _save_gamelist(root):
    try:
        st = os.stat(GAMELIST)
        mode = st.st_mode & 0o7777
    except OSError:
        mode = None
    try:
        ET.indent(root, space="\t")
    except Exception:
        pass
    body = ET.tostring(root, encoding="utf-8", xml_declaration=False)
    data = b"<?xml version='1.0' encoding='utf-8'?>\n" + body + b"\n"
    tmp = GAMELIST + ".cfm-tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    if mode is not None:
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
    os.replace(tmp, GAMELIST)


def _local_remove(q):
    d = _q1(q, "dir").strip()
    if not ID_RE.match(d):
        return _json({"ok": False, "error": "目录名无效"}, 400)
    cmap = _catalog_map()
    if d in cmap:
        return _json({"ok": False, "error": "这是商店目录里的应用，请用「卸载」交给商店管理器处理"}, 400)
    target = os.path.join(APPS_DIR, d)
    if not os.path.isdir(target) or os.path.islink(target):
        return _json({"ok": False, "error": "目录不存在"}, 404)
    rp = os.path.realpath(target)
    if os.path.dirname(rp) != os.path.realpath(APPS_DIR):
        return _json({"ok": False, "error": "目录不在商店应用目录内"}, 400)
    if rp == os.path.realpath(SELF_DIR):
        return _json({"ok": False, "error": "不能卸载正在运行的 CananaFileManager 自身"}, 403)

    removed_tiles = set()
    try:
        for fn in os.listdir(TILES_DIR):
            if not fn.endswith(".sh"):
                continue
            p = os.path.join(TILES_DIR, fn)
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    txt = f.read()
            except OSError:
                continue
            if re.search(r"/data/store/apps/" + re.escape(d) + r"(?:/|\b)", txt):
                removed_tiles.add(fn)
                try:
                    os.remove(p)
                except OSError:
                    pass
    except OSError:
        pass

    removed_imgs = []
    if removed_tiles and os.path.isfile(GAMELIST):
        try:
            tree = ET.parse(GAMELIST)
            root = tree.getroot()
            remaining_imgs = set()
            for g in list(root.findall("game")):
                pe = g.find("path")
                pth = (pe.text or "") if pe is not None else ""
                tile = pth[2:] if pth.startswith("./") else pth.lstrip("./")
                ie = g.find("image")
                img = (ie.text or "") if ie is not None else ""
                if tile in removed_tiles:
                    if img:
                        removed_imgs.append(img)
                    root.remove(g)
                elif img:
                    sp = _safe_tiles_path(img)
                    if sp:
                        remaining_imgs.add(os.path.realpath(sp))
            _save_gamelist(root)
            for img in removed_imgs:
                sp = _safe_tiles_path(img)
                if sp and os.path.realpath(sp) not in remaining_imgs:
                    try:
                        os.remove(sp)
                    except OSError:
                        pass
        except Exception:
            pass

    try:
        shutil.rmtree(target)
    except OSError as e:
        return _json({"ok": False, "error": "删除失败：%s" % e}, 500)
    return _json({"ok": True, "removed": d, "tiles": sorted(removed_tiles)})


# ---------- 图标 / 截图 ----------
def _icon(q):
    ident = _q1(q, "id").strip()
    if not ID_RE.match(ident):
        return 404, "image/png", b""
    cands = [
        os.path.join(MEDIA_DIR, ident, "icon.png"),
        os.path.join(CACHE_DIR, "icons", ident),
    ]
    for p in cands:
        b = _cache_read(p)
        if b:
            t = _img_type(b)
            if t:
                return 200, t, b
    c = _catalog_map().get(ident)
    if c:
        ref = c.get("icon") or ""
        if ref:
            b = _fetch(_raw_url(ref), timeout=12, limit=4 << 20)
            if b and _img_type(b):
                _cache_write(cands[1], b)
                return 200, _img_type(b), b
        return 404, "image/png", b""
    b = _extra_image(ident)
    if b:
        return 200, _img_type(b) or "image/png", b
    return 404, "image/png", b""


def _shot(q):
    ident = _q1(q, "id").strip()
    if not ID_RE.match(ident):
        return 404, "image/png", b""
    c = _catalog_map().get(ident) or {}
    shots = c.get("screenshots") or []
    try:
        idx = int(_q1(q, "i", "0"))
    except ValueError:
        idx = 0
    if idx < 0 or idx >= len(shots):
        return 404, "image/png", b""
    cache_path = os.path.join(CACHE_DIR, "shots", "%s_%d" % (ident, idx))
    b = _cache_read(cache_path)
    if b and _img_type(b):
        return 200, _img_type(b), b
    b = _fetch(_raw_url(shots[idx]), timeout=20, limit=6 << 20)
    if b and _img_type(b):
        _cache_write(cache_path, b)
        return 200, _img_type(b), b
    return 404, "image/png", b""


# ---------- 列表 ----------
def api_list():
    cli = _find_cli()
    cmap = _catalog_map()
    apps, descs, notes, stamp, err = _cli_list()
    out_apps = []
    if apps is not None:
        for a in apps:
            c = cmap.get(a["id"], {})
            req = c.get("requires") or {}
            size = a.get("size") or 0
            out_apps.append({
                "id": a["id"], "name": a["name"], "kind": a.get("kind", "app"),
                "developer": a.get("developer", ""), "genre": a.get("genre", ""),
                "players": a.get("players", ""),
                "have": a.get("have", ""), "new": a.get("new", ""),
                "state": a.get("state", ""), "state_zh": _state_zh(a),
                "size": size, "size_text": _human(size),
                "summary": a.get("summary", ""), "desc": descs.get(a["id"], c.get("description", "")),
                "notes": notes.get(a["id"], ""), "accent": a.get("accent", ""),
                "builtin": bool(c.get("builtin")),
                "devices": c.get("devices") or [],
                "requires_os": req.get("bananaos", ""),
                "shots": len(c.get("screenshots") or []),
                "icon": "/api/store/icon?id=" + urllib.parse.quote(a["id"], safe="")
                        + "&v=" + urllib.parse.quote(a.get("have") or a.get("new") or "", safe=""),
            })
    extras = _extras(set(cmap.keys()) | {a["id"] for a in (apps or [])})
    inst = sum(1 for a in out_apps if a["have"])
    upd = sum(1 for a in out_apps if a["state"] == "update")
    res = {
        "ok": True, "cli": bool(cli), "cli_error": err, "catalog_time": stamp,
        "apps": out_apps, "extras": extras,
        "counts": {"online": len(out_apps), "installed": inst, "updates": upd, "extras": len(extras)},
        "job": _job_snapshot(),
    }
    if not cli:
        res["cli_error"] = err or "没有找到 BananaOS 商店管理器（rocknixds-store）"
    return _json(res)


def api(path, q):
    """返回 (code, content_type, body) 或 None。"""
    try:
        if path == "/api/store/list":
            return api_list()
        if path == "/api/store/icon":
            return _icon(q)
        if path == "/api/store/shot":
            return _shot(q)
        if path == "/api/store/run":
            return _run(q)
        if path == "/api/store/job":
            return _json({"ok": True, "job": _job_snapshot()})
        if path == "/api/store/local_remove":
            return _local_remove(q)
    except Exception as e:
        return _json({"ok": False, "error": str(e)}, 500)
    return None


# ---------- 页面 ----------
STORE_TPL = r"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>商店管理 · 香蕉全能管理器</title>
<script>try{if(localStorage.getItem('bfm_theme')==='1')document.documentElement.className='dark'}catch(e){}</script>
<style>
*{box-sizing:border-box}
:root{--bg:#f5f6f8;--card:#fff;--line:#e3e8ef;--text:#222;--muted:#7a8fa6;--head:#1b1f24;--accent:#3a7bd5;--accent2:#2f6ac0;
 --soft:#eef3f9;--softline:#dbe5f0;--chiptext:#33516e;--btnb:#ccd2da;--btnh:#eef5fd;--btnc:#1a4d80;
 --ok:#1d5c34;--okbg:#e9f7ee;--okline:#bfe3cd;--warn:#7a5312;--warnbg:#fff4e0;--warnline:#f3d9a4;
 --bad:#8c2b2b;--badbg:#fdecec;--badline:#f2c5c5;--need:#1a4d80;--needbg:#e8f1ff;--needline:#b9d4f5;
 --mutec:#5b6b7b;--mutebg:#f1f4f8;--muteline:#e0e7ef;--shadow:0 1px 3px #0000000d;--mask:#0008}
html.dark{--bg:#11161c;--card:#1a212a;--line:#2c3642;--text:#dfe6ee;--muted:#8b9aab;--head:#0e1218;--accent:#3a7bd5;--accent2:#2f6ac0;
 --soft:#223041;--softline:#2f4256;--chiptext:#a9c4df;--btnb:#33404e;--btnh:#2b3746;--btnc:#dfe6ee;
 --ok:#8fe0a8;--okbg:#17331f;--okline:#255238;--warn:#f0d08a;--warnbg:#3a2f14;--warnline:#5c4a1f;
 --bad:#f0a3a3;--badbg:#3a1d1d;--badline:#5c2d2d;--need:#9ec8f5;--needbg:#1b2f47;--needline:#2d4d70;
 --mutec:#8b9aab;--mutebg:#232c37;--muteline:#33404e;--shadow:none;--mask:#000a}
body{margin:0;font:14px -apple-system,system-ui,"Segoe UI",sans-serif;background:var(--bg);color:var(--text)}
header{background:var(--head);color:#fff;padding:10px 16px;display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header h1{font-size:16px;margin:0 12px 0 0}
header .sp{flex:1}
.root{color:#9fb4c9;text-decoration:none;padding:5px 10px;border-radius:5px}
.root:hover{color:#fff}
.root.active,.libtag{background:var(--accent);color:#fff;padding:5px 10px;border-radius:5px}
.wk{background:#2b333c;color:#cfe0f2;border:1px solid #3d4a58;border-radius:6px;padding:5px 10px;font-size:12px;cursor:pointer;text-decoration:none;font-family:inherit}
.wk:hover{background:#36404c}
main{max-width:1180px;margin:16px auto;padding:0 14px 44px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:13px 15px;margin:12px 0;box-shadow:var(--shadow)}
.hero{display:flex;gap:14px;align-items:flex-start;justify-content:space-between;flex-wrap:wrap}
.hero h2{font-size:16px;margin:0 0 6px;color:var(--need)}
.hint{color:var(--muted);font-size:12px;line-height:1.65}
.chips{display:flex;gap:7px;flex-wrap:wrap;margin-top:9px}
.chip{background:var(--soft);border:1px solid var(--softline);color:var(--chiptext);border-radius:999px;padding:3px 10px;font-size:12px;white-space:nowrap}
.chip b{font-weight:600}
.chip.ok{background:var(--okbg);border-color:var(--okline);color:var(--ok)}
.chip.warn{background:var(--warnbg);border-color:var(--warnline);color:var(--warn)}
.chip.bad{background:var(--badbg);border-color:var(--badline);color:var(--bad)}
.btn{padding:8px 12px;border:1px solid var(--btnb);border-radius:8px;background:var(--card);color:var(--btnc);cursor:pointer;font-size:13px;font-family:inherit;line-height:1.2}
.btn:hover{background:var(--btnh);border-color:#a9c6e5}
.btn.pri{background:var(--accent);border-color:var(--accent);color:#fff}
.btn.pri:hover{background:var(--accent2)}
.btn.sm{padding:5px 9px;font-size:12px;border-radius:6px;white-space:nowrap}
.btn.danger-ghost{color:#b03a2e;border-color:#e6b8b3}
.btn.danger-ghost:hover{background:#fdeeec}
html.dark .btn.danger-ghost{color:#f0a3a3;border-color:#5c2d2d}
html.dark .btn.danger-ghost:hover{background:#3a1d1d}
.btn:disabled{opacity:.45;cursor:not-allowed}
.btn.pri:disabled{opacity:.55}
.banner{display:none;margin:10px 0;padding:9px 12px;border-radius:10px;background:var(--warnbg);border:1px solid var(--warnline);color:var(--warn);font-size:12.5px;line-height:1.6}
.banner.on{display:block}
.banner.err{background:var(--badbg);border-color:var(--badline);color:var(--bad)}
.tabs{display:flex;gap:8px;margin:14px 0 10px;flex-wrap:wrap}
.tab{padding:8px 14px;border-radius:9px;border:1px solid var(--line);background:var(--card);color:var(--text);cursor:pointer;font:inherit;font-size:13.5px}
.tab.on{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:600}
.tab .n{opacity:.75;font-size:12px;margin-left:3px}
.toolbar{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:10px}
input[type=search]{flex:1 1 220px;min-width:160px;padding:8px 11px;border:1px solid var(--btnb);border-radius:8px;background:var(--card);color:var(--text);font:inherit;font-size:13.5px}
input[type=search]:focus{outline:2px solid var(--accent);outline-offset:-1px}
.filters{display:flex;gap:6px;flex-wrap:wrap}
.fchip{border:1px solid var(--softline);background:var(--soft);color:var(--chiptext);border-radius:999px;padding:4px 11px;font-size:12px;cursor:pointer;font-family:inherit}
.fchip.on{background:var(--accent);border-color:var(--accent);color:#fff}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:10px}
.acard{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:11px 12px;display:flex;gap:11px;cursor:pointer;transition:border-color .15s,box-shadow .15s;box-shadow:var(--shadow);min-height:118px}
.acard:hover{border-color:#a9c6e5}
.icon{width:58px;height:58px;flex:none;border-radius:12px;background:var(--soft);overflow:hidden;display:flex;align-items:center;justify-content:center;position:relative}
.icon img{width:100%;height:100%;object-fit:contain;display:block}
.icon.noimg::after{content:"🧩";font-size:24px;opacity:.55}
.icon.sm{width:44px;height:44px;border-radius:10px}
.icon.big{width:82px;height:82px;border-radius:16px}
.amain{flex:1;min-width:0;display:flex;flex-direction:column}
.atop{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.aname{font-size:14.5px;font-weight:600;line-height:1.3;word-break:break-word}
.adev{font-size:11.5px;color:var(--muted);margin-top:2px}
.asum{font-size:12px;color:var(--muted);line-height:1.5;margin-top:5px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.afoot{display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap;margin-top:auto;padding-top:8px}
.aver{font-size:11.5px;color:var(--muted);font-variant-numeric:tabular-nums}
.aacts{display:flex;gap:5px;flex-wrap:wrap;justify-content:flex-end}
.tag{display:inline-block;font-size:11px;padding:1px 7px;border-radius:4px;border:1px solid transparent;white-space:nowrap;line-height:1.55}
.tag.ok{background:var(--okbg);border-color:var(--okline);color:var(--ok)}
.tag.warn{background:var(--warnbg);border-color:var(--warnline);color:var(--warn)}
.tag.need{background:var(--needbg);border-color:var(--needline);color:var(--need)}
.tag.bad{background:var(--badbg);border-color:var(--badline);color:var(--bad)}
.tag.mute{background:var(--mutebg);border-color:var(--muteline);color:var(--mutec)}
.sec{font-size:12.5px;color:var(--muted);margin:14px 0 6px;font-weight:600;letter-spacing:.2px}
.lwrap{background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:hidden;box-shadow:var(--shadow)}
.lrow{display:flex;align-items:center;gap:11px;padding:10px 12px;border-bottom:1px solid var(--line)}
.lrow:last-child{border-bottom:0}
.lmain{flex:1;min-width:0}
.lname{font-size:13.5px;font-weight:600;word-break:break-word;display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.lsub{font-size:11.5px;color:var(--muted);margin-top:3px;line-height:1.5;word-break:break-all}
.lsub code{font-family:ui-monospace,Consolas,monospace;font-size:11px}
.lacts{display:flex;gap:5px;flex-wrap:wrap;justify-content:flex-end;flex:none}
.empty{padding:26px 12px;text-align:center;color:var(--muted);font-size:13px;line-height:1.7}
#toast{position:fixed;left:50%;bottom:26px;transform:translate(-50%,16px);background:#1b2430;color:#fff;padding:10px 16px;border-radius:10px;font-size:13px;opacity:0;pointer-events:none;transition:.2s;z-index:500;max-width:90vw;text-align:center}
#toast.on{opacity:.96;transform:translate(-50%,0)}
.mask{position:fixed;inset:0;background:var(--mask);display:none;align-items:center;justify-content:center;z-index:400;padding:16px}
.mask.on{display:flex}
.dlg{background:var(--card);border:1px solid var(--line);border-radius:14px;width:100%;max-width:600px;max-height:88vh;display:flex;flex-direction:column;padding:15px 17px;box-shadow:0 14px 44px #0006}
.dlg h3{margin:0 0 8px;font-size:15.5px;color:var(--need)}
.dbody{overflow:auto;font-size:13px;line-height:1.7;flex:1;min-height:0}
.dfoot{display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap;margin-top:12px}
.dhead{display:flex;gap:13px;align-items:center;flex-wrap:wrap}
.dhead .dn{flex:1;min-width:150px}
.dhead .dn .t{font-size:17px;font-weight:700;line-height:1.3}
.dhead .dn .s{font-size:12px;color:var(--muted);margin-top:3px}
.dmeta{display:flex;gap:6px;flex-wrap:wrap;margin-top:10px}
.shots{display:flex;gap:8px;overflow-x:auto;padding:2px 0 6px;margin-top:8px}
.shots img{height:150px;border-radius:8px;border:1px solid var(--line);background:var(--soft);flex:none;object-fit:cover}
.block{margin-top:12px}
.block h4{margin:0 0 4px;font-size:12.5px;color:var(--muted);font-weight:600}
.text{white-space:pre-wrap;word-break:break-word;font-size:13px;line-height:1.72}
.warnbox{margin-top:10px;padding:8px 10px;border-radius:8px;background:var(--warnbg);border:1px solid var(--warnline);color:var(--warn);font-size:12.5px;line-height:1.6}
.jobdlg{max-width:520px}
.jobhead{display:flex;align-items:center;gap:10px}
.jobhead h3{margin:0;flex:1;font-size:15px;color:var(--need)}
.jobapp{font-size:12.5px;color:var(--muted);margin-top:3px}
.spin{width:18px;height:18px;border:2.5px solid var(--softline);border-top-color:var(--accent);border-radius:50%;animation:sp 0.8s linear infinite;flex:none}
.spin.ok{border-color:var(--okline);border-top-color:var(--ok);animation:none;position:relative}
.spin.ok::after{content:"✓";position:absolute;inset:-4px 0 0 2px;font-size:13px;color:var(--ok);font-weight:700}
.spin.fail{border-color:var(--badline);border-top-color:var(--bad);animation:none;position:relative}
.spin.fail::after{content:"✕";position:absolute;inset:-4px 0 0 3px;font-size:12px;color:var(--bad);font-weight:700}
@keyframes sp{to{transform:rotate(360deg)}}
.jsteps{overflow:auto;max-height:46vh;margin:10px 0 4px;padding:9px 11px;border-radius:10px;background:var(--soft);border:1px solid var(--softline);font-size:12.5px;line-height:1.8;color:var(--chiptext)}
.jstep{padding:1px 0;word-break:break-word}
.jstep.dim{opacity:.7}
.jstate{margin-top:8px;font-size:13px;font-weight:600;padding:8px 10px;border-radius:8px;display:none;line-height:1.6}
.jstate.on{display:block}
.jstate.ok{background:var(--okbg);border:1px solid var(--okline);color:var(--ok)}
.jstate.bad{background:var(--badbg);border:1px solid var(--badline);color:var(--bad)}
.jfoot{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:10px}
.jelap{font-size:12px;color:var(--muted);font-variant-numeric:tabular-nums}
@media (max-width:700px){
 header{position:sticky;top:0;z-index:60;padding:8px 12px;gap:8px}
 header h1{font-size:14.5px}
 .root,.libtag{padding:7px 9px;font-size:13px}
 main{padding:0 10px 36px}
 .grid{grid-template-columns:1fr}
 .acard{padding:10px}
 .icon{width:50px;height:50px}
}
</style></head><body>
<header>
<h1>🍌 香蕉全能管理器</h1>
<a class="root" href="@@HOME@@">📁 文件管理</a>
<a class="root" href="@@LIB@@">🎮 游戏管理</a>
<span class="libtag">🛒 商店管理</span>
<span class="sp"></span>
<button id="th" class="wk" onclick="themeToggle()" title="深色 / 浅色主题切换">🌙</button>
</header>
<main>
<div class="card hero">
 <div>
  <h2>🛒 商店管理</h2>
  <div class="hint">管理掌机上的商店应用；在线目录来自 BananaLinux 仓库（zjz1012/BananaLinux）的商店应用目录，下载、校验与安装交给掌机自带的商店管理器完成。</div>
  <div class="chips" id="statline"><span class="chip">正在读取…</span></div>
 </div>
 <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
  <button id="btnRefresh" class="btn pri" onclick="doRefresh()">🔄 刷新商店目录</button>
 </div>
</div>
<div id="banner" class="banner"></div>
<div class="tabs">
 <button id="tabOnline" class="tab on" onclick="setTab('online')">🌐 在线商店 <span class="n" id="cntOnline"></span></button>
 <button id="tabLocal" class="tab" onclick="setTab('local')">📦 本地应用 <span class="n" id="cntLocal"></span></button>
</div>
<div id="onlinePane">
 <div class="toolbar">
  <input id="q" type="search" placeholder="🔍 搜索应用名 / 开发者 / 分类 / 简介…" autocomplete="off" oninput="QRY=this.value;renderOnline()">
  <div class="filters" id="filters">
   <button class="fchip on" data-f="all" onclick="setFilter('all')">全部</button>
   <button class="fchip" data-f="update" onclick="setFilter('update')">可更新</button>
   <button class="fchip" data-f="installed" onclick="setFilter('installed')">已安装</button>
   <button class="fchip" data-f="install" onclick="setFilter('install')">可安装</button>
  </div>
 </div>
 <div id="grid" class="grid"></div>
</div>
<div id="localPane" style="display:none">
 <div id="localList"></div>
</div>
</main>

<div id="detailMask" class="mask" onclick="if(event.target===this)closeDetail()">
 <div class="dlg">
  <div id="detailBody" class="dbody"></div>
  <div class="dfoot" id="detailFoot"></div>
 </div>
</div>

<div id="cfMask" class="mask" onclick="if(event.target===this)closeConfirm()">
 <div class="dlg" style="max-width:460px">
  <h3 id="cfTitle"></h3>
  <div id="cfBody" class="dbody"></div>
  <div class="dfoot">
   <button class="btn" onclick="closeConfirm()">取消</button>
   <button id="cfOk" class="btn pri" style="background:#c0392b;border-color:#c0392b" onclick="confirmOk()">确定</button>
  </div>
 </div>
</div>

<div id="jobMask" class="mask">
 <div class="dlg jobdlg">
  <div class="jobhead"><span id="jobSpin" class="spin"></span><h3 id="jobTitle">正在处理…</h3></div>
  <div id="jobApp" class="jobapp"></div>
  <div id="jobSteps" class="jsteps"></div>
  <div id="jobState" class="jstate"></div>
  <div class="jfoot"><span id="jobElapsed" class="jelap"></span><button id="jobClose" class="btn pri" style="display:none" onclick="closeJob()">关闭</button></div>
 </div>
</div>
<div id="toast"></div>
<script>
var DATA=null, TAB='online', FILTER='all', QRY='', JOB=null, POLL_T=null, ELAP_T=null, CF_CB=null, DETAIL_ID='';
var ESC={'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'};
function e(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return ESC[c]})}
function $(id){return document.getElementById(id)}
function themeToggle(){
 var d=document.documentElement.classList.toggle('dark');
 try{localStorage.setItem('bfm_theme',d?'1':'0')}catch(err){}
 $('th').textContent=d?'☀️':'🌙';
}
$('th').textContent=document.documentElement.classList.contains('dark')?'☀️':'🌙';
function jget(url){
 return fetch(url,{cache:'no-store'}).then(function(r){return r.json()});
}
function toast(msg){
 var t=$('toast'); t.textContent=msg; t.classList.add('on');
 clearTimeout(t._tm); t._tm=setTimeout(function(){t.classList.remove('on')},3200);
}
function fmtTime(ts){
 if(!ts) return '未刷新';
 try{return new Date(ts*1000).toLocaleString('zh-CN',{hour12:false})}catch(err){return String(ts)}
}
function findApp(id){ if(!DATA) return null; for(var i=0;i<DATA.apps.length;i++) if(DATA.apps[i].id===id) return DATA.apps[i]; return null; }
function findExtra(id){ if(!DATA) return null; for(var i=0;i<DATA.extras.length;i++) if(DATA.extras[i].id===id) return DATA.extras[i]; return null; }
function devText(d){ if(d==='rgds-plus') return 'RG DS Plus'; if(d==='rgds') return 'RG DS'; return d||''; }

/* ---------- 加载与渲染 ---------- */
function load(first){
 return jget('/api/store/list').then(function(r){
  if(!r.ok){ banner(r.error||'读取失败', true); return; }
  DATA=r; renderAll();
  if(location.hash==='#local') setTab('local');
  if(r.cli_error) banner(r.cli_error, !r.cli);
  else if(!r.cli) banner('没有找到 BananaOS 商店管理器（rocknixds-store）：当前环境无法在线安装商店应用，只能查看与清理本地目录。', false);
  else if(!r.apps.length) banner('商店目录还是空的：点右上角「🔄 刷新商店目录」联网获取应用列表与最新版本。', false);
  else hideBanner();
  var j=r.job;
  if(j && j.state==='running' && (!JOB || JOB.id!==j.id)){ JOB=j; showJob(); startElapsed(); pollJob(); }
 }).catch(function(err){ banner('读取商店信息失败：'+err, true); });
}
function banner(msg, isErr){
 var b=$('banner'); b.textContent=msg; b.className='banner on'+(isErr?' err':'');
}
function hideBanner(){ if($('banner').className.indexOf('err')<0) $('banner').className='banner'; }

function renderAll(){ renderStats(); renderOnline(); renderLocal(); }

function renderStats(){
 if(!DATA) return;
 var c=DATA.counts||{};
 var html='';
 html+='<span class="chip">目录应用 <b>'+e(c.online||0)+'</b> 个</span>';
 html+='<span class="chip ok">已安装 <b>'+e(c.installed||0)+'</b></span>';
 html+='<span class="chip'+(c.updates?' warn':'')+'">可更新 <b>'+e(c.updates||0)+'</b></span>';
 html+='<span class="chip">目录时间 <b>'+e(fmtTime(DATA.catalog_time))+'</b></span>';
 $('statline').innerHTML=html;
 $('cntOnline').textContent='('+(c.online||0)+')';
 $('cntLocal').textContent='('+((c.installed||0)+(c.extras||0))+')';
 $('btnRefresh').disabled=!!(JOB&&JOB.state==='running');
}

function stateCls(st){
 if(st==='installed') return 'ok';
 if(st==='update') return 'warn';
 if(st==='install') return 'need';
 if(st==='unsupported'||st==='unavailable') return 'mute';
 if((st||'').indexOf('needs-')===0) return 'warn';
 return 'mute';
}
function actsHtml(a){
 var h='';
 if(a.state==='update')
  h+='<button class="btn pri sm" onclick="act(\'update\',\''+e(a.id)+'\',event)">⬆ 更新</button>';
 else if(a.state==='install')
  h+='<button class="btn pri sm" onclick="act(\'install\',\''+e(a.id)+'\',event)">⬇ '+(a.builtin?'恢复':'安装')+'</button>';
 if(a.have)
  h+='<button class="btn sm danger-ghost" onclick="askRemove(\''+e(a.id)+'\',event)">'+(a.builtin?'隐藏':'卸载')+'</button>';
 h+='<button class="btn sm" onclick="openDetail(\''+e(a.id)+'\',event)">详情</button>';
 return h;
}
function matchFilter(a){
 if(FILTER==='update') return a.state==='update';
 if(FILTER==='installed') return !!a.have;
 if(FILTER==='install') return a.state==='install';
 return true;
}
function matchQuery(a){
 if(!QRY) return true;
 var q=QRY.toLowerCase();
 return ((a.name||'')+' '+(a.id||'')+' '+(a.developer||'')+' '+(a.genre||'')+' '+(a.summary||'')).toLowerCase().indexOf(q)>=0;
}
function appCard(a){
 var ico=a.icon+'&t='+encodeURIComponent(a.have||a.new||'')+'_'+(DATA.catalog_time||0);
 var ver='';
 if(a.have&&a.new&&a.have!==a.new) ver='已装 '+e(a.have)+' → 最新 '+e(a.new);
 else if(a.have) ver='已装 '+e(a.have)+(a.new&&a.new!==a.have?' · 最新 '+e(a.new):'');
 else if(a.new) ver='最新 '+e(a.new)+(a.size_text?' · '+e(a.size_text):'');
 else ver=a.size_text||'';
 var tags='<span class="tag '+stateCls(a.state)+'">'+e(a.state_zh||a.state)+'</span>';
 if(a.builtin) tags+='<span class="tag mute">内置</span>';
 return '<div class="acard" onclick="openDetail(\''+e(a.id)+'\',event)">'
  +'<div class="icon"><img loading="lazy" src="'+e(ico)+'" alt="" onerror="this.parentNode.classList.add(\'noimg\');this.remove()"></div>'
  +'<div class="amain">'
  +'<div class="atop"><span class="aname">'+e(a.name)+'</span>'+tags+'</div>'
  +'<div class="adev">'+e(a.developer||'—')+(a.genre?' · '+e(a.genre):'')+(a.kind==='game'?' · 游戏':'')+'</div>'
  +'<div class="asum">'+e(a.summary||a.desc||'')+'</div>'
  +'<div class="afoot"><span class="aver">'+ver+'</span><span class="aacts">'+actsHtml(a)+'</span></div>'
  +'</div></div>';
}
function renderOnline(){
 if(!DATA) return;
 var list=DATA.apps.filter(function(a){return matchFilter(a)&&matchQuery(a)});
 if(!DATA.apps.length){
  $('grid').innerHTML='<div class="empty" style="grid-column:1/-1">还没有商店目录数据。点右上角「🔄 刷新商店目录」联网获取。</div>';
  return;
 }
 if(!list.length){
  $('grid').innerHTML='<div class="empty" style="grid-column:1/-1">没有符合条件的应用'+(QRY?'（搜索：'+e(QRY)+'）':'')+'。</div>';
  return;
 }
 $('grid').innerHTML=list.map(appCard).join('');
}
function localRowApp(a){
 var ico=a.icon+'&t='+encodeURIComponent(a.have||'')+'_'+(DATA.catalog_time||0);
 var tags='<span class="tag '+stateCls(a.state)+'">'+e(a.state==='update'?'可更新':'已安装')+'</span>';
 if(a.builtin) tags+='<span class="tag mute">系统内置</span>';
 var sub='<code>'+e(a.id)+'</code> · 已装 '+e(a.have)+(a.new&&a.new!==a.have?' · 最新 '+e(a.new):'')+(a.size_text?' · '+e(a.size_text):'');
 var acts='';
 if(a.state==='update') acts+='<button class="btn pri sm" onclick="act(\'update\',\''+e(a.id)+'\',event)">⬆ 更新</button>';
 acts+='<button class="btn sm danger-ghost" onclick="askRemove(\''+e(a.id)+'\',event)">'+(a.builtin?'从菜单隐藏':'卸载')+'</button>';
 acts+='<button class="btn sm" onclick="openDetail(\''+e(a.id)+'\',event)">详情</button>';
 return '<div class="lrow"><div class="icon sm"><img loading="lazy" src="'+e(ico)+'" alt="" onerror="this.parentNode.classList.add(\'noimg\');this.remove()"></div>'
  +'<div class="lmain"><div class="lname">'+e(a.name)+tags+'</div><div class="lsub">'+sub+'</div></div>'
  +'<div class="lacts">'+acts+'</div></div>';
}
function localRowExtra(x){
 var ico=x.icon+'&t='+encodeURIComponent(x.version||'')+'_'+(DATA.catalog_time||0);
 var sub='<code>/data/store/apps/'+e(x.id)+'</code> · 版本 '+e(x.version||'—')+(x.size_text?' · '+e(x.size_text):'')+' · 未收录在商店目录';
 var acts='';
 if(x.self) acts+='<button class="btn sm" disabled title="不能卸载正在运行的 CananaFileManager 自身">卸载</button>';
 else acts+='<button class="btn sm danger-ghost" onclick="askRemoveExtra(\''+e(x.id)+'\',event)">卸载</button>';
 return '<div class="lrow"><div class="icon sm"><img loading="lazy" src="'+e(ico)+'" alt="" onerror="this.parentNode.classList.add(\'noimg\');this.remove()"></div>'
  +'<div class="lmain"><div class="lname">'+e(x.name)+'<span class="tag mute">本地目录</span>'+(x.self?'<span class="tag need">当前管理器</span>':'')+'</div><div class="lsub">'+sub+'</div></div>'
  +'<div class="lacts">'+acts+'</div></div>';
}
function renderLocal(){
 if(!DATA) return;
 var inst=DATA.apps.filter(function(a){return !!a.have});
 var html='';
 if(inst.length){
  html+='<div class="sec">已安装的商店应用（'+inst.length+'）</div><div class="lwrap">'+inst.map(localRowApp).join('')+'</div>';
 }
 if(DATA.extras.length){
  html+='<div class="sec">其他本地目录（未收录在商店目录 · '+DATA.extras.length+'）</div><div class="lwrap">'+DATA.extras.map(localRowExtra).join('')+'</div>';
 }
 if(!html) html='<div class="empty">还没有安装任何商店应用。去「🌐 在线商店」看看有什么可以装的吧。</div>';
 $('localList').innerHTML=html;
}

/* ---------- 选项卡与筛选 ---------- */
function setTab(t){
 TAB=t;
 $('tabOnline').className='tab'+(t==='online'?' on':'');
 $('tabLocal').className='tab'+(t==='local'?' on':'');
 $('onlinePane').style.display=t==='online'?'':'none';
 $('localPane').style.display=t==='local'?'':'none';
}
function setFilter(f){
 FILTER=f;
 var bs=document.querySelectorAll('#filters .fchip');
 for(var i=0;i<bs.length;i++) bs[i].className='fchip'+(bs[i].getAttribute('data-f')===f?' on':'');
 renderOnline();
}

/* ---------- 详情弹窗 ---------- */
function openDetail(id, ev){
 if(ev) ev.stopPropagation();
 var a=findApp(id); if(!a) return;
 DETAIL_ID=id;
 var tags='<span class="tag '+stateCls(a.state)+'">'+e(a.state_zh||a.state)+'</span>';
 if(a.builtin) tags+='<span class="tag mute">系统内置</span>';
 if(a.devices&&a.devices.length) tags+='<span class="tag mute">支持：'+e(a.devices.map(devText).join(' / '))+'</span>';
 if(a.requires_os) tags+='<span class="tag warn">需要 BananaOS '+e(a.requires_os)+'</span>';
 var meta='';
 if(a.have) meta+='<span class="chip ok">已装 <b>'+e(a.have)+'</b></span>';
 if(a.new) meta+='<span class="chip'+(a.state==='update'?' warn':'')+'">最新 <b>'+e(a.new)+'</b></span>';
 if(a.size_text) meta+='<span class="chip">大小 <b>'+e(a.size_text)+'</b></span>';
 if(a.genre) meta+='<span class="chip">分类 <b>'+e(a.genre)+'</b></span>';
 if(a.players) meta+='<span class="chip">人数 <b>'+e(a.players)+'</b></span>';
 var h='<div class="dhead"><div class="icon big"><img src="'+e(a.icon)+'&t='+encodeURIComponent(a.have||a.new||'')+'" alt="" onerror="this.parentNode.classList.add(\'noimg\');this.remove()"></div>'
  +'<div class="dn"><div class="t">'+e(a.name)+'</div><div class="s">'+e(a.developer||'—')+(a.genre?' · '+e(a.genre):'')+' · <code>'+e(a.id)+'</code></div><div class="dmeta">'+tags+'</div><div class="chips">'+meta+'</div></div></div>';
 if(a.summary) h+='<div class="block"><h4>简介</h4><div class="text">'+e(a.summary)+'</div></div>';
 if(a.desc) h+='<div class="block"><h4>详细说明</h4><div class="text">'+e(a.desc)+'</div></div>';
 if(a.notes) h+='<div class="block"><h4>版本更新说明</h4><div class="text">'+e(a.notes)+'</div></div>';
 if(a.shots>0){
  var sc='';
  for(var i=0;i<a.shots;i++){
   sc+='<img loading="lazy" src="/api/store/shot?id='+encodeURIComponent(id)+'&i='+i+'&t='+(DATA.catalog_time||0)+'" alt="" onerror="this.style.display=\'none\'">';
  }
  h+='<div class="block"><h4>应用截图</h4><div class="shots">'+sc+'</div></div>';
 }
 if(a.state==='unsupported') h+='<div class="warnbox">这个应用没有为当前掌机机型提供版本（支持的机型：'+e((a.devices||[]).map(devText).join(' / ')||'未知')+'）。</div>';
 if(a.state.indexOf('needs-')===0) h+='<div class="warnbox">当前系统版本偏低，安装需要 '+e(a.state_zh)+'。</div>';
 if(a.builtin) h+='<div class="warnbox">这是 BananaOS 系统自带的内置应用：「'+(a.have?'卸载只是从掌机菜单里隐藏，随时可以再「恢复」':'恢复后会重新出现在掌机菜单里')+'」。</div>';
 $('detailBody').innerHTML=h;
 var foot='';
 if(a.state==='update') foot+='<button class="btn pri" onclick="closeDetail();act(\'update\',\''+e(a.id)+'\')">⬆ 更新到 '+e(a.new)+'</button>';
 else if(a.state==='install') foot+='<button class="btn pri" onclick="closeDetail();act(\'install\',\''+e(a.id)+'\')">⬇ '+(a.builtin?'恢复到菜单':'安装')+'</button>';
 if(a.have) foot+='<button class="btn danger-ghost" onclick="closeDetail();askRemove(\''+e(a.id)+'\')">'+(a.builtin?'从菜单隐藏':'卸载')+'</button>';
 foot+='<button class="btn" onclick="closeDetail()">关闭</button>';
 $('detailFoot').innerHTML=foot;
 $('detailMask').classList.add('on');
}
function closeDetail(){ $('detailMask').classList.remove('on'); DETAIL_ID=''; }

/* ---------- 确认弹窗 ---------- */
function ask(title, bodyHtml, okText, cb){
 $('cfTitle').textContent=title;
 $('cfBody').innerHTML=bodyHtml;
 $('cfOk').textContent=okText||'确定';
 CF_CB=cb;
 $('cfMask').classList.add('on');
}
function closeConfirm(){ $('cfMask').classList.remove('on'); CF_CB=null; }
function confirmOk(){ var cb=CF_CB; closeConfirm(); if(cb) cb(); }
function askRemove(id, ev){
 if(ev) ev.stopPropagation();
 var a=findApp(id); if(!a) return;
 var body;
 if(a.builtin) body='<p>「'+e(a.name)+'」是系统内置应用。</p><p>“'+'从菜单隐藏'+'”只是把它从掌机菜单里去掉，不会删除系统文件，之后随时可以在商店里重新「恢复」。</p>';
 else body='<p>确定要卸载 <b>'+e(a.name)+'</b>（'+e(a.id)+'）吗？</p><p>应用本体及其磁贴会从掌机移除；应用保存的数据（如存档、缓存、设置）按商店规则保留。</p>';
 ask(a.builtin?'从菜单隐藏 ':'卸载 '+e(a.name), body, a.builtin?'从菜单隐藏':'卸载', function(){ runAction('remove', id, a.name); });
}
function askRemoveExtra(id, ev){
 if(ev) ev.stopPropagation();
 var x=findExtra(id); if(!x) return;
 ask('删除本地目录', '<p>确定要删除本地目录 <b>'+e(x.name)+'</b>（<code>/data/store/apps/'+e(id)+'</code>）吗？</p><p>目录里所有文件以及对应的磁贴 / 菜单条目都会被一起删除，且无法恢复。</p>',
  '删除', function(){ removeExtra(id, x.name); });
}
function removeExtra(id, name){
 fetch('/api/store/local_remove?dir='+encodeURIComponent(id),{cache:'no-store'}).then(function(r){return r.json()}).then(function(r){
  if(!r.ok){ toast(r.error||'删除失败'); return; }
  toast('已删除 '+name); load(false);
 }).catch(function(err){ toast('删除失败：'+err); });
}

/* ---------- 后台任务 ---------- */
function jobTitle(j){
 var map={refresh:'刷新商店目录',install:'安装应用',update:'更新应用',remove:'卸载应用'};
 var t=map[j.action]||'商店任务';
 if(j.name) t+='：'+j.name;
 return t;
}
function doRefresh(){
 if(!DATA||!DATA.cli){ toast(DATA&&DATA.cli_error?DATA.cli_error:'没有找到 BananaOS 商店管理器'); return; }
 if(JOB&&JOB.state==='running'){ toast('已有商店任务正在进行，请等它结束'); return; }
 runAction('refresh','','');
}
function act(action, id, ev){
 if(ev) ev.stopPropagation();
 var a=findApp(id); var name=a?a.name:id;
 runAction(action, id, name);
}
function runAction(action, id, name){
 jget('/api/store/run?action='+encodeURIComponent(action)+(id?'&id='+encodeURIComponent(id):'')).then(function(r){
  if(!r.ok){ toast(r.error||'无法开始操作'); return; }
  JOB=r.job; showJob(); startElapsed(); pollJob(); renderStats();
 }).catch(function(err){ toast('请求失败：'+err); });
}
function showJob(){
 $('jobMask').classList.add('on');
 renderJob();
}
function startElapsed(){
 clearInterval(ELAP_T);
 ELAP_T=setInterval(renderElapsed, 500);
}
function stopElapsed(){ clearInterval(ELAP_T); ELAP_T=null; }
function renderElapsed(){
 if(!JOB){ $('jobElapsed').textContent=''; return; }
 var sec=JOB.elapsed||0;
 if(JOB.state==='running'&&JOB.t0) sec=Math.max(0, Math.floor(Date.now()/1000-JOB.t0));
 var m=Math.floor(sec/60), s=Math.floor(sec%60);
 $('jobElapsed').textContent=(JOB.state==='running'?'已用时 ':'耗时 ')+(m?m+' 分 ':'')+s+' 秒';
}
function renderJob(){
 if(!JOB) return;
 var j=JOB;
 $('jobTitle').textContent=jobTitle(j);
 $('jobApp').textContent=j.action==='refresh'?'在线目录：BananaLinux 仓库（zjz1012/BananaLinux）的商店应用目录':((j.app?'应用 ID：'+j.app:''));
 var steps='';
 if(j.steps&&j.steps.length){
  steps=j.steps.map(function(s,i){
   return '<div class="jstep'+(s.kind==='info'?' dim':'')+'">▸ '+e(s.text)+'</div>';
  }).join('');
 } else if(j.state==='running'){
  steps='<div class="jstep dim">处理中，请稍候…</div>';
 }
 $('jobSteps').innerHTML=steps;
 var sp=$('jobSpin'), st=$('jobState'), cl=$('jobClose');
 if(j.state==='running'){
  sp.className='spin'; st.className='jstate'; st.textContent='';
  cl.style.display='none';
 } else if(j.state==='done'){
  sp.className='spin ok';
  st.className='jstate on ok'; st.textContent='✓ '+(j.result||'完成');
  cl.style.display='';
 } else {
  sp.className='spin fail';
  st.className='jstate on bad'; st.textContent='✕ 失败：'+(j.error||'未知错误');
  cl.style.display='';
 }
 if(j.state!=='running') stopElapsed();
 renderElapsed();
 renderStats();
}
function pollJob(){
 clearTimeout(POLL_T);
 POLL_T=setTimeout(function(){
  jget('/api/store/job').then(function(r){
   if(!r.ok){ POLL_T=setTimeout(pollJob,1200); return; }
   var prevState=JOB?JOB.state:'';
   JOB=r.job; renderJob();
   if(JOB.state==='running'){ pollJob(); }
   else {
    if(prevState==='running'||prevState==='') load(false);
   }
  }).catch(function(){ POLL_T=setTimeout(pollJob,1500); });
 }, 750);
}
function closeJob(){
 if(JOB&&JOB.state==='running') return;
 $('jobMask').classList.remove('on');
 JOB=null; renderStats();
 load(false);
}

/* ---------- 启动 ---------- */
load(true);
</script>
</body></html>
"""


def render_store(root_key=None, roots=None):
    rk = html.escape(root_key or "card1")
    q = urllib.parse.quote(rk, safe="")
    return (STORE_TPL
            .replace("@@HOME@@", "/?root=" + q)
            .replace("@@LIB@@", "/library?root=" + q))
