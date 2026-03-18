#!/usr/bin/env python3
"""
Superforest Reddit Monitor
Scans Reddit for conversations about Grow a Garden, Garden Horizons,
and cozy Roblox games — sends Discord alerts for engagement opportunities.

Setup:
  1. pip install feedparser requests
  2. Set DISCORD_WEBHOOK_URL env var (or paste below)
  3. Run: python reddit_monitor.py
  4. For continuous monitoring: use cron or systemd timer (every 15 min)

No Reddit API key needed — uses public RSS feeds.
"""

import feedparser
import requests
import json
import os
import time
import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path

# ─── CONFIG ───────────────────────────────────────────────────────────────────

DISCORD_WEBHOOK_URL = os.environ.get(
    "DISCORD_WEBHOOK_URL",
    "YOUR_WEBHOOK_URL_HERE"  # paste your Discord webhook URL
)

# How far back to look (seconds). 3600 = 1 hour, 86400 = 1 day
MAX_AGE_SECONDS = 86400

# File to track posts we've already sent
SEEN_POSTS_FILE = Path(__file__).parent / ".seen_reddit_posts.json"

# ─── SEARCH QUERIES ───────────────────────────────────────────────────────────
# Each query targets a different angle. Reddit RSS search supports basic queries.

SEARCHES = [
    # Direct competitor mentions
    {
        "query": "grow a garden roblox",
        "label": "GAG Mention",
        "subreddit": None,  # global search
    },
    {
        "query": "garden horizons roblox",
        "label": "Garden Horizons",
        "subreddit": None,
    },
    # Players looking for alternatives
    {
        "query": "games like grow a garden",
        "label": "Looking for Alternatives",
        "priority": True,
    },
    {
        "query": "roblox cozy games forest",
        "label": "Cozy Forest Games",
    },
    {
        "query": "roblox tree growing game",
        "label": "Tree Game Search",
        "priority": True,
    },
    {
        "query": "roblox garden game 2026",
        "label": "Garden Game Search",
    },
    # Frustration signals = high opportunity
    {
        "query": "grow a garden boring OR repetitive OR bored OR done",
        "label": "GAG Frustration",
        "priority": True,
    },
    {
        "query": "grow a garden what else OR alternative OR similar OR instead",
        "label": "GAG Seeking Alternative",
        "priority": True,
    },
    # Superforest direct mentions (track brand awareness)
    {
        "query": "superforest roblox",
        "label": "Superforest Mention",
        "priority": True,
    },
    # Broader cozy/MMO Roblox discovery
    {
        "query": "best roblox games 2026 cozy OR chill OR relaxing",
        "label": "Cozy Roblox Recs",
    },
    {
        "query": "roblox conservation OR reforestation game",
        "label": "Conservation Gaming",
        "priority": True,
    },
]

# ─── HIGH-VALUE KEYWORD SCORING ───────────────────────────────────────────────
# Posts containing these get flagged as higher priority

HIGH_VALUE_KEYWORDS = [
    "what should i play",
    "recommend",
    "suggestion",
    "alternative",
    "looking for",
    "similar to",
    "games like",
    "bored of",
    "getting boring",
    "anything else",
    "new game",
    "what's good",
    "underrated",
    "hidden gem",
    "conservation",
    "plant trees",
    "reforest",
    "cozy mmo",
]

NEGATIVE_KEYWORDS = [
    # Filter out low-value posts
    "hack", "exploit", "free robux", "script",
    "nsfw", "drama", "beef",
]

# ─── CORE LOGIC ───────────────────────────────────────────────────────────────

def load_seen_posts() -> set:
    if SEEN_POSTS_FILE.exists():
        try:
            data = json.loads(SEEN_POSTS_FILE.read_text())
            return set(data.get("seen", []))
        except Exception:
            return set()
    return set()


def save_seen_posts(seen: set):
    # Keep only last 2000 entries to prevent file bloat
    trimmed = list(seen)[-2000:]
    SEEN_POSTS_FILE.write_text(json.dumps({"seen": trimmed}))


def post_id(entry) -> str:
    """Generate a unique ID for a Reddit post."""
    raw = entry.get("id", entry.get("link", entry.get("title", "")))
    return hashlib.md5(raw.encode()).hexdigest()


def score_post(title: str, summary: str) -> tuple[int, list[str]]:
    """Score a post 0-10 based on engagement opportunity. Returns (score, matched_keywords)."""
    text = (title + " " + summary).lower()

    # Reject if negative keywords present
    for neg in NEGATIVE_KEYWORDS:
        if neg in text:
            return -1, []

    score = 0
    matched = []

    for kw in HIGH_VALUE_KEYWORDS:
        if kw in text:
            score += 2
            matched.append(kw)

    # Bonus for question marks (people asking = opportunity)
    if "?" in title:
        score += 1
        matched.append("question")

    # Bonus if it's in a relevant subreddit
    for sub in ["roblox", "robloxgamedev", "gaming", "indiegaming"]:
        if sub in text:
            score += 1
            break

    return min(score, 10), matched


def strip_html(text: str) -> str:
    """Remove HTML tags from RSS summary."""
    return re.sub(r"<[^>]+>", "", text).strip()


def fetch_reddit_rss(query: str, subreddit: str = None, sort: str = "new") -> list:
    """Fetch Reddit search results via RSS. No auth needed."""
    if subreddit:
        url = f"https://www.reddit.com/r/{subreddit}/search.rss?q={query}&sort={sort}&t=day&restrict_sr=on"
    else:
        url = f"https://www.reddit.com/search.rss?q={query}&sort={sort}&t=day"

    headers = {
        "User-Agent": "SuperforestMonitor/1.0 (Discord webhook bot)"
    }

    try:
        feed = feedparser.parse(url, request_headers=headers)
        return feed.entries
    except Exception as e:
        print(f"  [!] Error fetching '{query}': {e}")
        return []


