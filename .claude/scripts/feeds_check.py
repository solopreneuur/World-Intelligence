#!/usr/bin/env python3
"""Fetch every feed live and report on it, for the pull request check.

Uses the daily run's own fetching code. A feed is judged on everything it holds, not
on what is recent, because good feeds can be quiet for weeks. It fails if any feed
cannot be fetched or has no dated entries after one retry. Show HN may pass on its
fallback, and a feed in KNOWN_BLOCKED only gives a warning. Writes a Markdown table,
and changes nothing.

Usage: python3 .claude/scripts/feeds_check.py [--summary FILE]
"""
import argparse
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import feedparser

from rss_ingest import (
    FEEDS, SHOW_HN, clean, download, entry_date, load_feeds, read_anthropic, read_show_hn_fallback, with_retry,
)
from used_links import normalize

# Sites that turn away GitHub's servers. The daily run cannot read them either.
KNOWN_BLOCKED = {
    "Business of Fashion": "its site asks visitors from GitHub's servers to prove they are human (seen Dec 31, 2026)",
}

# Pages the daily skill opens itself. Reported only: a failure there never stops a run.
PAGES = {
    "TikTok for Business page": "https://ads.tiktok.com/business/en/blog",
    "Klaviyo What's New page": "https://www.klaviyo.com/whats-new",
}


def check_page(url):
    text = clean(download(url)[2].decode("utf-8", "replace"), 10**6)
    dates = re.findall(r"\b(?:[A-Z][a-z]{2,8}\.? \d{1,2}, \d{4}|\d{4}-\d{2}-\d{2})\b", text)
    return f"{len(text):,} characters, {len(dates)} dates, first {dates[0] if dates else 'none'}"


def check_feed(feed):
    def fetch():
        status, content_type, body = download(feed.url)
        entries = feedparser.parse(body, response_headers={"content-type": content_type}).entries
        dates = [d for d in map(entry_date, entries) if d]
        if not dates:
            raise ValueError(f"HTTP {status}, {len(entries)} entries, none dated")
        # Whatever is still after the ? once tracking is removed, to spot new trackers.
        query = normalize(next((e.link for e in entries if e.get("link")), "")).partition("?")[2]
        return status, len(entries), len(dates), max(dates), query

    return with_retry(fetch)


def check_tldr(feeds):
    """The newest issue must open and hold real text, since its feed has none."""
    def fetch():
        feed = next(f for f in feeds if f.name == "TLDR AI")
        entries = [e for e in feedparser.parse(download(feed.url)[2]).entries if entry_date(e)]
        link = max(entries, key=entry_date).link
        length = len(clean(download(link)[2].decode("utf-8", "replace"), 10**6))
        if length < 2000:
            raise ValueError(f"{link} holds only {length} characters")
        return f"{link} holds {length:,} characters"

    return with_retry(fetch)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--summary", help="also append the report to this file")
    args = parser.parse_args()

    feeds = load_feeds(FEEDS)
    since = datetime.now(timezone.utc) - timedelta(hours=72)
    with ThreadPoolExecutor(8) as pool:
        fallback = pool.submit(with_retry, lambda: len(read_show_hn_fallback(since)) or 1 / 0)
        tldr = pool.submit(check_tldr, feeds)
        anthropic = pool.submit(with_retry, read_anthropic)
        pages = {name: pool.submit(with_retry, lambda url=url: check_page(url)) for name, url in PAGES.items()}
        results = list(pool.map(check_feed, feeds))

    failures, warnings = [], []
    lines = ["| Feed | Group | HTTP | Entries | Dated | Newest | URL |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for feed, (found, error) in zip(feeds, results):
        if found:
            status, entries, dated, newest, query = found
            cells = [status, entries, dated, f"{newest:%Y-%m-%d}"]
            if query:
                warnings.append(f"{feed.name} links keep these parameters: `{query}`")
        else:
            cells = ["FAILED", "", "", ""]
            on_fallback = feed.name == SHOW_HN and not fallback.result()[1]
            known = KNOWN_BLOCKED.get(feed.name)
            (warnings if on_fallback or known else failures).append(
                f"{feed.name}: {error}{f'. Known: {known}' if known else ''}")
        lines.append("| " + " | ".join(map(str, [feed.name, feed.group, *cells, f"`{feed.url}`"])) + " |")

    checks = []
    for name, (found, error) in [
        ("Show HN fallback", (fallback.result()[0] and f"{fallback.result()[0]} posts in 72 hours", fallback.result()[1])),
        ("Newest TLDR AI issue", tldr.result()),
        ("Anthropic News", (anthropic.result()[0] and
                            f"{len(anthropic.result()[0])} dated articles, newest {max(a[0] for a in anthropic.result()[0])}",
                            anthropic.result()[1])),
    ]:
        checks.append(f"- {name}: {found if found else 'FAILED, ' + error}")
        if not found:
            failures.append(f"{name}: {error}")

    for name, page in pages.items():
        found, error = page.result()
        checks.append(f"- {name}: {found or 'did not load, ' + error}")

    working = sum(1 for found, _ in results if found)
    report = "\n".join([
        f"# Feed check: {working} of {len(feeds)} feeds working", "",
        *[f"- **Failed:** {f}" for f in failures], *[f"- **Warning:** {w}" for w in warnings], *checks, "", *lines, "",
    ])
    print(report)
    if args.summary:
        with open(args.summary, "a") as file:
            file.write(report)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
