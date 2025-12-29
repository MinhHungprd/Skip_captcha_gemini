
import sys
import time
import json
import signal
import re
from pathlib import Path

# --- Package Imports ---
if __name__ == "__main__":
    import os
    sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flowrunner.config import (
    POLL_INTERVAL, DEFAULT_COOLDOWN_MS, PLAY_PKG
)
from flowrunner.logger import log_event, tlog, ms_since
from flowrunner.core.snapshot import update_screen_wh_from_health, take_snapshot
from flowrunner.core.matcher import (
    build_steps_index, match_page_local, await_nonblock_tick, match_page_by_name
)
from flowrunner.core.actions import run_actions

PROCESSING_STEP_NAME = "proccessing"
PROCESSING_KILL_AFTER_S = 10.0

def main_loop(steps, main_pkg):
    if not update_screen_wh_from_health():
        log_event("sys", "health fail")
        return
    
    from flowrunner.api import jpost
    if PLAY_PKG:
        log_event("sys", f"Start App: {PLAY_PKG}")
        jpost("/start_pkg", {"pkg": PLAY_PKG, "monkey": True, "wait_s": 1.0}, 2.0)
        time.sleep(10.0)

    # Normalize steps
    norm = []
    for st in steps:
        norm.append({
            "name": st.get("name"),
            "page": st.get("page"),
            "actions": st.get("actions") or [],
            "cooldown_ms": int(st.get("cooldown_ms", DEFAULT_COOLDOWN_MS)),
            "stability": max(1, int(st.get("page",{}).get("stability", 1)))
        })

    build_steps_index(steps)
    
    last_fired = [0.0] * len(norm)
    stable     = [0] * len(norm)
    last_pkg   = None
    consecutive_no_match = 0
    processing_seen_t0 = None
    
    from flowrunner.api import jpost # delayed import

    while True:
        loop_t0 = time.perf_counter()
        fired = False
        matched_name = None
        
        try:
            snap = take_snapshot()
            cur = snap["pkg"]
            came_from_play = (last_pkg == PLAY_PKG and (main_pkg is None or cur == main_pkg))
            last_pkg = cur
            
            came_from_play = (last_pkg == PLAY_PKG and (main_pkg is None or cur == main_pkg))
            last_pkg = cur
            
            # Match steps
            for i, step in enumerate(norm):
                if step["page"] is None: continue
                
                t1 = time.perf_counter()
                ok, _ = match_page_local(step["page"], snap)
                tlog(f"match[{step['name']}]", ms_since(t1))
                
                if ok: stable[i] += 1
                else:  stable[i] = 0
                
                if not ok or stable[i] < step["stability"]: continue
                
                now = time.perf_counter()
                if (now - last_fired[i])*1000.0 < step["cooldown_ms"]: continue
                
                nm = step["name"].strip().lower()
                matched_name = nm
                
                # Processing stuck check (Generic)
                if nm == PROCESSING_STEP_NAME:
                    if processing_seen_t0 is None: processing_seen_t0 = now
                    elif (now - processing_seen_t0) > PROCESSING_KILL_AFTER_S and main_pkg:
                        log_event("proc", "stuck -> restart")
                        jpost("/start_pkg", {"pkg":main_pkg, "stop":True, "monkey":True}, 1.0)
                        time.sleep(1.0)
                        jpost("/start_pkg", {"pkg":main_pkg, "monkey":True}, 1.0)
                        processing_seen_t0 = None
                else:
                    processing_seen_t0 = None
                    
                log_event("match", step["name"])
                run_actions(step["actions"], main_pkg, page_key=step["name"])
                last_fired[i]=now; stable[i]=0; fired=True
                break
            
            if not fired:
                consecutive_no_match += 1
                await_nonblock_tick(None, main_pkg)
                # handle_ad_if_needed removed matching logic
                time.sleep(POLL_INTERVAL)
            else:
                consecutive_no_match = 0
                await_nonblock_tick(matched_name, main_pkg)
                time.sleep(0.1)

        except KeyboardInterrupt:
            break
        finally:
            tlog("loop", ms_since(loop_t0))

# Config Loader
def guess_main_pkg(steps):
    from collections import Counter
    pkgs=[]
    for st in steps:
        pg=(st or {}).get("page") or {}
        for p in (pg.get("pkg_any") or []): pkgs.append(p)
    cnt=Counter([p for p in pkgs if p!=PLAY_PKG])
    return cnt.most_common(1)[0][0] if cnt else None

def main():
    if len(sys.argv) < 2:
        print("Usage: python -m flowrunner.main <config.json>")
        sys.exit(1)
        
    p = Path(sys.argv[1])
    raw = p.read_text(encoding="utf-8")
    
    # Strip comments helper? 
    raw = re.sub(r"//.*$", "", raw, flags=re.MULTILINE)
    
    steps = json.loads(raw)
    main_pkg = guess_main_pkg(steps)
    log_event("sys", f"pkg={main_pkg}")
    
    main_loop(steps, main_pkg)

if __name__ == "__main__":
    main()