def build_discord_embed(entry, search_config: dict, score: int, keywords: list) -> dict:
    """Build a Discord embed for a Reddit post."""

    title = entry.get("title", "No title")[:256]
    link = entry.get("link", "")
    author = entry.get("author", "unknown")
    summary = strip_html(entry.get("summary", ""))[:300]
    subreddit = ""

    # Try to extract subreddit from link
    sub_match = re.search(r"/r/(\w+)/", link)
    if sub_match:
        subreddit = f"r/{sub_match.group(1)}"

    is_priority = search_config.get("priority", False) or score >= 5
    label = search_config["label"]

    # Color: green for high priority, yellow for medium, gray for low
    if score >= 6:
        color = 0x2ECC71  # green
        priority_label = "HIGH"
    elif score >= 3 or is_priority:
        color = 0xF1C40F  # yellow
        priority_label = "MEDIUM"
    else:
        color = 0x95A5A6  # gray
        priority_label = "LOW"

    keyword_str = ", ".join(keywords) if keywords else "general match"

    embed = {
        "title": f"{'🔥' if score >= 5 else '🌱'} {title}",
        "url": link,
        "description": summary if summary else "*No preview available*",
        "color": color,
        "fields": [
            {"name": "Category", "value": label, "inline": True},
            {"name": "Priority", "value": priority_label, "inline": True},
            {"name": "Subreddit", "value": subreddit or "N/A", "inline": True},
            {"name": "Author", "value": f"u/{author}", "inline": True},
            {"name": "Score", "value": f"{score}/10", "inline": True},
            {"name": "Matched", "value": keyword_str, "inline": True},
        ],
        "footer": {"text": "Superforest Reddit Monitor"},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    return embed


def send_discord_alert(embeds: list):
    """Send up to 10 embeds per Discord webhook call."""
    if not embeds:
        return

    if DISCORD_WEBHOOK_URL == "YOUR_WEBHOOK_URL_HERE":
        print("  [!] No webhook URL set. Printing to console instead:\n")
        for e in embeds:
            print(f"  {e['title']}")
            print(f"  {e['url']}")
            print(f"  Score: {e['fields'][4]['value']} | {e['fields'][0]['value']}")
            print()
        return

    # Discord allows max 10 embeds per message
    for i in range(0, len(embeds), 10):
        batch = embeds[i : i + 10]
        payload = {
            "username": "Superforest Scout",
            "avatar_url": "https://superforest.com/favicon.ico",
            "content": f"**{len(batch)} new Reddit opportunity{'s' if len(batch) != 1 else ''}** 🌲",
            "embeds": batch,
        }

        try:
            resp = requests.post(
                DISCORD_WEBHOOK_URL,
                json=payload,
                headers={"Content-Type": "application/json"},
            )
            if resp.status_code == 429:
                retry_after = resp.json().get("retry_after", 5)
                print(f"  [!] Rate limited. Waiting {retry_after}s...")
                time.sleep(retry_after)
                requests.post(DISCORD_WEBHOOK_URL, json=payload)
            elif resp.status_code not in (200, 204):
                print(f"  [!] Discord returned {resp.status_code}: {resp.text[:200]}")
        except Exception as e:
            print(f"  [!] Failed to send webhook: {e}")

        time.sleep(1)  # respect rate limits


def run_scan():
    """Main scan loop."""
    print(f"[{datetime.now().strftime('%H:%M:%S')}] Starting Reddit scan...")

    seen = load_seen_posts()
    new_embeds = []
    total_checked = 0

    for search in SEARCHES:
        query = search["query"]
        label = search["label"]
        subreddit = search.get("subreddit")

        print(f"  Scanning: {label} ({query})")

        entries = fetch_reddit_rss(query, subreddit)
        time.sleep(2)  # be nice to Reddit

        for entry in entries:
            pid = post_id(entry)
            if pid in seen:
                continue

            total_checked += 1
            title = entry.get("title", "")
            summary = strip_html(entry.get("summary", ""))

            score, keywords = score_post(title, summary)

            if score < 0:
                seen.add(pid)
                continue

            # Only alert on score >= 2 (some relevance) or priority searches
            if score >= 2 or search.get("priority", False):
                embed = build_discord_embed(entry, search, score, keywords)
                new_embeds.append((score, embed))

            seen.add(pid)

    # Sort by score descending — highest opportunity first
    new_embeds.sort(key=lambda x: x[0], reverse=True)
    embeds_to_send = [e for _, e in new_embeds]

    if embeds_to_send:
        print(f"\n  Found {len(embeds_to_send)} new opportunities. Sending alerts...")
        send_discord_alert(embeds_to_send)
    else:
        print(f"\n  No new opportunities this scan. ({total_checked} posts checked)")

    save_seen_posts(seen)
    print(f"  Done.\n")


# ─── ENTRY POINT ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Superforest Reddit Monitor")
    parser.add_argument(
        "--loop",
        type=int,
        default=0,
        help="Run continuously with N minute interval (0 = run once)",
    )
    args = parser.parse_args()

    if args.loop > 0:
        print(f"Running every {args.loop} minutes. Ctrl+C to stop.\n")
        while True:
            try:
                run_scan()
                time.sleep(args.loop * 60)
            except KeyboardInterrupt:
                print("\nStopped.")
                break
    else:
        run_scan()
