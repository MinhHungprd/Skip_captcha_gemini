# ====== FILE 1/2: u2d.py (updated) ======
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
u2d.py — HTTP bridge (uiautomator2 only; no OpenCV/Numpy)
NEW:
  - GET  /uidump_summary   → Trả về danh sách node (class,id,text,desc,bounds) + tâm theo % (cx_pct, cy_pct)
    * Mục tiêu: lấy % tap trực tiếp từ UI dump, nhanh và gọn cho runner
    * Body (POST cũng được): {
        "only_classes": ["android.widget.Image", ...],  # lọc theo class (tùy chọn)
        "limit": 0  # 0 = không giới hạn
      }

Các endpoints cũ giữ nguyên: /health, /pkg, /exists, /tap_abs, /tap_pct, /swipe_pct, /key, /start_pkg, /screencap
"""
import os, time, threading, traceback, json, re, base64, io, signal
import xml.etree.ElementTree as ET
import subprocess
from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException
from typing import Optional

app = Flask(__name__)
app.url_map.strict_slashes = False

U2D_LOG = int(os.environ.get("U2D_LOG", "1"))  # NEW
# disable werkzeug/app logs nếu U2D_LOG=0
if U2D_LOG == 0:
    import logging
    logging.getLogger('werkzeug').disabled = True
    app.logger.disabled = True

def ulog(msg: str):
    if U2D_LOG != 0:
        print(msg, flush=True)

SERIAL     = None
_DEVICE    = None
_STATE     = "booting"  # booting | ready | error
_LAST_ERR  = ""
_LOCK      = threading.RLock()
_BG_STARTED= False
_BG_THREAD = None

_WH_CACHE  = [1080, 1920]
_APP_CACHE = {}
u2 = None
ADB = os.environ.get("ADB_PATH") or "adb"
ORIENT_USE_ADB_DUMPSYS = int(os.environ.get("ORIENT_USE_ADB_DUMPSYS", "0"))
START_PKG_LIGHT = int(os.environ.get("START_PKG_LIGHT", "1"))

# ---------- helpers ----------

def _safe(v):
    if isinstance(v, (str, int, float, bool)) or v is None: return v
    try: return str(v)
    except Exception: return None

def _set_state(state: str, err: str = ""):
    global _STATE, _LAST_ERR
    with _LOCK: _STATE, _LAST_ERR = state, err


def _win_wh(d):
    try:
        w, h = d.window_size(); w, h = int(w), int(h)
        with _LOCK: _WH_CACHE[0], _WH_CACHE[1] = w, h
        return w, h
    except Exception:
        with _LOCK: return int(_WH_CACHE[0]), int(_WH_CACHE[1])


def _cur_pkg(d):
    try:
        cur = d.app_current() or {}
        pkg = cur.get("package") or cur.get("currentPackageName") or ""
        safe_cur = {k: _safe(v) for k, v in cur.items()}
        with _LOCK: _APP_CACHE.clear(); _APP_CACHE.update(safe_cur)
        return pkg
    except Exception:
        return ""


def _dev_ready_or_json():
    with _LOCK: d, st = _DEVICE, _STATE
    if st != "ready" or d is None:
        ensure_bg_init()
        return None, jsonify({"ok": False, "state": st, "error": "device not ready"}), 200
    return d, None, None


def ensure_bg_init():
    global _BG_STARTED, _BG_THREAD
    with _LOCK:
        if _BG_STARTED: return
        _BG_STARTED = True
    t = threading.Thread(target=_bg_worker, name="u2d-init", daemon=True)
    t.start()
    with _LOCK: _BG_THREAD = t


def _bg_worker():
    """
    - Kết nối uiautomator2 1 lần (có retry + backoff nếu lỗi).
    - Sau khi connect OK -> lưu vào _DEVICE, cập nhật state=ready.
    - Sau đó dùng d trong vòng while True gọi work(d), KHÔNG reconnect mỗi vòng.
    """
    global _DEVICE, u2

    # 1) Đảm bảo import được uiautomator2
    if globals().get("u2") is None:
        import importlib
        globals()["u2"] = importlib.import_module("uiautomator2")

    d = None
    backoff = 1.0

    # 2) Vòng lặp chỉ để RECONNECT cho đến khi thành công
    while True:
        try:
            _set_state("booting")

            # Kết nối tới device (SERIAL là ip:port hoặc None -> default device)
            d = u2.connect(SERIAL) if SERIAL else u2.connect()

            # Chạm d.info để xác thực kết nối
            _ = d.info

            # Lưu kích thước màn hình vào cache
            try:
                w, h = d.window_size()
                with _LOCK:
                    _WH_CACHE[0], _WH_CACHE[1] = int(w), int(h)
            except Exception:
                pass

            # Lưu app_current vào cache (nếu cần)
            try:
                cur = d.app_current() or {}
                safe_cur = {k: _safe(v) for k, v in cur.items()}
                with _LOCK:
                    _APP_CACHE.clear()
                    _APP_CACHE.update(safe_cur)
            except Exception:
                pass

            # Lưu device vào biến global dùng chung
            with _LOCK:
                globals()["_DEVICE"] = d

            _set_state("ready")
            break  # CONNECT THÀNH CÔNG -> THOÁT VÒNG RECONNECT
        except Exception as e:
            _set_state("error", f"{type(e).__name__}: {e}")
            time.sleep(backoff)
            backoff = min(backoff * 1.7, 10.0)  # exponential backoff tối đa 10s
            continue

def _clamp(v, lo, hi):
    try: v = float(v)
    except Exception: v = lo
    return max(lo, min(hi, v))

# --- ORIENTATION HELPERS ---
ORIENT_RE   = re.compile(r"mCurrentOrientation=(\d+)")   # 1=PORTRAIT, 2=LANDSCAPE
ROTATE_RE   = re.compile(r"SurfaceOrientation:\s*(\d)")  # 0,1,2,3 -> 0/90/180/270

def _adb_sh(serial: str, args: list[str], timeout: float = 3.0) -> str:
    """
    Chạy: adb -s <serial> shell <args...>, trả về stdout (str), không raise nếu lỗi nhẹ.
    """
    try:
        p = subprocess.run([ADB, "-s", serial, "shell", *args],
                        capture_output=True, text=True, timeout=timeout)
        out = (p.stdout or "") + (p.stderr or "")
        return out.strip()
    except Exception:
        return ""

def _map_rotation_to_deg(rot_val: int) -> int:
    # Android Surface.ROTATION_* -> degrees
    return {0: 0, 1: 90, 2: 180, 3: 270}.get(int(rot_val), 0)

# def _read_orientation_via_dumpsys(serial: str) -> tuple[str|None, int|None]:
#     """
#     Trả về (mode, degrees) nếu đọc được, ngược lại (None, None).
#     mode ∈ {"portrait", "landscape"}
    
