# -*- coding: utf-8 -*-
"""CFM《LinkRom在线服务》模块（独立模块，主程序 try/except 导入）：
- 本机识别码读取：芯片序列号（/sys/firmware/devicetree/base/serial-number，RK3568 OTP）+ Wi-Fi MAC
- 一键上传注册设备到 LinkROM 网关，显示每日 100 张剩余额度
- 刮削前强制同步服务器信息（CFM 后端与 LinkROM 网关双重强制），支持选择指定平台 ROM 刮削
- WebP 等格式由浏览器 Canvas 统一转 PNG 后原子写入 roms/<目录>/media/box/<stem>.png
- 只写包内自身 data/linkrom_svc.json 与所选 ROM 目录下的 media/box 封面文件，不碰系统目录。
"""
import base64
import binascii
import hashlib
import html
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

SELF_DIR = os.path.dirname(os.path.abspath(__file__))
if SELF_DIR not in sys.path:
    sys.path.insert(0, SELF_DIR)

try:
    import library as _lib
except Exception:  # pragma: no cover
    _lib = None

_DEFAULT_SERVER_B64 = "aHR0cDovLzExMi43NC4yMTUuMjY6MTk3ODE="  # 默认服务地址编码内置，页面与接口均不回传明文地址
SERVER_URL = (os.environ.get("LRS_SERVER_URL") or base64.b64decode(_DEFAULT_SERVER_B64).decode("ascii")).rstrip("/")
_STATE_LOCK = threading.RLock()
_SESSION_LOCK = threading.RLock()
_CURRENT_SESSION = {"id": "", "started": 0.0}

# CFM 平台 sid -> LinkROM 服务端标准平台名
SID_TO_LR = {
    "nes": "FC", "snes": "SFC", "megadrive": "MD", "nds": "NDS",
    "gba": "GBA", "gbc": "GBC", "gb": "GB", "psx": "PS1",
    "ps2": "PS2", "psp": "PSP", "3ds": "3DS", "arcade": "Arcade", "neogeo": "NeoGeo",
}

_ROOT_MAP = {"card1": "/data", "card2": "/run/sd2"}


def _state_file():
    d = os.environ.get("CFM_DIR") or os.path.join(SELF_DIR, "data")
    if os.path.basename(d.rstrip("/")) != "data" and os.environ.get("CFM_DIR"):
        # Store 包 CFM_DIR 本身即 data/ 目录；若外部传入包根目录则放入 data/ 子目录
        if os.path.isdir(os.path.join(d, "data")):
            d = os.path.join(d, "data")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        d = SELF_DIR
    return os.path.join(d, "linkrom_svc.json")


def _load_state():
    with _STATE_LOCK:
        try:
            with open(_state_file(), "r", encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}


def _save_state(d):
    with _STATE_LOCK:
        p = _state_file()
        tmp = p + ".tmp-%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, p)


def _cache_status(st):
    """缓存服务端状态到本地（不存 device_key 到 last_status 展示副本之外的位置）。"""
    try:
        d = _load_state()
        slim = {k: v for k, v in (st or {}).items() if k not in ("device_key",)}
        d["last_status"] = slim
        d["last_status_wall"] = time.time()
        _save_state(d)
    except Exception:
        pass


def read_identity():
    """读取芯片序列号（DT serial）与 Wi-Fi MAC（只读）。"""
    chip_serial = ""
    for p in ("/sys/firmware/devicetree/base/serial-number", "/proc/device-tree/serial-number"):
        try:
            with open(p, "rb") as f:
                raw = f.read(256)
            s = raw.replace(b"\x00", b"").decode("utf-8", "ignore").strip()
            if s:
                chip_serial = s
                break
        except Exception:
            continue
    wifi_mac = ""

    def _valid_mac(v):
        v = (v or "").strip().lower()
        if re.fullmatch(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}", v) and v != "00:00:00:00:00:00":
            return v
        return ""

    for cand in ("wlan0", "wlan1", "wifi0"):
        try:
            m = _valid_mac(open("/sys/class/net/%s/address" % cand).read())
            if m:
                wifi_mac = m
                break
        except Exception:
            pass
    if not wifi_mac:
        try:
            for n in sorted(os.listdir("/sys/class/net")):
                if n == "lo" or n.startswith(("usb", "rndis", "eth", "br", "docker")):
                    continue
                m = _valid_mac(open("/sys/class/net/%s/address" % n).read())
                if m:
                    wifi_mac = m
                    break
        except Exception:
            pass
    uid = chip_serial if chip_serial else ("mac-" + wifi_mac.replace(":", "") if wifi_mac else "")
    return {"chip_serial": chip_serial, "wifi_mac": wifi_mac, "device_uid": uid}


def _root_base(root_key):
    rk = str(root_key or "card1")
    if rk not in _ROOT_MAP:
        return None
    p = _ROOT_MAP[rk]
    return p if os.path.isdir(p) else None


def _http_post_json(path, obj, timeout=25):
    url = SERVER_URL + path
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "CFM-LinkRomOnline/1.0",
        "Accept": "application/json, image/*",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(40 << 20)
            ct = (resp.headers.get("Content-Type") or "").lower()
            hdr_meta = resp.headers.get("X-LRS-Meta") or ""
            return resp.status, ct, body, hdr_meta
    except urllib.error.HTTPError as e:
        try:
            body = e.read(4 << 20)
        except Exception:
            body = b""
        return e.code, "application/json", body, ""
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as e:
        reason = str(getattr(e, "reason", None) or str(e) or "连接超时")
        reason = reason.replace(SERVER_URL, "LinkROM云端图库")
        reason = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b", "云端", reason)
        raise RuntimeError("连接 LinkROM 服务器失败（%s）" % reason)


def _parse_meta_b64(s):
    if not s:
        return {}
    try:
        pad = "=" * ((4 - len(s) % 4) % 4)
        return json.loads(base64.urlsafe_b64decode(s + pad).decode("utf-8"))
    except Exception:
        return {}


def _safe_json(ct, body):
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except Exception:
        return {"ok": False, "error": "服务器返回了无法解析的数据"}


def _do_register():
    ident = read_identity()
    if not ident["chip_serial"] and not ident["wifi_mac"]:
        return 500, {"ok": False, "error": "未能读取到芯片序列号或 Wi-Fi MAC，无法上传设备标识"}
    try:
        code, ct, body, _ = _http_post_json("/api/cfm-svc/register", {
            "chip_serial": ident["chip_serial"],
            "wifi_mac": ident["wifi_mac"],
            "model": "RG DS Plus",
        }, timeout=25)
    except RuntimeError as e:
        return 502, {"ok": False, "error": "一键上传失败：" + str(e)}
    j = _safe_json(ct, body)
    if code == 200 and j.get("ok") and j.get("device_key"):
        st = _load_state()
        st["device_key"] = j["device_key"]
        st["device_uid"] = j.get("device_uid") or ident["device_uid"]
        st["registered_wall"] = time.time()
        _save_state(st)
        _cache_status(j)
        out = dict(j)
        out.pop("device_key", None)
        out["bound"] = True
        return 200, out
    out = dict(j) if isinstance(j, dict) else {"error": "服务器返回异常"}
    out["ok"] = False
    return code if code >= 400 else 500, out


