
import time
import re
from flowrunner.api import jget, jpost
from flowrunner.config import SNAP_PKG_EVERY, SNAP_UIDUMP_TIMEOUT, set_screen_size, set_serial
from flowrunner.logger import log_event, tlog, ms_since

# Helpers for matching
_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")

_last_pkg = None
_pkg_round = 0

def update_screen_wh_from_health(force: bool = False) -> bool:
    """
    Check health, update screen size & serial
    """
    # Simply making it stateless-ish for this module, or use global state from config
    # For now, implementing the logic to call health
    rp = jget("/health", 5, tag="health")

    if rp.get("ok") and isinstance(rp.get("wh"), list) and len(rp["wh"]) == 2:
        set_screen_size(int(rp["wh"][0] or 1080), int(rp["wh"][1] or 2220))
        set_serial((rp.get("serial") or "").strip() or None)
        log_event("health", f"ok wh={rp.get('wh')} serial={rp.get('serial')}")
        return True
    else:
        log_event("health", f"FAIL: {rp.get('error')}")
        return False


def take_snapshot():
    global _last_pkg, _pkg_round
    t0 = time.perf_counter()
    _pkg_round += 1
    pkg = _last_pkg
    
    # Get Pkg every N rounds
    if _pkg_round % max(1, SNAP_PKG_EVERY) == 0 or _last_pkg is None:
        rp_pkg = jget("/pkg", 1.2, tag="snap/pkg")
        pkg = (rp_pkg.get("pkg") or "").lower()
        _last_pkg = pkg
    
    # Get Dump
    rp = jpost("/uidump_summary", {}, to=SNAP_UIDUMP_TIMEOUT, tag="snap/uidump")
    nodes = rp.get("nodes") or []
    
    tlog("snapshot(total)", ms_since(t0))
    return {"pkg": pkg, "nodes": nodes}

def take_snapshot_nodes_only():
    rp = jpost("/uidump_summary", {}, to=SNAP_UIDUMP_TIMEOUT, tag="snap/fast")
    nodes = rp.get("nodes") or []
    return {"nodes": nodes}

# --- Node Helpers ---

def n_res(n): 
    return (n.get("res") or n.get("resource-id") or "")

def node_has_id(n, needle): 
    return needle in n_res(n)

def node_has_text(n, s):
    t = ((n.get("text") or "") + " " + (n.get("desc") or "")).lower()
    return s.lower() in t

def node_center_abs(n):
    b = n.get("bounds") or ""
    m = _BOUNDS_RE.match(str(b))
    if not m:
        return None
    x1,y1,x2,y2 = map(int, m.groups())
    cx = (x1 + x2)//2
    cy = (y1 + y2)//2
    return cx, cy

def node_center_pct_raw(n):
    # Try getting direct pct from u2d dump
    try:
        cx = float(n.get("cx_pct"))
        cy = float(n.get("cy_pct"))
        if cx is None or cy is None: raise ValueError
        return cx, cy
    except Exception:
        # Fallback to bounds calculation if U2D didn't provide pct
        # This requires screen size... let's just use what we have or return None
        #Ideally u2d always returns pct now.
        return 0, 0