#     """
#     if not ORIENT_USE_ADB_DUMPSYS:
#         return None, None
#     # Ưu tiên lấy định hướng: dumpsys window
#     w = _adb_sh(serial, ["dumpsys", "window"])
#     mode = None
#     if w:
#         m = ORIENT_RE.search(w)
#         if m:
#             val = int(m.group(1))
#             if val == 1:
#                 mode = "portrait"
#             elif val == 2:
#                 mode = "landscape"

#     # Lấy góc quay (0/90/180/270): dumpsys input
#     deg = None
#     i = _adb_sh(serial, ["dumpsys", "input"])
#     if i:
#         r = ROTATE_RE.search(i)
#         if r:
#             deg = _map_rotation_to_deg(int(r.group(1)))

#     return mode, deg

def _fallback_orientation_via_size(d) -> tuple[str, int]:
    """
    Fallback: dựa theo kích thước màn hình hiện tại.
    """
    try:
        w, h = d.window_size()
        if w >= h:
            return "landscape", 90  # quy ước phổ biến
        else:
            return "portrait", 0
    except Exception:
        return "portrait", 0  # an toàn

# ---------- exists/text (giữ nguyên từ bản của bạn) ----------

def _exists_ids(d, ids):
    found = []
    for rid_raw in ids or []:
        try:
            rid = str(rid_raw)
            res = rid[3:] if rid.startswith("id:") else rid
            ok = False
            try:
                if d(resourceId=res).exists: ok = True
            except Exception: pass
            if not ok:
                try:
                    x1 = d.xpath(f"//*[@resource-id='{res}']").exists
                    x2 = d.xpath(f"//*[contains(@resource-id,'{res}')]").exists
                    ok = bool(x1 or x2)
                except Exception: pass
            if ok: found.append(f"id:{res}")
        except Exception: pass
    return found


