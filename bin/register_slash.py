#!/usr/bin/env python3
"""Register the slash commands globally as user-installable commands.

PUT replaces the application's whole global command list, so both commands
are always sent together, with integration_types [0, 1] (guild install +
user install) and contexts [0, 1, 2] (guild, bot DM, private channel /
group DM). Global changes can take up to an hour to appear.

    python3 bin/register_slash.py            # dry: prints what it would PUT
    python3 bin/register_slash.py --apply    # actually register

Requires bot_id in the config (see config.example.json) and the bot token
file. Also prints the user-install URL.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import BOT_ID, COMMAND_NAME, VOICE_COMMAND_NAME
from discord_api import call

OPTION = [{"name": "text", "description": "聞きたいこと",
           "type": 3, "required": True}]  # STRING
COMMANDS = [
    {"name": COMMAND_NAME, "description": "Yotsugiに聞く",
     "options": OPTION, "integration_types": [0, 1], "contexts": [0, 1, 2]},
    {"name": VOICE_COMMAND_NAME, "description": "Yotsugiに聞く（音声で返信）",
     "options": OPTION, "integration_types": [0, 1], "contexts": [0, 1, 2]},
]


def main():
    if not BOT_ID:
        sys.exit("bot_id is not configured (see config.example.json)")
    path = f"/applications/{BOT_ID}/commands"
    if "--apply" not in sys.argv:
        print(f"would PUT {path} {json.dumps(COMMANDS, ensure_ascii=False)}")
        return
    status, out = call("PUT", path, COMMANDS)
    print(status, json.dumps(out, ensure_ascii=False)[:300])
    print("user install URL: https://discord.com/oauth2/authorize"
          f"?client_id={BOT_ID}&integration_type=1&scope=applications.commands")


if __name__ == "__main__":
    main()
