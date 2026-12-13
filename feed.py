"""
Calistenia YouTube -> Discord forum feed (THE CREW).

Checks the YouTube RSS feed of each channel below and posts every new
video as a new thread in a Discord forum channel through a webhook.
The first time a channel is checked, its current videos are only
remembered (not posted), so the forum is not flooded.

Needs one secret: DISCORD_WEBHOOK_URL (webhook of the calistenia forum).
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

CHANNELS = {
    "UCsadXomBhBQQxA1IL9zauNA": "Les OUTSIDERZ",
    "UCqjwF8rxRsotnojGl4gM0Zw": "THENX",
    "UCLNUgoV7t47kRN8KpLHK5GQ": "Viktor Kamenov",
    "UCbipI7oQJsOUXXWRvGjkYmg": "Andry Strong",
    "UCpIoF2UfscJv4cNSyLjuA6w": "SaturnoMovement",
    "UCp8G-W6Y6yAopqrNwDWnGWg": "Juan Corrales",
}

STATE_FILE = "state.json"
KEEP_IDS = 50          # how many video ids to remember per channel
MAX_POSTS_PER_RUN = 5  # safety limit per channel per run

NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
}
UA = {"User-Agent": "Mozilla/5.0 (calistenia-feed; +https://github.com)"}


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
        f.write("\n")


def fetch_videos(channel_id):
    """Return a list of (video_id, title, link), newest first."""
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    last_error = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=20) as resp:
                root = ET.fromstring(resp.read())
            videos = []
            for entry in root.findall("atom:entry", NS):
                vid = entry.findtext("yt:videoId", namespaces=NS)
                title = entry.findtext("atom:title", namespaces=NS) or "Nuevo video"
                link_el = entry.find("atom:link", NS)
                link = link_el.get("href") if link_el is not None else f"https://www.youtube.com/watch?v={vid}"
                if vid:
                    videos.append((vid, title, link))
            return videos
        except (urllib.error.URLError, ET.ParseError, TimeoutError) as e:
            last_error = e
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"could not read feed: {last_error}")


def post_to_forum(webhook, channel_name, title, link):
    thread_name = f"{channel_name} | {title}"[:100]
    payload = {
        "thread_name": thread_name,
        "content": f"🎥 **{channel_name}** subió un video nuevo:\n{link}",
        "username": "Calistenia Feed",
        "allowed_mentions": {"parse": []},
    }
    for attempt in range(4):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            webhook + ("&" if "?" in webhook else "?") + "wait=true",
            data=data,
            headers={"Content-Type": "application/json", **UA},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20):
                return
        except urllib.error.HTTPError as e:
            body = e.read()
            if e.code == 429:  # rate limited: wait and retry
                retry = json.loads(body or b"{}").get("retry_after", 5)
                time.sleep(float(retry) + 1)
                continue
            if e.code == 400 and "thread_name" in payload:
                # Normal text channel (not a forum): post as a plain message
                payload.pop("thread_name")
                payload["content"] = f"🎥 **{channel_name}** subió un video nuevo: **{title}**\n{link}"
                continue
            raise RuntimeError(f"Discord said {e.code}: {body[:300]!r}")
    raise RuntimeError("Discord kept rate limiting")


def main():
    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook:
        sys.exit("Missing DISCORD_WEBHOOK_URL secret")

    state = load_state()
    errors = 0

    for channel_id, name in CHANNELS.items():
        try:
            videos = fetch_videos(channel_id)
        except RuntimeError as e:
            print(f"[{name}] skipped: {e}")
            errors += 1
            continue

        ids = [v[0] for v in videos]
        if channel_id not in state:
            state[channel_id] = ids[:KEEP_IDS]
            print(f"[{name}] first run: remembered {len(ids)} videos, nothing posted")
            continue

        seen = set(state[channel_id])
        new = [v for v in videos if v[0] not in seen][:MAX_POSTS_PER_RUN]
        for vid, title, link in reversed(new):  # oldest first
            try:
                post_to_forum(webhook, name, title, link)
                print(f"[{name}] posted: {title}")
                state[channel_id] = ([vid] + state[channel_id])[:KEEP_IDS]
                time.sleep(2)
            except RuntimeError as e:
                print(f"[{name}] could not post '{title}': {e}")
                errors += 1
        if not new:
            print(f"[{name}] nothing new")

    save_state(state)
    if errors == len(CHANNELS):
        sys.exit("Every channel failed")


if __name__ == "__main__":
    main()
