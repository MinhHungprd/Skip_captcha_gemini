
import time
from .snapshot import node_has_id, node_has_text, take_snapshot
from flowrunner.logger import tlog, log_event, ms_since
from flowrunner.api import jpost, jget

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
    
    # Check package
    pkgs = [x.lower() for x in (page_rule.get("pkg_any") or [])]
    if pkgs and all(snap["pkg"] != p and not snap["pkg"].endswith(p) for p in pkgs):
        tlog("match_page_local (pkg_miss)", ms_since(t0))
        return False, "pkg miss"

    nodes = snap["nodes"]
    
    # Negative checks
    if page_rule.get("must_not_ids") and _test_ids_any(page_rule["must_not_ids"], nodes):
        tlog("match_page_local (must_not_ids HIT)", ms_since(t0))
        return False, "must_not_ids"
    if page_rule.get("must_not_text") and _test_text_any(page_rule["must_not_text"], nodes):
        tlog("match_page_local (must_not_text HIT)", ms_since(t0))
        return False, "must_not_text"

    # All checks
    if not _test_ids_all(page_rule.get("ids_all") or [], nodes):
        tlog("match_page_local (ids_all MISS)", ms_since(t0))
        return False, "ids_all miss"
    if not _test_text_all(page_rule.get("text_all") or [], nodes):
        tlog("match_page_local (text_all MISS)", ms_since(t0))
        return False, "text_all miss"

    # Any checks
    any_ids        = page_rule.get("any_of_ids") or []
    any_text       = page_rule.get("any_of_text") or []
    dont_have_text = page_rule.get("dont_have_text") or []
    any_mode       = (page_rule.get("any_mode") or "and").lower().strip()

    ids_ok = _test_ids_any(any_ids, nodes)
    
    # Text logic
    if dont_have_text:
        text_ok = (True if not any_text else _test_text_any(any_text, nodes)) and (not _test_text_any(dont_have_text, nodes))
    else:
        text_ok = _test_text_any(any_text, nodes)

    ok = (ids_ok and text_ok) if any_mode=="and" else (ids_ok or text_ok)
    
    tlog("match_page_local (end)", ms_since(t0))
    if not ok: return False, f"any_mode={any_mode} ids_ok={ids_ok} txt_ok={text_ok}"
    return True, "ok"

# --- Await Watchdog (Global state) ---
_STEPS_BY_NAME = {}
_AWAIT_WATCHDOGS = {}

def build_steps_index(steps):
    global _STEPS_BY_NAME
    _STEPS_BY_NAME = {}
    for s in steps or []:
        if isinstance(s, dict):
            name = str(s.get("name") or "").strip().lower()
            if name: _STEPS_BY_NAME[name] = s

def match_page_by_name(name: str, snap=None) -> bool:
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

def schedule_await_nonblock(name: str, timeout_s: float, restart_app: bool):
    if not name: return
    dl = time.time() + float(timeout_s)
    _AWAIT_WATCHDOGS[name.strip().lower()] = {"deadline": dl, "restart": bool(restart_app)}

def await_nonblock_tick(matched_step_name: str | None, main_pkg: str):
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

def wait_until_page(name: str, timeout_s: float, poll_s: float = 1.5) -> bool:
    t0 = time.time()
    while (time.time() - t0) < float(timeout_s):
        if match_page_by_name(name):
            return True
        time.sleep(float(poll_s))
    return False
