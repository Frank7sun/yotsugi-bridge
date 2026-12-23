#!/usr/bin/env python3
"""Shared configuration for yotsugi-bridge.

Values come from environment variables first, then from a JSON config file
(default ~/.config/yotsugi-bridge/config.json, override with
YOTSUGI_BRIDGE_CONFIG). See config.example.json in the repository root.
The bot token itself is never stored in the config file; it lives in a
separate mode-600 token file (default ~/.config/yotsugi-bridge/token,
override with YOTSUGI_BRIDGE_TOKEN_FILE).
"""
import json
import os

CONFIG_FILE = os.environ.get(
    "YOTSUGI_BRIDGE_CONFIG",
    os.path.expanduser("~/.config/yotsugi-bridge/config.json"))


def _load():
    try:
        with open(CONFIG_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


_CFG = _load()


def get(key, env, default=""):
    return os.environ.get(env) or str(_CFG.get(key, default))


BOT_ID = get("bot_id", "YOTSUGI_BRIDGE_BOT_ID")
OWNER_ID = get("owner_id", "YOTSUGI_BRIDGE_OWNER_ID")
# Owner-only by default: non-owner mentions/replies/DMs/slash commands are
# rejected in-script and never wake the agent. Set owner_only=false (config)
# or YOTSUGI_BRIDGE_OWNER_ONLY=0 to allow non-owners (rate-limited).
OWNER_ONLY = get("owner_only", "YOTSUGI_BRIDGE_OWNER_ONLY", "true") \
    .strip().lower() not in ("0", "false", "no", "off")
COMMAND_NAME = get("command_name", "YOTSUGI_BRIDGE_COMMAND", "yotsugi")
VOICE_COMMAND_NAME = get("voice_command_name",
                         "YOTSUGI_BRIDGE_VOICE_COMMAND",
                         COMMAND_NAME + "-voice")
CONFIG_DIR = os.path.expanduser(get(
    "config_dir", "YOTSUGI_BRIDGE_CONFIG_DIR", "~/.config/yotsugi-bridge"))
TOKEN_FILE = os.path.expanduser(get(
    "token_file", "YOTSUGI_BRIDGE_TOKEN_FILE",
    os.path.join(CONFIG_DIR, "token")))
STATE_DIR = os.path.expanduser(get(
    "state_dir", "YOTSUGI_BRIDGE_STATE_DIR",
    "~/.local/state/yotsugi-bridge"))
