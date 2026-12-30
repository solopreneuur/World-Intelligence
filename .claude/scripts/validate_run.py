#!/usr/bin/env python3
"""Check a run's output before it is committed. Exits 1 and lists every problem.

The checks are structural only (files, dates, sections). They do not judge the
writing, so a dull digest passes and a missing one does not.

Usage: python3 .claude/scripts/validate_run.py daily  [--date YYYY-MM-DD]
       python3 .claude/scripts/validate_run.py weekly [--date YYYY-MM-DD]
The date defaults to today in New York.
"""
from __future__ import annotations

import argparse
import re
import subprocess
from datetime import date, datetime
from zoneinfo import ZoneInfo

from publish_daily import AREA, DAILY_DIR, FOOTER, LIVE, find_digest, split_frontmatter

FORMAT_VERSION = "1"
WEEKLY_SECTIONS = [
    "Awaiting your approval",
    "System notes",
    "Top Signals",
    "Emerging Patterns",
    "Quiet But Important",
    "Cross-Topic Connections",
    "Vault Knowledge Activated",
    "Questions to Track",
]


def is_date(value: str) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def last_digest(live: str) -> str:
    match = re.search(r"^Last Digest:[ \t]*(.*?)[ \t]*$", live, re.M)
    return match.group(1) if match else ""


def section_text(text: str, title: str) -> str | None:
    match = re.search(rf"^## {re.escape(title)}[ \t]*$(.*?)(?=^## |\Z)", text, re.M | re.S)
    return match.group(1).strip() if match else None


def check_daily(day: str) -> list[str]:
    path = DAILY_DIR / f"{day}.md"
    if not path.exists():
        return [f"{path} does not exist"]
    problems = []
    fields, body = split_frontmatter(path.read_text())

    if fields.get("date") != day:
        problems.append(f"frontmatter date is {fields.get('date')!r}, expected {day}")
    if fields.get("status") not in ("complete", "partial"):
        problems.append(f"frontmatter status is {fields.get('status')!r}, expected complete or partial")
    if fields.get("format_version") != FORMAT_VERSION:
        problems.append(f"frontmatter format_version is {fields.get('format_version')!r}, expected {FORMAT_VERSION}")
    start, end = fields.get("coverage_start", ""), fields.get("coverage_end", "")
    if not (is_date(start) and is_date(end) and start <= end <= day):
        problems.append(f"coverage window {start!r} to {end!r} is not a valid range ending by {day}")

    summary = re.search(r"^>.*If you read nothing else.*?(?=^(?!>)|\Z)", body, re.M | re.S)
    labels = re.findall(r"^>\s*\d+\.\s+\*\*.+?\*\*", summary.group(0), re.M) if summary else []
    if len(labels) != 3:
        problems.append(f'"If you read nothing else" summary has {len(labels)} labelled lines, expected 3')
    if not section_text(body, "System notes"):
        problems.append('"## System notes" is missing or empty')

    span = find_digest(body, day)
    if not span:
        return problems + [f'"## {day}" digest section is missing']
    section = body[span[0]:].strip()
    if not re.search(r"^\*\*\[.+?\]\(https?://", section, re.M):
        problems.append("digest section has no linked items")
    if not re.search(r"^### .*Predictions", section, re.M):
        problems.append("Predictions section is missing")
    if not FOOTER.search(section):
        problems.append('footer line ("X items across Y topics") is missing')

    live = LIVE.read_text() if LIVE.exists() else ""
    if last_digest(live) != day:
        problems.append(f"Last Digest in {LIVE} is {last_digest(live)!r}, expected {day}")
    if section not in live:
        problems.append(f"{LIVE} does not hold today's digest; run publish_daily.py")
    if len(re.findall(rf"^## {day}\b", live, re.M)) > 1:
        problems.append(f"{LIVE} holds more than one digest for {day}")
    return problems


def check_weekly(day: str) -> list[str]:
    problems = []
    path = AREA / "_Briefings" / f"{day} Weekly Briefing.md"
    if path.exists():
        text = path.read_text()
        problems += [
            f'"## {title}" is missing or empty in the briefing'
            for title in WEEKLY_SECTIONS
            if not section_text(text, title)
        ]
    else:
        problems.append(f"{path} does not exist")

    # The archive is taken before the skill runs, so it shows what went in.
    # Without digests, a commit would replace a good archive with an empty one.
    archive = AREA / "_Archive" / f"LIVE-{day}.md"
    archived = archive.read_text() if archive.exists() else ""
    if not re.search(r"^## \d{4}-\d{2}-\d{2}\b", archived, re.M):
        problems.append(f"{archive} is missing or holds no daily digests")

    live = LIVE.read_text() if LIVE.exists() else ""
    if re.search(r"^## \d{4}-\d{2}-\d{2}\b", live, re.M):
        problems.append(f"{LIVE} was not reset")
    if last_digest(live) != last_digest(archived):
        problems.append(
            f"Last Digest changed from {last_digest(archived)!r} to {last_digest(live)!r}; the reset must keep it"
        )

    changed = subprocess.run(
        ["git", "status", "--porcelain", "--", "07_Context"], capture_output=True, text=True, check=True
    ).stdout.strip()
    if changed:
        problems.append("the weekly run changed 07_Context/, which only approved promotions may do")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("kind", choices=["daily", "weekly"])
    parser.add_argument("--date", default=datetime.now(ZoneInfo("America/New_York")).date().isoformat())
    args = parser.parse_args()

    problems = (check_daily if args.kind == "daily" else check_weekly)(args.date)
    for problem in problems:
        print(f"- {problem}")
    if not problems:
        print(f"OK: {args.kind} run for {args.date} passed")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
