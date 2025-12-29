
import requests
import time
from .config import U2D
from .logger import tlog, ms_since

# Reuse session
SESSION = requests.Session()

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
            
        tlog(f"HTTP {method} {path}" + (f" ({tag})" if tag else ""), ms_since(t0))
        return data
    except requests.exceptions.RequestException as e:
        tlog(f"HTTP {method} {path}" + (f" ({tag})" if tag else ""), ms_since(t0))
        return {"ok": False, "error": f"req: {e}", "status": 0}

def jget(p, to=2.0, tag=None):     
    return _req("GET",  p, None, to, tag=tag)

def jpost(p, j, to=2.0, tag=None): 
    return _req("POST", p, j,   to, tag=tag)

def gemini_chat(prompt, image_path, timeout=120, reuse=True):
    url = "http://localhost:5000/chat"
    payload = {
        "prompt": prompt,
        "video_path": image_path,  # Server uses generic file handling
        "reuse": reuse
    }
    t0 = time.perf_counter()
    try:
        r = requests.post(url, json=payload, timeout=timeout)
        tlog(f"GEMINI call", ms_since(t0))
        if r.status_code == 200:
            return r.json()
        return {"status": "error", "error": f"HTTP {r.status_code}: {r.text}"}
    except Exception as e:
        tlog(f"GEMINI fail", ms_since(t0))
        return {"status": "error", "error": str(e)}
