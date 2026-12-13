"""
Calistenia YouTube -> Discord feed (THE CREW, #calisthenics).

Every run reads the Videos and Shorts pages of each channel below and
posts every new upload to Discord through a webhook. The first time a
channel is checked its current uploads are only remembered (not posted),
so the channel is not flooded.

YouTube's RSS feeds kept answering 503, so this reads the channel pages
instead (the same data the YouTube website shows).

Needs one secret: DISCORD_WEBHOOK_URL.
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

sys.stdout.reconfigure(line_buffering=True)

CHANNELS = {
    "UCjP9r9CVuIQSD0rViBDIcgw": "Valentin OTZ",
    "UCqjwF8rxRsotnojGl4gM0Zw": "THENX",
    "UCLNUgoV7t47kRN8KpLHK5GQ": "Viktor Kamenov",
    "UCbipI7oQJsOUXXWRvGjkYmg": "Andry Strong",
    "UCpIoF2UfscJv4cNSyLjuA6w": "SaturnoMovement",
    "UCp8G-W6Y6yAopqrNwDWnGWg": "Juan Corrales",
}

STATE_FILE = "state.json"
KEEP_IDS = 300         # remembered ids per channel (must exceed what a page shows)
MAX_POSTS_PER_RUN = 5  # safety limit per channel per run

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Cookie": "CONSENT=YES+cb; SOCS=CAI",
}
INITIAL_DATA = re.compile(r"var ytInitialData = (\{.*?\});</script>", re.S)


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
        f.write("\n")


def get(url):
    last_error = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read().decode("utf-8", "replace")
        except (urllib.error.URLError, TimeoutError) as e:
            last_error = e
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"could not open {url}: {last_error}")


def walk(node, found):
    """Collect (video_id, title, link) from YouTube page data."""
    if isinstance(node, list):
        for item in node:
            walk(item, found)
        return
    if not isinstance(node, dict):
        return
    for key, value in node.items():
        if key == "lockupViewModel" and isinstance(value, dict):
            vid = value.get("contentId")
            title = (
                value.get("metadata", {})
                .get("lockupMetadataViewModel", {})
                .get("title", {})
                .get("content")
            )
            if vid and len(vid) == 11 and value.get("contentType", "").endswith("VIDEO"):
                found.append((vid, title or "Nuevo video", f"https://www.youtube.com/watch?v={vid}"))
        elif key == "shortsLockupViewModel" and isinstance(value, dict):
            match = re.search(r"\"videoId\":\s*\"([\w-]{11})\"", json.dumps(value.get("onTap", {})))
            title = value.get("overlayMetadata", {}).get("primaryText", {}).get("content")
            if match:
                vid = match.group(1)
                found.append((vid, title or "Nuevo short", f"https://www.youtube.com/shorts/{vid}"))
        else:
            walk(value, found)


def fetch_uploads(channel_id):
    """Return uploads from the Videos and Shorts tabs, newest first per tab."""
    uploads, errors = [], []
    for tab in ("videos", "shorts"):
        try:
            html = get(f"https://www.youtube.com/channel/{channel_id}/{tab}")
            match = INITIAL_DATA.search(html)
            if not match:
                raise RuntimeError("page had no video data (maybe a consent page)")
            found = []
            walk(json.loads(match.group(1)), found)
            uploads.extend(found)
        except (RuntimeError, ValueError) as e:
            errors.append(f"{tab}: {e}")
    if not uploads:
        raise RuntimeError("; ".join(errors) or "no uploads found")
    seen, unique = set(), []
    for item in uploads:
        if item[0] not in seen:
            seen.add(item[0])
            unique.append(item)
    return unique


def post(webhook, channel_name, title, link):
    payload = {
        "thread_name": f"{channel_name} | {title}"[:100],
        "content": f"🎥 **{channel_name}** subió un video nuevo:\n{link}",
        "username": "Calistenia Feed",
        "allowed_mentions": {"parse": []},
    }
    for attempt in range(4):
        req = urllib.request.Request(
            webhook + ("&" if "?" in webhook else "?") + "wait=true",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "calistenia-feed"},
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
    failed = 0

    for channel_id, name in CHANNELS.items():
        try:
            uploads = fetch_uploads(channel_id)
        except RuntimeError as e:
            print(f"[{name}] skipped: {e}")
            failed += 1
            continue

        if channel_id not in state:
            state[channel_id] = [u[0] for u in uploads][:KEEP_IDS]
            print(f"[{name}] first run: remembered {len(uploads)} uploads, nothing posted")
            continue

        seen = set(state[channel_id])
        all_new = [u for u in uploads if u[0] not in seen]
        posted = []
        for vid, title, link in reversed(all_new[:MAX_POSTS_PER_RUN]):  # oldest first
            try:
                post(webhook, name, title, link)
                print(f"[{name}] posted: {title}")
                posted.append(vid)
                time.sleep(2)
            except RuntimeError as e:
                print(f"[{name}] could not post '{title}': {e}")
        if not all_new:
            print(f"[{name}] nothing new")

        # New uploads that were not posted stay unknown, so the next run retries them.
        pending = {u[0] for u in all_new} - set(posted)
        remembered = list(reversed(posted)) + state[channel_id]
        known = set(remembered)
        for vid, _, _ in uploads:
            if vid not in known and vid not in pending:
                remembered.append(vid)
                known.add(vid)
        state[channel_id] = remembered[:KEEP_IDS]

    save_state(state)
    if failed == len(CHANNELS):
        sys.exit("Every channel failed")


if __name__ == "__main__":
    main()
