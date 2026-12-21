#!/usr/bin/env python3
"""Discord REST helper.

Auth: bot token file via bot_auth.py (see config.py).
Token never printed or in argv.
"""
import json, os, sys, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bot_auth import authorize, opener, read_json

def call(method, path, body=None):
    url = "https://discord.com/api/v10" + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("User-Agent", "DiscordBot (yotsugi-bridge, 1.0)")
    if data:
        req.add_header("Content-Type", "application/json")
    authorize(req)
    try:
        with opener().open(req, timeout=30) as r:
            if r.status == 204:
                return r.status, {}
            return r.status, read_json(r)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")[:500]

if __name__ == "__main__":
    method, path = sys.argv[1], sys.argv[2]
    body = json.loads(sys.argv[3]) if len(sys.argv) > 3 else None
    status, out = call(method, path, body)
    print(status)
    print(json.dumps(out, ensure_ascii=False)[:4000])
