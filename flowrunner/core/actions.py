
import time
import json
import random
from flowrunner.api import jpost
from flowrunner.config import get_screen_size
from flowrunner.logger import log_action, log_checkpoint, log_event
from .snapshot import take_snapshot
from .matcher import match_page_by_name, match_page_local, schedule_await_nonblock, wait_until_page

# Globals for tap_one_in_page state
_TAP_ONE_LAST_PAGE = None
_TAP_ONE_DONE = False
_LAST_CAPTCHA_HASH = None

def _abs_to_pct(x, y):
    w, h = get_screen_size()
    return (x/w*100.0, y/h*100.0)

def _tap_rand_abs(x1, y1, x2, y2):
    try:
        rx = random.randint(int(x1), int(x2))
        ry = random.randint(int(y1), int(y2))
        jpost("/tap_abs", {"x": rx, "y": ry}, 1.5, tag="tap_rand(abs)")
        time.sleep(0.05)
    except Exception:
        pass

def do_checkpoint(a, when_label):
    # Only logs point NA or present, removed wallet updating logic
    try:
        cp_delay_ms = int((a or {}).get("checkpoint_delay_ms", 250))
    except Exception:
        cp_delay_ms = 250
    if cp_delay_ms > 0: time.sleep(cp_delay_ms/1000.0)
    
    # We remove wallet point updating but keep checkpoint logging if user wants to see it?
    # User said "remove functions related to ad, captcha, wallet".
    # Point checkpointing WAS for wallet. So I'll simplify this to just a log.
    log_checkpoint(f"{when_label}")