def _do_sync(clear_on_invalid=True):
    st = _load_state()
    key = st.get("device_key") or ""
    if not key:
        return 200, {"ok": False, "code": "unregistered", "bound": False, "error": "尚未绑定设备，请先点击「一键上传并绑定设备」"}
    try:
        code, ct, body, _ = _http_post_json("/api/cfm-svc/sync", {"device_key": key}, timeout=20)
    except RuntimeError as e:
        return 502, {"ok": False, "bound": True, "error": "同步服务器信息失败：" + str(e)}
    j = _safe_json(ct, body)
    if code == 401 or j.get("code") == "invalid_key":
        if clear_on_invalid:
            st = _load_state()
            st.pop("device_key", None)
            st["last_status"] = None
            _save_state(st)
        return 200, {"ok": False, "code": "invalid_key", "bound": False, "error": j.get("error") or "设备凭证已失效，请重新一键上传绑定"}
    if not j.get("ok"):
        j["ok"] = False
        return 502, j
    _cache_status(j)
    out = dict(j)
    out.pop("device_key", None)
    out["bound"] = True
    return 200, out


def handle_get(path, q):
    if path == "/api/lrsvc/identity":
        ident = read_identity()
        st = _load_state()
        return 200, dict(ident, ok=True, bound=bool(st.get("device_key")))
    if path == "/api/lrsvc/local":
        ident = read_identity()
        st = _load_state()
        return 200, dict(ident, ok=True, bound=bool(st.get("device_key")),
                         cached=st.get("last_status"), cached_at=st.get("last_status_wall") or 0)
    return 404, {"ok": False, "error": "未知接口"}


def _item_has_box(entry, it):
    folder = it.get("folder") or entry.get("folder") or ""
    mf = (entry.get("mediaByFolder") or {}).get(folder) or entry.get("mediaFiles") or {}
    box = mf.get("box") or {}
    return bool(box.get(str(it.get("stem") or "").lower()))


def _disk_has_box(base, folder, stem):
    """直接查磁盘 media/box 下是否已有非空封面（不依赖扫描缓存，刚写入的封面也能立即识别）。"""
    if not base or not _safe_folder(folder) or not _safe_stem(stem):
        return False
    box_dir = os.path.join(base, "roms", folder, "media", "box")
    if not os.path.isdir(box_dir):
        return False
    for s in (str(stem), str(stem).lower()):
        for ext in (".png", ".jpg", ".jpeg", ".webp"):
            try:
                p = os.path.join(box_dir, s + ext)
                if os.path.isfile(p) and os.path.getsize(p) > 100:
                    return True
            except OSError:
                pass
    return False


def _collect_roms_for_sid(sid, sys_caches=None):
    """统一收集某平台 ROM：按最终封面落盘目标 (root_key, folder, stem.lower()) 去重，has_box 结合磁盘实时检查。
    保证平台列表 missing 数与实际待刮队列严格一致。"""
    roots = _all_root_keys()
    roms = []
    seen_target = set()
    for rkey in roots:
        if sys_caches is not None and rkey in sys_caches:
            smap = sys_caches[rkey]
        else:
            smap = _scan_systems(rkey)
        entry = (smap or {}).get(sid)
        if not entry:
            continue
        base = _root_base(rkey)
        for it in (entry.get("items") or []):
            folder = it.get("folder") or entry.get("folder") or sid
            rel = it.get("rel") or ""
            stem = str(it.get("stem") or "")
            if not _safe_folder(folder) or not _safe_stem(stem):
                continue
            tkey = (rkey, folder, stem.lower())
            if tkey in seen_target:
                continue
            seen_target.add(tkey)
            has_box = bool(_item_has_box(entry, it) or _disk_has_box(base, folder, stem))
            roms.append({
                "root_key": rkey, "sid": sid, "lr_platform": SID_TO_LR.get(sid, sid),
                "folder": folder, "rel": rel,
                "name": it.get("name") or "", "stem": stem,
                "size": int(it.get("size") or 0),
                "has_box": has_box,
            })
    roms.sort(key=lambda x: (x["name"].lower(), x["root_key"], x["rel"]))
    return roms


def _scan_systems(root_key):
    base = _root_base(root_key)
    if not base or _lib is None:
        return {}
    try:
        res = _lib.scan_target(base)
        return (res or {}).get("systems") or {}
    except Exception:
        return {}


def _all_root_keys():
    """自动识别所有当前挂载存在的存储根（如卡1 /data 与卡2 /run/sd2），无需前端选择。"""
    return [k for k in _ROOT_MAP.keys() if _root_base(k)]


def _safe_folder(folder):
    folder = str(folder or "")
    return bool(folder) and len(folder) <= 100 and folder not in (".", "..") and not re.search(r"[/\\\x00]", folder)


def _safe_stem(stem):
    stem = str(stem or "").strip()
    return bool(stem) and len(stem) <= 200 and stem not in (".", "..") and not re.search(r"[/\\\x00]", stem)


def handle_post(path, body, q):
    body = body if isinstance(body, dict) else {}

    if path == "/api/lrsvc/register":
        return _do_register()

    if path == "/api/lrsvc/sync":
        return _do_sync()

    if path == "/api/lrsvc/platforms":
        roots = _all_root_keys()
        sys_caches = {rkey: _scan_systems(rkey) for rkey in roots}
        all_sids = []
        seen_sid = set()
        for rkey in roots:
            for sid in (sys_caches.get(rkey) or {}).keys():
                if sid not in seen_sid and SID_TO_LR.get(sid):
                    seen_sid.add(sid)
                    all_sids.append(sid)
        out = []
        for sid in all_sids:
            roms = _collect_roms_for_sid(sid, sys_caches)
            if not roms:
                continue
            has_box = sum(1 for r in roms if r["has_box"])
            lr_p = SID_TO_LR.get(sid) or sid
            nm = (_lib.BANANA_SYSTEMS.get(sid) or {}).get("name") or lr_p if _lib else lr_p
            agg = {"sid": sid, "lr_platform": lr_p, "name": nm, "total": len(roms),
                   "has_box": has_box, "missing": len(roms) - has_box}
            agg["label"] = "%s（%s · ROM %d / 已有封面 %d）" % (lr_p, sid, agg["total"], has_box)
            out.append(agg)
        out.sort(key=lambda x: (-x["missing"], x["lr_platform"]))
        return 200, {"ok": True, "root_key": "all", "roots": roots, "platforms": out}

    if path == "/api/lrsvc/roms":
        sid = str(body.get("sid") or "")
        roms = _collect_roms_for_sid(sid)
        roots = _all_root_keys()
        return 200, {"ok": True, "roms": roms, "lr_platform": SID_TO_LR.get(sid, sid), "roots": roots}

    if path == "/api/lrsvc/begin":
        # 刮削前强制同步服务器信息：同步失败/封禁/额度耗尽一律拒绝启动
        code, j = _do_sync()
        if not j.get("ok"):
            return 200, j
        if j.get("banned"):
            return 200, {"ok": False, "code": "banned", "error": "本机已被服务器禁止刮削，请联系管理员解封", "status": j}
        if int(j.get("remaining") or 0) <= 0:
            return 200, {"ok": False, "code": "limit_exceeded",
                         "error": "今日刮削额度已用完（%s/%s 张），请明天再来" % (j.get("used_today"), j.get("daily_limit")), "status": j}
        out = dict(j)
        out["ok"] = True
        with _SESSION_LOCK:
            _CURRENT_SESSION["id"] = uuid.uuid4().hex
            _CURRENT_SESSION["started"] = time.time()
            out["session_id"] = _CURRENT_SESSION["id"]
        return 200, out

    if path == "/api/lrsvc/scrape_one":
        return _scrape_one(body)

    if path == "/api/lrsvc/save_cover":
        return _save_cover(body)

    return 404, {"ok": False, "error": "未知接口"}


_SHA_LOCK = threading.RLock()


def _sha_cache_path():
    return os.path.join(os.path.dirname(_state_file()), "lrs_sha256_cache.json")


