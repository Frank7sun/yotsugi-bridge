#!/usr/bin/env python3
"""Shared auth for Discord REST helpers.

Reads the bot token from the token file (default
~/.config/yotsugi-bridge/token, mode 600; see config.py). The token value
is never printed, logged, or put in argv.

If the host must egress through an HTTP proxy, it is taken from
https_proxy / HTTPS_PROXY env if present, else parsed from
/etc/environment.
"""
import os
import urllib.request

import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import TOKEN_FILE


def read_bot_token():
    try:
        with open(TOKEN_FILE) as f:
            token = f.read().strip()
    except FileNotFoundError:
        return None
    if token.startswith("Bot "):
        token = token[4:].strip()
    return token or None


def load_proxy():
    for key in ("https_proxy", "HTTPS_PROXY"):
        if os.environ.get(key):
            return os.environ[key]
    try:
        with open("/etc/environment") as f:
            for line in f:
                line = line.strip()
                if line.startswith(("https_proxy=", "HTTPS_PROXY=")):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")


def opener():
    handlers = [NoRedirect()]
    proxy = load_proxy()
    if proxy:
        handlers.append(urllib.request.ProxyHandler(
            {"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def authorize(req):
    """Attach bot auth to a urllib Request."""
    token = read_bot_token()
    if token:
        req.add_header("Authorization", f"Bot {token}")
        return "token-file"
    raise RuntimeError("bot token file not found: " + TOKEN_FILE)


def read_json(resp):
    import json
    raw = resp.read()
    return json.loads(raw) if raw else {}
