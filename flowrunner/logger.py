
import time
import sys
from .config import want_info, want_debug, FLOW_POINT_LOG, FLOW_LOG

def log_info(msg):
    if want_info(): print(f"[flow] {msg}", flush=True)

def log_point(tag, msg):
    if str(tag).lower() == "point":
        if FLOW_POINT_LOG:
            print(f"[flow][{tag}] {msg}", flush=True)
        return

def log_event(tag, msg):
    if FLOW_LOG == True: # Exact match logic from original
        print(f"[flow][{tag}] {msg}", flush=True)

def log_action(text):
    # if want_info(): print(f"[flow][action] {text}", flush=True)
    return

def log_checkpoint(text):
    if want_info(): print(f"[flow][checkpoint] {text}", flush=True)

def tlog(tag, ms):
    # if want_debug() and FLOW_TIMING: print(f"[flow][t] {tag}: {ms:.1f}ms", flush=True)
    return

def ms_since(t0): 
    return (time.perf_counter() - t0) * 1000.0