def _exists_texts(d, texts):
    found = []
    for t_raw in texts or []:
        try:
            t = str(t_raw)
            t_norm = re.sub(r"\s+", " ", t.strip())
            ok = False
            try:
                if d(text=t_norm).exists or d(description=t_norm).exists: ok = True
            except Exception: pass
            if not ok:
                try:
                    if d(textContains=t_norm).exists or d(descriptionContains=t_norm).exists: ok = True
                except Exception: pass
            if not ok:
                patt = f"(?i).*{re.escape(t_norm)}.*"
                try:
                    if d(textMatches=patt).exists or d(descriptionMatches=patt).exists: ok = True
                except Exception: pass
            if not ok:
                try:
                    x1 = d.xpath(f"//*[@text='{t_norm}']").exists
                    x2 = d.xpath(f"//*[contains(@text,'{t_norm}')]").exists
                    x3 = d.xpath(f"//*[@content-desc='{t_norm}']").exists
                    x4 = d.xpath(f"//*[contains(@content-desc,'{t_norm}')]").exists
                    ok = bool(x1 or x2 or x3 or x4)
                except Exception: pass
            if ok: found.append(t)
        except Exception: pass
    return found


def _ensure_wake(d):
    try:
        if not d.info.get("screenOn", True):
            d.screen_on(); time.sleep(0.2)
        try: d.unlock()
        except Exception: pass
    except Exception: pass

# ---------- error handler ----------
@app.errorhandler(Exception)
def _any_ex(e):
    if isinstance(e, HTTPException):
        return e
    tb = traceback.format_exc()
    return jsonify({"ok": False, "state": "error", "error": f"{type(e).__name__}: {e}", "trace": tb}), 200

# ---------- util routes ----------
@app.get("/health")
@app.get("/health/")
def health():
    with _LOCK:
        st, err, wh, ac = _STATE, _LAST_ERR, list(_WH_CACHE), dict(_APP_CACHE)
    ok = (st == "ready")
    # THÊM serial=SERIAL ở đây
    return jsonify({
        "ok": ok,
        "state": st,
        "last_error": err,
        "error": (err or ("device not ready" if not ok else "")),
        "wh": wh,
        "app": ac,
        "serial": SERIAL
    }), 200

@app.get("/pkg")
def pkg_route():
    d, resp, code = _dev_ready_or_json()
    if not d: return resp, code
    pkg = _cur_pkg(d)
    return jsonify({"ok": True, "pkg": pkg}), 200

@app.post("/exists")
def exists_route():
    d, resp, code = _dev_ready_or_json()
    if not d: return resp, code
    payload = request.get_json(silent=True) or {}
    ids    = payload.get("ids")   or []
    texts  = payload.get("texts") or []
    need   = int(payload.get("min_hits", 1))
    found_ids   = _exists_ids(d, ids) if ids else []
    found_texts = _exists_texts(d, texts) if texts else []
    hits = len(found_ids) + len(found_texts)
    return jsonify({"ok": hits >= max(1, need), "hits": hits, "found": found_ids + found_texts}), 200

@app.post("/tap_abs")
def tap_abs_route():
    d, resp, code = _dev_ready_or_json()
    if not d: return resp, code
    j = request.get_json(silent=True) or {}
    try:
        x = int(j.get("x")); y = int(j.get("y"))
    except Exception:
        return jsonify({"ok": False, "error": "missing/invalid x/y"}), 200
    _ensure_wake(d)
    w, h = _win_wh(d)
    X = max(0, min(w-1, x)); Y = max(0, min(h-1, y))
    try:
        d.click(X, Y); return jsonify({"ok": True, "x": X, "y": Y}), 200
    except Exception as e:
        return jsonify({"ok": False, "error": f"tap_abs: {type(e).__name__}: {e}"}), 200

# @app.get("/orientation")
# def get_orientation_route():
#     """
#     Trả về trạng thái xoay màn hình:
#     {
#       "ok": true,
#       "mode": "portrait" | "landscape",
#       "rotation_deg": 0|90|180|270,
#       "source": "dumpsys" | "size-fallback"
#     }
#     """
#     d, resp, code = _dev_ready_or_json()
#     if not d:
#         return resp, code

#     serial = SERIAL  # hoặc d.serial nếu bạn có thuộc tính này
#     mode, deg = _read_orientation_via_dumpsys(serial)

#     if mode is None or deg is None:
#         mode, deg = _fallback_orientation_via_size(d)
#         return jsonify({"ok": True, "mode": mode, "rotation_deg": int(deg), "source": "size-fallback"}), 200