def execute_single_action(a, main_pkg, page_key=None):
    global _TAP_ONE_LAST_PAGE, _TAP_ONE_DONE

    s = a if isinstance(a, str) else json.dumps(a, ensure_ascii=False)
    log_action(s)

    # Checkpoint logic
    is_cp = isinstance(a, dict) and bool(a.get("checkpoint") or a.get("check_point"))
    cp_when = "before"
    if isinstance(a, dict): cp_when = str(a.get("checkpoint_when") or a.get("check_point_when") or "before").lower().strip()
    if cp_when not in ("before", "after", "both"): cp_when = "before"

    if is_cp and cp_when in ("before", "both"):
        try: do_checkpoint(a, "before")
        except Exception: pass

    if isinstance(a, dict):
        # IF NOT PAGE
        if "if_not_page" in a:
            cfg = a.get("if_not_page") or {}
            ms = float(cfg.get("sleep", 0) or cfg.get("sleep_ms", 0))
            if ms < 0: ms = 0.0
            
            snap_now = take_snapshot()
            ok = False
            page_name = (cfg.get("page_name") or cfg.get("name") or "").strip()
            if page_name:
                ok = match_page_by_name(page_name, snap=snap_now)
            else:
                page_rule = cfg.get("page") or {}
                if page_rule:
                    try: ok, _ = match_page_local(page_rule, snap_now)
                    except Exception: ok = False
            
            if not ok and ms > 0:
                time.sleep(ms / 1000.0)

        # TAP
        if "tap" in a:
            x_abs = float(a["tap"][0]); y_abs = float(a["tap"][1])
            px, py = _abs_to_pct(x_abs, y_abs)
            jpost("/tap_pct", {"px": px, "py": py, "fast": True}, 1.5, tag="tap_pct(flow-ABS)"); time.sleep(0.05)

        if "tap_rand" in a:
            box = a["tap_rand"]
            if isinstance(box, list) and len(box) == 4:
                _tap_rand_abs(*box)
                time.sleep(0.5)

        # TAP ONE IN PAGE
        if "tap_one_in_page" in a:
            box = a["tap_one_in_page"]
            if isinstance(box, list) and len(box) == 4:
                cur_key = str(page_key) if page_key else "__default__"
                if _TAP_ONE_LAST_PAGE != cur_key:
                    _TAP_ONE_LAST_PAGE = cur_key
                    _TAP_ONE_DONE = False
                
                if not _TAP_ONE_DONE:
                    _tap_rand_abs(*box)
                    time.sleep(0.5)
                    _TAP_ONE_DONE = True

        # SOLVE CAPTCHA (GEMINI)
        if "solve_captcha_2captcha" in a:
            from flowrunner.api import gemini_chat, jget
            import os
            
            # 1. Take screenshot (save to temp file)
            # Use u2d to get screenshot path or download it. 
            # Assuming u2d has /screenshot endpoint or we can get it via adb.
            # Ideally u2d endpoint returns the path or we download.
            # Let's use flowrunner local approach: download from u2d /snapshot/raw or similar?
            # u2d.py implementation says: /screenshot -> returns file.
            # So we save it.
            
            # 1. Smart Wait for UI to settle (dynamic)
            # Instead of fixed 1.2s, we poll ui dump every 0.1s. 
            # If 2 consecutive dumps are identical (or similar count), we assume stable.
            stable_start = time.perf_counter()
            from flowrunner.core.snapshot import take_snapshot_nodes_only
            
            last_node_count = -1
            stable_hits = 0
            
            # Max wait 1.5s, min check interval 0.1s
            while time.perf_counter() - stable_start < 1.5:
                # Quick check based on node count or simple hash to avoid heavier overhead
                try:
                    sn = take_snapshot_nodes_only()
                    curr_count = len(sn.get("nodes", []))
                    
                    if curr_count == last_node_count:
                        stable_hits += 1
                        if stable_hits >= 2: # Stable for 200ms
                            log_event("captcha", f"screen stable in {int((time.perf_counter()-stable_start)*1000)}ms")
                            break
                    else:
                        stable_hits = 0
                    
                    last_node_count = curr_count
                except:
                    pass
                    
                time.sleep(0.1) 

            t_cap = time.perf_counter()
            try:
                # Capture screenshot to a temporary file
                import tempfile
                with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp_img:
                    img_path = tmp_img.name
                
                # Download screenshot from u2d
                # u2d /screencap returns {"ok": true, "png_b64": "..."}
                import requests
                import base64
                import hashlib
                from flowrunner.config import U2D
                
                # Global duplicate check
                global _LAST_CAPTCHA_HASH
                
                r_img = requests.get(f"{U2D}/screencap", timeout=8)
                got_img = False
                if r_img.status_code == 200:
                    rj = r_img.json()
                    if rj.get("ok"):
                        b64 = rj.get("png_b64")
                        if b64:
                            raw_bytes = base64.b64decode(b64)
                            
                            # Fast Duplicate Check (MD5)
                            cur_hash = hashlib.md5(raw_bytes).hexdigest()
                            if _LAST_CAPTCHA_HASH == cur_hash:
                                log_event("captcha", "duplicate image (100% match), skipping gemini")
                                if os.path.exists(img_path): os.remove(img_path)
                                return
                            _LAST_CAPTCHA_HASH = cur_hash
                            
                            with open(img_path, "wb") as f:
                                f.write(raw_bytes)
                            got_img = True
                
                if not got_img:
                    log_event("captcha", "fail to get screenshot from u2d")
                    # Cleanup and skip
                    if os.path.exists(img_path): os.remove(img_path)
                    if os.path.exists(img_path): os.remove(img_path)
                    return 
                
                # 2. Read Prompt
                prompt_path = os.path.join("prompt", "1.txt")
                if os.path.exists(prompt_path):
                    with open(prompt_path, "r", encoding="utf-8") as f:
                        prompt_text = f.read()
                else:
                    prompt_text = "Analyze image and return JSON."
                
                # 3. Call Gemini
                log_event("captcha", "sending to gemini...")
                res = gemini_chat(prompt_text, img_path)
                
                # 4. Parse Result
                found_actions = []
                if res.get("status") == "success":
                    raw_res = res.get("result", "")
                    
                    # Robust extraction: find first '[' and last ']'
                    start_idx = raw_res.find('[')
                    end_idx = raw_res.rfind(']')
                    
                    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
                        final_json_str = raw_res[start_idx : end_idx+1]
                        try:
                            found_actions = json.loads(final_json_str)
                        except:
                            log_event("captcha", f"json parse fail: {final_json_str[:50]}")
                    else:
                         log_event("captcha", f"no json list found in: {raw_res[:50]}...")
                        
                # 5. Execute Actions
                if isinstance(found_actions, list):
                    log_event("captcha", f"gemini found {len(found_actions)} actions")
                    for fa in found_actions:
                        try:
                            execute_single_action(fa, main_pkg, page_key="gemini-solve")
                        except Exception as e:
                             log_event("captcha", f"exec error: {e}")
                            
                time.sleep(0.1) # sleep optimized from 2.5s
                
                # Cleanup
                if os.path.exists(img_path): os.remove(img_path)

            except Exception as e:
                log_event("captcha", f"error: {e}")

        # TAP PC/ABS explicit
        if "tap_pct" in a:
            px, py = float(a["tap_pct"][0]), float(a["tap_pct"][1])
            jpost("/tap_pct", {"px": px, "py": py, "fast": True}, 1.5, tag="tap_pct(flow-PCT)"); time.sleep(0.05)

        if "tap_abs" in a:
            jpost("/tap_abs", {"x": int(a["tap_abs"][0]), "y": int(a["tap_abs"][1])}, 1.5, tag="tap_abs(flow)"); time.sleep(0.05)
        
        if "key" in a:
            jpost("/key", {"name": a["key"]}, 1.0, tag="key(flow)")
            
        if "swipe" in a:
            sw = a["swipe"]
            if isinstance(sw, list) and len(sw) == 5:
                x1,y1,x2,y2,dur_ms = sw
                w,h = get_screen_size()
                px1,py1 = x1/w*100, y1/h*100
                px2,py2 = x2/w*100, y2/h*100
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

        # --- EXTENDED GEMINI ACTIONS ---
        act_type = a.get("action")
        
        # Helper for sleep_after
        def _get_sleep_after(act):
            return float(act.get("sleep_after") or 0) / 1000.0

        if act_type == "tap":
            nx = float(a.get("norm_x", 0))
            ny = float(a.get("norm_y", 0))
            px, py = nx / 10.0, ny / 10.0
            # Pressure is not yet supported by u2d tap_pct, but we honor sleep_after
            jpost("/tap_pct", {"px": px, "py": py, "fast": True}, 1.5, tag="tap_pct(gemini)")
            
            s = _get_sleep_after(a)
            if s > 0: time.sleep(s)
            
        elif act_type == "input_text":
            text = str(a.get("text") or "")
            if text:
                from flowrunner.config import get_serial
                import subprocess
                serial = get_serial()
                cmd = ["adb"]
                if serial: cmd.extend(["-s", serial])
                escaped_text = text.replace(" ", "%s")
                cmd.extend(["shell", "input", "text", escaped_text])
                try:
                    subprocess.run(cmd, timeout=5)
                    log_event("action", f"input_text: {text}")
                except Exception as e:
                    log_event("action", f"input_text fail: {e}")
            
            s = _get_sleep_after(a)
            if s > 0: time.sleep(s)

        elif act_type == "human_swipe":
            path = a.get("path") or []
            dur_ms = float(a.get("duration_ms", 1000))
            h_start = float(a.get("hold_at_start", 0)) / 1000.0
            h_end   = float(a.get("hold_at_end", 0))   / 1000.0
            
            w, h = get_screen_size()
            
            # Convert norm 0-1000 to pixels
            pixels = []
            for p in path:
                if len(p) >= 2:
                    rx = float(p[0]) / 1000.0 * w
                    ry = float(p[1]) / 1000.0 * h
                    pixels.append([int(rx), int(ry)])
            
            if pixels:
                 jpost("/touch_path", {
                     "points": pixels,
                     "duration": dur_ms / 1000.0,
                     "hold_start": h_start,
                     "hold_end": h_end
                 }, 5.0, tag="human_swipe")
            
            s = _get_sleep_after(a)
            if s > 0: time.sleep(s)

        elif act_type == "circle":
            # Circular swipe: center_x, center_y, radius (0-1000), duration
            cx = float(a.get("center_x", 500)) / 10.0
            cy = float(a.get("center_y", 500)) / 10.0
            # Radius in prompts is usually 0-1000 scale relative to width? Protocol says 0-1000.
            # tap used /10.0 implying 0-1000 -> 0-100%
            rad = float(a.get("radius", 100)) / 10.0 # pct
            dur = float(a.get("duration", 1000)) / 1000.0
            
            w, h = get_screen_size()
            
            import math
            steps = 12 # Smoother
            pixels = []
            
            cx_px = cx * w / 100.0
            cy_px = cy * h / 100.0
            rad_px = rad * w / 100.0 # Assuming radius based on width scale
            
            for i in range(steps + 1): 
                angle = 2 * math.pi * i / steps
                px = cx_px + rad_px * math.cos(angle)
                py = cy_px + rad_px * math.sin(angle)
                pixels.append([int(px), int(py)])
            
            jpost("/touch_path", {"points": pixels, "duration": dur}, 3.0, tag="circle")
            
            s = _get_sleep_after(a)
            if s > 0: time.sleep(s)

        elif act_type == "swipe":
             sx = float(a.get("start_x", 0)) / 10.0
             sy = float(a.get("start_y", 0)) / 10.0
             ex = float(a.get("end_x", 0)) / 10.0
             ey = float(a.get("end_y", 0)) / 10.0
             dur = float(a.get("duration_ms", 300)) / 1000.0
             jpost("/swipe_pct", {"x1": sx, "y1": sy, "x2": ex, "y2": ey, "duration": dur}, 1.0)
             
             s = _get_sleep_after(a)
             if s > 0: time.sleep(s)

        # Handling sleep logic inside generic dict is done at end of execute_single_action usually?
        # Check standard sleep keys:
        if "sleep_after" in a:
             ms = float(a.get("sleep_after", 0))
             if ms > 0: time.sleep(ms / 1000.0)

        # -------------------------------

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
                    schedule_await_nonblock(name, timeout_s, restart_app)
                    log_event("await", f"scheduled nonblocking name={name} t={timeout_s}s restart={restart_app}")
                else:
                    log_event("await", f"blocking wait name={name} t={timeout_s}s")
                    ok = wait_until_page(name, timeout_s, 1.5)
                    if not ok and restart_app and main_pkg:
                        try:
                            jpost("/start_pkg", {"pkg": main_pkg, "stop": True, "monkey": True, "wait_s": 0.8}, 2.5)
                            time.sleep(0.6)
                            jpost("/start_pkg", {"pkg": main_pkg, "monkey": True, "wait_s": 0.8}, 2.5)
                            log_event("await", f"timeout → restart app {main_pkg}")
                        except Exception:
                            pass
        
        if "sleep_rand" in a:
            v = a.get("sleep_rand", 0)
            if isinstance(v, (list, tuple)) and len(v) == 2:
                lo, hi = float(v[0]), float(v[1])
            else:
                lo = hi = float(v)
            if lo > hi: lo, hi = hi, lo
            if hi < 0: lo = hi = 0.0
            time.sleep(random.uniform(lo, hi) / 1000.0)
            
        if "sleep" in a:
            ms = float(a.get("sleep", 0))
            if ms > 0: time.sleep(ms / 1000.0)

    # String actions
    elif isinstance(a, str):
        low = a.strip().lower()
        if low in ("mở lại ứng dụng", "mo lai ung dung", "mở lại app", "resume app"):
            if main_pkg: jpost("/start_pkg", {"pkg": main_pkg, "monkey": True, "wait_s": 0.5}, 2.0, tag="start_pkg(resume-flow)")
        elif low == "kill_and_open_app":
            if main_pkg:
                jpost("/start_pkg", {"pkg": main_pkg, "stop": True, "monkey": True, "wait_s": 0.8}, 2.5)
                time.sleep(0.6)
                jpost("/start_pkg", {"pkg": main_pkg, "monkey": True, "wait_s": 0.8}, 2.5)

    if is_cp and cp_when in ("after", "both"):
        try: do_checkpoint(a, "after")
        except Exception: pass

def run_actions(actions, main_pkg, page_key=None):
    for a in actions:
        execute_single_action(a, main_pkg, page_key)
