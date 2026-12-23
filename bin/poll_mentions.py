#!/usr/bin/env python3
"""Poll Discord REST for bot mentions / owner DMs. Prints JSON list of new items.

Optimized: guild/channel/role lists cached 10 min in state; independent calls
run in parallel; message fetches only for channels whose last_message_id moved.
The guild list itself is re-checked every 60s (one cheap call) so a newly
joined server is picked up within a minute instead of waiting out the cache.
"""
import json, os, sys, time
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from discord_api import call
from config import BOT_ID, OWNER_ID, OWNER_ONLY, STATE_DIR
STATE = os.path.join(STATE_DIR, "poll-state.json")
CACHE_TTL = 600
GUILD_CHECK_TTL = 60

def load():
    try:
        with open(STATE) as f: return json.load(f)
    except Exception:
        return {"last": {}, "dm_channel": None, "initialized": False}

def save(s):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f: json.dump(s, f)
    os.replace(tmp, STATE)

def refresh_cache(state):
    """Guilds, text channels, bot roles. Cached in state for CACHE_TTL."""
    if state.get("cache_at", 0) > time.time() - CACHE_TTL and state.get("guilds"):
        # Cache is fresh, but a server the bot just joined would stay invisible
        # until it expires. Compare guild ids once a minute; refresh on change.
        if state.get("guild_check_at", 0) > time.time() - GUILD_CHECK_TTL:
            return
        state["guild_check_at"] = time.time()
        st, guilds = call("GET", "/users/@me/guilds")
        if st != 200 or {g["id"] for g in guilds} == {g["id"] for g in state["guilds"]}:
            return
    else:
        st, guilds = call("GET", "/users/@me/guilds")
        if st != 200:
            return
        state["guild_check_at"] = time.time()
    def guild_info(g):
        with ThreadPoolExecutor(3) as ex:
            f_ch = ex.submit(call, "GET", f"/guilds/{g['id']}/channels")
            f_th = ex.submit(call, "GET", f"/guilds/{g['id']}/threads/active")
            f_me = ex.submit(call, "GET", f"/guilds/{g['id']}/members/{BOT_ID}")
            (_, chs), (_, th), (_, member) = f_ch.result(), f_th.result(), f_me.result()
        channels = [{"id": c["id"], "name": c.get("name", "")}
                    for c in (chs if isinstance(chs, list) else []) if c.get("type") in (0, 5)]
        threads = [{"id": c["id"], "name": c.get("name", "")}
                   for c in (th.get("threads", []) if isinstance(th, dict) else [])]
        roles = member.get("roles", []) if isinstance(member, dict) else []
        return {"id": g["id"], "name": g["name"], "channels": channels + threads, "roles": roles}
    with ThreadPoolExecutor(4) as ex:
        state["guilds"] = list(ex.map(guild_info, guilds))
    state["bot_roles"] = sorted({r for g in state["guilds"] for r in g["roles"]})
    state["cache_at"] = time.time()

def channel_activity(state):
    """One channels call per guild to learn last_message_id, in parallel with DM fetch."""
    jobs = {}
    with ThreadPoolExecutor(8) as ex:
        futs = {}
        for g in state.get("guilds", []):
            futs[ex.submit(call, "GET", f"/guilds/{g['id']}/channels")] = ("guild", g)
            futs[ex.submit(call, "GET", f"/guilds/{g['id']}/threads/active")] = ("threads", g)
        if state.get("dm_channel"):
            last = state["last"].get(state["dm_channel"])
            path = f"/channels/{state['dm_channel']}/messages?limit=100" + (f"&after={last}" if last else "")
            futs[ex.submit(call, "GET", path)] = ("dm", None)
        changed = []  # (channel_id, guild_name, channel_name)
        dm_msgs = []
        known = {c["id"]: (g["name"], c["name"]) for g in state.get("guilds", []) for c in g["channels"]}
        for fut, (kind, g) in futs.items():
            st, data = fut.result()
            if st != 200:
                continue
            if kind == "dm":
                dm_msgs = data if isinstance(data, list) else []
            else:
                rows = data if kind == "guild" else data.get("threads", [])
                for c in rows:
                    if kind == "guild" and c.get("type") not in (0, 5):
                        continue
                    last = state["last"].get(c["id"])
                    lm = c.get("last_message_id")
                    if lm and (not last or int(lm) > int(last)):
                        changed.append((c["id"], g["name"], c.get("name", "")))
                    if c["id"] not in known:
                        state["cache_at"] = 0  # new channel/thread: refresh cache next poll
        return changed, dm_msgs

