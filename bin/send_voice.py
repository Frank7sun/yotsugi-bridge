#!/usr/bin/env python3
"""Send a Discord voice message (ogg/opus) via REST multipart upload.

Usage: send_voice.py <channel_id> <audio_file> [reply_to_message_id]
Audio is converted to ogg/opus with ffmpeg if needed.
"""
import base64, json, math, struct, subprocess, sys, tempfile, urllib.request, urllib.error, uuid, wave, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bot_auth import authorize, opener, read_json

def to_ogg(src):
    if src.endswith(".ogg"):
        return src, None
    tmp = tempfile.NamedTemporaryFile(suffix=".ogg", delete=False)
    tmp.close()
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-c:a", "libopus", "-b:a", "32k", tmp.name], check=True)
    return tmp.name, tmp.name

def duration_and_waveform(src):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", src])
    dur = float(out.decode().strip())
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", src, "-ac", "1", "-ar", "8000", "-f", "s16le", "-"])
    n = len(raw) // 2
    samples = struct.unpack("<%dh" % n, raw[: n * 2])
    points = 64
    chunk = max(1, n // points)
    amps = []
    for i in range(points):
        seg = samples[i * chunk:(i + 1) * chunk]
        peak = max((abs(s) for s in seg), default=0)
        amps.append(min(255, int(peak / 32768 * 255)))
    return dur, base64.b64encode(bytes(amps)).decode()

def main():
    channel_id, audio = sys.argv[1], sys.argv[2]
    reply_to = sys.argv[3] if len(sys.argv) > 3 else None
    ogg, tmp = to_ogg(audio)
    dur, waveform = duration_and_waveform(ogg)
    payload = {
        "flags": 8192,
        "attachments": [{
            "id": "0",
            "filename": "voice-message.ogg",
            "duration_secs": dur,
            "waveform": waveform,
        }],
    }
    if reply_to:
        payload["message_reference"] = {"message_id": reply_to}
    boundary = "----yotsugi-bridge" + uuid.uuid4().hex
    with open(ogg, "rb") as f:
        file_bytes = f.read()
    body = b""
    body += ("--%s\r\nContent-Disposition: form-data; name=\"payload_json\"\r\nContent-Type: application/json\r\n\r\n" % boundary).encode()
    body += json.dumps(payload).encode() + b"\r\n"
    body += ("--%s\r\nContent-Disposition: form-data; name=\"files[0]\"; filename=\"voice-message.ogg\"\r\nContent-Type: audio/ogg\r\n\r\n" % boundary).encode()
    body += file_bytes + b"\r\n"
    body += ("--%s--\r\n" % boundary).encode()
    url = "https://discord.com/api/v10/channels/%s/messages" % channel_id
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("User-Agent", "DiscordBot (yotsugi-bridge, 1.0)")
    req.add_header("Content-Type", "multipart/form-data; boundary=%s" % boundary)
    authorize(req)
    try:
        with opener().open(req, timeout=60) as r:
            print(r.status)
            print(json.dumps(read_json(r), ensure_ascii=False)[:2000])
    except urllib.error.HTTPError as e:
        print(e.code)
        print(e.read().decode(errors="replace")[:1000])
    finally:
        if tmp:
            os.unlink(tmp)

if __name__ == "__main__":
    main()