#     return jsonify({"ok": True, "mode": mode, "rotation_deg": int(deg), "source": "dumpsys"}), 200

@app.post("/tap_pct")
def tap_pct_route():
    d, resp, code = _dev_ready_or_json()
    if not d: return resp, code
    j = request.get_json(silent=True) or {}
    try:
        px = float(j.get("px")); py = float(j.get("py"))
    except Exception:
        return jsonify({"ok": False, "error": "missing/invalid px/py"}), 200

    _ensure_wake(d)
    w, h = _win_wh(d)
    base_w = min(w, h)
    base_h = max(w, h)

    if w <= h:
        # màn dọc: giống hiện tại
        X = int(round(px * w / 100.0))
        Y = int(round(py * h / 100.0))
    else:
        # màn ngang: đảo lại base như cách uidump_summary đã dùng
        # (cx_pct = cx*100/base_w với base_w = h, cy_pct = cy*100/base_h với base_h = w)
        X = int(round(px * base_w / 100.0))  # ~ cx
        Y = int(round(py * base_h / 100.0))  # ~ cy

    X = max(0, min(w - 1, X))
    Y = max(0, min(h - 1, Y))
    try:
        d.click(X, Y)
        return jsonify({"ok": True, "x": X, "y": Y, "wh": [w, h]}), 200
    except Exception as e:
        return jsonify({"ok": False, "error": f"tap_pct: {type(e).__name__}: {e}"}), 200


@app.post("/swipe_pct")
def swipe_pct_route():
    d, resp, code = _dev_ready_or_json()
    if not d: return resp, code
    j = request.get_json(silent=True) or {}
    x1 = _clamp(j.get("x1", 50), 0, 100); y1 = _clamp(j.get("y1", 80), 0, 100)
    x2 = _clamp(j.get("x2", 50), 0, 100); y2 = _clamp(j.get("y2", 20), 0, 100)
    dur = float(j.get("duration", 0.2))
    _ensure_wake(d)
    w, h = _win_wh(d)
    X1 = int(round(x1*w/100.0)); Y1 = int(round(y1*h/100.0))
    X2 = int(round(x2*w/100.0)); Y2 = int(round(y2*h/100.0))
    try:
        d.swipe(X1, Y1, X2, Y2, duration=dur)
        return jsonify({"ok": True, "from_to": [X1,Y1,X2,Y2], "duration": dur}), 200
    except Exception as e:
        return jsonify({"ok": False, "error": f"swipe_pct: {type(e).__name__}: {e}"}), 200

@app.post("/touch_path")
def touch_path_route():
    d, resp, code = _dev_ready_or_json()
    if not d: return resp, code
    j = request.get_json(silent=True) or {}
    points = j.get("points") or []
    if len(points) < 1:
        return jsonify({"ok": False, "error": "need >=1 points"}), 200
    
    dur = float(j.get("duration", 0.5))
    hold_start = float(j.get("hold_start", 0))
    hold_end   = float(j.get("hold_end", 0))
    
    # Validation/Clamping
    if dur < 0: dur = 0.1
    
    _ensure_wake(d)
    w, h = _win_wh(d)
    
    # Convert points (presumed pixels, but verifying bounds)
    safe_points = []
    for p in points:
        safe_points.append((max(0, min(w-1, int(p[0]))), max(0, min(h-1, int(p[1])))))
        
    try:
        # 1. Touch Down
        x0, y0 = safe_points[0]
        d.touch.down(x0, y0)
        
        if hold_start > 0:
            time.sleep(hold_start)
            
        # 2. Move (if more than 1 point)
        if len(safe_points) > 1:
            moves = safe_points[1:]
            # Calculate dt per segment (simple constant time approach)
            # Assuming point density controls velocity
            dt = dur / len(moves)
            for mp in moves:
                d.touch.move(mp[0], mp[1])
                # sleep small amount to throttling? u2d touch moves are async? 
                # uiautomator2 touch.move usually is synchronous IPC but fast.
                # To respect "duration", we need to sleep.
                time.sleep(dt)
                
        # 3. Hold End
        if hold_end > 0:
            time.sleep(hold_end)
            
        # 4. Up
        d.touch.up() # x,y optional, uses last
        
        return jsonify({"ok": True, "count": len(safe_points)}), 200
    except Exception as e:
        # Try to release to be safe
        try: d.touch.up()
        except: pass
        return jsonify({"ok": False, "error": f"touch_path: {type(e).__name__}: {e}"}), 200

