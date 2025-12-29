
import os
from pathlib import Path

# --- Constants & Env Vars ---

# U2D Server address
U2D = os.environ.get("U2D", "http://127.0.0.1:5301")

# Logging Config
FLOW_TIMING = (os.environ.get("FLOW_TIMING", "0") != "0")
FLOW_POINT_LOG = int(os.environ.get("FLOW_POINT_LOG", "1"))
FLOW_LOG = int(os.environ.get("FLOW_LOG", "1"))

def want_debug(): return FLOW_LOG == "1"
def want_info():  return FLOW_LOG in ("1", "1")

# Timing / Polling
POLL_INTERVAL         = float(os.environ.get("FLOW_POLL_INTERVAL", "0.2"))
DEFAULT_COOLDOWN_MS   = int(os.environ.get("FLOW_DEFAULT_COOLDOWN_MS", "200"))

# Snapshot Config
SNAP_PKG_EVERY        = int(os.environ.get("SNAP_PKG_EVERY", "4"))
SNAP_UIDUMP_TIMEOUT   = float(os.environ.get("SNAP_UIDUMP_TIMEOUT", "4.0"))
HEALTH_MIN_INTERVAL_S = float(os.environ.get("HEALTH_MIN_INTERVAL_S", "15.0"))

# App Constants
PLAY_PKG = "com.rucaptcha.bot"

# Globals
_SCREEN_W = 1080
_SCREEN_H = 2220
_U2D_SERIAL = None

def set_screen_size(w, h):
    global _SCREEN_W, _SCREEN_H
    _SCREEN_W = int(w)
    _SCREEN_H = int(h)

def get_screen_size():
    return _SCREEN_W, _SCREEN_H

def set_serial(s):
    global _U2D_SERIAL
    _U2D_SERIAL = s

def get_serial():
    return _U2D_SERIAL
