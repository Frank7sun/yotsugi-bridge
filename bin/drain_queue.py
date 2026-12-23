#!/usr/bin/env python3
"""Hook entry point: emit new Discord items as a JSON list.

If the Gateway client heartbeat is fresh, it is authoritative: drain its
queue only, no REST polling. Otherwise fall back to poll_mentions.py (plus
any queued slash items). Handled message ids are remembered for 7 days and
filtered from both sources, so the Gateway<->polling transition cannot
double-reply. Dry runs (YOTSUGI_BRIDGE_DRY_RUN=1) consume nothing.
"""
import glob
import json
import os
import subprocess
import sys
import time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import STATE_DIR, TOKEN_FILE, OWNER_ONLY
QUEUE_DIR = os.path.join(STATE_DIR, "queue")
ALIVE_FILE = os.path.join(STATE_DIR, "gateway-alive")
SEEN_FILE = os.path.join(STATE_DIR, "seen.json")
BIN = os.path.dirname(os.path.abspath(__file__))
DRY = os.environ.get("YOTSUGI_BRIDGE_DRY_RUN") == "1" or os.environ.get("HATCH_HOOK_DRY_RUN") == "1"


def gateway_alive():
    try:
        return time.time() - os.path.getmtime(ALIVE_FILE) < 90
    except FileNotFoundError:
        return False


def load_seen():
    try:
        with open(SEEN_FILE) as f:
            seen = json.load(f)
    except Exception:
        seen = {}
    cutoff = time.time() - 7 * 86400
    return {k: v for k, v in seen.items() if v > cutoff}


def save_seen(seen):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = SEEN_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(seen, f)
    os.replace(tmp, SEEN_FILE)


def drain():
    items = []
    for path in sorted(glob.glob(os.path.join(QUEUE_DIR, "*.json"))):
        try:
            with open(path) as f:
                items.append(json.load(f))
        except Exception:
            pass
        if not DRY:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
    return items


def poll():
    try:
        out = subprocess.run(
            [sys.executable, os.path.join(BIN, "poll_mentions.py")],
            capture_output=True, text=True, timeout=100,
            env={**os.environ},
        )
        return json.loads(out.stdout or "[]")
    except Exception:
        return []


def maybe_ensure_gateway():
    """Reinstall+start the systemd unit if the gateway is down, throttled.
    Only when a token is placed (otherwise the client would just wait) and
    the heartbeat is stale. Never blocks message handling for long."""
    token = TOKEN_FILE
    if DRY or gateway_alive() or not os.path.exists(token):
        return
    stamp = os.path.join(STATE_DIR, "ensure-attempt")
    try:
        if time.time() - os.path.getmtime(stamp) < 300:
            return
    except FileNotFoundError:
        pass
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(stamp, "w") as f:
        f.write(str(int(time.time())))
    try:
        subprocess.run(["bash", os.path.join(BIN, "ensure_gateway.sh")],
                       capture_output=True, timeout=30)
    except Exception:
        pass


def sweep_interactions():
    """Delete interaction-token files older than 15 min (token expired)."""
    if DRY:
        return
    idir = os.path.join(STATE_DIR, "interactions")
    try:
        names = os.listdir(idir)
    except OSError:
        return
    now = time.time()
    for name in names:
        p = os.path.join(idir, name)
        try:
            if now - os.path.getmtime(p) > 15 * 60:
                os.remove(p)
        except OSError:
            pass


def main():
    sweep_interactions()
    maybe_ensure_gateway()
    items = drain()
    if not gateway_alive():
        items += poll()
    seen = load_seen()
    fresh = []
    for it in items:
        if OWNER_ONLY and not it.get("is_owner"):
            continue
        mid = it.get("message_id")
        if mid and mid in seen:
            continue
        if mid:
            seen[mid] = time.time()
        fresh.append(it)
    if not DRY:
        save_seen(seen)
    print(json.dumps(fresh, ensure_ascii=False))


if __name__ == "__main__":
    main()