@app.post("/key")
def key_route():
    d, resp, code = _dev_ready_or_json()
    if not d: return resp, code
    j = request.get_json(silent=True) or {}
    name = (j.get("name") or "").lower()
    if not name: return jsonify({"ok": False, "error": "missing key name"}), 200
    try:
        d.press(name); return jsonify({"ok": True, "key": name}), 200
    except Exception as e:
        return jsonify({"ok": False, "error": f"key: {type(e).__name__}: {e}"}), 200

def _is_foreground(d, pkg: str) -> bool:
    try:
        cur = d.app_current() or {}
        cur_pkg = (cur.get("package") or cur.get("currentPackageName") or "").lower()
        return cur_pkg == (pkg or "").lower()
    except Exception:
        return False

def _resolve_launchable(d, pkg: str) -> Optional[str]:
    """
    Trả về component 'com.pkg/.MainActivity' nếu tìm được.
    Thử 'cmd package resolve-activity --brief', fallback 'pm dump' (nhẹ), nếu không có thì None.
    """
    try:
        # Android 9+ thường OK
        out = d.shell(["cmd", "package", "resolve-activity", "--brief", pkg]).output or ""
        # dạng: com.dapp.metablox/.MainActivity
        line = out.strip().splitlines()[-1].strip()
        if "/" in line and line.startswith(pkg):
            return line
    except Exception:
        pass
    # Fallback đơn giản: thử tìm LAUNCHER activity trong pm dump (không quá nặng)
    try:
        dump = d.shell(["pm", "dump", pkg]).output or ""
        # tìm Activity có CATEGORY_LAUNCHER và ACTION_MAIN
        # lấy component gần đó dạng com.pkg/.SomethingActivity
        comp = None
        for ln in dump.splitlines():
            ln = ln.strip()
            if ln.startswith(pkg) and ("/" in ln) and (".activity" in ln.lower() or "activity" in ln.lower()):
                comp = ln.split()[0]
                break
        if comp and comp.startswith(pkg) and "/" in comp:
            return comp
    except Exception:
        pass
    return None

# @app.post("/orientation")
# def orientation_route():
#     d, resp, code = _dev_ready_or_json()
#     if not d: return resp, code
#     j = request.get_json(silent=True) or {}
#     mode = (j.get("mode") or "portrait").lower()
#     d.freeze_rotation(True)
#     if mode in ("portrait","p","n"): d.set_orientation("n")
#     elif mode in ("landscape","l","left"): d.set_orientation("l")
#     elif mode in ("landscape-right","r","right"): d.set_orientation("r")
#     elif mode in ("auto","a"):
#         d.freeze_rotation(False)
#     return jsonify({"ok": True, "mode": mode}), 200

