#!/usr/bin/env python3
"""Yotsugi Bridge Discord Gateway client (raw Gateway protocol over websockets).

Speaks the Gateway protocol directly with the `websockets` library
(discord.py/aiohttp cannot complete the WebSocket handshake through some
HTTP egress proxies; websockets handles proxy CONNECT correctly). REST
calls (typing, interaction defer) go through urllib with the same proxy.

Proxy config: taken from https_proxy/HTTPS_PROXY env if present, else
parsed from /etc/environment (the systemd unit deliberately carries no
proxy values).

Reads the bot token from the token file (default
~/.config/yotsugi-bridge/token, mode 600; never pass it via
argv/env/logs). Detects mentions, replies to the bot, owner DMs,
bot-role mentions and the slash commands, and queues each item as a JSON
file for the worker (see drain_queue.py). While connected it refreshes a
heartbeat file so the worker knows Gateway is authoritative and skips
REST polling. If the token file is absent it waits quietly and starts as
soon as it appears.
"""
import asyncio
import json
import os
import random
import stat
import sys
import time
import urllib.error
import urllib.request
import uuid

import websockets
from websockets.exceptions import ConnectionClosed

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import BOT_ID, OWNER_ID, OWNER_ONLY, CONFIG_DIR, TOKEN_FILE, STATE_DIR
from config import COMMAND_NAME, VOICE_COMMAND_NAME
QUEUE_DIR = os.path.join(STATE_DIR, "queue")
INTERACTIONS_DIR = os.path.join(STATE_DIR, "interactions")
ALIVE_FILE = os.path.join(STATE_DIR, "gateway-alive")
RATE_FILE = os.path.join(STATE_DIR, "rate.json")
GATEWAY_URL = "wss://gateway.discord.gg/?v=10&encoding=json"
API = "https://discord.com/api/v10"
# GUILDS | GUILD_MESSAGES | DIRECT_MESSAGES | MESSAGE_CONTENT
INTENTS = (1 << 0) | (1 << 9) | (1 << 12) | (1 << 15)
FATAL_CLOSE = {4004, 4010, 4011, 4012, 4013, 4014}  # auth/intents: retrying won't help


def log(msg):
    print(f"[gateway] {msg}", flush=True)


def load_proxy():
    for key in ("https_proxy", "HTTPS_PROXY"):
        if os.environ.get(key):
            return os.environ[key]
    try:
        with open("/etc/environment") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() in ("https_proxy", "HTTPS_PROXY"):
                    return v.strip().strip('"').strip("'")
    except OSError:
        pass
    return None


PROXY = load_proxy()


def read_token():
    try:
        with open(TOKEN_FILE) as f:
            token = f.read().strip()
    except FileNotFoundError:
        return None
    if token.startswith("Bot "):
        token = token[4:].strip()
    return token or None


def check_token_perms():
    try:
        mode = stat.S_IMODE(os.stat(TOKEN_FILE).st_mode)
    except FileNotFoundError:
        return
    if mode & 0o077:
        log(f"WARNING: {TOKEN_FILE} mode is {oct(mode)}, should be 600")


def enqueue(item):
    os.makedirs(QUEUE_DIR, exist_ok=True)
    os.chmod(STATE_DIR, 0o700)
    path = os.path.join(QUEUE_DIR, f"{int(time.time()*1000)}-{uuid.uuid4().hex[:8]}.json")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(item, f, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def store_interaction(d):
    """Save the interaction token in a 600 file; return its reference id.

    The token must not travel in the queue/hook payload: the hook payload
    redacts token-like values, which left a deferred reply hanging on
    2026-12-21. The queue item carries only the ref; interaction_reply.py
    reads the file and deletes it after use. Tokens expire in ~15 min,
    so stale files are swept here too.
    """
    os.makedirs(INTERACTIONS_DIR, exist_ok=True)
    os.chmod(STATE_DIR, 0o700)
    os.chmod(INTERACTIONS_DIR, 0o700)
    now = time.time()
    for name in os.listdir(INTERACTIONS_DIR):
        p = os.path.join(INTERACTIONS_DIR, name)
        try:
            if now - os.path.getmtime(p) > 15 * 60:
                os.remove(p)
        except OSError:
            pass
    ref = uuid.uuid4().hex
    path = os.path.join(INTERACTIONS_DIR, ref + ".json")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"application_id": d["application_id"],
                   "token": d["token"], "id": d["id"],
                   "created": int(now)}, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return ref


