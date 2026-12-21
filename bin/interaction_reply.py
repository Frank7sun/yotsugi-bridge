#!/usr/bin/env python3
"""Reply to a deferred slash interaction via its webhook.

The interaction token never travels in the hook payload (it gets redacted
there, which broke replies on 2026-12-21). Instead gateway.py stores it
in a 600 file under ~/.local/state/yotsugi-bridge/interactions/<ref>.json
and the queue item carries only interaction.ref. This helper reads the
token from that file, edits the deferred original response, then deletes
the file. Stale files (>15 min, token expired) are swept on each run.

Reads JSON from stdin: {"ref": ..., "content": ...}
Pass "followup": true to post an additional message instead of editing.
Legacy {"application_id","token","content"} is still accepted.
--dry-run: resolve the ref and report, without network or deletion.
"""
import glob
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bot_auth import opener

import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import STATE_DIR
INTERACTIONS_DIR = os.path.join(STATE_DIR, "interactions")
REF_RE = re.compile(r"^[0-9a-f]{16,64}$")
MAX_AGE = 15 * 60


def sweep_stale(keep=None):
    now = time.time()
    for path in glob.glob(os.path.join(INTERACTIONS_DIR, "*.json")):
        if keep and os.path.abspath(path) == os.path.abspath(keep):
            continue
        try:
            if now - os.path.getmtime(path) > MAX_AGE:
                os.remove(path)
        except OSError:
            pass


def resolve_ref(ref):
    if not REF_RE.match(ref or ""):
        raise ValueError("invalid interaction ref")
    path = os.path.join(INTERACTIONS_DIR, ref + ".json")
    with open(path) as f:
        data = json.load(f)
    return path, data["application_id"], data["token"]


def main():
    dry = "--dry-run" in sys.argv
    req_data = json.load(sys.stdin)
    content = req_data["content"][:2000]
    path = None
    if req_data.get("ref"):
        path, app_id, token = resolve_ref(req_data["ref"])
    else:  # legacy direct-token form
        app_id, token = req_data["application_id"], req_data["token"]
    sweep_stale(keep=path)
    if dry:
        print(f"dry-run ok: ref resolves, application_id={app_id}, "
              f"content_chars={len(content)}")
        return
    if req_data.get("followup"):
        url = f"https://discord.com/api/v10/webhooks/{app_id}/{token}"
        method = "POST"
    else:
        url = (f"https://discord.com/api/v10/webhooks/{app_id}/{token}"
               "/messages/@original")
        method = "PATCH"
    req = urllib.request.Request(
        url, data=json.dumps({"content": content}).encode(), method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "DiscordBot (yotsugi-bridge, 1.0)")
    try:
        with opener().open(req, timeout=30) as r:
            print(r.status)
    except urllib.error.HTTPError as e:
        print(e.code)
        print(e.read().decode(errors="replace")[:500])
        sys.exit(1)
    finally:
        if path:
            try:
                os.remove(path)
            except OSError:
                pass


if __name__ == "__main__":
    main()