@app.post("/start_pkg")
def start_pkg_route():
    d, resp, code = _dev_ready_or_json()
    if not d:
        return resp, code
    j = request.get_json(silent=True) or {}
    pkg = j.get("pkg")
    act = j.get("activity")  # ".MainActivity" hoặc "com.pkg/.MainActivity"
    stop = bool(j.get("stop", False))
    use_monkey = bool(j.get("monkey", False))        # đổi mặc định: KHÔNG monkey
    wait_s = float(j.get("wait_s", 0.6))
    prefer_am = bool(j.get("prefer_am", True))        # mặc định ưu tiên AM
    tries_detail = []

    if not pkg:
        return jsonify({"ok": False, "error": "missing pkg"}), 200

    # ---------- helpers chỉ dùng trong hàm ----------
    # ---------- helpers chỉ dùng trong hàm ----------
    if START_PKG_LIGHT:
        # MODE NHẸ: không gọi settings get/put liên tục, chỉ đọc size + khóa xoay bằng API
        def _read_rot():
            try:
                w, h = d.window_size()
            except Exception:
                w, h = -1, -1
            # giữ format 4 phần tử cho dễ log, nhưng không đụng settings
            return "?", "?", w, h

        def _HARD_LOCK(guard_s=0.0):
            try:
                d.freeze_rotation(True)
                d.set_orientation("n")
            except Exception as e:
                tries_detail.append(f"HARD_LOCK(light):{type(e).__name__}:{e}")
            # không loop guard, tránh gọi shell liên tục
    else:
        # MODE CŨ: FULL settings + guard loop (SPAM SHELL/ADB)
        def _read_rot():
            try:
                ar = d.shell(["settings","get","system","accelerometer_rotation"]).output.strip()
            except Exception:
                ar = "?"
            try:
                ur = d.shell(["settings","get","system","user_rotation"]).output.strip()
            except Exception:
                ur = "?"
            try:
                w, h = d.window_size()
            except Exception:
                w, h = -1, -1
            return ar, ur, w, h

        def _HARD_LOCK(guard_s=2.0):
            try:
                d.shell(["settings","put","system","accelerometer_rotation","0"])
                d.shell(["settings","put","system","user_rotation","0"])
            except Exception as e:
                tries_detail.append(f"HARD_LOCK:settings:{type(e).__name__}:{e}")
            try:
                d.freeze_rotation(True)
                d.set_orientation("n")
            except Exception as e:
                tries_detail.append(f"HARD_LOCK:api:{type(e).__name__}:{e}")
            import time
            t0 = time.time()
            while time.time() - t0 < float(guard_s):
                try:
                    ar = d.shell(["settings","get","system","accelerometer_rotation"]).output.strip()
                    if ar != "0":
                        d.shell(["settings","put","system","accelerometer_rotation","0"])
                    w, h = d.window_size()
                    if w > h:
                        d.set_orientation("n")
                        d.freeze_rotation(True)
                except Exception as e:
                    tries_detail.append(f"HARD_LOCK:guard:{type(e).__name__}:{e}")
                time.sleep(0.2)
                
    def _is_fg(p):
        try:
            cur = d.app_current() or {}
            return (cur.get("package") == p)
        except Exception:
            return False

    try:
        _ensure_wake(d)

        # ---- PRE-LOCK: khóa cứng ngay từ đầu ----
        ar0, ur0, w0, h0 = _read_rot()
        _HARD_LOCK(guard_s=0.4)
        ar1, ur1, w1, h1 = _read_rot()
        tries_detail.append(f"pre: ar={ar0} ur={ur0} wh={w0}x{h0} -> after_prelock ar={ar1} ur={ur1} wh={w1}x{h1}")

        # 0) stop app nếu yêu cầu
        if stop:
            try:
                d.app_stop(pkg); time.sleep(0.2)
            except Exception as e:
                tries_detail.append(f"app_stop:{type(e).__name__}:{e}")

        # 1) Nếu có activity -> ưu tiên AM -n
        if act:
            comp = act if "/" in act else f"{pkg}/{act}"
            cmd = ["am","start",
                   "-a","android.intent.action.MAIN",
                   "-c","android.intent.category.LAUNCHER",
                   "-f","0x10200000",  # NEW_TASK | RESET_TASK_IF_NEEDED
                   "-n", comp]
            r = d.shell(cmd).output
            tries_detail.append(f"am start -n {comp}: {r.strip()[:120]}")
            time.sleep(wait_s)
            # Post-lock
            ar2, ur2, w2, h2 = _read_rot()
            _HARD_LOCK(guard_s=2.0)
            ar3, ur3, w3, h3 = _read_rot()
            tries_detail.append(f"post(am -n): ar={ar2} ur={ur2} wh={w2}x{h2} -> after_postlock ar={ar3} ur={ur3} wh={w3}x{h3}")
            if _is_fg(pkg):
                _win_wh(d); _cur_pkg(d)
                return jsonify({
                    "ok": True, "method": "am -n", "detail": tries_detail,
                    "rotation": {
                        "pre": [ar0,ur0,w0,h0],
                        "after_pre": [ar1,ur1,w1,h1],
                        "post": [ar2,ur2,w2,h2],
                        "after_post": [ar3,ur3,w3,h3]
                    }
                }), 200

        # 2) AM -p (không cần biết activity)
        r = d.shell(["am","start","-p",pkg]).output
        tries_detail.append(f"am start -p {pkg}: {r.strip()[:120]}")
        time.sleep(wait_s)
        ar2, ur2, w2, h2 = _read_rot()
        _HARD_LOCK(guard_s=2.0)
        ar3, ur3, w3, h3 = _read_rot()
        tries_detail.append(f"post(am -p): ar={ar2} ur={ur2} wh={w2}x{h2} -> after_postlock ar={ar3} ur={ur3} wh={w3}x{h3}")
        if _is_fg(pkg):
            _win_wh(d); _cur_pkg(d)
            return jsonify({
                "ok": True, "method": "am -p", "detail": tries_detail,
                "rotation": {
                    "pre": [ar0,ur0,w0,h0],
                    "after_pre": [ar1,ur1,w1,h1],
                    "post": [ar2,ur2,w2,h2],
                    "after_post": [ar3,ur3,w3,h3]
                }
            }), 200

        # 3) resolve activity rồi AM -n
        comp = _resolve_launchable(d, pkg)
        if comp:
            r = d.shell(["am","start",
                         "-a","android.intent.action.MAIN",
                         "-c","android.intent.category.LAUNCHER",
                         "-f","0x10200000",
                         "-n", comp]).output
            tries_detail.append(f"resolve+am -n {comp}: {r.strip()[:120]}")
            time.sleep(wait_s)
            ar2, ur2, w2, h2 = _read_rot()
            _HARD_LOCK(guard_s=2.0)
            ar3, ur3, w3, h3 = _read_rot()
            tries_detail.append(f"post(resolve+am -n): ar={ar2} ur={ur2} wh={w2}x{h2} -> after_postlock ar={ar3} ur={ur3} wh={w3}x{h3}")
            if _is_fg(pkg):
                _win_wh(d); _cur_pkg(d)
                return jsonify({
                    "ok": True, "method": "resolve+am -n", "detail": tries_detail,
                    "rotation": {
                        "pre": [ar0,ur0,w0,h0],
                        "after_pre": [ar1,ur1,w1,h1],
                        "post": [ar2,ur2,w2,h2],
                        "after_post": [ar3,ur3,w3,h3]
                    }
                }), 200

        # 4) Chỉ khi prefer_am=False mới thử app_start
        if not prefer_am:
            try:
                d.app_start(pkg, stop=False, use_monkey=use_monkey, wait=True)
            except TypeError:
                d.app_start(pkg, stop=False)
            except Exception as e:
                tries_detail.append(f"app_start:{type(e).__name__}:{e}")
            time.sleep(wait_s)
            ar2, ur2, w2, h2 = _read_rot()
            _HARD_LOCK(guard_s=2.0)
            ar3, ur3, w3, h3 = _read_rot()
            tries_detail.append(f"post(app_start): ar={ar2} ur={ur2} wh={w2}x{h2} -> after_postlock ar={ar3} ur={ur3} wh={w3}x{h3}")
            if _is_fg(pkg):
                _win_wh(d); _cur_pkg(d)
                return jsonify({
                    "ok": True, "method": "app_start", "detail": tries_detail,
                    "rotation": {
                        "pre": [ar0,ur0,w0,h0],
                        "after_pre": [ar1,ur1,w1,h1],
                        "post": [ar2,ur2,w2,h2],
                        "after_post": [ar3,ur3,w3,h3]
                    }
                }), 200

        # 5) Monkey (cú chốt, nếu thật sự cần) — vẫn khóa sau đó
        if not prefer_am and use_monkey:
            r = d.shell(["monkey","-p",pkg,"-c","android.intent.category.LAUNCHER","1"]).output
            tries_detail.append(f"monkey -p {pkg}: {r.strip()[:120]}")
            time.sleep(wait_s)
            ar2, ur2, w2, h2 = _read_rot()
            _HARD_LOCK(guard_s=2.0)
            ar3, ur3, w3, h3 = _read_rot()
            tries_detail.append(f"post(monkey): ar={ar2} ur={ur2} wh={w2}x{h2} -> after_postlock ar={ar3} ur={ur3} wh={w3}x{h3}")
            if _is_fg(pkg):
                _win_wh(d); _cur_pkg(d)
                return jsonify({
                    "ok": True, "method": "monkey", "detail": tries_detail,
                    "rotation": {
                        "pre": [ar0,ur0,w0,h0],
                        "after_pre": [ar1,ur1,w1,h1],
                        "post": [ar2,ur2,w2,h2],
                        "after_post": [ar3,ur3,w3,h3]
                    }
                }), 200

        # Fail
        cur = d.app_current() or {}
        return jsonify({
            "ok": False,
            "error": "failed to bring app to foreground",
            "detail": tries_detail,
            "current": {k: _safe(v) for k, v in cur.items()}
        }), 200

    except Exception as e:
        return jsonify({"ok": False, "error": f"start_pkg:{type(e).__name__}:{e}"}), 200


