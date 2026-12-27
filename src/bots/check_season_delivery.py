"""Read-only delivery check. Independent of the publishers and their saved state."""
from html.parser import HTMLParser
import os
import re
import time

import requests

from constants.channels import (
    BS_DISCORD_CHANNEL_ID_GAUGES, BS_DISCORD_CHANNEL_ID_SEASONS, BS_TELE_CHAT_ID_SEASONS,
)
from data_access import season_chain


class TelegramPosts(HTMLParser):
    """Only read message bodies, excluding the channel description and link previews."""
    def __init__(self):
        super().__init__()
        self.posts = []
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "div":
            if self.depth:
                self.depth += 1
            elif "tgme_widget_message_text" in attrs.get("class", "").split():
                self.depth = 1
                self.posts.append([])
        elif self.depth and tag == "a":
            self.posts[-1].append(attrs.get("href", ""))
        elif self.depth and tag == "br":
            self.posts[-1].append("\n")

    def handle_endtag(self, tag):
        if self.depth and tag == "div":
            self.depth -= 1

    def handle_data(self, data):
        if self.depth:
            self.posts[-1].append(data)


class DuplicateSeasonHeader(ValueError):
    """Multiple reports started for the confirmed Sunrise."""


def telegram_delivered(number, tx):
    url = "https://t.me/s/" + BS_TELE_CHAT_ID_SEASONS.lstrip("@")
    response = requests.get(url, timeout=12)
    response.raise_for_status()
    parser = TelegramPosts()
    parser.feed(response.content.decode("utf-8"))
    if not parser.posts:
        raise ValueError("No readable posts")
    # The publisher starts the first post with a shorter heading if market data fails.
    header = re.compile(r"^(?:[🌅⏱]\ufe0f?\s*)?Season\s+(\d+)(?:\s+has started!|\s*$)")
    footer = f"https://basescan.org/tx/{tx}"
    seen = in_report = has_group = delivered = False
    for post in parser.posts:
        text = "".join(post).strip()
        match = header.match(text.partition("\n")[0])
        if match:
            in_report = int(match.group(1)) == number
            if in_report and seen:
                raise DuplicateSeasonHeader()
            seen = seen or in_report
        if not in_report:
            continue

        # The current renderer always sends Group Convert or its unavailable
        # fallback before the link pair. Older reports have only a BaseScan link.
        has_group = has_group or "Group Convert" in text.partition(footer)[0]
        if footer in post:
            delivered = has_group or "https://pinto.money/explorer/auto-convert" not in post
            # Keep scanning for duplicates, including retries after a full report.
            in_report = False
    return delivered


def discord_delivered(token, channel, number, tx):
    response = requests.get(
        f"https://discord.com/api/v10/channels/{channel}/messages?limit=10",
        headers={"Authorization": f"Bot {token}"}, timeout=12, allow_redirects=False,
    )
    response.raise_for_status()
    messages = response.json()
    if not isinstance(messages, list):
        raise ValueError("Invalid Discord response")
    bot_posts = [row["content"] for row in messages if row["author"].get("bot")]
    if bot_posts and not any(bot_posts):
        raise ValueError("Message contents unavailable")
    if channel == BS_DISCORD_CHANNEL_ID_GAUGES:
        return any(f"Season {number}\n\n**Seed Gauge**" in body for body in bot_posts)
    return any(f"Season {number} has started!" in body and tx in body for body in bot_posts)


def confirmed_sunrise():
    for endpoint in season_chain.providers():
        try:
            number, block, stamp, _ = season_chain.current(endpoint)
            tx, _ = season_chain.receipt(endpoint, number, block)
            return number, tx, stamp
        except Exception:
            continue
    raise RuntimeError("No fresh confirmed Base Sunrise. Delivery is unverified.")


def check():
    number, tx, stamp = confirmed_sunrise()
    print(f"Checking Season {number} against https://basescan.org/tx/{tx}")
    checks = {"Telegram Seasons": lambda: telegram_delivered(number, tx)}
    token = os.getenv("DISCORD_SEASON_READER_TOKEN")
    if token:
        checks["Discord Seasons"] = lambda: discord_delivered(
            token, BS_DISCORD_CHANNEL_ID_SEASONS, number, tx
        )
        checks["Discord Gauges"] = lambda: discord_delivered(
            token, BS_DISCORD_CHANNEL_ID_GAUGES, number, tx
        )
    else:
        print("::warning::Discord Seasons and Gauges unchecked. No reader configured.")

    failures = []
    for name, read in checks.items():
        try:
            delivered = read()
        except DuplicateSeasonHeader:
            failures.append(f"{name} duplicate Season headers")
            continue
        except Exception as error:
            # Never print response bodies, authorization headers, or provider URLs.
            failures.append(f"{name} unreadable ({type(error).__name__})")
            continue
        if delivered:
            print(f"{name} confirmed Season {number}")
        elif time.time() - stamp < 15 * 60:
            print(f"::warning::{name} pending within 15 minutes of Sunrise")
        else:
            failures.append(f"{name} missing or incomplete")
    if failures:
        raise RuntimeError(f"Season {number} — " + ", ".join(failures))


if __name__ == "__main__":
    try:
        check()
    except RuntimeError as error:
        raise SystemExit(str(error))