def _load_sha_cache():
    try:
        with open(_sha_cache_path(), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_sha_cache(d):
    try:
        while len(d) > 20000:
            d.pop(next(iter(d)))
        p = _sha_cache_path()
        tmp = p + ".tmp-%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception:
        pass


def rom_file_sha256(rom_abs):
    """计算本地 ROM 文件的 SHA-256，按 size+mtime 持久化缓存（仅名称未命中兜底时调用）。"""
    with _SHA_LOCK:
        st = os.stat(rom_abs)
        size, mt = int(st.st_size), int(st.st_mtime)
        cache = _load_sha_cache()
        ent = cache.get(rom_abs)
        if isinstance(ent, list) and len(ent) == 3 and ent[0] == size and ent[1] == mt and ent[2]:
            return str(ent[2]), True
        h = hashlib.sha256()
        with open(rom_abs, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        digest = h.hexdigest()
        try:
            st2 = os.stat(rom_abs)
            if int(st2.st_size) == size and int(st2.st_mtime) == mt:
                cache[rom_abs] = [size, mt, digest]
                _save_sha_cache(cache)
        except Exception:
            pass
        return digest, False


def _try_cover_once(key, payload):
    """单次请求 /cover，遇到 need_sync 自动同步并重试一次。返回 (is_img, ct, raw_or_none, meta_or_j)。"""
    def _call():
        return _http_post_json("/api/cfm-svc/cover", payload, timeout=75)

    code, ct, raw, meta_hdr = _call()
    if code == 200 and ct.startswith("image/") and raw:
        return True, ct, raw, _parse_meta_b64(meta_hdr)
    j = _safe_json(ct, raw)
    if code == 429 or (j.get("code") or "") == "rate_limited":
        # 服务端 429 退避重试一次（不扣张数）；仍限流则返回 code=rate_limited 交前端等待
        try:
            wait_s = max(0.0, min(float(j.get("retry_after") or 2), 8.0))
        except Exception:
            wait_s = 2.0
        if wait_s > 0:
            time.sleep(wait_s)
        code2, ct2, raw2, meta2 = _call()
        if code2 == 200 and ct2.startswith("image/") and raw2:
            return True, ct2, raw2, _parse_meta_b64(meta2)
        return False, ct2, raw2, _safe_json(ct2, raw2)
    if (j.get("code") or "") == "need_sync":
        _, sj = _do_sync()
        if sj.get("ok") and not sj.get("banned") and int(sj.get("remaining") or 0) > 0:
            code, ct, raw, meta_hdr = _call()
            if code == 200 and ct.startswith("image/") and raw:
                return True, ct, raw, _parse_meta_b64(meta_hdr)
            return False, ct, raw, _safe_json(ct, raw)
        return False, "application/json", b"", {"ok": False, "code": sj.get("code") or "need_sync",
                                               "banned": sj.get("banned"), "stop": True,
                                               "error": sj.get("error") or "重新同步服务器信息失败"}
    return False, ct, raw, j


def _scrape_one(body):
    st = _load_state()
    key = st.get("device_key") or ""
    if not key:
        return 200, {"ok": False, "stop": True, "code": "unregistered", "error": "设备未绑定，请先一键上传"}

    req_sid = str(body.get("session_id") or "")
    with _SESSION_LOCK:
        cur_sid = _CURRENT_SESSION.get("id") or ""
    if cur_sid and req_sid != cur_sid:
        return 200, {"ok": False, "stop": True, "code": "stale_session",
                     "error": "检测到另一个刮削页面已启动新任务，本页面已自动停止以保护额度不重复扣"}

    root_key = str(body.get("root_key") or "card1")
    folder = str(body.get("folder") or "")
    rel = str(body.get("rel") or "")
    name = str(body.get("name") or "")
    stem = str(body.get("stem") or "")
    sid = str(body.get("sid") or "")
    size_bytes = int(body.get("size") or 0)
    use_hash = body.get("use_hash", True)
    if isinstance(use_hash, str):
        use_hash = use_hash.lower() not in ("0", "false", "")

    base = _root_base(root_key)
    if not base or not _safe_folder(folder) or not rel or rel.startswith("/") or ".." in rel.replace("\\", "/").split("/"):
        return 200, {"ok": False, "stop": True, "error": "非法的 ROM 路径参数"}
    rom_abs = os.path.normpath(os.path.join(base, "roms", folder, rel.replace("/", os.sep)))
    rom_root = os.path.normpath(os.path.join(base, "roms", folder)) + os.sep
    if not rom_abs.startswith(rom_root) or not os.path.isfile(rom_abs):
        return 200, {"ok": True, "matched": False, "code": "gone", "message": "ROM 文件已不存在，跳过"}

    # 默认未要求强制重刮时，实时复查磁盘封面：已有封面直接跳过、绝不向服务器发请求扣费
    force = body.get("force", False)
    if isinstance(force, str):
        force = force.lower() not in ("0", "false", "")
    if not force and _disk_has_box(base, folder, stem):
        return 200, {"ok": True, "matched": False, "code": "already_has_box", "already_has_box": True,
                     "message": "本地 media/box 已有该封面，已跳过（未请求服务器，不扣额度）"}

    lr_platform = SID_TO_LR.get(sid) or sid
    payload = {"device_key": key, "platform": lr_platform, "filename": name, "stem": stem, "size_bytes": size_bytes}

    try:
        is_img, ct, raw, info = _try_cover_once(key, payload)
    except RuntimeError as e:
        return 200, {"ok": True, "matched": False, "code": "net_err", "message": str(e)}

    if is_img:
        meta = info or {}
        _update_cached_quota(meta)
        return 200, {
            "ok": True, "matched": True, "b64": base64.b64encode(raw).decode("ascii"),
            "content_type": ct.split(";")[0], "meta": meta,
        }

    j = info if isinstance(info, dict) else {}
    jcode = j.get("code") or ""
    if j.get("stop") or jcode in ("banned", "limit_exceeded", "invalid_key") or j.get("banned"):
        return 200, {"ok": False, "stop": True, "code": jcode, "error": j.get("error") or "已被服务器拒绝刮削"}
    if jcode == "rate_limited":
        return 200, {"ok": True, "matched": False, "code": "rate_limited", "rate_limited": True,
                     "retry_after": j.get("retry_after") or 5,
                     "message": j.get("error") or "服务器限流，稍候再试"}
    if not j.get("ok"):
        return 200, {"ok": True, "matched": False, "code": jcode or "err", "message": j.get("error") or "请求失败"}

    # 规则 1：名称（含清洗/别名）未命中时，启用 SHA-256 本地缓存兜底匹配
    if use_hash and (j.get("need_hash") or jcode in ("nomatch", "nocover")):
        try:
            digest, from_cache = rom_file_sha256(rom_abs)
        except Exception as e:
            return 200, {"ok": True, "matched": False, "code": jcode or "nomatch",
                         "message": "%s（本地算 SHA-256 失败：%s）" % (j.get("message") or "名称未匹配", e),
                         "remaining": j.get("remaining")}
        hp = dict(payload, sha256=digest)
        try:
            is_img2, ct2, raw2, info2 = _try_cover_once(key, hp)
        except RuntimeError as e:
            return 200, {"ok": True, "matched": False, "code": "net_err", "message": "哈希查询网络异常：%s" % e}
        if is_img2:
            meta2 = info2 or {}
            meta2["via"] = "sha256"
            meta2["sha_cached"] = bool(from_cache)
            _update_cached_quota(meta2)
            return 200, {
                "ok": True, "matched": True, "b64": base64.b64encode(raw2).decode("ascii"),
                "content_type": ct2.split(";")[0], "meta": meta2,
            }
        j2 = info2 if isinstance(info2, dict) else {}
        j2code = j2.get("code") or ""
        if j2.get("stop") or j2code in ("banned", "limit_exceeded", "invalid_key") or j2.get("banned"):
            return 200, {"ok": False, "stop": True, "code": j2code, "error": j2.get("error") or "已被服务器拒绝刮削"}
        if j2code == "rate_limited" or not j2.get("ok"):
            return 200, {"ok": True, "matched": False, "code": j2code or "err",
                         "retry_after": j2.get("retry_after"),
                         "message": j2.get("error") or "哈希查询请求失败（未扣张数）"}
        return 200, {"ok": True, "matched": False, "code": j2code or jcode or "nomatch",
                     "message": "名称未匹配，SHA-256 哈希也未在服务器库找到（可能压缩包重打包或库未收录）",
                     "remaining": j2.get("remaining", j.get("remaining"))}

    return 200, {"ok": True, "matched": False, "code": jcode or "nomatch",
                 "message": j.get("message") or "服务器未匹配到封面", "remaining": j.get("remaining")}


def _update_cached_quota(meta):
    if not meta:
        return
    try:
        d = _load_state()
        ls = d.get("last_status") or {}
        for k in ("used_today", "remaining", "daily_limit", "traffic_today", "traffic_total", "total_used"):
            if k in meta:
                ls[k] = meta[k]
        d["last_status"] = ls
        _save_state(d)
    except Exception:
        pass


def _report_save(key, log_id, ok_flag, detail=""):
    if not log_id:
        return {}
    try:
        code, ct, raw, _ = _http_post_json("/api/cfm-svc/save-report", {
            "device_key": key, "log_id": int(log_id), "ok": bool(ok_flag), "detail": detail[:100],
        }, timeout=10)
        j = _safe_json(ct, raw)
        if isinstance(j, dict) and j.get("ok"):
            _update_cached_quota(j)
        return j if isinstance(j, dict) else {}
    except Exception:
        return {}


def _save_cover(body):
    st = _load_state()
    key = st.get("device_key") or ""
    root_key = str(body.get("root_key") or "card1")
    folder = str(body.get("folder") or "")
    stem = str(body.get("stem") or "")
    b64 = str(body.get("b64") or "")
    log_id = body.get("log_id") or 0
    base = _root_base(root_key)
    if not base or not _safe_folder(folder) or not _safe_stem(stem):
        return 400, {"ok": False, "error": "保存参数不合法（folder/stem 非法）"}

    rom_folder_abs = os.path.normpath(os.path.join(base, "roms", folder))
    if not os.path.isdir(rom_folder_abs):
        return 400, {"ok": False, "error": "ROM 目录不存在：roms/%s" % folder}

    try:
        raw = base64.b64decode(b64.encode("ascii"), validate=True)
    except (binascii.Error, ValueError):
        return 400, {"ok": False, "error": "封面数据不是合法 base64"}

    # 判定最终落盘格式：优先 PNG，JPEG 兜底存 .jpg（WebP 已由浏览器转成 PNG）
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = ".png"
    elif raw.startswith(b"\xff\xd8\xff"):
        ext = ".jpg"
    else:
        rep = _report_save(key, log_id, False, "非 PNG/JPEG 数据")
        return 200, {"ok": False, "error": "返回的图片不是可识别的 PNG/JPEG 格式，已申请退回本次额度",
                     "refunded": rep.get("refunded", False), "remaining": rep.get("remaining")}

    if len(raw) <= 0 or len(raw) > (32 << 20):
        rep = _report_save(key, log_id, False, "图片大小异常")
        return 200, {"ok": False, "error": "图片大小异常，已申请退回本次额度", "remaining": rep.get("remaining")}

    box_dir = os.path.join(rom_folder_abs, "media", "box")
    low_stem = stem.lower()
    target = os.path.join(box_dir, low_stem + ext)
    tmp = os.path.join(box_dir, ".lrs-%s-%d.tmp" % (low_stem[:40], os.getpid()))
    try:
        os.makedirs(box_dir, exist_ok=True)
        with open(tmp, "wb") as f:
            f.write(raw)
        os.replace(tmp, target)
    except Exception as e:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        rep = _report_save(key, log_id, False, str(e))
        return 200, {"ok": False, "error": "写入封面失败：%s（已申请退回本次额度）" % e,
                     "refunded": rep.get("refunded", False), "remaining": rep.get("remaining")}

    # 新封面原子落盘成功后，清理 media/box 内同 stem 不同扩展名的旧图，避免旧 .jpg 干扰
    try:
        for n in os.listdir(box_dir):
            s, e = os.path.splitext(n)
            if s.lower() == low_stem and e.lower() in (".png", ".jpg", ".jpeg", ".webp") and n != os.path.basename(target):
                try:
                    os.remove(os.path.join(box_dir, n))
                except Exception:
                    pass
    except Exception:
        pass

    rep = _report_save(key, log_id, True, "已写入 %s" % target)
    return 200, {
        "ok": True, "path": target, "ext": ext, "bytes": len(raw),
        "remaining": rep.get("remaining"), "used_today": rep.get("used_today"),
    }


# ---------- 页面渲染 ----------

def render_page(root_key, lang="zh"):
    tpl = _PAGE_TPL
    return tpl.replace("@@ROOT_KEY@@", html.escape(str(root_key or "card1"), quote=True))


def main_identity_widget_html():
    """注入主页（文件管理）工具栏旁的「本机识别码」入口与弹窗，不占独立页面空间。"""
    return _MAIN_WIDGET_HTML


_MAIN_WIDGET_HTML = r"""
<div id="lrsIdMask" style="position:fixed;inset:0;background:rgba(15,23,42,.55);z-index:220;display:none;align-items:center;justify-content:center;padding:12px">
  <div style="background:#fff;color:#1e293b;border-radius:14px;width:min(560px,100%);max-height:90vh;overflow:auto;padding:18px 20px;box-shadow:0 20px 50px #0006">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px">
      <b style="font-size:16px">🆔 本机识别码（系统信息）</b>
      <button type="button" onclick="lrsIdClose()" style="padding:4px 10px;border:1px solid #cbd5e1;background:#f8fafc;border-radius:8px;cursor:pointer">关闭</button>
    </div>
    <div style="font-size:12.5px;color:#475569;line-height:1.6;margin-bottom:10px">芯片序列号来自 RK3568 芯片 OTP，刷机、换 TF 卡均不变，是本机最稳定的唯一标识；Wi-Fi MAC 作为辅助识别。</div>
    <div style="margin-bottom:10px"><div style="font-size:12px;color:#64748b;margin-bottom:4px">芯片序列号（Chip Serial）</div>
      <div style="display:flex;gap:6px"><input id="lrsIdChip" readonly style="flex:1;padding:8px;border:1px solid #cbd5e1;border-radius:8px;font-family:monospace;font-size:13px"><button type="button" onclick="lrsCopyEl('lrsIdChip')" style="padding:0 12px;border:1px solid #cbd5e1;background:#f1f5f9;border-radius:8px;cursor:pointer">复制</button></div></div>
    <div style="margin-bottom:10px"><div style="font-size:12px;color:#64748b;margin-bottom:4px">Wi-Fi MAC</div>
      <div style="display:flex;gap:6px"><input id="lrsIdMac" readonly style="flex:1;padding:8px;border:1px solid #cbd5e1;border-radius:8px;font-family:monospace;font-size:13px"><button type="button" onclick="lrsCopyEl('lrsIdMac')" style="padding:0 12px;border:1px solid #cbd5e1;background:#f1f5f9;border-radius:8px;cursor:pointer">复制</button></div></div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
      <button type="button" onclick="lrsCopyCombo()" style="padding:8px 12px;border:1px solid #3a7bd5;color:#3a7bd5;background:#eff6ff;border-radius:8px;cursor:pointer">📋 一键复制全部识别信息</button>
      <a id="lrsIdGo" href="/linkrom?root=card1" style="padding:8px 12px;background:#3a7bd5;color:#fff;border-radius:8px;text-decoration:none;font-size:13px">前往 LinkRom在线服务 →</a>
      <span id="lrsIdMsg" style="font-size:12.5px;color:#16a34a;align-self:center"></span>
    </div>
  </div>
</div>
<script>
(function(){
  function findBar(){
    var b=document.getElementById('bkb');
    if(b && b.parentNode) return b.parentNode;
    return null;
  }
  function inject(){
    if(document.getElementById('lrsIdBtn')) return;
    var bar=findBar(); if(!bar) return;
    var btn=document.createElement('button');
    btn.id='lrsIdBtn'; btn.type='button'; btn.textContent='🆔 本机识别码';
    btn.title='查看本机芯片序列号 + Wi-Fi MAC，一键复制';
    btn.onclick=lrsIdOpen;
    if(b.parentNode) b.parentNode.insertBefore(btn, b.nextSibling);
  }
  window.lrsCopyText=function(txt, cb){
    function fb(){
      var ta=document.createElement('textarea'); ta.value=txt; ta.style.position='fixed'; ta.style.opacity='0';
      document.body.appendChild(ta); ta.focus(); ta.select();
      var ok=false; try{ok=document.execCommand('copy');}catch(e){}
      document.body.removeChild(ta); if(cb) cb(ok);
    }
    if(navigator.clipboard && window.isSecureContext){ navigator.clipboard.writeText(txt).then(function(){if(cb)cb(true);}).catch(fb); }
    else fb();
  };
  window.lrsIdOpen=function(){
    document.getElementById('lrsIdMask').style.display='flex';
    document.getElementById('lrsIdMsg').textContent='读取中…';
    fetch('/api/lrsvc/identity?root='+encodeURIComponent(ROOT_KEY||'card1'),{cache:'no-store'}).then(function(r){return r.json();}).then(function(j){
      document.getElementById('lrsIdChip').value=j.chip_serial||'（未读取到）';
      document.getElementById('lrsIdMac').value=j.wifi_mac||'（未读取到）';
      var m=new URLSearchParams(location.search).get('root')||'card1';
      document.getElementById('lrsIdGo').href='/linkrom?root='+encodeURIComponent(m);
      document.getElementById('lrsIdMsg').textContent=j.chip_serial?'已读取硬件标识':'未读取到芯片序列号（将使用 Wi-Fi MAC 标识）';
    }).catch(function(){document.getElementById('lrsIdMsg').textContent='读取失败';});
  };
  window.lrsIdClose=function(){ document.getElementById('lrsIdMask').style.display='none'; };
  window.lrsCopyEl=function(id){
    var el=document.getElementById(id); if(!el) return;
    lrsCopyText(el.value, function(ok){ document.getElementById('lrsIdMsg').textContent=ok?'✓ 已复制到剪贴板':'复制失败，请手动长按选择复制'; });
  };
  window.lrsCopyCombo=function(){
    var c=document.getElementById('lrsIdChip').value, m=document.getElementById('lrsIdMac').value;
    lrsCopyText('芯片序列号: '+c+'\nWi-Fi MAC: '+m, function(ok){ document.getElementById('lrsIdMsg').textContent=ok?'✓ 已复制全部识别信息':'复制失败'; });
  };
  inject();
  setInterval(inject, 1500);
})();
</script>
"""


_PAGE_TPL = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>LinkRom在线服务 - 香蕉全能管理器</title>
<style>
:root{color-scheme:light}
*{box-sizing:border-box}
body{margin:0;background:#f4f6f9;color:#1f2937;font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif}
html.dark body{background:#10161d;color:#e5edf5}
header{background:#1b1f24;color:#fff;padding:10px 16px}
main{max-width:1080px;margin:0 auto;padding:14px 12px 40px}
.lrs-card{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:14px 16px;margin-bottom:14px;box-shadow:0 1px 3px rgba(15,23,42,.04)}
html.dark .lrs-card{background:#17202b;border-color:#2c3948}
.lrs-card h2{margin:0 0 6px;font-size:16px}
.lrs-hint{font-size:12.5px;color:#64748b;line-height:1.6;margin:0 0 10px}
html.dark .lrs-hint{color:#94a3b8}
.lrs-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px}
.lrs-kv{flex:1 1 280px;min-width:0}
.lrs-kv label{display:block;font-size:12px;color:#64748b;margin-bottom:3px}
html.dark .lrs-kv label{color:#94a3b8}
.lrs-in{width:100%;padding:8px 10px;border:1px solid #cbd5e1;border-radius:8px;font-size:13.5px;background:#f8fafc;color:inherit}
html.dark .lrs-in{background:#101820;border-color:#334155}
.lrs-mono{font-family:ui-monospace,Consolas,monospace}
button.lrs-btn{padding:9px 14px;border:1px solid #cbd5e1;background:#f8fafc;color:#1e293b;border-radius:8px;font-size:13.5px;cursor:pointer;white-space:nowrap}
html.dark button.lrs-btn{background:#202b38;border-color:#3b495b;color:#e2e8f0}
button.lrs-btn:hover{filter:brightness(.97)}
button.lrs-pri{background:#3a7bd5;border-color:#3a7bd5;color:#fff;font-weight:600}
button.lrs-grn{background:#16a34a;border-color:#16a34a;color:#fff;font-weight:600}
button.lrs-red{background:#dc2626;border-color:#dc2626;color:#fff;font-weight:600}
button.lrs-btn:disabled{opacity:.5;cursor:not-allowed}
.lrs-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:8px 0 12px}
.lrs-box{background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:10px 12px}
html.dark .lrs-box{background:#101820;border-color:#2c3948}
.lrs-box .t{font-size:12px;color:#64748b}
html.dark .lrs-box .t{color:#94a3b8}
.lrs-box .n{font-size:22px;font-weight:700;margin-top:2px;font-variant-numeric:tabular-nums}
.lrs-ok{color:#16a34a}.lrs-err{color:#dc2626}.lrs-warn{color:#d97706}.lrs-mut{color:#64748b}
.lrs-badge{display:inline-block;padding:2px 9px;border-radius:99px;font-size:12px;font-weight:600;background:#e2e8f0;color:#334155}
.lrs-badge.b{background:#dcfce7;color:#15803d}
.lrs-badge.no{background:#fee2e2;color:#b91c1c}
.lrs-bar{height:12px;background:#e2e8f0;border-radius:8px;overflow:hidden;margin:8px 0}
html.dark .lrs-bar{background:#263342}
.lrs-bar>div{height:100%;width:0;background:linear-gradient(90deg,#3a7bd5,#16a34a);transition:width .2s}
.lrs-log{background:#0f172a;color:#dbeafe;border-radius:8px;padding:10px 12px;height:230px;overflow:auto;font:12px/1.6 ui-monospace,Consolas,monospace;white-space:pre-wrap;word-break:break-all}
.lrs-sel{padding:8px 10px;border:1px solid #cbd5e1;border-radius:8px;font-size:13.5px;background:#fff;color:inherit;max-width:100%}
html.dark .lrs-sel{background:#101820;border-color:#334155}
</style>
</head>
<body>
<header><h1>LinkRom在线服务</h1></header>
<main>
  <div class="lrs-card">
    <h2>🆔 本机识别码（芯片序列号 + Wi-Fi MAC）</h2>
    <p class="lrs-hint">芯片序列号读取自 RK3568 芯片 OTP（<span class="lrs-mono">/sys/firmware/devicetree/base/serial-number</span>），刷机或换 TF 卡都不会变，是掌机唯一码的首选；Wi-Fi MAC 作为辅助标识。服务来源：<span class="lrs-mono">LinkROM 云端图库</span></p>
    <div class="lrs-row">
      <div class="lrs-kv"><label>芯片序列号（Chip Serial）</label><input id="chipSerial" class="lrs-in lrs-mono" readonly placeholder="读取中…"></div>
      <button class="lrs-btn" type="button" onclick="copyField('chipSerial',this)">📋 复制序列号</button>
      <div class="lrs-kv"><label>Wi-Fi MAC 地址</label><input id="wifiMac" class="lrs-in lrs-mono" readonly placeholder="读取中…"></div>
      <button class="lrs-btn" type="button" onclick="copyField('wifiMac',this)">📋 复制 MAC</button>
    </div>
    <div class="lrs-row" style="margin-top:10px">
      <button id="regBtn" class="lrs-btn lrs-grn" type="button" onclick="doRegister()">⬆ 一键上传并绑定设备（芯片序列号 + Wi-Fi MAC）</button>
      <button class="lrs-btn" type="button" onclick="copyCombo(this)">📋 复制全部识别码</button>
      <span id="bindBadge" class="lrs-badge">未绑定</span>
      <span id="regMsg" style="font-size:12.5px"></span>
    </div>
  </div>

  <div class="lrs-card">
    <h2>📊 刮削额度与服务器同步 <span style="font-weight:400;font-size:12px" class="lrs-mut">（默认每台机器每天限 100 张）</span></h2>
    <div class="lrs-grid">
      <div class="lrs-box"><div class="t">今日已刮削</div><div class="n" id="stUsed">—</div></div>
      <div class="lrs-box"><div class="t">每日上限</div><div class="n" id="stLimit">100</div></div>
      <div class="lrs-box"><div class="t">剩余刮削额度</div><div class="n lrs-ok" id="stRem">—</div></div>
      <div class="lrs-box"><div class="t">今日使用流量</div><div class="n" id="stTraffic" style="font-size:17px">—</div></div>
      <div class="lrs-box"><div class="t">累计总刮削 / 总流量</div><div class="n" id="stTotal" style="font-size:16px">—</div></div>
    </div>
    <div class="lrs-row">
      <button id="syncBtn" class="lrs-btn" type="button" onclick="manualSync()">🔄 同步服务器信息</button>
      <span id="srvState" class="lrs-badge">状态未知</span>
      <span id="syncInfo" class="lrs-hint" style="margin:0"></span>
    </div>
    <div id="banWarn" style="display:none;background:#fef2f2;color:#b91c1c;border:1px solid #fecaca;padding:8px 12px;border-radius:8px;font-size:13px;margin-top:6px">⚠️ 该设备已被管理员禁止刮削，无法开始刮削。请联系服务器管理员在后台解除封禁。</div>
  </div>

  <div class="lrs-card">
    <h2>🎯 选择平台刮削封面</h2>
    <p class="lrs-hint">已<b>自动识别所有存储</b>（内置存储与 TF 卡插卡自动合并扫描，无需选择存储卡）。只刮 LinkROM 服务器有对应封面的游戏；封面统一以 <span class="lrs-mono">.png</span> 写入该 ROM 所在目录的 <span class="lrs-mono">media/box/&lt;名字&gt;.png</span>（若服务器下发 WebP，会在浏览器里自动转成 PNG）。<b>每次点「开始刮削」前都会强制同步服务器信息</b>，同步失败或额度不足不会开始。</p>
    <div class="lrs-row">
      <label style="font-size:13px">指定平台：</label>
      <select id="platSel" class="lrs-sel" style="min-width:280px"><option value="">正在扫描平台…</option></select>
      <label style="font-size:13px;display:flex;align-items:center;gap:5px"><input type="checkbox" id="skipHas" checked> 跳过已有封面的 ROM（推荐，省额度）</label>
    </div>
    <div class="lrs-row" style="margin-top:8px;align-items:flex-start">
      <label style="font-size:13px;display:flex;align-items:center;gap:5px"><input type="checkbox" id="useHash" checked> 名称匹配不到时用 SHA-256 哈希兜底（推荐）</label>
    </div>
    <div style="font-size:12px;color:#6b7280;line-height:1.6;margin-top:4px">
      匹配顺序：精确文件名/同名 → 去地区/汉化版/修改版标签、去首字母前缀（如 R 忍者神龟2）→ 系列别名与早期汉化名（口袋妖怪/宝可梦、太空战士/最终幻想等）→ 同名多版本自动共用封面 → SHA-256 哈希兜底。哈希兜底仅在前面都没找到时才读本机 ROM 算哈希，并按大小+修改时间永久缓存，二次运行直接读缓存秒查。
    </div>
    <div class="lrs-row" style="margin-top:10px">
      <button id="startBtn" class="lrs-btn lrs-pri" type="button" onclick="startScrape()">▶ 开始刮削（先同步服务器信息）</button>
      <button id="stopBtn" class="lrs-btn lrs-red" type="button" disabled onclick="stopScrape()">⏹ 停止刮削</button>
      <span id="runState" class="lrs-mut" style="font-size:12.5px"></span>
    </div>
    <div class="lrs-bar"><div id="progFill"></div></div>
    <div class="lrs-row" style="font-size:12.5px">
      <span>进度：<b id="pDone">0</b> / <span id="pTotal">0</span></span>
      <span>成功：<b class="lrs-ok" id="pOk">0</b></span>
      <span>未匹配/跳过：<b class="lrs-warn" id="pMiss">0</b></span>
      <span>失败：<b class="lrs-err" id="pFail">0</b></span>
      <span style="margin-left:auto;max-width:52%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" id="curFile"></span>
    </div>
    <div id="logBox" class="lrs-log" style="margin-top:8px">[准备就绪] 提示：首次使用请先点上方「一键上传并绑定设备」，然后选择平台开始刮削。
</div>
  </div>
</main>
<script>
(function(){
  var ROOT0 = '@@ROOT_KEY@@';
  var bound = false, running = false, stopFlag = false, sessionId = '';
  var S = {done:0, total:0, ok:0, miss:0, fail:0};

  function $(id){ return document.getElementById(id); }
  function esc(s){ return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
  function fmtSize(n){ n=Number(n||0); if(n<1024)return n+' B'; if(n<1048576)return (n/1024).toFixed(1)+' KB'; return (n/1048576).toFixed(2)+' MB'; }
  function nowStr(){ var d=new Date(); function p(x){return x<10?'0'+x:''+x;} return p(d.getHours())+':'+p(d.getMinutes())+':'+p(d.getSeconds()); }
  function log(msg, cls){
    var b=$('logBox'); if(!b) return;
    var line=document.createElement('div'); if(cls) line.className=cls;
    line.textContent='['+nowStr()+'] '+msg; b.appendChild(line);
    b.scrollTop=b.scrollHeight;
    while(b.childNodes.length>400) b.removeChild(b.firstChild);
  }

  function apiGet(p){
    return fetch(p,{cache:'no-store',credentials:'same-origin'}).then(function(r){return r.json();});
  }
  function apiPost(p, body){
    var ctrl=new AbortController(); var timer=setTimeout(function(){try{ctrl.abort();}catch(e){}}, 90000);
    return fetch(p,{method:'POST',cache:'no-store',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{}),signal:ctrl.signal})
      .then(function(r){return r.json();}).finally(function(){clearTimeout(timer);});
  }

  window.lrsCopy=function(txt, el){
    function done(ok){
      if(!el) return;
      var old=el.textContent; el.textContent=ok?'✓ 已复制':'复制失败';
      setTimeout(function(){ el.textContent=old; }, 1400);
    }
    function fb(){
      var ta=document.createElement('textarea'); ta.value=txt; ta.style.position='fixed'; ta.style.opacity='0';
      document.body.appendChild(ta); ta.focus(); ta.select();
      var ok=false; try{ok=document.execCommand('copy');}catch(e){}
      document.body.removeChild(ta); done(ok);
    }
    if(navigator.clipboard && window.isSecureContext){ navigator.clipboard.writeText(txt).then(function(){done(true);}).catch(fb); }
    else fb();
  };
  window.copyField=function(id, el){ lrsCopy($(id).value, el); };
  window.copyCombo=function(el){ lrsCopy('芯片序列号: '+$('chipSerial').value+'\nWi-Fi MAC: '+$('wifiMac').value, el); };

  function applyStatus(j, fromCache){
    if(!j) return;
    bound = j.bound !== undefined ? j.bound : bound;
    var badge=$('bindBadge');
    badge.textContent = bound ? '✅ 已绑定设备' : '未绑定';
    badge.className = 'lrs-badge ' + (bound ? 'b' : '');
    if(j.daily_limit !== undefined){
      $('stUsed').textContent = j.used_today;
      $('stLimit').textContent = j.daily_limit;
      $('stRem').textContent = j.remaining;
      $('stTraffic').textContent = fmtSize(j.traffic_today);
      $('stTotal').textContent = (j.total_used||0) + ' 张 / ' + fmtSize(j.traffic_total||0);
    }
    var ss=$('srvState');
    if(j.banned){
      ss.textContent='🚫 已被禁止刮削'; ss.className='lrs-badge no';
      $('banWarn').style.display='block';
    } else {
      ss.textContent = bound ? '🟢 服务正常' : '未注册';
      ss.className = 'lrs-badge ' + (bound ? 'b' : '');
      $('banWarn').style.display='none';
    }
    if(fromCache) $('syncInfo').textContent='当前显示本地缓存额度，刮削前会自动同步最新服务器信息';
  }

  function refreshIdentity(){
    apiGet('/api/lrsvc/local').then(function(j){
      $('chipSerial').value=j.chip_serial||'（未读取到）';
      $('wifiMac').value=j.wifi_mac||'（未读取到）';
      bound=!!j.bound;
      applyStatus(j.cached, true);
      if(!j.cached){ $('bindBadge').textContent=bound?'已绑定（点同步获取额度）':'未绑定'; $('bindBadge').className='lrs-badge '+(bound?'b':''); }
      if(bound){ doSync(true); }
    });
  }

  window.doRegister=function(){
    if(running) return;
    var btn=$('regBtn'); btn.disabled=true;
    $('regMsg').textContent='正在上传芯片序列号与 Wi-Fi MAC…'; $('regMsg').className='lrs-mut';
    apiPost('/api/lrsvc/register', {}).then(function(j){
      btn.disabled=false;
      if(j.ok){
        bound=true;
        applyStatus(j, false);
        $('regMsg').textContent='上传成功！今日剩余刮削额度 '+j.remaining+' 张（每日上限 '+j.daily_limit+' 张）';
        $('regMsg').className='lrs-ok';
        log('✅ 设备一键上传并绑定成功，剩余刮削额度 '+j.remaining+' 张','lrs-ok');
      } else {
        $('regMsg').textContent=j.error||'上传失败'; $('regMsg').className='lrs-err';
        log('❌ 上传失败：'+(j.error||''),'lrs-err');
      }
    }).catch(function(e){ btn.disabled=false; $('regMsg').textContent='上传请求异常：'+e; $('regMsg').className='lrs-err'; });
  };

  function doSync(silent){
    return apiPost('/api/lrsvc/sync', {}).then(function(j){
      if(j.ok){ applyStatus(j, false); $('syncInfo').textContent='已同步服务器信息（剩余 '+j.remaining+' 张）· '+nowStr(); }
      else {
        bound = j.bound !== false ? bound : false;
        applyStatus(j, false);
        if(!silent) log('同步失败：'+(j.error||''),'lrs-err');
      }
      return j;
    }).catch(function(e){
      $('srvState').textContent='⚠️ 连接服务器失败'; $('srvState').className='lrs-badge no';
      if(!silent) log('连接服务器失败：'+e,'lrs-err');
      return {ok:false};
    });
  }
  window.manualSync=function(){ doSync(false); };

  function loadPlatforms(){
    var sel=$('platSel');
    sel.innerHTML='<option value="">正在自动扫描全部存储平台…</option>';
    apiPost('/api/lrsvc/platforms', {}).then(function(j){
      var ps=j.platforms||[];
      sel.innerHTML='';
      if(!ps.length){
        sel.innerHTML='<option value="">未在所有存储中扫描到可刮削平台（支持 GB/GBC/GBA/FC/SFC/MD/NDS 等）</option>';
        return;
      }
      var totalMiss=0; ps.forEach(function(p){ totalMiss+=p.missing; });
      sel.innerHTML='<option value="__all">🌐 全部可刮平台（缺封面共 '+totalMiss+' 个）</option>';
      ps.forEach(function(p){
        var o=document.createElement('option'); o.value=p.sid;
        o.textContent=p.lr_platform+'（'+p.sid+'）：ROM '+p.total+' 个，缺封面 '+p.missing+' 个';
        sel.appendChild(o);
      });
    }).catch(function(e){ sel.innerHTML='<option value="">平台扫描失败</option>'; });
  }

  function collectQueue(){
    var val=$('platSel').value, skip=$('skipHas').checked;
    if(!val) return Promise.resolve([]);
    var sids=[];
    if(val==='__all'){ var opts=$('platSel').options; for(var i=0;i<opts.length;i++){ var v=opts[i].value; if(v&&v!=='__all') sids.push(v); } }
    else sids=[val];
    var seen={}, chain=Promise.resolve([]);
    sids.forEach(function(sid){
      chain=chain.then(function(acc){
        return apiPost('/api/lrsvc/roms', {sid: sid}).then(function(j){
          var rs=(j.roms||[]);
          if(skip) rs=rs.filter(function(r){ return !r.has_box; });
          var add=[];
          rs.forEach(function(r){ var k=r.root_key+'|'+r.folder+'|'+String(r.stem||r.name).toLowerCase(); if(!seen[k]){ seen[k]=1; add.push(r); } });
          return acc.concat(add);
        });
      });
    });
    return chain;
  }

  // WebP / JPEG → PNG（浏览器 Canvas 转码；原图已是 PNG 直接返回）
  function toPngB64(b64, ctype){
    if(ctype==='image/png') return Promise.resolve({b64:b64, ctype:'image/png'});
    var bin=atob(b64), arr=new Uint8Array(bin.length);
    for(var i=0;i<bin.length;i++) arr[i]=bin.charCodeAt(i);
    var url=URL.createObjectURL(new Blob([arr],{type:ctype||'image/webp'}));
    return new Promise(function(res, rej){
      var im=new Image();
      im.onload=function(){
        try{
          var c=document.createElement('canvas'); c.width=im.naturalWidth; c.height=im.naturalHeight;
          c.getContext('2d').drawImage(im,0,0);
          var d=c.toDataURL('image/png');
          URL.revokeObjectURL(url);
          res({b64:d.slice(d.indexOf(',')+1), ctype:'image/png'});
        }catch(e){ URL.revokeObjectURL(url); rej(e); }
      };
      im.onerror=function(){ URL.revokeObjectURL(url); rej(new Error('浏览器解码图片失败')); };
      im.src=url;
    });
  }

  function updateProg(){
    $('pDone').textContent=S.done; $('pTotal').textContent=S.total;
    $('pOk').textContent=S.ok; $('pMiss').textContent=S.miss; $('pFail').textContent=S.fail;
    $('progFill').style.width=(S.total?Math.min(100,Math.round(S.done*100/S.total)):0)+'%';
  }

  window.stopScrape=function(){
    if(!running) return;
    stopFlag=true; $('runState').textContent='正在停止…（当前这张处理完后即停）'; $('stopBtn').disabled=true;
  };

  window.startScrape=function(){
    if(running) return;
    if(!bound){ log('⚠️ 请先点击「一键上传并绑定设备」，再开始刮削','lrs-warn'); alert('请先点击上方「一键上传并绑定设备」上传芯片序列号与 Wi-Fi MAC'); return; }
    running=true; stopFlag=false;
    $('startBtn').disabled=true; $('stopBtn').disabled=false;
    $('runState').textContent='正在强制同步服务器信息…';
    log('🔄 刮削前先同步服务器信息…');

    apiPost('/api/lrsvc/begin', {}).then(function(bj){
      if(!bj.ok){
        running=false; $('startBtn').disabled=false; $('stopBtn').disabled=true; $('runState').textContent='未开始';
        applyStatus(bj.status||bj, false);
        log('⛔ 已拒绝开始刮削：'+(bj.error||'同步服务器信息失败'),'lrs-err');
        alert('无法开始刮削：'+(bj.error||'同步服务器信息失败'));
        return;
      }
      applyStatus(bj, false);
      sessionId = bj.session_id || '';
      log('✅ 服务器同步完成：今日已用 '+bj.used_today+' / '+bj.daily_limit+'，剩余额度 '+bj.remaining+' 张。','lrs-ok');
      $('runState').textContent='正在生成指定平台任务列表…';
      return collectQueue().then(function(queue){
        S={done:0,total:queue.length,ok:0,miss:0,fail:0}; updateProg();
        if(!queue.length){
          running=false; $('startBtn').disabled=false; $('stopBtn').disabled=true; $('runState').textContent='无待处理 ROM';
          log('所选平台没有需要处理的 ROM（可取消「跳过已有封面」重试）。','lrs-warn');
          return;
        }
        log('📋 待处理 ROM 共 '+queue.length+' 个（已按封面目标去重并核对磁盘，已有封面自动剔除），开始刮削…');
        if(bj.remaining != null && queue.length > Number(bj.remaining)){
          log('⚠️ 提示：本次队列 '+queue.length+' 个超过今日剩余额度 '+bj.remaining+' 张，额度用完后的新游戏会被拒绝；同一游戏今日已刮过的复用不再扣张数。','lrs-warn');
        }
        $('runState').textContent='刮削进行中';
        return runLoop(queue, 0);
      });
    }).catch(function(e){
      running=false; $('startBtn').disabled=false; $('stopBtn').disabled=true;
      log('⛔ 同步/启动异常：'+e,'lrs-err');
    });
  };

  function finishBatch(){
    var wasStop = stopFlag;
    var msg=(wasStop?'⏹ 已手动停止。':'🏁 本批刮削结束。')+'成功 '+S.ok+' 张，未匹配/跳过 '+S.miss+' 个，失败 '+S.fail+' 个（总处理 '+S.done+'/'+S.total+'）。';
    log(msg,'lrs-ok');
    $('runState').textContent = wasStop ? '已停止' : '已完成';
    running=false; stopFlag=false;
    $('startBtn').disabled=false; $('stopBtn').disabled=true;
    doSync(true); loadPlatforms();
  }

  function runLoop(queue, idx){
    if(idx>=queue.length || stopFlag || !running){
      finishBatch();
      return Promise.resolve();
    }
    var r=queue[idx];
    $('curFile').textContent=r.name;
    $('curFile').title=r.name;
    $('runState').textContent='刮削中 '+(idx+1)+'/'+queue.length;

    // 无分叉单链设计：各分支只返回 {delay:毫秒}，绝不自行调用 next/runLoop/setTimeout(runLoop)；
    // 统一在末尾唯一的 .then 里递归下一项，数学上保证每个 idx 只处理一次、进度 S.done 永不超过 S.total。
    return apiPost('/api/lrsvc/scrape_one', {root_key:r.root_key, sid:r.sid, folder:r.folder, rel:r.rel, name:r.name, stem:r.stem, size:r.size, use_hash:$('useHash').checked, session_id:sessionId, force:!$('skipHas').checked})
      .then(function(j){
        if(j.stop){
          S.done++; updateProg();
          log('⛔ 刮削已中止：'+(j.error||j.code),'lrs-err');
          return {delay:0, halt:true};
        }
        if(!j.matched){
          S.miss++; S.done++; updateProg();
          if(j.code==='rate_limited'){
            var ws=Math.max(1,Math.min(parseInt(j.retry_after||5,10)||5,30));
            log('⏳ 服务器限流保护，休息 '+ws+' 秒后继续刮削（本次未扣额度，串行继续不分叉）','lrs-warn');
            return {delay:ws*1000};
          }
          if(j.code==='already_has_box') log('↷ 跳过 '+r.name+'（本地已有封面，未请求服务器不扣额度）');
          else if(j.code==='net_err') log('网络异常跳过 '+r.name+'：'+(j.message||''),'lrs-warn');
          else log('· 未匹配 '+r.name+'（'+(j.message||j.code||'未找到')+'）');
          return {delay:120};
        }
        return toPngB64(j.b64, j.content_type).catch(function(){ return {b64:j.b64, ctype:j.content_type}; })
          .then(function(imgData){
            return apiPost('/api/lrsvc/save_cover', {root_key:r.root_key, folder:r.folder, stem:r.stem, b64:imgData.b64, log_id:j.meta&&j.meta.log_id});
          })
          .then(function(sj){
            S.done++;
            if(sj.ok){
              S.ok++;
              if(sj.remaining!==undefined&&sj.remaining!==null) $('stRem').textContent=sj.remaining;
              var via=(j.meta&&j.meta.via)||'exact';
              var tag=via==='sha256'?' [SHA-256哈希匹配'+(j.meta&&j.meta.sha_cached?'·读缓存':'')+']':(via==='alias'?' [别名/汉化名匹配]':(via==='clean'?' [标签/前缀清洗匹配]':''));
              if(j.meta&&j.meta.multi_share) tag+=' [同名共用封面]';
              if(j.meta&&j.meta.dup_reuse) tag+=' [今日已刮复用·未重复扣额度]';
              log('✔ '+r.name+' → '+(j.meta&&j.meta.title||'')+tag+'（已存 media/box/'+(sj.path?String(sj.path).split('/').pop():r.stem.toLowerCase()+(sj.ext||'.png'))+'，剩余额度 '+(sj.remaining!=null?sj.remaining:'-')+'）','lrs-ok');
            } else {
              S.fail++;
              if(sj.remaining!==undefined&&sj.remaining!==null) $('stRem').textContent=sj.remaining;
              log('✘ '+r.name+' 保存失败：'+(sj.error||''),'lrs-err');
            }
            updateProg();
            return {delay:150};
          });
      })
      .catch(function(e){
        S.fail++; S.done++; updateProg();
        log('✘ 请求异常 '+r.name+'：'+e,'lrs-err');
        return {delay:200};
      })
      .then(function(step){
        step = step || {delay:150};
        if(step.halt){
          running=false;
          doSync(true);
          $('startBtn').disabled=false; $('stopBtn').disabled=true;
          $('runState').textContent='已安全中止';
          log('⛔ 已安全中止：成功 '+S.ok+' 张，未匹配/跳过 '+S.miss+' 个，失败 '+S.fail+' 个（处理 '+S.done+'/'+S.total+'），旧页面不会再继续扣费。','lrs-warn');
          return Promise.resolve();
        }
        if(stopFlag || !running){
          finishBatch();
          return Promise.resolve();
        }
        return new Promise(function(res){ setTimeout(res, step.delay==null?150:step.delay); })
          .then(function(){ return runLoop(queue, idx+1); });
      });
  }

  refreshIdentity();
  loadPlatforms();
})();
</script>
</body></html>
"""