class RateLimiter:
    """Same guard as poll_mentions.py: non-owners 60s/author, 20/hour total."""

    def __init__(self):
        try:
            with open(RATE_FILE) as f:
                self.state = json.load(f)
        except Exception:
            self.state = {}

    def allow(self, author_id):
        if str(author_id) == OWNER_ID:
            return True
        now = time.time()
        wakes = [t for t in self.state.get("nonowner_wakes", []) if t > now - 3600]
        if now - self.state.get(str(author_id), 0) < 60 or len(wakes) >= 20:
            self.state["nonowner_wakes"] = wakes
            self._save()
            return False
        self.state[str(author_id)] = now
        wakes.append(now)
        self.state["nonowner_wakes"] = wakes
        self._save()
        return True

    def _save(self):
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = RATE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f)
        os.replace(tmp, RATE_FILE)


rate = RateLimiter()


def touch_alive():
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(ALIVE_FILE, "w") as f:
        f.write(str(int(time.time())))


def clear_alive():
    try:
        os.remove(ALIVE_FILE)
    except FileNotFoundError:
        pass


def rest_sync(token, method, path, body=None):
    """One REST call via the egress proxy. Returns HTTP status (0 on error)."""
    data = json.dumps(body).encode() if body is not None else b""
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Authorization", f"Bot {token}")
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "DiscordBot (yotsugi-bridge, 1.0)")
    handlers = []
    if PROXY:
        handlers.append(urllib.request.ProxyHandler({"https": PROXY, "http": PROXY}))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(req, timeout=15) as r:
            r.read()
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception as e:
        log(f"REST {method} {path.split('?')[0]} failed: {type(e).__name__}")
        return 0


