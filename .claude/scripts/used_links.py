#!/usr/bin/env python3
"""Remember which links earlier briefs used, so the same item is not run twice.

The record is one committed file, 02_Areas/World-Intelligence/_State/used-links.json.
A daily run never edits it directly:
  1. rss_ingest.py reads it and leaves out items other days already used.
  2. publish_daily.py stages the new version in _run/used-links.json.
  3. The workflow runs `save` once the brief has passed its checks, and commits
     the record and the brief together. A failed run therefore changes nothing.

Usage: python3 .claude/scripts/used_links.py save --date YYYY-MM-DD
       python3 .claude/scripts/used_links.py report [--days 14]   items per source
       python3 .claude/scripts/used_links.py seed [--days 7]      fill it from past briefs
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit
from zoneinfo import ZoneInfo

AREA = Path("02_Areas/World-Intelligence")
STATE = AREA / "_State/used-links.json"
STAGED = Path("_run/used-links.json")
INGEST = Path("_run/ingest.json")      # what rss_ingest.py offered this run
REVIEWED = Path("_run/reviewed.txt")   # links the daily skill read but did not publish

KEEP_DAYS = 35  # the Brand stack step looks back 30 days, the longest of any step

# Sources whose items count as done once they are read, published or not.
REVIEW_SOURCES = ("Show HN", "TLDR AI", "Anthropic News")

TRACKING = {"fbclid", "gclid", "igshid", "mc_cid", "mc_eid", "traffic_source", "cmpid"}
TRACKING_BY_HOST = {"wsj.com": {"mod"}, "bbc.com": {"at_medium", "at_campaign"}, "bbc.co.uk": {"at_medium", "at_campaign"}}

MD_LINK = re.compile(r"\]\((https?://(?:[^()\s]|\([^()\s]*\))+)\)")
FR_NUMBER = re.compile(r"(?<!\d)((?:[A-Z]\d-)?\d{4}-\d{4,6})(?!\d)")


def today() -> str:
    return datetime.now(ZoneInfo("America/New_York")).date().isoformat()


def normalize(url: str) -> str:
    """One spelling per page: no scheme, www, fragment, trailing slash or tracking."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").removeprefix("www.")
    drop = set(TRACKING)
    for domain, names in TRACKING_BY_HOST.items():
        if host == domain or host.endswith("." + domain):
            drop |= names
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in drop and not key.lower().startswith(("utm_", "syn-"))
    ]
    return host + parts.path.rstrip("/") + ("?" + urlencode(sorted(query)) if query else "")


def keys(url: str) -> list[str]:
    """Every id a link can be recognised by: its normalized URL and, for the
    Federal Register, its document number."""
    if not url:
        return []
    found = [normalize(url)]
    if found[0].startswith("federalregister.gov/"):
        found += [f"FR {number}" for number in FR_NUMBER.findall(urlsplit(url).path)]
    return found


def load(path: Path = STATE) -> list[dict]:
    """Records are {"date", "source", "how", "keys"}, plus "section" if published."""
    if not path.exists():
        return []
    return json.loads(path.read_text())["links"]