def fetch_messages(cid, last):
    path = f"/channels/{cid}/messages?limit=100" + (f"&after={last}" if last else "")
    st, msgs = call("GET", path)
    return msgs if st == 200 and isinstance(msgs, list) else []

def collect(state, cid, gname, cname, is_dm, msgs, items):
    if not msgs:
        return
    msgs = sorted(msgs, key=lambda m: int(m["id"]))
    state["last"][cid] = msgs[-1]["id"]
    if not state.get("initialized"):
        return
    for m in msgs:
        author = m.get("author", {})
        if author.get("id") == BOT_ID or author.get("bot"):
            continue
        if OWNER_ONLY and author.get("id") != OWNER_ID:
            continue
        mentioned = any(u.get("id") == BOT_ID for u in m.get("mentions", [])) \
            or f"<@{BOT_ID}>" in m.get("content", "") or f"<@!{BOT_ID}>" in m.get("content", "") \
            or bool(set(m.get("mention_roles", [])) & set(state.get("bot_roles", [])))
        reply_to_bot = (m.get("referenced_message") or {}).get("author", {}).get("id") == BOT_ID
        if (is_dm and author.get("id") == OWNER_ID) or mentioned or reply_to_bot:
            if author.get("id") != OWNER_ID:
                # Token-abuse guard: per-author cooldown + global hourly cap for non-owners.
                now = time.time()
                rate = state.setdefault("rate", {})
                wakes = [t for t in rate.get("nonowner_wakes", []) if t > now - 3600]
                if now - rate.get(author.get("id"), 0) < 60 or len(wakes) >= 20:
                    rate["nonowner_wakes"] = wakes
                    continue
                rate[author.get("id")] = now
                wakes.append(now)
                rate["nonowner_wakes"] = wakes
            items.append({
                "channel_id": cid, "guild": gname, "channel": cname, "is_dm": is_dm,
                "message_id": m["id"], "author_id": author.get("id"),
                "author": author.get("global_name") or author.get("username"),
                "is_owner": author.get("id") == OWNER_ID,
                "content": m.get("content", "")[:1500],
                "attachments": [a.get("url") for a in m.get("attachments", [])][:5],
            })

def main():
    state = load()
    if not state.get("dm_channel"):
        st, dm = call("POST", "/users/@me/channels", {"recipient_id": OWNER_ID})
        if st in (200, 201):
            state["dm_channel"] = dm["id"]
    refresh_cache(state)
    changed, dm_msgs = channel_activity(state)
    items = []
    collect(state, state.get("dm_channel"), "DM", "owner-dm", True, dm_msgs, items)
    if changed:
        with ThreadPoolExecutor(8) as ex:
            results = list(ex.map(lambda c: fetch_messages(c[0], state["last"].get(c[0])), changed))
        for (cid, gname, cname), msgs in zip(changed, results):
            collect(state, cid, gname, cname, False, msgs, items)
    state["initialized"] = True
    if items and os.environ.get("YOTSUGI_BRIDGE_DRY_RUN") != "1" and os.environ.get("HATCH_HOOK_DRY_RUN") != "1":
        # Typing indicator (REST, lasts ~10s) so people see a reply is coming.
        chans = {i["channel_id"] for i in items}
        with ThreadPoolExecutor(8) as ex:
            list(ex.map(lambda c: call("POST", f"/channels/{c}/typing"), chans))
    if os.environ.get("YOTSUGI_BRIDGE_DRY_RUN") != "1" and os.environ.get("HATCH_HOOK_DRY_RUN") != "1":
        save(state)
    print(json.dumps(items, ensure_ascii=False))

if __name__ == "__main__":
    main()
