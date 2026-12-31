#!/usr/bin/env python3
"""Derive everything else from the day's generated daily file.

The daily skill writes one file:
  02_Areas/World-Intelligence/_Briefings/Daily/YYYY-MM-DD.md

This script copies from it, so the same text is never generated twice:
  1. the "## YYYY-MM-DD ..." section into 00_Inbox/WORLD-INTEL-LIVE.md
     (appended, or replaced if that day is already there)
  2. the `Last Digest:` line at the top of the live file
  3. the day's links into _run/used-links.json, which used_links.py explains

It is safe to run more than once. [MANUAL] items in the live file are kept.

Usage: python3 .claude/scripts/publish_daily.py --date YYYY-MM-DD
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from used_links import stage

AREA = Path("02_Areas/World-Intelligence")
DAILY_DIR = AREA / "_Briefings/Daily"
LIVE = Path("00_Inbox/WORLD-INTEL-LIVE.md")
TEMPLATE = AREA / "_Templates/live-file-template.md"

FOOTER = re.compile(r"^\*.*\bitems across\b.*$", re.M)
NEXT_DIGEST = re.compile(r"^## (?:\d{4}-\d{2}-\d{2}\b|\[Date\])", re.M)


def split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Return (fields, body). Fields are the flat `key: value` lines."""
    match = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
    if not match:
        return {}, text
    fields = {}
    for line in match.group(1).splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            fields[key.strip()] = value.split(" #")[0].strip().strip("\"'")
    return fields, match.group(2)


def find_digest(text: str, label: str) -> tuple[int, int] | None:
    """Span of the digest headed `## label`, up to the next digest heading."""
    start = re.search(rf"^## {re.escape(label)}(?![\w-])", text, re.M)
    if not start:
        return None
    following = NEXT_DIGEST.search(text, start.end())
    return start.start(), following.start() if following else len(text)


def manual_items(section: str) -> list[str]:
    """The user's own paragraphs inside an old section: anything after the
    footer, plus anything tagged [MANUAL]."""
    footer = None
    for footer in FOOTER.finditer(section):
        pass
    generated = section[: footer.end()] if footer else section
    after = section[footer.end():] if footer else ""
    kept = [p for p in re.split(r"\n\s*\n", generated) if "[MANUAL]" in p]
    kept += re.split(r"\n\s*\n", after)
    return [p.strip() for p in kept if p.strip(" \n-")]


def update_live(live: str, section: str, day: str) -> str:
    # The weekly reset leaves the template's "[Date]" example in place.
    example = find_digest(live, "[Date]")
    if example:
        kept = manual_items(live[slice(*example)])
        live = "\n\n".join([live[: example[0]].rstrip(), *kept, live[example[1]:]])

    old = find_digest(live, day)
    if old:
        kept = [p for p in manual_items(live[slice(*old)]) if p not in section]
        live = "\n\n".join([live[: old[0]].rstrip(), section, *kept, live[old[1]:]])
    else:
        live = f"{live.rstrip()}\n\n{section}\n"

    if re.search(r"^Last Digest:.*$", live, re.M):
        live = re.sub(r"^Last Digest:.*$", f"Last Digest: {day}", live, count=1, flags=re.M)
    else:
        live = f"Last Digest: {day}\n\n{live}"
    return live.rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--date", required=True, help="YYYY-MM-DD, New York date")
    day = parser.parse_args().date

    source = DAILY_DIR / f"{day}.md"
    if not source.exists():
        print(f"ERROR: {source} does not exist", file=sys.stderr)
        return 1
    _, body = split_frontmatter(source.read_text())
    span = find_digest(body, day)
    if not span:
        print(f'ERROR: {source} has no "## {day}" section', file=sys.stderr)
        return 1
    section = body[span[0]:].strip()

    live = LIVE.read_text() if LIVE.exists() else TEMPLATE.read_text()
    LIVE.write_text(update_live(live, section, day))
    print(f"updated {LIVE} from {source}")
    print(stage(day, section))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