@app.get("/screencap")
def screencap_route():
    d, resp, code = _dev_ready_or_json()
    if not d: return resp, code
    try:
        img = d.screenshot()
        buf = io.BytesIO(); img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        w, h = _win_wh(d)
        return jsonify({"ok": True, "png_b64": b64, "w": w, "h": h}), 200
    except Exception as e:
        return jsonify({"ok": False, "error": f"screencap: {type(e).__name__}: {e}"}), 200

# ---------- NEW: /uidump_summary ----------

_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")

def _parse_bounds(b):
    if not b: return None
    m = _BOUNDS_RE.match(str(b));
    if not m: return None
    x1,y1,x2,y2 = map(int, m.groups());
    if x2 < x1 or y2 < y1: return None
    return x1,y1,x2,y2

@app.route("/uidump_summary", methods=["GET","POST"])
def uidump_summary():
    d, resp, code = _dev_ready_or_json()
    if not d: return resp, code
    j = request.get_json(silent=True) or {}
    only_classes = set(j.get("only_classes") or [])
    limit = int(j.get("limit", 0) or 0)
    try:
        xml_str = d.dump_hierarchy(compressed=True)
    except Exception as e:
        return jsonify({"ok": False, "error": f"dump_hierarchy: {type(e).__name__}: {e}"}), 200
    try:
        root = ET.fromstring(xml_str)
    except Exception as e:
        return jsonify({"ok": False, "error": f"xml-parse: {type(e).__name__}: {e}"}), 200

    w, h = _win_wh(d)
    out = []
    def _visit(node):
        nonlocal out
        if not isinstance(node.tag, str):
            for c in node: _visit(c); return
        cls = node.attrib.get("class") or node.attrib.get("className") or ""
        if only_classes and cls not in only_classes: pass
        else:
            res = node.attrib.get("resource-id") or node.attrib.get("resourceId") or ""
            text= node.attrib.get("text") or ""
            desc= node.attrib.get("content-desc") or node.attrib.get("contentDescription") or ""
            bstr= node.attrib.get("bounds") or ""
            bb  = _parse_bounds(bstr)
            if bb:
                x1,y1,x2,y2 = bb
                cx = (x1+x2)/2.0; cy=(y1+y2)/2.0
                base_w = min(w, h)  # quy chiếu theo chiều dọc
                base_h = max(w, h)
                cx_pct = round(cx * 100.0 / max(1, base_w), 2)
                cy_pct = round(cy * 100.0 / max(1, base_h), 2)
                out.append({
                    "class": cls,
                    "res": res,
                    "text": text,
                    "desc": desc,
                    "bounds": bstr,
                    "cx": int(cx), "cy": int(cy),
                    "cx_pct": cx_pct, "cy_pct": cy_pct,
                    "w_pct": round((x2-x1)*100.0/max(1,w),2),
                    "h_pct": round((y2-y1)*100.0/max(1,h),2)
                })
        for c in node: _visit(c)

    _visit(root)
    if limit > 0: out = out[:limit]
    return jsonify({"ok": True, "wh": [w,h], "count": len(out), "nodes": out}), 200

