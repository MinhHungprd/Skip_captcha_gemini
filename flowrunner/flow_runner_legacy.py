#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
flow_runner.py — snapshot-based runner + ad-skip + wallet-picker + immediate logout (action & checkpoint logs)

BỔ SUNG (ads ngang):
- Phát hiện trang quảng cáo ngang: nếu có bất kỳ node có cx_pct/cy_pct > 100 ⇒ landscape-ad page.
- Khi là quảng cáo ngang: chỉ chọn ứng viên thỏa ((186<x<204) or (1<x<20)) and (0.5<y<20) trên GIÁ TRỊ THÔ (không chuẩn hóa).
- Khi tap: vẫn gửi giá trị phần trăm thô (có thể >100) như yêu cầu.

Các tính năng khác giữ nguyên: chọn ví, unable_to_watch_ad → đặt is_done/processing, flow logout, logging ngắn gọn (action/event/checkpoint).
"""

import sys, json, time, os, requests, re, signal, io
from pathlib import Path
from urllib.parse import urlparse
import sys, json, time, os, requests, re, signal, io, base64

# server giải reCAPTCHA (skip grid)
CAPTCHA_SERVER_URL = os.environ.get(
    "CAPTCHA_SERVER_URL",
    "http://127.0.0.1:8000/services",
)

# --- force UTF-8 console on Windows ---
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
os.environ.setdefault("PYTHONUTF8", "1")

# ================= ENV / CONST =================
U2D = os.environ.get("U2D", "http://127.0.0.1:5301")
RUN_MODE = (os.environ.get("RUN_MODE") or "").strip().lower()  # "" | "logout"
SESSION = requests.Session()

FLOW_TIMING = (os.environ.get("FLOW_TIMING", "0") != "0")
FLOW_POINT_LOG = int(os.environ.get("FLOW_POINT_LOG", "1"))
FLOW_LOG = int(os.environ.get("FLOW_LOG", "0"))
def _want_debug(): return FLOW_LOG == "1"
def _want_info():  return FLOW_LOG in ("1", "1")

def log_info(msg):
    if _want_info(): print(f"[flow] {msg}", flush=True)
def log_point(tag, msg):
    # Giữ nguyên nhánh 'point' — giờ đã đọc từ ENV
    if str(tag).lower() == "point":
        if FLOW_POINT_LOG:
            print(f"[flow][{tag}] {msg}", flush=True)
        return
def log_event(tag, msg):
    if FLOW_LOG == True:
        print(f"[flow][{tag}] {msg}", flush=True)
def log_action(text):
    # if _want_info(): print(f"[flow][action] {text}", flush=True)
    return
def log_checkpoint(text):
    if _want_info(): print(f"[flow][checkpoint] {text}", flush=True)
def tlog(tag, ms):
    # if _want_debug() and FLOW_TIMING: print(f"[flow][t] {tag}: {ms:.1f}ms", flush=True)
    return
def _ms_since(t0): return (time.perf_counter() - t0) * 1000.0

# Poll & cooldown
POLL_INTERVAL         = float(os.environ.get("FLOW_POLL_INTERVAL", "1.5"))
DEFAULT_COOLDOWN_MS   = int(os.environ.get("FLOW_DEFAULT_COOLDOWN_MS", "1000"))

# AD detection tuning
AD_NO_MATCH_THRESHOLD = int(os.environ.get("AD_NO_MATCH_THRESHOLD", "3"))
AD_TAP_RETRY_EACH_MS  = int(os.environ.get("AD_TAP_RETRY_EACH_MS", "100"))

AD_TOP_Y_MAX_PCT      = float(os.environ.get("AD_TOP_Y_MAX_PCT", "20.0"))
AD_SIDE_X_INNER_PCT   = float(os.environ.get("AD_SIDE_X_INNER_PCT", "50.0"))
AD_SIDE_EPS           = float(os.environ.get("AD_SIDE_EPS", "1.0"))
AD_TOP_EPS            = float(os.environ.get("AD_TOP_EPS", "0.25"))

SNAP_PKG_EVERY        = int(os.environ.get("SNAP_PKG_EVERY", "4"))
SNAP_UIDUMP_TIMEOUT   = float(os.environ.get("SNAP_UIDUMP_TIMEOUT", "4.0"))
_HEALTH_LAST_OK = False
_HEALTH_LAST_TS = 0.0
HEALTH_MIN_INTERVAL_S = float(os.environ.get("HEALTH_MIN_INTERVAL_S", "15.0"))
AD_MAX_CAND_AREA_PCT = 1.0  # 0–100 (full-screen = 100)
AD_MIN_CAND_AREA_PCT = 0.02     # bỏ box quá nhỏ (line 1px, rác)

FORBIDDEN_AD_TEXTS = [
    "cài đặt","tải ngay","install","get","mua ngay",
    "open","mở","chi tiết","details","download",
    "tải xuống","play","trailer","đăng ký","subscribe",
    "xem thêm", "xem chi tiết", "xem ngay",
    "thử ngay", "try now", "learn more"
]


PLAY_PKG = "com.android.vending"

# Wallet DB
WALLET_DIR           = Path("wallet")
WALLET_ADDR_RES_ID   = "com.dapp.metablox:id/tv_address"
WALLET_JSON_SCHEMA   = {"ID_wallet": "", "is_done": False, "processing": False, "point": 0}
REWARD_POINT_RES_ID  = "com.dapp.metablox:id/tv_reward_total3"

# Trạng thái: đã quét hết MAX_PAGES mà không còn ví để chọn
_WALLET_EXHAUSTED = False

# Swipe list ví (ABS → % tham chiếu)
SWIPE_X_PCT      = 938/1080*100.0
SWIPE_Y1_PCT     = 1365/2220*100.0
SWIPE_Y2_PCT     = 483/2220*100.0
SWIPE_DURATION_S = 0.5
SWIPE_WAIT_EXTRA_S = float(os.environ.get("SWIPE_WAIT_EXTRA_S", "2.0"))

WALLET_POST_TAP_WAIT_S = float(os.environ.get("WALLET_POST_TAP_WAIT_S", "3.0"))
LOGOUT_CONFIG_PATH = Path("logout_config.json")

_SCREEN_W = 1080
_SCREEN_H = 2220
_U2D_SERIAL = None

# =============== HTTP ===============
def _req(method, path, payload=None, to=2.0, tag=None):
    url = f"{U2D}{path}"
    t0 = time.perf_counter()
    try:
        if method == "GET":
            r = SESSION.get(url, timeout=to)
        else:
            r = SESSION.post(url, json=payload or {}, timeout=to)
        try:
            data = r.json()
        except Exception:
            data = {"ok": False, "error": f"non-json: {r.text[:160]}", "status": r.status_code}
        if 200 <= r.status_code < 300:
            data.setdefault("ok", True)
        else:
            data.setdefault("ok", False)
            data.setdefault("status", r.status_code)
        tlog(f"HTTP {method} {path}" + (f" ({tag})" if tag else ""), _ms_since(t0))
        return data
    except requests.exceptions.RequestException as e:
        tlog(f"HTTP {method} {path}" + (f" ({tag})" if tag else ""), _ms_since(t0))
        return {"ok": False, "error": f"req: {e}", "status": 0}

def jget(p, to=2.0, tag=None):     return _req("GET",  p, None, to, tag=tag)
def jpost(p, j, to=2.0, tag=None): return _req("POST", p, j,   to, tag=tag)

# =============== Snapshot ===============
_last_pkg = None
_pkg_round = 0

def _update_screen_wh_from_health(force: bool = False) -> bool:
    """
    Gọi /health để lấy wh + serial.
    - Mặc định: MỖI PROCESS chỉ gọi /health đúng 1 lần.
    - Các lần gọi sau (force=False) sẽ dùng lại kết quả cũ, KHÔNG request nữa.
    - Trả về True/False tùy kết quả health lần đầu.
    """
    global _SCREEN_W, _SCREEN_H, _U2D_SERIAL
    global _HEALTH_LAST_OK, _HEALTH_LAST_TS

    # Nếu đã health-check ít nhất 1 lần và không ép force -> dùng cache, không gọi /health nữa
    if _HEALTH_LAST_TS > 0.0 and not force:
        return _HEALTH_LAST_OK

    now = time.time()
    _HEALTH_LAST_TS = now  # đánh dấu đã health-check trong process này

    rp = jget("/health", 5, tag="health")

    if rp.get("ok") and isinstance(rp.get("wh"), list) and len(rp["wh"]) == 2:
        _SCREEN_W, _SCREEN_H = int(rp["wh"][0] or 1080), int(rp["wh"][1] or 2220)
        _U2D_SERIAL = (rp.get("serial") or "").strip() or None
        log_event("health", f"ok wh={rp.get('wh')} serial={_U2D_SERIAL}")
        _HEALTH_LAST_OK = True
        return True
    else:
        log_event("health", f"FAIL: {rp.get('error')}")
        _HEALTH_LAST_OK = False
        return False


def take_snapshot():
    global _last_pkg, _pkg_round
    t0 = time.perf_counter()
    _pkg_round += 1
    pkg = _last_pkg
    if _pkg_round % max(1, SNAP_PKG_EVERY) == 0 or _last_pkg is None:
        pkg = (jget("/pkg", 1.2, tag="snap/pkg").get("pkg") or "").lower()
        _last_pkg = pkg
    rp = jpost("/uidump_summary", {}, to=SNAP_UIDUMP_TIMEOUT, tag="snap/uidump")
    nodes = rp.get("nodes") or []
    tlog("snapshot(total)", _ms_since(t0))
    return {"pkg": pkg, "nodes": nodes}

def _take_snapshot_nodes_only():
    """
    Snapshot nhanh chỉ lấy danh sách nodes để kiểm tra orientation,
    không thay đổi _last_pkg/_pkg_round.
    """
    rp = jpost("/uidump_summary", {}, to=SNAP_UIDUMP_TIMEOUT, tag="snap/fast")
    nodes = rp.get("nodes") or []
    return {"nodes": nodes}

# =============== Helpers: centers ===============
_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")

def _tap_iv_active_close_if_present(snap) -> bool:
    """
    Tìm node com.dapp.metablox:id/iv_active_close trong snapshot
    và tap vào tâm bounds. Trả về True nếu tap được, False nếu không thấy.
    """
    nodes = snap.get("nodes") or []
    target_id = "com.dapp.metablox:id/iv_active_close"
    for n in nodes:
        if n_res(n) == target_id:
            center = _node_center_abs(n)
            if not center:
                continue
            x_abs, y_abs = center
            # tap ABS cho chắc, không phụ thuộc cx_pct
            jpost("/tap_abs", {"x": int(x_abs), "y": int(y_abs)}, 1.5, tag="tap_abs(iv_active_close)")
            time.sleep(0.05)
            return True
    return False

def _node_center_abs(n):
    b = n.get("bounds") or ""
    m = _BOUNDS_RE.match(str(b))
    if not m:
        return None
    x1,y1,x2,y2 = map(int, m.groups())
    cx = (x1 + x2)//2
    cy = (y1 + y2)//2
    return cx, cy

def _node_center_pct_from_bounds(n):
    abs_center = _node_center_abs(n)
    if not abs_center: return (0.0, 0.0)
    cx_px, cy_px = abs_center
    return (cx_px/_SCREEN_W*100.0, cy_px/_SCREEN_H*100.0)

def _node_center_pct_raw(n):
    """Đọc trực tiếp cx_pct/cy_pct từ snapshot (CÓ THỂ >100). Fallback sang bounds nếu thiếu."""
    try:
        cx = float(n.get("cx_pct"))
        cy = float(n.get("cy_pct"))
        # nếu parse OK nhưng None → raise để fallback
        if cx is None or cy is None: raise ValueError
        return cx, cy
    except Exception:
        return _node_center_pct_from_bounds(n)

# =============== Matching ===============
def n_res(n):  return (n.get("res") or n.get("resource-id") or "")
def node_has_id(n, needle): return needle in n_res(n)
def node_has_text(n, s):
    t = ((n.get("text") or "") + " " + (n.get("desc") or "")).lower()
    return s.lower() in t

def _test_ids_any(arr, nodes):
    if not arr: return True
    for a in arr:
        if any(node_has_id(n, a) for n in nodes): return True
    return False

def _test_text_any(arr, nodes):
    if not arr: return True
    for a in arr:
        if any(node_has_text(n, a) for n in nodes): return True
    return False

def _test_ids_all(arr, nodes):
    if not arr: return True
    for a in arr:
        if not any(node_has_id(n, a) for n in nodes): return False
    return True

def _test_text_all(arr, nodes):
    if not arr: return True
    for a in arr:
        if not any(node_has_text(n, a) for n in nodes): return False
    return True

def match_page_local(page_rule, snap):
    t0 = time.perf_counter()
    pkgs = [x.lower() for x in (page_rule.get("pkg_any") or [])]
    if pkgs and all(snap["pkg"] != p and not snap["pkg"].endswith(p) for p in pkgs):
        tlog("match_page_local (pkg_miss)", _ms_since(t0)); return False, "pkg miss"

    nodes = snap["nodes"]
    if page_rule.get("must_not_ids") and _test_ids_any(page_rule["must_not_ids"], nodes):
        tlog("match_page_local (must_not_ids HIT)", _ms_since(t0)); return False, "must_not_ids"
    if page_rule.get("must_not_text") and _test_text_any(page_rule["must_not_text"], nodes):
        tlog("match_page_local (must_not_text HIT)", _ms_since(t0)); return False, "must_not_text"

    if not _test_ids_all(page_rule.get("ids_all") or [], nodes):
        tlog("match_page_local (ids_all MISS)", _ms_since(t0)); return False, "ids_all miss"
    if not _test_text_all(page_rule.get("text_all") or [], nodes):
        tlog("match_page_local (text_all MISS)", _ms_since(t0)); return False, "text_all miss"

    any_ids        = page_rule.get("any_of_ids") or []
    any_text       = page_rule.get("any_of_text") or []
    dont_have_text = page_rule.get("dont_have_text") or []
    any_mode       = (page_rule.get("any_mode") or "and").lower().strip()

    ids_ok = _test_ids_any(any_ids, nodes)
    if dont_have_text:
        text_ok = (True if not any_text else _test_text_any(any_text, nodes)) and (not _test_text_any(dont_have_text, nodes))
    else:
        text_ok = _test_text_any(any_text, nodes)

    ok = (ids_ok and text_ok) if any_mode=="and" else (ids_ok or text_ok)
    tlog("match_page_local (end)", _ms_since(t0))
    if not ok: return False, f"any_mode={any_mode} ids_ok={ids_ok} txt_ok={text_ok}"
    return True, "ok"

# =============== Await-page non-blocking watchdog (giữ nguyên) ===============
_STEPS_BY_NAME = {}
_AWAIT_WATCHDOGS = {}
def _build_steps_index(steps):
    global _STEPS_BY_NAME
    _STEPS_BY_NAME = {}
    for s in steps or []:
        if isinstance(s, dict):
            name = str(s.get("name") or "").strip().lower()
            if name: _STEPS_BY_NAME[name] = s
def _match_page_by_name(name: str, snap=None) -> bool:
    if not name: return False
    st = _STEPS_BY_NAME.get(name.strip().lower()) or {}
    rule = st.get("page") or {}
    if not rule: return False
    snap_now = snap or take_snapshot()
    try:
        ok, _ = match_page_local(rule, snap_now)
        return bool(ok)
    except Exception:
        return False

def _is_wallet_page(snap) -> bool:
    """
    Kiểm tra có còn ở trang chọn ví hay không.
    Ưu tiên dùng rule 'trang_chon_vi' trong config, fallback check res-id ví.
    """
    try:
        # Dùng lại rule match page theo tên step
        if _match_page_by_name("trang_chon_vi", snap=snap):
            return True
    except Exception:
        pass

    # Fallback: trên màn còn node ví (WALLET_ADDR_RES_ID) thì vẫn coi là đang ở trang chọn ví
    try:
        for n in (snap.get("nodes") or []):
            if n_res(n) == WALLET_ADDR_RES_ID:
                return True
    except Exception:
        pass

    return False

def _wait_until_page(name: str, timeout_s: float, poll_s: float = 1.5) -> bool:
    t0 = time.time()
    while (time.time() - t0) < float(timeout_s):
        if _match_page_by_name(name):
            return True
        time.sleep(float(poll_s))
    return False
def _schedule_await_nonblock(name: str, timeout_s: float, restart_app: bool):
    if not name: return
    dl = time.time() + float(timeout_s)
    _AWAIT_WATCHDOGS[name.strip().lower()] = {"deadline": dl, "restart": bool(restart_app)}
def _await_nonblock_tick(matched_step_name: str | None, main_pkg: str):
    if not _AWAIT_WATCHDOGS: return
    now = time.time()
    to_del = []
    for name, info in list(_AWAIT_WATCHDOGS.items()):
        if matched_step_name and name == matched_step_name.strip().lower():
            to_del.append(name); continue
        if now >= info.get("deadline", 0):
            log_event("await-nb", f"timeout name={name}")
            if info.get("restart") and main_pkg:
                try:
                    jpost("/start_pkg", {"pkg": main_pkg, "stop": True, "monkey": True, "wait_s": 0.6}, 2.5)
                    time.sleep(0.5)
                    jpost("/start_pkg", {"pkg": main_pkg, "monkey": True, "wait_s": 0.8}, 2.5)
                    time.sleep(1.0)
                except Exception:
                    pass
            to_del.append(name)
    for k in to_del:
        _AWAIT_WATCHDOGS.pop(k, None)

# =============== Ad detect/tap (ĐÃ THÊM LOGIC QUẢNG CÁO NGANG) ===============
NAVBAR_RES_IDS = ("android:id/navigationBarBackground",)

def _nav_strips_pct(nodes):
    """Trả về list [(x_left_pct, x_right_pct), ...] của thanh điều hướng (nếu có)."""
    strips = []
    for n in nodes or []:
        rid = (n.get("res") or n.get("resource-id") or "")
        if rid not in NAVBAR_RES_IDS:
            continue
        b = n.get("bounds") or ""
        m = _BOUNDS_RE.match(str(b))
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        left = x1 / _SCREEN_W * 100.0
        right = x2 / _SCREEN_W * 100.0
        if right < left:
            left, right = right, left
        strips.append((left, right))
    return strips

def _in_nav_strip(cx_pct, nav_strips, margin_pct=1.0):
    """True nếu cx_pct nằm trong strip thanh điều hướng (có nới biên margin_pct)."""
    if not nav_strips:
        return False
    for left, right in nav_strips:
        if cx_pct >= (left - margin_pct) and cx_pct <= (right + margin_pct):
            return True
    return False
def _nav_side(nav_strips):
    """
    Xác định thanh điều hướng nằm bên trái hay bên phải màn hình.
    Trả về "left" | "right" | None.
    """
    if not nav_strips:
        return None
    mids = []
    for left, right in nav_strips:
        mids.append((left + right) / 2.0)
    if not mids:
        return None
    avg = sum(mids) / len(mids)
    return "left" if avg < 50.0 else "right"


def _landscape_pref_taps(nav_strips):
    """
    Khi màn hình ngang: tap các điểm cố định trước khi tap# ứng viên.

    - Nếu thanh điều hướng bên trái:
        288, 126 (sleep 100ms)
        190, 118 (sleep 100ms)
        BACK (sleep 3000ms)
    - Nếu thanh điều hướng bên phải:
        237, 126 (sleep 100ms)
        146, 118 (sleep 100ms)
        BACK (sleep 3000ms)
    """
    side = _nav_side(nav_strips)
    if not side:
        return
    try:
        # if side == "left":
        #     seq = [
        #         (288, 126, 0.100),
        #         (190, 118, 0.100),
        #     ]
        # else:  # "right"
        #     seq = [
        #         (237, 126, 0.100),
        #         (146, 118, 0.100),
        #         (55, 111, 0.100)
        #     ]

        # # Tap 2 điểm
        # for x, y, slp in seq:
        #     jpost("/tap_abs", {"x": int(x), "y": int(y)}, 1.5, tag="tap_abs(pre-land)")
        #     time.sleep(slp)

        # BACK + đợi 3s
        jpost("/key", {"name": "BACK"}, 1.0, tag="key(pre-land-back)")
        time.sleep(3.0)
    except Exception:
        # Không để lỗi pre-tap làm vỡ flow chính
        pass

def _dbg_drop(n, why):
    if _want_debug():
        try:
            cx, cy = _node_center_pct_raw(n)
            print(f"[flow][ad-cand] drop: {why} | raw=({cx:.2f}%, {cy:.2f}%) cls={n.get('class')} bounds={n.get('bounds')}", flush=True)
        except Exception:
            pass

def _is_landscape_ad_page(snap) -> bool:
    """Nếu có bất kỳ node có cx_pct/cy_pct > 100 ⇒ coi là trang quảng cáo ngang."""
    for n in (snap.get("nodes") or []):
        try:
            cx = float(n.get("cx_pct", 0) or 0)
            cy = float(n.get("cy_pct", 0) or 0)
            if cx > 100.0 or cy > 100.0:
                return True
        except Exception:
            continue
    return False

def _orientation_changed_during_ad(initial_is_land: bool) -> bool:
    """
    Dùng snapshot mới để kiểm tra xem trạng thái landscape/portrait
    có còn giống lúc bắt đầu ad_try_from_snapshot không.
    Nếu khác thì dừng chuỗi tap# để tránh tap nhầm layout.
    """
    try:
        snap_now = _take_snapshot_nodes_only()
    except Exception:
        return False
    try:
        now_is_land = _is_landscape_ad_page(snap_now)
    except Exception:
        return False
    return bool(now_is_land) != bool(initial_is_land)

def _tap_pct_identity(px, py):
    # Giữ NGUYÊN giá trị phần trăm thô (kể cả >100) theo yêu cầu.
    try: return float(px), float(py)
    except: return 50.0, 50.0

# EXPLICIT_RES_KEYS = ["skip", "close", "dismiss", "xbutton", "btn_close", "btn_skip"]
# EXPLICIT_TXT_KEYS = ["x", "close", "skip", "bỏ qua", "đóng", "跳过", "广告"]

# def _explicit_ad_targets(nodes, is_landscape: bool, nav_strips=None):
#     raw = []
#     for n in nodes or []:
#         rid = (n.get("res") or n.get("resource-id") or "").lower()
#         txt = ((n.get("text") or "") + " " + (n.get("desc") or "")).strip().lower()

#         if not (any(k in rid for k in EXPLICIT_RES_KEYS) or any(k in txt for k in EXPLICIT_TXT_KEYS)):
#             continue

#         # --- lọc theo diện tích box ---
#         try:
#             w_pct = float(n.get("w_pct") or 0.0)
#             h_pct = float(n.get("h_pct") or 0.0)
#         except Exception:
#             w_pct = h_pct = 0.0
#         area_pct = (w_pct * h_pct) / 100.0  # % diện tích màn
#         if area_pct > AD_MAX_CAND_AREA_PCT:
#             _dbg_drop(n, f"explicit area too big ({area_pct:.2f}%)")
#             continue
#         # --------------------------------

#         cx, cy = _node_center_pct_raw(n)  # dùng GIÁ TRỊ THÔ từ uidump_summary

#         # Landscape: bỏ ứng viên nằm trên strip nav (nút hệ thống)
#         if is_landscape and _in_nav_strip(cx, nav_strips):
#             _dbg_drop(n, "explicit in nav-strip")
#             continue

#         if is_landscape:
#             # Giữ nguyên range landscape bạn đang dùng
#             cond = (((170.0 < cx < 204.0) or (1.0 < cx < 30.0)) and (0.3 < cy < 8.0))
#             if not cond:
#                 _dbg_drop(n, "explicit not in landscape-range")
#                 continue
#         else:
#             # Chế độ dọc: giữ heuristic cũ, chỉ bỏ các node ở mép
#             x, y = cx, cy
#             if x == 0.0 or x == 100.0 or y == 0.0:
#                 _dbg_drop(n, "explicit at edge")
#                 continue
#             side = AD_SIDE_X_INNER_PCT
#             top = AD_TOP_Y_MAX_PCT
#             on_side = ((x >= (100.0 - (side + AD_SIDE_EPS))) and x < 99.5) or (x <= (side + AD_SIDE_EPS))
#             if not on_side or not (y <= (top + AD_TOP_EPS) and y > 1.0):
#                 _dbg_drop(n, "explicit fail portrait-heuristic")
#                 continue

#         raw.append(n)

#     # Ưu tiên node ở phía trên và lệch về góc (cy nhỏ, cx lớn với góc phải)
#     def _key(n):
#         cx, cy = _node_center_pct_raw(n)
#         return (cy, -cx)

#     raw.sort(key=_key)
#     return raw


def _heuristic_candidates(nodes, is_landscape: bool, nav_strips=None):
    cands = []
    for n in nodes or []:
        tnorm = ((n.get("text") or "") + " " + (n.get("desc") or "")).lower()
        # Tránh tap vào các nút Install/Get/Mua ngay... cho cả dọc lẫn ngang
        if any(w in tnorm for w in FORBIDDEN_AD_TEXTS):
            _dbg_drop(n, "forbidden text")
            continue

        # --- lọc theo diện tích box ---
        try:
            w_pct = float(n.get("w_pct") or 0.0)
            h_pct = float(n.get("h_pct") or 0.0)
        except Exception:
            w_pct = h_pct = 0.0
        area_pct = (w_pct * h_pct) / 100.0  # % diện tích màn hình

        if area_pct > AD_MAX_CAND_AREA_PCT:
            _dbg_drop(n, f"heuristic area too big ({area_pct:.4f}%)")
            continue
        if 0 < AD_MIN_CAND_AREA_PCT and area_pct < AD_MIN_CAND_AREA_PCT:
            _dbg_drop(n, f"heuristic area too small ({area_pct:.6f}%)")
            continue
        # --------------------------------

        cx, cy = _node_center_pct_raw(n)  # % thô từ uidump_summary
        x, y = cx, cy

        # Bỏ node nằm trên strip nav (chỉ áp dụng cho landscape)
        if is_landscape and _in_nav_strip(cx, nav_strips):
            _dbg_drop(n, "in nav-strip")
            continue

        # ====== Điều kiện gộp cho cả dọc + ngang ======
        # 1) Range “màn ngang” cũ: khoảng 1–30 và 170–205, y rất thấp
        land_like = (((100 < x < 205.0) or (1.0 < x < 101))
                     and (0.3 < y < 20.0))

        # 2) Range “màn dọc” cũ: sát 2 bên + ở top
        side = AD_SIDE_X_INNER_PCT
        top = AD_TOP_Y_MAX_PCT
        on_side = ((x >= (100.0 - (side + AD_SIDE_EPS))) and x < 99.5) or \
                  (x <= (side + AD_SIDE_EPS))
        portrait_like = on_side and (y <= (top + AD_TOP_EPS) and y > 0.5)

        if land_like or portrait_like:
            cands.append(n)
        else:
            _dbg_drop(n, f"not in merged-range (x={x:.2f}, y={y:.2f})")

    def _key(n):
        cx, cy = _node_center_pct_raw(n)
        return (cy, -cx)

    cands.sort(key=_key)
    return cands


import random

def ad_try_from_snapshot(snap, fast=True) -> bool:
    t0 = time.perf_counter()
    nodes = snap["nodes"]
    is_land = _is_landscape_ad_page(snap)
    initial_is_land = is_land

    # Tính strip thanh điều hướng nhưng CHỈ khi landscape
    nav_strips = _nav_strips_pct(nodes) if is_land else None

    # Nếu là quảng cáo màn ngang → chạy pre-tap trước
    if is_land and nav_strips:
        _landscape_pref_taps(nav_strips)

        # Sau pre-tap + BACK: nếu đã chuyển sang dọc thì KHÔNG tap ứng viên nữa
        if _orientation_changed_during_ad(initial_is_land):
            log_event("ad", "orientation changed to portrait after pre-land → stop")
            tlog("ad_try_from_snapshot: stop after pre-land", _ms_since(t0))
            return True  # đã làm hành động (pre-tap), coi như đã xử lý QC lần này

    # === Chỉ dùng heuristic candidates ===
    cands = _heuristic_candidates(nodes, is_land, nav_strips)
    if not cands:
        tlog("ad_try_from_snapshot: candidates=0", _ms_since(t0))
        return False

    cand_list = list(cands)
    random.shuffle(cand_list)  # random thứ tự

    sent = False
    seen = set()          # loại trùng theo (cx,cy)
    tap_count = 0
    MAX_TAPS = 3

    for n in cand_list:
        if tap_count >= MAX_TAPS:
            break

        # Nếu trong lúc chuẩn bị tap mà orientation khác ban đầu → dừng, tránh tap nhầm
        if _orientation_changed_during_ad(initial_is_land):
            log_event("ad", "orientation changed during taps → skip")
            tlog("ad_try_from_snapshot: orientation changed", _ms_since(t0))
            break

        cx, cy = _node_center_pct_raw(n)  # % thô từ uidump_summary
        key = (round(cx, 2), round(cy, 2))
        if key in seen:
            continue
        seen.add(key)

        px, py = _tap_pct_identity(cx, cy)  # giữ nguyên % (kể cả >100 nếu landscape encode)

        log_event("ad", f"(heuristic+pre-land) tap#{tap_count+1} pct=({px:.2f}%,{py:.2f}%)")
        jpost("/tap_pct", {"px": px, "py": py, "fast": True}, 1.5, tag="tap_pct(ad-fast)")

        sent = True
        tap_count += 1

        # Nghỉ giữa các tap (nếu bạn đã có AD_TAP_RETRY_EACH_MS)
        try:
            time.sleep(AD_TAP_RETRY_EACH_MS / 1000.0)
        except NameError:
            time.sleep(0.2)

    tlog("ad_try_from_snapshot: done", _ms_since(t0))
    return sent


def handle_ad_if_needed(main_pkg: str, came_from_play: bool, consecutive_no_match: int, snap) -> bool:
    if consecutive_no_match < AD_NO_MATCH_THRESHOLD and not came_from_play:
        return False
    t0 = time.perf_counter()
    cur = (snap["pkg"] or "").lower()

    # if cur == PLAY_PKG:
    #     log_event("ad", "at Play → BACK + resume")
    #     jpost("/key", {"name":"BACK"}); time.sleep(0.2)
    #     if main_pkg:
    #         jpost("/start_pkg", {"pkg": main_pkg, "monkey": True, "wait_s": 5.0})
    #     time.sleep(0.4)
    #     rp = jget("/pkg", 1.0)
    #     globals()["_last_pkg"] = (rp.get("pkg") or "").lower()
    #     return True

    log_event("ad", f"no_match={consecutive_no_match} came_from_play={came_from_play} cur={cur}")
    log_event("ad", f"back flow")
    ad_try_from_snapshot(snap, fast=True)
    jpost("/key", {"name": "BACK"}, 1.0, tag="key(pre-land-back)")
    time.sleep(1.0)
    jpost("/start_pkg", {"pkg": main_pkg, "monkey": False, "wait_s": 2.0}, 2.0, tag="start_pkg(resume-flow)")
    tlog("ad_handler(total)", _ms_since(t0))
    return True

# =============== Wallet DB helpers (giữ nguyên các logic gần đây) ===============
def _wallet_db_has_not_done() -> bool:
    """Kiểm tra trong DB (theo serial/host-port hiện tại) còn ví nào is_done=False không."""
    db = _load_wallet_db()
    for it in db:
        if not isinstance(it, dict):
            continue
        if not bool(it.get("is_done", False)):
            return True
    return False

def _parse_int_from_text(s: str) -> int | None:
    if s is None: return None
    digits = re.sub(r"[^\d]", "", str(s))
    if not digits: return None
    try: return int(digits)
    except Exception: return None

def _get_point_from_snapshot(snap) -> int | None:
    for n in snap.get("nodes") or []:
        rid = (n.get("res") or n.get("resource-id") or "")
        if rid == REWARD_POINT_RES_ID:
            txt = (n.get("text") or "").strip()
            val = _parse_int_from_text(txt)
            if val is not None: return val
    return None

def _update_point_for_processing_wallet(new_point: int):
    if new_point is None: return
    db = _load_wallet_db()
    changed = False
    for it in db:
        if not isinstance(it, dict): continue
        if bool(it.get("processing", False)):
            old = 0
            try: old = int(it.get("point", 0) or 0)
            except Exception: old = 0
            if new_point != old:
                it["point"] = int(new_point)
                diff = new_point - old
                sign = "+" if diff >= 0 else ""
                log_point("point", f"{new_point} ({sign}{diff})")
                changed = True
            break
    if changed: _save_wallet_db(db)

def _wallet_key_from_serial_or_hostport() -> str:
    if _U2D_SERIAL:
        return _U2D_SERIAL.replace(":", "_")
    try:
        u = urlparse(U2D)
        host = u.hostname or "127.0.0.1"
        port = u.port or 0
        return f"{host}_{port}"
    except Exception:
        return "127.0.0.1_0"

def _wallet_file() -> Path:
    WALLET_DIR.mkdir(parents=True, exist_ok=True)
    return WALLET_DIR / f"{_wallet_key_from_serial_or_hostport()}.json"

def _load_wallet_db() -> list:
    p = _wallet_file()
    if not p.exists(): return []
    try:
        db = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []
    changed=False
    for it in db:
        if not isinstance(it, dict): continue
        if "proccessing" in it:
            it["processing"] = bool(it.get("processing", False) or it.get("proccessing", False))
            it.pop("proccessing", None); changed=True
        if "processing" not in it:
            it["processing"] = False; changed=True
        if "is_done" not in it:
            it["is_done"] = False; changed=True
        if "point" not in it or not isinstance(it.get("point"), int):
            try: it["point"] = int(it.get("point", 0) or 0)
            except Exception: it["point"] = 0
            changed = True
    if changed: _save_wallet_db(db)
    return db

def _save_wallet_db(items: list):
    for it in items:
        if isinstance(it, dict) and "proccessing" in it:
            it.pop("proccessing", None)
    p = _wallet_file()
    p.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")

def _upsert_wallet_ids_from_snapshot(snap) -> list:
    t0 = time.perf_counter()
    nodes = snap["nodes"] or []
    db = _load_wallet_db()
    known = {(x.get("ID_wallet") or ""): i for i,x in enumerate(db) if isinstance(x, dict)}
    added = 0
    for n in nodes:
        if n_res(n) == WALLET_ADDR_RES_ID:
            wid = (n.get("text") or "").strip()
            if wid and wid not in known:
                item = {"ID_wallet": wid, "is_done": False, "processing": False, "point": 0}
                db.append(item)
                known[wid] = len(db)-1
                added += 1
    if added > 0:
        _save_wallet_db(db)
        log_event("wallet", f"added {added} new ID(s)")
    tlog("wallet: upsert from snapshot", _ms_since(t0))
    return db

def _first_not_done_on_screen(snap, db: list):
    ids = {( (x.get("ID_wallet") or "") ): i for i,x in enumerate(db) if isinstance(x,dict)}
    for n in snap["nodes"] or []:
        if n_res(n) == WALLET_ADDR_RES_ID:
            wid = (n.get("text") or "").strip()
            if not wid: continue
            idx = ids.get(wid, None)
            if idx is None:
                return n, None
            item = db[idx]
            if not bool(item.get("is_done", False)) and not bool(item.get("processing", False)):
                return n, idx
    return None, None

def _clear_all_processing():
    db = _load_wallet_db(); changed=False
    for it in db:
        if not isinstance(it, dict): continue
        if it.get("processing", False):
            it["processing"] = False
            changed=True
    if changed:
        _save_wallet_db(db)
        log_event("wallet", "cleared all processing flags")

SYNONYMS = {
    "fire hydrant": ["fire hydrant", "hydrant", "hydrants", "fire hydrants"],
    "bicycle": ["bicycle", "bicycles", "bike", "bikes"],
    "boat": ["boat", "boats", "ship", "ships"],
    "bridge": ["bridge", "bridges"],
    "bus": ["bus", "buses"],
    "car": ["car", "cars", "automobile", "automobiles", "vehicle", "vehicles"],
    "chimney": ["chimney", "chimneys"],
    "crosswalk": [
        "crosswalk",
        "crosswalks",
        "pedestrian crossing",
        "pedestrian crossings",
    ],
    "motorcycle": [
        "motorcycle",
        "motorcycles",
        "motor bike",
        "motor bikes",
        "motorbike",
        "motorbikes",
    ],
    "palmtree": [
        "palm tree",
        "palm trees",
        "palm",
        "palms",
        "palmtree",
        "palmtrees",
    ],
    "pedestrian crossing": [
        "pedestrian crossing",
        "pedestrian crossings",
        "crosswalk",
        "crosswalks",
    ],
    "stairs": [
        "stair",
        "stairs",
        "staircase",
        "staircases",
        "stairway",
        "stairways",
    ],
    "tractor": ["tractor", "tractors"],
    "traffic_lights": [
        "traffic light",
        "traffic lights",
        "traffic signal",
        "traffic signals",
        "stoplight",
        "stoplights",
    ],
    "tree": ["tree", "trees"],
    "taxi": ["taxi", "taxis"]
}

def _detect_captcha_target_from_nodes(nodes) -> str | None:
    """
    Quét TOÀN BỘ text/desc trong UI, map sang canonical theo SYNONYMS.
    Trả về: 'bicycle', 'bus', 'traffic_lights', ...
    """
    if not nodes:
        return None

    best_key = None
    best_len = 0

    def _try(text: str | None):
        nonlocal best_key, best_len
        if not text:
            return
        low = text.lower()
        for canonical, variants in SYNONYMS.items():
            for v in variants:
                v_low = v.lower()
                if v_low in low:
                    if len(v_low) > best_len:
                        best_len = len(v_low)
                        best_key = canonical

    for n in nodes:
        _try((n.get("text") or "").strip())
        _try((n.get("desc") or "").strip())

    return best_key

def _extract_captcha_hint_from_nodes(nodes) -> tuple[str | None, str | None]:
    """
    Lấy:
      - hint_text: câu hướng dẫn (select all..., chọn tất cả...)
      - target_key: object canonical theo SYNONYMS (bicycle, bus, traffic_lights, ...)

    Hint: tìm câu có pattern EN/VI.
    Target: tìm trên TOÀN BỘ UI bằng SYNONYMS.
    """
    if not nodes:
        return None, None

    # -------- 1) Tìm câu hướng dẫn (hint) như cũ --------
    instruction_candidates = []

    patterns_en = [
        "select all", "click all", "click each", "select each",
        "select every", "select the image", "select the images",
        "select the squares", "click on all", "click on each",
    ]
    patterns_vi = [
        "chọn tất cả", "chọn các hình", "chọn mọi hình", "chọn mọi ô",
        "nhấp vào tất cả", "bấm vào tất cả", "chọn tất cả hình ảnh",
        "chọn tất cả ảnh", "chọn những hình ảnh",
    ]

    for n in nodes:
        txt = (n.get("text") or "").strip()
        desc = (n.get("desc") or "").strip()
        full = (txt + " " + desc).strip()
        if not full:
            continue
        low = full.lower()

        if any(p in low for p in patterns_en) or any(p in low for p in patterns_vi):
            instruction_candidates.append(full)

    hint = None
    if instruction_candidates:
        instruction_candidates.sort(key=len, reverse=True)
        hint = instruction_candidates[0]

    # -------- 2) Tìm target bằng SYNONYMS trên toàn UI --------
    target_key = _detect_captcha_target_from_nodes(nodes)

    return hint, target_key

def _solve_captcha_2captcha(
    hint_text: str | None,
    tap_interval_s: float = 0.6,
    auto_from_ui: bool = False,
    fallback_target: str | None = None,
) -> bool:
    """
    - Nếu auto_from_ui=True: lấy hint + target từ UI (SYNONYMS).
    - Chụp màn hình qua /screencap trên u2d.
    - Gửi ảnh tới CAPTCHA_SERVER_URL (/services, skip_captcha GRID) kèm:
        + command: 'select all squares with'
        + target: object canonical (bicycle, bus, ...)
    """

    ui_hint: str | None = None
    ui_target: str | None = None

    # ---- Lấy hint + target từ UI nếu cần ----
    if auto_from_ui:
        try:
            snap = take_snapshot()
            nodes = snap.get("nodes") or []
            ui_hint, ui_target = _extract_captcha_hint_from_nodes(nodes)
            if ui_hint:
                hint_text = ui_hint
                log_event("captcha", f"auto hint from UI: {ui_hint}")
            if ui_target:
                log_event("captcha", f"auto target from UI: {ui_target}")
        except Exception as e:
            log_event("captcha", f"auto hint failed: {type(e).__name__}: {e}")

    if not hint_text:
        hint_text = "Select all squares with <object>"

    # ---- Quyết định target cuối cùng ----
    target: str | None = None
    if ui_target:
        target = ui_target
    elif fallback_target:
        t = fallback_target.strip().lower()
        if t:
            target = t

    # === Fallback: không detect được đối tượng => tap_rand box cố định ===
    if not target:
        log_event(
            "captcha",
            "no target detected from UI or config (hint only). Fallback tap_rand box.",
        )
        # tap ngẫu nhiên trong box ABS [183,1214,234,1260]
        _tap_rand_abs(183, 1214, 234, 1260)
        time.sleep(tap_interval_s)
        return True   # đã thực hiện hành động, coi như xử lý xong lượt này

    # ---- Chụp màn hình hiện tại ----
    def _grab_screen() -> tuple[str | None, float | None, float | None]:
        try:
            r = SESSION.get(f"{U2D}/screencap", timeout=10)
            r.raise_for_status()
            js = r.json()
        except Exception as e:
            log_event("captcha", f"screencap error: {type(e).__name__}: {e}")
            return None, None, None

        if not js.get("ok"):
            log_event("captcha", f"screencap failed: {js}")
            return None, None, None

        png_b64 = js.get("png_b64")
        w = js.get("w")
        h = js.get("h")
        if not png_b64 or w is None or h is None:
            log_event("captcha", "screencap missing png_b64/w/h")
            return None, None, None

        try:
            w_f = float(w)
            h_f = float(h)
        except Exception:
            log_event("captcha", f"invalid w/h from screencap: w={w}, h={h}")
            return None, None, None

        return png_b64, w_f, h_f

    png_b64, w_f, h_f = _grab_screen()
    if not png_b64:
        return False

    try:
        img_bytes = base64.b64decode(png_b64)
    except Exception as e:
        log_event("captcha", f"decode png_b64 error: {type(e).__name__}: {e}")
        return False

    files = {
        "file": ("screencap.png", img_bytes, "image/png"),
    }
    data = {
        "command": "select all squares with",
        "target": target,
    }

    try:
        r = SESSION.post(CAPTCHA_SERVER_URL, data=data, files=files, timeout=30)
        r.raise_for_status()
        js = r.json()
    except Exception as e:
        log_event("captcha", f"server request error: {type(e).__name__}: {e}")
        return False

    if js.get("status") != "ok":
        log_event("captcha", f"server returned non-ok: {js}")
        return False

    points = js.get("points") or []
    if not points:
        log_event("captcha", f"server returned 0 points: {js}")
        return False

    total_taps = 0
    for p in points:
        try:
            x = float(p["x"])
            y = float(p["y"])
        except Exception:
            continue

        px = x / w_f * 100.0
        py = y / h_f * 100.0

        jpost(
            "/tap_pct",
            {"px": px, "py": py, "fast": True},
            1.5,
            tag="tap_pct(captcha)",
        )
        total_taps += 1
        time.sleep(tap_interval_s)

    log_event(
        "captcha",
        f"server tapped {total_taps} points with hint='{hint_text}', target='{target}'",
    )
    return total_taps > 0



def _tap_pct_safe(px, py, tag="tap_pct(wallet)"):
    x, y = _tap_pct_identity(px, py)
    jpost("/tap_pct", {"px": x, "py": y, "fast": True}, 1.5, tag=tag)

def _swipe_wallet_list() -> float:
    jpost("/swipe_pct", {
        "x1": SWIPE_X_PCT, "y1": SWIPE_Y1_PCT,
        "x2": SWIPE_X_PCT, "y2": SWIPE_Y2_PCT,
        "duration": SWIPE_DURATION_S
    }, 2.2, tag="swipe_pct(wallet)")
    return SWIPE_DURATION_S

def _get_processing_wallet_id():
    db = _load_wallet_db()
    for it in db:
        if isinstance(it, dict) and bool(it.get("processing", False)):
            return it.get("ID_wallet") or None
    return None

def _set_only_one_processing(idx: int):
    db = _load_wallet_db()
    for k,it in enumerate(db):
        if not isinstance(it, dict): continue
        it["processing"] = (k == idx)
    _save_wallet_db(db)
    log_event("wallet", f"processing=True id={db[idx].get('ID_wallet')}")

def _mark_processing_done():
    db = _load_wallet_db()
    chg=False; wid=None
    for it in db:
        if isinstance(it, dict) and bool(it.get("processing", False)):
            it["is_done"] = True
            wid = it.get("ID_wallet")
            chg=True
            log_event("wallet", f"set is_done=True for {wid}")
            break
    if chg: _save_wallet_db(db)
    return wid

def _set_processing_false_by_id(wallet_id: str):
    if not wallet_id:
        _clear_all_processing(); return
    db = _load_wallet_db(); changed=False
    for it in db:
        if isinstance(it, dict) and (it.get("ID_wallet") or "") == wallet_id:
            if it.get("processing", False):
                it["processing"] = False
                changed=True
                log_event("wallet", f"processing=False for {wallet_id}")
            break
    if changed: _save_wallet_db(db)

# =============== ABS↔% helpers ===============
def _abs_swipe_to_pct(x1,y1,x2,y2):
    return (x1/_SCREEN_W*100.0, y1/_SCREEN_H*100.0, x2/_SCREEN_W*100.0, y2/_SCREEN_H*100.0)

# =============== Logout flow ===============
def _load_logout_steps():
    if not LOGOUT_CONFIG_PATH.exists():
        log_event("logout", "logout_config.json not found"); return []
    try:
        data = json.loads(LOGOUT_CONFIG_PATH.read_text(encoding="utf-8"))
        if isinstance(data, list): return data
    except Exception as e:
        log_event("logout", f"parse error: {e}")
    return []
def _tap_rand_abs(x1, y1, x2, y2):
    """Tap ngẫu nhiên trong box ABS (x1,y1,x2,y2)."""
    try:
        rx = random.randint(int(x1), int(x2))
        ry = random.randint(int(y1), int(y2))
        jpost("/tap_abs", {"x": rx, "y": ry}, 1.5, tag="tap_rand(abs)")
        time.sleep(0.05)
    except Exception:
        pass
# ========== STATE cho tap_one_in_page ==========
_TAP_ONE_LAST_PAGE = None     # tên trang/step lần gần nhất gọi tap_one_in_page
_TAP_ONE_DONE = False         # đã tap trong trang hiện tại chưa

def _run_actions(actions, main_pkg, page_key=None):
    def _do_checkpoint(a, when_label):
        try:
            cp_delay_ms = int((a or {}).get("checkpoint_delay_ms", 250))
        except Exception:
            cp_delay_ms = 250
        if cp_delay_ms > 0: time.sleep(cp_delay_ms/1000.0)
        snap_now = take_snapshot()
        pval = _get_point_from_snapshot(snap_now)
        if pval is not None:
            log_checkpoint(f"{when_label}: point={pval}")
            _update_point_for_processing_wallet(pval)
        else:
            log_checkpoint(f"{when_label}: point=NA")

    for a in actions:
        s = a if isinstance(a, str) else json.dumps(a, ensure_ascii=False)
        log_action(s)

        is_cp = isinstance(a, dict) and bool(a.get("checkpoint") or a.get("check_point"))
        cp_when = "before"
        if isinstance(a, dict): cp_when = str(a.get("checkpoint_when") or a.get("check_point_when") or "before").lower().strip()
        if cp_when not in ("before", "after", "both"): cp_when = "before"

        if is_cp and cp_when in ("before", "both"):
            try: _do_checkpoint(a, "before")
            except Exception: pass

        if isinstance(a, dict):

            # ========= NEW: if_not_page =========
            # Cú pháp đề xuất:
            # { "if_not_page": {
            #       "page": { ...rule page giống trong step... },
            #       "sleep": 30000
            #   }
            # }
            # Hoặc dùng tên step:
            # { "if_not_page": {
            #       "page_name": "trang_khoi_dau",
            #       "sleep": 30000
            #   }
            # }
            if "if_not_page" in a:
                cfg = a.get("if_not_page") or {}

                # thời gian sleep (ms)
                try:
                    ms = float(cfg.get("sleep") or cfg.get("sleep_ms") or 0)
                except Exception:
                    ms = 0.0
                if ms < 0:
                    ms = 0.0

                # chụp lại trang hiện tại
                snap_now = take_snapshot()

                # ưu tiên dùng page_name (tên step), nếu không có thì dùng rule "page"
                ok = False
                page_name = (cfg.get("page_name") or cfg.get("name") or "").strip()
                if page_name:
                    ok = _match_page_by_name(page_name, snap=snap_now)
                else:
                    page_rule = cfg.get("page") or {}
                    if page_rule:
                        try:
                            ok, _msg = match_page_local(page_rule, snap_now)
                        except Exception:
                            ok = False

                # nếu KHÔNG phải trang mong muốn -> sleep
                if not ok and ms > 0:
                    time.sleep(ms / 1000.0)
            # ========= END if_not_page =========

            if "tap" in a:
                x_abs = float(a["tap"][0]); y_abs = float(a["tap"][1])
                px = x_abs/_SCREEN_W*100.0; py = y_abs/_SCREEN_H*100.0
                jpost("/tap_pct", {"px": px, "py": py, "fast": True}, 1.5, tag="tap_pct(flow-ABS)"); time.sleep(0.05)

            if "tap_rand" in a:
                box = a["tap_rand"]
                if isinstance(box, list) and len(box) == 4:
                    x1, y1, x2, y2 = box
                    _tap_rand_abs(float(x1), float(y1), float(x2), float(y2))
                    time.sleep(0.5)

            # ========= NEW: tap_one_in_page =========
            if "tap_one_in_page" in a:
                box = a["tap_one_in_page"]
                if isinstance(box, list) and len(box) == 4:
                    global _TAP_ONE_LAST_PAGE, _TAP_ONE_DONE

                    # xác định "key" của trang hiện tại (ưu tiên tên step)
                    cur_key = str(page_key) if page_key else "__default__"

                    # nếu sang trang khác → reset cờ
                    if _TAP_ONE_LAST_PAGE != cur_key:
                        _TAP_ONE_LAST_PAGE = cur_key
                        _TAP_ONE_DONE = False

                    # chỉ tap 1 lần cho mỗi trang
                    if not _TAP_ONE_DONE:
                        x1, y1, x2, y2 = box
                        _tap_rand_abs(float(x1), float(y1), float(x2), float(y2))
                        time.sleep(0.5)
                        _TAP_ONE_DONE = True

            # ========= END tap_one_in_page =========
            if "solve_captcha_2captcha" in a:
                cfg = a.get("solve_captcha_2captcha") or {}

                raw_hint = cfg.get("hint_text")
                auto_from_ui = False
                if not raw_hint:
                    auto_from_ui = True

                hint = str(raw_hint) if raw_hint is not None else None

                try:
                    tap_itv = float(cfg.get("tap_interval_s", 0.6))
                except Exception:
                    tap_itv = 0.6

                cfg_target = (cfg.get("target") or "").strip().lower() or None

                _solve_captcha_2captcha(
                    hint,
                    tap_itv,
                    auto_from_ui=auto_from_ui,
                    fallback_target=cfg_target,
                )



            if "tap_pct" in a:
                px = float(a["tap_pct"][0]); py = float(a["tap_pct"][1])
                jpost("/tap_pct", {"px": px, "py": py, "fast": True}, 1.5, tag="tap_pct(flow-PCT)"); time.sleep(0.05)

            if "tap_abs" in a:
                jpost("/tap_abs", {"x": int(a["tap_abs"][0]), "y": int(a["tap_abs"][1])}, 1.5, tag="tap_abs(flow)"); time.sleep(0.05)

            if "key" in a:
                jpost("/key", {"name": a["key"]}, 1.0, tag="key(flow)")

            if "swipe" in a:
                sw = a["swipe"]
                if isinstance(sw, list) and len(sw) == 5:
                    x1, y1, x2, y2, dur_ms = sw
                    px1, py1, px2, py2 = _abs_swipe_to_pct(float(x1), float(y1), float(x2), float(y2))
                    dur_s = float(dur_ms)/1000.0
                    jpost("/swipe_pct", {"x1": px1, "y1": py1, "x2": px2, "y2": py2, "duration": dur_s}, 2.5, tag="swipe_pct(flow-ABS-list)")
                    time.sleep(dur_s + 0.25)
                else:
                    jpost("/swipe_pct", {
                        "x1": sw.get("from_to", [50, 80, 50, 20])[0],
                        "y1": sw.get("from_to", [50, 80, 50, 20])[1],
                        "x2": sw.get("from_to", [50, 80, 50, 20])[2],
                        "y2": sw.get("from_to", [50, 80, 50, 20])[3],
                        "duration": float(sw.get("duration", 0.2))
                    }, 2.0, tag="swipe_pct(flow)")
                    time.sleep(float(sw.get("duration", 0.2)) + 0.2)

            if "start_pkg" in a:
                jpost("/start_pkg", {
                    "pkg": a["start_pkg"],
                    "activity": a.get("activity"),
                    "stop": bool(a.get("stop", False)),
                    "monkey": True,
                    "wait_s": 0.5
                }, 2.0, tag="start_pkg(flow)")

            if "await_page" in a:
                ap = a.get("await_page") or {}
                name = str(ap.get("name") or "").strip()
                timeout_s = float(ap.get("timeout_s", 120))
                nonblocking = bool(ap.get("nonblocking", False))
                restart_app = bool(ap.get("restart_app", False))

                if not name:
                    log_event("await", "skip: missing name")
                else:
                    if nonblocking:
                        _schedule_await_nonblock(name, timeout_s, restart_app)
                        log_event("await", f"scheduled nonblocking name={name} t={timeout_s}s restart={restart_app}")
                    else:
                        log_event("await", f"blocking wait name={name} t={timeout_s}s")
                        ok = _wait_until_page(name, timeout_s, 1.5)
                        if not ok and restart_app and main_pkg:
                            try:
                                jpost("/start_pkg", {"pkg": main_pkg, "stop": True, "monkey": True, "wait_s": 0.8}, 2.5)
                                time.sleep(0.6)
                                jpost("/start_pkg", {"pkg": main_pkg, "monkey": True, "wait_s": 0.8}, 2.5)
                                log_event("await", f"timeout → restart app {main_pkg}")
                            except Exception:
                                pass
            if "sleep_rand" in a:
                try:
                    v = a.get("sleep_rand", 0)
                    # Hỗ trợ dạng [a, b] hoặc một số đơn (coi như a == b)
                    if isinstance(v, (list, tuple)) and len(v) == 2:
                        lo = float(v[0])
                        hi = float(v[1])
                    else:
                        lo = hi = float(v)
                except Exception:
                    lo = hi = 0.0

                # Chuẩn hóa
                if lo > hi:
                    lo, hi = hi, lo
                if hi < 0:
                    lo = hi = 0.0

                ms = random.uniform(lo, hi)
                if ms < 0:
                    ms = 0.0

                time.sleep(ms / 1000.0)
                
            if "sleep" in a:
                try: ms = float(a.get("sleep", 0))
                except Exception: ms = 0.0
                if ms < 0: ms = 0.0
                time.sleep(ms / 1000.0)

        elif isinstance(a, str) and a.strip().lower() in ("mở lại ứng dụng", "mo lai ung dung", "mở lại app", "resume app"):
            if main_pkg: jpost("/start_pkg", {"pkg": main_pkg, "monkey": True, "wait_s": 0.5}, 2.0, tag="start_pkg(resume-flow)")

        elif isinstance(a, str) and a.strip().lower() in ("kill_and_open_app"):
            if main_pkg: jpost("/start_pkg", {"pkg": main_pkg, "stop": True, "monkey": True, "wait_s": 0.8}, 2.5)
            time.sleep(0.6)
            if main_pkg: jpost("/start_pkg", {"pkg": main_pkg, "monkey": True, "wait_s": 0.8}, 2.5)

        if is_cp and cp_when in ("after", "both"):
            try: _do_checkpoint(a, "after")
            except Exception: pass


def _page_matched(snap, step):
    ok,_ = match_page_local(step.get("page") or {}, snap); return ok

def run_logout_flow(main_pkg, wallet_id: str|None, stop_name="trang_khoi_dau", max_seconds=90.0):
    log_event("logout", f"begin for {wallet_id if wallet_id else '(unknown)'}")
    steps = _load_logout_steps()
    if not steps:
        log_event("logout", "steps empty → return")
        _set_processing_false_by_id(wallet_id or ""); return
    t0 = time.perf_counter()
    while True:
        if (time.perf_counter()-t0) > max_seconds:
            log_event("logout", "timeout → break"); break
        snap = take_snapshot()
        for st in steps:
            name = st.get("name") or "?"
            if _page_matched(snap, st):
                log_event("logout", f"[MATCH] {name}")
                _run_actions(st.get("actions") or [], main_pkg, page_key=name)
                if name == stop_name:
                    log_event("logout", "reached stop page → end")
                    _set_processing_false_by_id(wallet_id or ""); return
                break
        time.sleep(0.12)
    _set_processing_false_by_id(wallet_id or "")

# =============== Wallet picker (Trang_chon_vi) ===============
def handle_wallet_choose_if_needed(step_name: str, snap) -> bool:
    global _WALLET_EXHAUSTED

    if step_name.lower() != "trang_chon_vi".lower():
        return False

    # Nếu đã vào chế độ exhausted: chỉ check DB, không swipe / take_snapshot nữa
    if _WALLET_EXHAUSTED:
        # Nhẹ: check lại xem DB còn ví nào is_done=False không
        if _wallet_db_has_not_done():
            # Có ví chưa done xuất hiện lại -> bật lại chế độ chọn ví bình thường
            log_event("wallet", "not_done wallet appears again -> re-enable picker")
            _WALLET_EXHAUSTED = False
            # Tiếp tục xuống logic bình thường với snapshot hiện tại (không dumpui thêm)
        else:
            # Vẫn hết ví: không dumpui, chỉ ngủ 10s để giảm tải
            log_event("wallet", "all wallets done (exhausted) -> skip uidump/swipe, sleep 10s")
            time.sleep(10.0)
            return False

    # Nếu đang có processing=true → clear về False để tránh double-pick
    db_now = _load_wallet_db()
    any_processing = None
    for it in db_now:
        if isinstance(it, dict) and it.get("processing", False):
            any_processing = (it.get("ID_wallet") or "")
            break
    if any_processing is not None:
        _set_processing_false_by_id(any_processing)

    # Upsert & chọn ví
    db = _upsert_wallet_ids_from_snapshot(snap)
    MAX_PAGES = 4
    for _ in range(MAX_PAGES):
        # Nếu đã rớt khỏi trang chọn ví → dừng, KHÔNG swipe nữa
        if not _is_wallet_page(snap):
            log_event("wallet", "not wallet page anymore → stop swipe")
            return False

        n, idx = _first_not_done_on_screen(snap, db)
        if n is not None:
            cx_pct, cy_pct = _node_center_pct_raw(n)  # lấy thô (đúng vị trí từ dump)
            log_event("wallet", f"select {n.get('text')} at {cx_pct:.2f}% {cy_pct:.2f}%")
            if isinstance(idx, int):
                _set_only_one_processing(idx)
            _tap_pct_safe(cx_pct, cy_pct, tag="tap_pct(wallet-pick)")
            time.sleep(WALLET_POST_TAP_WAIT_S)
            return True

        # Không tìm được ví nào trên màn hiện tại
        # Nếu trên màn cũng không còn node ví → dừng luôn, tránh lướt sang trang khác
        has_wallet_node = any(
            n_res(nd) == WALLET_ADDR_RES_ID
            for nd in (snap.get("nodes") or [])
        )
        if not has_wallet_node:
            log_event("wallet", "no wallet nodes on screen → stop swipe")
            return False

        # Còn đang ở trang ví & vẫn thấy node ví -> tiếp tục lướt
        dur = _swipe_wallet_list()
        time.sleep(dur + SWIPE_WAIT_EXTRA_S)
        snap = take_snapshot()
        db = _upsert_wallet_ids_from_snapshot(snap)

    # Quét đủ MAX_PAGES mà vẫn không chọn được ví nào -> bật chế độ exhausted
    log_event("wallet", "no selectable wallet after MAX_PAGES → mark exhausted-mode")
    _WALLET_EXHAUSTED = True
    return False


# =============== Main flow loop ===============
PROCESSING_STEP_NAME = "proccessing"
PROCESSING_KILL_AFTER_S = 10.0

def run_flow(steps, main_pkg):
    # Health check 1 lần đầu, nếu fail thì thoát mềm, tránh spam crash
    if not _update_screen_wh_from_health():
        log_event("sys", "health check FAILED -> stop run_flow()")
        time.sleep(2.0)  # optional: nghỉ chút tránh spam restart
        return

    norm = []
    for st in steps:
        nm  = st.get("name") or "?"
        pg  = st.get("page") or {}
        acts = st.get("actions") or []
        cd  = int(st.get("cooldown_ms", DEFAULT_COOLDOWN_MS))
        stab = max(1, int(pg.get("stability", 1)))
        norm.append({
            "name": nm,
            "page": pg,
            "actions": acts,
            "cooldown_ms": cd,
            "stability": stab
        })

    last_fired = [0.0] * len(norm)
    stable     = [0]   * len(norm)

    last_pkg = None
    consecutive_no_match = 0
    processing_seen_t0 = None

    try:
        _build_steps_index(steps)
    except Exception:
        pass

    while True:
        loop_t0 = time.perf_counter()
        fired = False
        matched_name = None
        try:
            snap = take_snapshot()
            cur  = snap["pkg"]
            came_from_play = (last_pkg == PLAY_PKG and (main_pkg is None or cur == main_pkg))
            last_pkg = cur

            # Nếu có ví processing=true & is_done=true → chạy logout
            db = _load_wallet_db()
            pd_wallet = None
            for it in db:
                if not isinstance(it, dict):
                    continue
                if bool(it.get("processing", False)) and bool(it.get("is_done", False)):
                    pd_wallet = it.get("ID_wallet") or None
                    break
            if pd_wallet:
                log_event("wallet", f"processing&done → logout {pd_wallet}")
                run_logout_flow(main_pkg, wallet_id=pd_wallet, stop_name="trang_khoi_dau", max_seconds=90.0)
                time.sleep(0.2)

            if cur == PLAY_PKG:
                _await_nonblock_tick(None, main_pkg)
                handle_ad_if_needed(main_pkg, True, AD_NO_MATCH_THRESHOLD, snap)
                time.sleep(POLL_INTERVAL)
                tlog("loop: total", _ms_since(loop_t0))
                continue

            for i, step in enumerate(norm):
                pg = step["page"]
                if not pg:
                    continue

                t1 = time.perf_counter()
                ok, _ = match_page_local(pg, snap)
                tlog(f"loop: match_page_local[{step['name']}]", _ms_since(t1))

                if ok:
                    stable[i] += 1
                else:
                    stable[i] = 0

                if not ok or stable[i] < step["stability"]:
                    continue

                now = time.perf_counter()
                if (now - last_fired[i]) * 1000.0 < step["cooldown_ms"]:
                    continue

                name_lower = (step.get("name") or "").strip().lower()
                matched_name = name_lower

                if name_lower == PROCESSING_STEP_NAME:
                    if processing_seen_t0 is None:
                        processing_seen_t0 = time.perf_counter()
                    else:
                        elapsed = time.perf_counter() - processing_seen_t0
                        if elapsed > PROCESSING_KILL_AFTER_S and main_pkg:
                            log_event("proc", f"'{PROCESSING_STEP_NAME}' > {PROCESSING_KILL_AFTER_S:.0f}s -> restart app")
                            jpost("/start_pkg", {"pkg": main_pkg, "stop": True, "monkey": True, "wait_s": 0.8}, 2.5)
                            time.sleep(0.6)
                            jpost("/start_pkg", {"pkg": main_pkg, "monkey": True, "wait_s": 0.8}, 2.5)
                            processing_seen_t0 = None
                else:
                    processing_seen_t0 = None

                if name_lower == "unable_to_watch_ad":
                    wid = _mark_processing_done()
                    log_event("match", step['name'])
                    _run_actions(step["actions"], main_pkg, page_key=step.get("name"))
                    wid2 = wid or _get_processing_wallet_id()
                    if wid2:
                        log_event("unable", f"run logout for {wid2}")
                        run_logout_flow(main_pkg, wallet_id=wid2, stop_name="trang_khoi_dau", max_seconds=90.0)
                    else:
                        log_event("unable", "no processing wallet → logout anyway")
                        run_logout_flow(main_pkg, wallet_id=None, stop_name="trang_khoi_dau", max_seconds=90.0)
                    last_fired[i] = time.perf_counter()
                    stable[i] = 0
                    fired = True
                    break

                if name_lower == "trang_chon_vi":
                    if handle_wallet_choose_if_needed(step['name'], snap):
                        last_fired[i] = time.perf_counter()
                        stable[i] = 0
                        fired = True
                        break

                # NEW: tự detect nút iv_active_close ở trang_chu_qc
                if name_lower == "trang_chu_qc":
                    if _tap_iv_active_close_if_present(snap):
                        last_fired[i] = time.perf_counter()
                        stable[i] = 0
                        fired = True
                        break
                    # nếu không tìm được node, fallback xuống _run_actions như bình thường

                log_event("match", step['name'])
                _run_actions(step["actions"], main_pkg, page_key=step.get("name"))
                last_fired[i] = time.perf_counter()
                stable[i] = 0
                fired = True
                break

            if not fired:
                consecutive_no_match += 1
                _await_nonblock_tick(None, main_pkg)
                if handle_ad_if_needed(main_pkg, came_from_play, consecutive_no_match, snap):
                    consecutive_no_match = 0
                time.sleep(POLL_INTERVAL)
            else:
                consecutive_no_match = 0
                _await_nonblock_tick(matched_name, main_pkg)
                time.sleep(0.10)
        except KeyboardInterrupt:
            log_event("sys", "Ctrl+C → exit")
            break
        finally:
            tlog("loop: total", _ms_since(loop_t0))

# =============== Flow loader ===============
def _strip_comments(t: str):
    t = re.sub(r"/\*.*?\*/", "", t, flags=re.S)
    t = re.sub(r"(?m)^\s*//.*?$", "", t)
    t = re.sub(r"(?m)//.*?$", "", t)
    return t

def _split_top_level_objects(t: str):
    objs,i,n,depth,start=[],0,len(t),0,None
    while i<n:
        c=t[i]
        if c=='{':
            if depth==0: start=i
            depth+=1
        elif c=='}':
            depth-=1
            if depth==0 and start is not None:
                objs.append(t[start:i+1]); start=None
        i+=1
    return objs

def _guess_main_pkg(steps):
    from collections import Counter
    pkgs=[]
    for st in steps:
        pg=(st or {}).get("page") or {}
        for p in (pg.get("pkg_any") or []): pkgs.append(p)
    cnt=Counter([p for p in pkgs if p!=PLAY_PKG])
    return cnt.most_common(1)[0][0] if cnt else None

def load_flow_like(path: Path):
    raw=path.read_text(encoding="utf-8"); txt=_strip_comments(raw)
    try:
        obj=json.loads(txt)
        if isinstance(obj, list): 
            return {"mode":"flow","data":obj,"main_pkg":_guess_main_pkg(obj)}
        return {"mode":"blocks","data":obj}
    except Exception:
        pass
    items=[]
    for ch in _split_top_level_objects(txt):
        try: o=json.loads(ch)
        except Exception: continue
        page_key,page_val=None,None
        for k,v in o.items():
            if k=="actions": continue
            page_key,page_val=k,v; break
        actions=o.get("actions",[])
        if page_key and isinstance(page_val,dict): 
            items.append({"name":page_key,"page":page_val,"actions":actions})
        elif "actions" in o and not page_key:
            items.append({"name":"actions_only","page":{},"actions":actions})
    return {"mode":"flow","data":items,"main_pkg":_guess_main_pkg(items)}

# =============== Entry ===============
def main():
    try: signal.signal(signal.SIGINT, signal.default_int_handler)
    except Exception: pass

    if RUN_MODE == "logout":
        main_pkg = None
        try:
            cfg_txt = Path("config.json").read_text(encoding="utf-8")
            cfg = json.loads(cfg_txt)
            if isinstance(cfg, list): main_pkg = _guess_main_pkg(cfg)
        except Exception:
            main_pkg = None
        log_event("main", f"RUN_MODE=logout, pkg={main_pkg}")
        run_logout_flow(main_pkg, wallet_id=None, stop_name="trang_khoi_dau", max_seconds=90.0)
        log_event("main", "logout session done → exit"); sys.exit(0)

    if len(sys.argv)<2:
        print("Usage: flow_runner.py <config.json>"); sys.exit(2)
    p=Path(sys.argv[1]); raw=p.read_text(encoding="utf-8")
    try:
        obj=json.loads(raw)
        if isinstance(obj,list): steps=obj; main_pkg=_guess_main_pkg(obj)
        else: raise ValueError("config must be a list of steps")
    except Exception:
        from json import loads
        def _split(t):
            t=re.sub(r"/\*.*?\*/","",t,flags=re.S)
            t=re.sub(r"(?m)//.*$","",t)
            objs=[];i=0;n=len(t);depth=0;start=None
            while i<n:
                c=t[i]
                if c=='{':
                    if depth==0: start=i
                    depth+=1
                elif c=='}':
                    depth-=1
                    if depth==0 and start is not None:
                        objs.append(t[start:i+1]); start=None
                i+=1
            return objs
        steps=[]
        for ch in _split(raw):
            try:
                o=loads(ch)
                for k,v in list(o.items()):
                    if k!='actions':
                        steps.append({"name":k,"page":v,"actions":o.get('actions',[])})
                        break
            except Exception: pass
        main_pkg=_guess_main_pkg(steps)
    log_event("main", f"pkg={main_pkg}")
    run_flow(steps, main_pkg)

if __name__=='__main__':
    main()