def dump(path: Path, records: list[dict], day: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ",\n".join("  " + json.dumps(r, ensure_ascii=False) for r in records)
    path.write_text(f'{{"updated": "{day}", "links": [\n{lines}\n]}}\n')


def used_on_other_days(day: str) -> set[str]:
    """What to leave out today. Today's own links stay available to a forced rerun."""
    return {key for record in load() if record["date"] != day for key in record["keys"]}


def digest_links(section: str) -> list[dict]:
    """Every link in a digest, with the heading it is under and its named source."""
    links, heading = [], ""
    for line in section.splitlines():
        if line.startswith("### "):
            heading = line[4:].strip()
        named = re.search(r"\)\*\* — \*(.+?)\*", line)
        for position, url in enumerate(MD_LINK.findall(line)):
            source = named.group(1) if named and position == 0 else ""
            links.append({"url": url, "section": heading, "source": source})
    return links


def add(records: list[dict], new: dict) -> None:
    """Add a record unless one of its keys is already there."""
    if new["keys"] and not any(set(new["keys"]) & set(r["keys"]) for r in records):
        records.append(new)


def stage(day: str, section: str) -> str:
    """Write the next version of the record to _run/. Returns a one-line summary."""
    offered = {}
    if INGEST.exists():
        ingest = json.loads(INGEST.read_text())
        if ingest["date"] == day:
            offered = {key: item for item in ingest["items"] for key in item["keys"]}

    oldest = (date.fromisoformat(day) - timedelta(days=KEEP_DAYS)).isoformat()
    records = [r for r in load() if oldest <= r["date"] and r["date"] != day]
    before = len(records)
    for link in digest_links(section):
        ids = keys(link["url"])
        item = next((offered[key] for key in ids if key in offered), None)
        add(records, {
            "date": day,
            "source": item["source"] if item else "Web",
            "how": "published",
            "section": link["section"],
            "keys": sorted({*ids, *(item["keys"] if item else [])}),
        })
    published = len(records) - before

    # Only links rss_ingest.py offered today count, so nothing else can get in.
    lines = [line.strip() for line in REVIEWED.read_text().splitlines()] if REVIEWED.exists() else []
    all_show_hn = "Show HN: all" in lines
    wanted = {key for line in lines if line.startswith("http") for key in keys(line)}
    for item in {id(i): i for i in offered.values()}.values():
        if item["source"] not in REVIEW_SOURCES:
            continue
        if wanted & set(item["keys"]) or (all_show_hn and item["source"] == "Show HN"):
            add(records, {"date": day, "source": item["source"], "how": "reviewed", "keys": item["keys"]})

    dump(STAGED, records, day)
    return f"staged {published} published and {len(records) - before - published} reviewed links in {STAGED}"


def save(day: str) -> int:
    if not STAGED.exists() or json.loads(STAGED.read_text())["updated"] != day:
        print(f"ERROR: {STAGED} was not staged for {day}; run publish_daily.py", file=sys.stderr)
        return 1
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(STAGED.read_text())
    print(f"saved {STATE}")
    return 0


def seed(day: str, days: int) -> int:
    """Add the links of the past week's briefs. Safe to repeat."""
    oldest = (date.fromisoformat(day) - timedelta(days=days)).isoformat()
    texts = [p.read_text() for p in sorted((AREA / "_Briefings/Daily").glob("*.md"))]
    texts += [Path("00_Inbox/WORLD-INTEL-LIVE.md").read_text()]
    texts += [p.read_text() for p in sorted((AREA / "_Archive").glob("LIVE-*.md")) if p.stem[5:] >= oldest]
    records = load()
    before = len(records)
    for text in texts:
        for match in re.finditer(r"^## (\d{4}-\d{2}-\d{2})\b.*?(?=^## |\Z)", text, re.M | re.S):
            if match.group(1) < oldest:
                continue
            for link in digest_links(match.group(0)):
                add(records, {
                    "date": match.group(1),
                    "source": link["source"] or "Web",
                    "how": "published",
                    "section": link["section"],
                    "keys": keys(link["url"]),
                })
    records.sort(key=lambda r: r["date"])
    dump(STATE, records, day)
    print(f"added {len(records) - before} links to {STATE}")
    return 0


def report(day: str, days: int) -> int:
    """Published items per source, feeds with none included."""
    from rss_ingest import FEEDS, load_feeds

    oldest = (date.fromisoformat(day) - timedelta(days=days - 1)).isoformat()
    recent = [r for r in load() if r["date"] >= oldest and r["how"] == "published"]
    counts = Counter(r["source"] for r in recent)
    feeds = [feed.name for feed in load_feeds(FEEDS)]
    print(f"Published links per source, {oldest} to {day}")
    for name in sorted(set(feeds) | set(counts), key=lambda n: (-counts[n], n)):
        sections = Counter(r["section"] for r in recent if r["source"] == name)
        detail = ", ".join(f"{section} {n}" for section, n in sections.most_common(4))
        print(f"{counts[name]:>4}  {name}{' (' + detail + ')' if detail else ''}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=["save", "report", "seed"])
    parser.add_argument("--date", default=today())
    parser.add_argument("--days", type=int)
    args = parser.parse_args()
    if args.action == "save":
        return save(args.date)
    if args.action == "seed":
        return seed(args.date, args.days or 7)
    return report(args.date, args.days or 14)


if __name__ == "__main__":
    raise SystemExit(main())
