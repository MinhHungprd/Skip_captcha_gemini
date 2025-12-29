
import sys
import os
import time
import json
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flowrunner.config import PLAY_PKG
from flowrunner.core.snapshot import take_snapshot
from flowrunner.core.matcher import match_page_local

def main():
    if len(sys.argv) < 2:
        print("Usage: python debug_match.py <config.json> [page_name]")
        return # Exit without error for tool usage

    cfg_path = sys.argv[1]
    target_page = sys.argv[2] if len(sys.argv) > 2 else "start_page"
    
    print(f"Loading config: {cfg_path}")
    with open(cfg_path, 'r', encoding='utf-8') as f:
        steps = json.load(f)
    
    step = next((s for s in steps if s.get("name") == target_page), None)
    if not step:
        print(f"Page '{target_page}' not found in config.")
        return

    print(f"Taking snapshot...")
    snap = take_snapshot()
    pkg = snap.get("pkg")
    nodes = snap.get("nodes", [])
    print(f"Snapshot PKG: {pkg}")
    print(f"Node count: {len(nodes)}")
    
    # Dump all text seen
    print("--- Visible Text ---")
    seen_text = []
    for n in nodes:
        t = (n.get("text") or "").strip()
        d = (n.get("desc") or "").strip()
        if t: seen_text.append(f"TEXT: {t}")
        if d: seen_text.append(f"DESC: {d}")
    
    for x in seen_text[:20]: # Show first 20
        print(x)
    if len(seen_text) > 20: print("... (more)")
    print("--------------------")

    print(f"Matching rule for '{target_page}': {json.dumps(step['page'], indent=2)}")
    ok, reason = match_page_local(step["page"], snap)
    print(f"MATCH RESULT: {ok}", flush=True)
    print(f"REASON: {reason}", flush=True)
    
    with open("debug_log.txt", "w", encoding="utf-8") as f:
        f.write(f"PKG: {pkg}\nNodes: {len(nodes)}\nMatch: {ok}\nReason: {reason}\n")

if __name__ == "__main__":
    main()