@app.post("/auto_close_ad_vision")
def auto_close_ad_vision_disabled():
    return jsonify({"ok": False, "error": "disabled: no OpenCV/Numpy in this build"}), 200

@app.get("/__routes")
def __routes(): return jsonify({"routes": sorted(str(r) for r in app.url_map.iter_rules())})

# ----- main -----

def _handle_sig(signum, frame):
    print(f"[u2d] signal={signum} -> exit", flush=True)
    raise SystemExit(0)  # thay vì os._exit(0)
    
def parse_args():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.getenv("PORT", "5273")))
    ap.add_argument("--serial", type=str, required=True)
    return ap.parse_args()

# và quấn app.run trong try/except để thoát êm:
if __name__ == "__main__":
    try:
        signal.signal(signal.SIGINT, _handle_sig)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _handle_sig)
    except Exception:
        pass

    args = parse_args()
    SERIAL = args.serial
    ulog(f"[u2d] starting Flask on 127.0.0.1:{args.port} (serial={SERIAL})")
    ensure_bg_init()
    try:
        ulog("[u2d] routes: " + ", ".join(sorted(str(r) for r in app.url_map.iter_rules())))
    except Exception:
        pass

    try:
        app.run(host="127.0.0.1", port=args.port, threaded=True, use_reloader=False)
    except SystemExit:
        pass  # thoát êm