class Gateway:
    def __init__(self, token):
        self.token = token
        self.seq = None
        self.session_id = None
        self.resume_url = None
        self.guild_names = {}       # guild_id -> name
        self.channel_info = {}      # channel_id -> (guild_id, name)
        self.bot_roles = {}         # guild_id -> set(role_id)
        self.ack_received = True
        self.connected = False

    # ---------- event handling ----------

    def on_guild_create(self, g):
        gid = g["id"]
        self.guild_names[gid] = g.get("name", gid)
        for c in g.get("channels", []):
            self.channel_info[c["id"]] = (gid, c.get("name", ""))
        for t in g.get("threads", []):
            self.channel_info[t["id"]] = (gid, t.get("name", ""))
        for m in g.get("members", []):
            if m.get("user", {}).get("id") == BOT_ID:
                self.bot_roles[gid] = set(m.get("roles", []))

    def on_message(self, m):
        author = m.get("author", {})
        if author.get("id") == BOT_ID or author.get("bot"):
            return
        if OWNER_ONLY and author.get("id") != OWNER_ID:
            return
        gid = m.get("guild_id")
        is_dm = gid is None
        content = m.get("content", "")
        mentioned = any(u.get("id") == BOT_ID for u in m.get("mentions", [])) \
            or f"<@{BOT_ID}>" in content or f"<@!{BOT_ID}>" in content
        role_mentioned = bool(
            set(m.get("mention_roles", [])) & self.bot_roles.get(gid, set()))
        reply_to_bot = (m.get("referenced_message") or {}).get("author", {}).get("id") == BOT_ID
        if not ((is_dm and author.get("id") == OWNER_ID) or mentioned
                or role_mentioned or reply_to_bot):
            return
        if not rate.allow(author.get("id")):
            return
        gname, cname = "DM", "owner-dm"
        if gid:
            gname = self.guild_names.get(gid, gid)
            cname = self.channel_info.get(m["channel_id"], (gid, m["channel_id"]))[1]
        enqueue({
            "kind": "message",
            "channel_id": m["channel_id"],
            "guild": gname,
            "channel": cname,
            "is_dm": is_dm,
            "message_id": m["id"],
            "author_id": author.get("id"),
            "author": (m.get("member") or {}).get("nick")
                      or author.get("global_name") or author.get("username"),
            "is_owner": author.get("id") == OWNER_ID,
            "content": content[:1500],
            "attachments": [a.get("url") for a in m.get("attachments", [])][:5],
        })
        asyncio.create_task(asyncio.to_thread(
            rest_sync, self.token, "POST", f"/channels/{m['channel_id']}/typing"))

    async def on_interaction(self, d):
        if d.get("type") != 2:  # application command only
            return
        data = d.get("data", {})
        if data.get("name") not in (COMMAND_NAME, VOICE_COMMAND_NAME):
            return
        want_voice = data.get("name") == VOICE_COMMAND_NAME
        user = (d.get("member") or {}).get("user") or d.get("user") or {}
        if OWNER_ONLY and user.get("id") != OWNER_ID:
            await asyncio.to_thread(
                rest_sync, self.token, "POST",
                f"/interactions/{d['id']}/{d['token']}/callback",
                {"type": 4, "data": {"content": "このコマンドはオーナー専用です。",
                                     "flags": 64}})
            return
        # Defer first, inside Discord's 3s window.
        status = await asyncio.to_thread(
            rest_sync, self.token, "POST",
            f"/interactions/{d['id']}/{d['token']}/callback", {"type": 5})
        if not rate.allow(user.get("id")):
            await asyncio.to_thread(
                rest_sync, self.token, "PATCH",
                f"/webhooks/{d['application_id']}/{d['token']}/messages/@original",
                {"content": "ちょっと待ってね（レート制限中）"})
            return
        text = ""
        for opt in data.get("options", []):
            if opt.get("name") == "text":
                text = str(opt.get("value", ""))
        gid = d.get("guild_id")
        # User-installed invocations can come from guilds/group DMs the bot
        # is not in: guild_id may be present but unknown, and channel posting
        # (voice replies) will fail there. Interaction webhook replies work.
        bot_in_guild = gid in self.guild_names if gid else False
        ctx = d.get("context")  # 0 guild, 1 bot DM, 2 private channel
        enqueue({
            "kind": "slash",
            "channel_id": d.get("channel_id"),
            "guild": (self.guild_names.get(gid) or f"unknown guild {gid}") if gid else "DM",
            "channel": self.channel_info.get(
                d.get("channel_id"), (gid, "dm" if not gid else d.get("channel_id")))[1],
            "is_dm": gid is None,
            "context": ctx,
            "bot_in_guild": bot_in_guild,
            "authorizing_integration_owners": d.get("authorizing_integration_owners"),
            "message_id": None,
            "author_id": user.get("id"),
            "author": (d.get("member") or {}).get("nick")
                      or user.get("global_name") or user.get("username"),
            "is_owner": user.get("id") == OWNER_ID,
            "content": text[:1500],
            "attachments": [],
            "voice": want_voice,
            "interaction": {
                "application_id": d["application_id"],
                "id": d["id"],
                "ref": store_interaction(d),
            },
        })
        if status not in (200, 204):
            log(f"interaction defer returned {status}")

    def dispatch(self, t, d):
        if t == "READY":
            self.session_id = d["session_id"]
            self.resume_url = d.get("resume_gateway_url")
            for g in d.get("guilds", []):
                self.guild_names.setdefault(g["id"], g.get("name", g["id"]))
            self.connected = True
            touch_alive()
            log(f"READY as {d['user']['username']} guilds={list(self.guild_names.values())}")
        elif t == "RESUMED":
            self.connected = True
            touch_alive()
            log("RESUMED")
        elif t == "GUILD_CREATE":
            self.on_guild_create(d)
            log(f"guild available: {d.get('name')} ({d['id']})")
        elif t == "GUILD_DELETE":
            self.guild_names.pop(d["id"], None)
            self.bot_roles.pop(d["id"], None)
        elif t in ("CHANNEL_CREATE", "CHANNEL_UPDATE", "THREAD_CREATE", "THREAD_UPDATE"):
            if d.get("guild_id"):
                self.channel_info[d["id"]] = (d["guild_id"], d.get("name", ""))
        elif t in ("CHANNEL_DELETE", "THREAD_DELETE"):
            self.channel_info.pop(d["id"], None)
        elif t == "GUILD_MEMBER_UPDATE":
            if d.get("user", {}).get("id") == BOT_ID:
                self.bot_roles[d["guild_id"]] = set(d.get("roles", []))
        elif t == "MESSAGE_CREATE":
            self.on_message(d)
        elif t == "INTERACTION_CREATE":
            asyncio.create_task(self.on_interaction(d))

    # ---------- connection ----------

    async def heartbeat_loop(self, ws, interval):
        await asyncio.sleep(interval * random.random())  # first beat jitter
        while True:
            if not self.ack_received:
                log("heartbeat ACK missed; reconnecting")
                await ws.close(code=4000)
                return
            self.ack_received = False
            await ws.send(json.dumps({"op": 1, "d": self.seq}))
            await asyncio.sleep(interval)

    async def alive_loop(self):
        while True:
            if self.connected:
                touch_alive()
            await asyncio.sleep(20)

    async def run_once(self):
        """One connection. Returns True if session is resumable."""
        url = self.resume_url if (self.session_id and self.resume_url) else GATEWAY_URL
        if "?" not in url:
            url += "/?v=10&encoding=json"
        async with websockets.connect(
                url, proxy=PROXY, max_size=2 ** 23, ping_interval=None) as ws:
            hb_task = None
            try:
                async for raw in ws:
                    msg = json.loads(raw)
                    op, d = msg.get("op"), msg.get("d")
                    if msg.get("s") is not None:
                        self.seq = msg["s"]
                    if op == 10:  # HELLO
                        interval = d["heartbeat_interval"] / 1000
                        self.ack_received = True
                        hb_task = asyncio.create_task(self.heartbeat_loop(ws, interval))
                        if self.session_id:
                            await ws.send(json.dumps({"op": 6, "d": {
                                "token": self.token,
                                "session_id": self.session_id,
                                "seq": self.seq,
                            }}))
                        else:
                            await ws.send(json.dumps({"op": 2, "d": {
                                "token": self.token,
                                "intents": INTENTS,
                                "properties": {"os": "linux", "browser": "yotsugi-bridge",
                                               "device": "yotsugi-bridge"},
                                "presence": {"status": "online", "afk": False},
                            }}))
                    elif op == 11:  # heartbeat ACK
                        self.ack_received = True
                    elif op == 1:  # server requests heartbeat now
                        await ws.send(json.dumps({"op": 1, "d": self.seq}))
                    elif op == 7:  # reconnect requested
                        log("reconnect requested by server")
                        return True
                    elif op == 9:  # invalid session
                        resumable = bool(d)
                        log(f"invalid session (resumable={resumable})")
                        if not resumable:
                            self.session_id = None
                            self.seq = None
                            await asyncio.sleep(random.uniform(1, 5))
                        return resumable
                    elif op == 0:
                        self.dispatch(msg.get("t"), d)
            finally:
                if hb_task:
                    hb_task.cancel()
        return True

    async def run(self):
        asyncio.create_task(self.alive_loop())
        backoff = 1
        while True:
            try:
                await self.run_once()
                backoff = 1
            except ConnectionClosed as e:
                code = e.rcvd.code if e.rcvd else None
                log(f"connection closed (code={code})")
                if code in FATAL_CLOSE:
                    log("fatal close code; exiting for systemd/start-limit")
                    clear_alive()
                    sys.exit(1)
                if code in (4007, 4009):  # invalid seq / session timed out
                    self.session_id = None
                    self.seq = None
            except Exception as e:
                log(f"connection error: {type(e).__name__}: {e}")
            self.connected = False
            clear_alive()
            await asyncio.sleep(backoff + random.uniform(0, 1))
            backoff = min(backoff * 2, 60)


async def main():
    os.makedirs(CONFIG_DIR, exist_ok=True)
    os.chmod(CONFIG_DIR, 0o700)
    token = read_token()
    if token is None:
        log(f"no token at {TOKEN_FILE}; waiting for it to be placed")
        while token is None:
            await asyncio.sleep(30)
            token = read_token()
        log("token file appeared; starting")
    check_token_perms()
    if not PROXY:
        log("WARNING: no proxy found in env or /etc/environment; direct connect will likely fail")
    try:
        await Gateway(token).run()
    finally:
        clear_alive()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
