#!/usr/bin/env python3
"""Check a run's output before it is committed. Exits 1 and lists every problem.

The checks are structural only (files, dates, sections, counts). They do not judge the
writing, so a dull digest passes and a missing one does not.

Usage: python3 .claude/scripts/validate_run.py daily  [--date YYYY-MM-DD]
       python3 .claude/scripts/validate_run.py weekly [--date YYYY-MM-DD]
The date defaults to today in New York.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from datetime import date, datetime
from zoneinfo import ZoneInfo

from publish_daily import AREA, DAILY_DIR, FOOTER, LIVE, find_digest, split_frontmatter
from used_links import MD_LINK, STAGED, STATE, digest_links, keys

FORMAT_VERSION = "2"

# The digest's sections in order, and whether each must be there.
DAILY_SECTIONS = [
    ("Big stories", True),
    ("Left field", True),
    ("Quick hits", True),
    ("Econ", True),
    ("Brand stack", False),
    ("New AI tools", False),
    ("Creator Economy & Marketing", False),
    ("🔭 Predictions", True),
]
STORY_PARTS = ["What happened", "Why it matters", "What to watch"]
WORDS_PER_MINUTE = 230
MOST_MINUTES = 21  # a 15 to 20 minute read, with a little slack

# Optional tool sections: heading, most items, labels every item needs.
TOOL_SECTIONS = [
    ("New AI tools", 3, ["Availability"]),
    ("Brand stack", 3, ["Availability", "Price", "Use"]),
]
# Search budgets the system notes must report: label, most searches.
SEARCH_NOTES = [("AI tool searches", 6), ("Brand stack searches", 7)]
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


def subsection(section: str, title: str) -> str | None:
    match = re.search(rf"^### {re.escape(title)}[ \t]*$(.*?)(?=^### |\Z)", section, re.M | re.S)
    return re.sub(r"^---[ \t]*$", "", match.group(1), flags=re.M).strip() if match else None


def minutes(body: str) -> float:
    """Reading time of the summary and digest, without the system notes or links."""
    text = re.sub(r"^## System notes[ \t]*$.*?(?=^## )", "", body, flags=re.M | re.S)
    text = MD_LINK.sub("]", text)
    return len(re.findall(r"\w[\w'’.,-]*", text)) / WORDS_PER_MINUTE


def check_stories(section: str, notes: str) -> list[str]:
    """The big stories, left field, quick hits and creator items, and their counts."""
    problems = []
    headings = [h.strip() for h in re.findall(r"^### (.+)$", section, re.M)]
    order = [title for title, _ in DAILY_SECTIONS]
    for heading in headings:
        if heading not in order:
            problems.append(f'"### {heading}" is not a section of the daily layout')
    if [h for h in order if h in headings] != [h for h in headings if h in order]:
        problems.append(f"sections are repeated or out of order, expected: {', '.join(order)}")
    texts = {title: subsection(section, title) for title in order}
    for title, required in DAILY_SECTIONS:
        if required and not texts[title]:
            problems.append(f'"### {title}" is missing or empty')

    big = re.split(r"^(?=\*\*\d+\. )", texts["Big stories"] or "", flags=re.M)[1:]
    if not 1 <= len(big) <= 10:
        problems.append(f'"### Big stories" has {len(big)} numbered stories, expected 1 to 10')
    for number, story in enumerate(big, 1):
        if not re.match(rf"\*\*{number}\. \[.+?\]\(https?://\S+\)\*\* — \*.+?\*", story):
            problems.append(f'big story {number} does not start "**{number}. [Headline](URL)** — *Source*"')
        for part in STORY_PARTS:
            if not re.search(rf"^\*{part}:\*[ \t]*\S", story, re.M):
                problems.append(f'big story {number} has no "*{part}:*"')

    left = re.findall(r"^\*\*\[.+?\]\(https?://", texts["Left field"] or "", re.M)
    if texts["Left field"] and not 1 <= len(left) <= 2:
        problems.append(f'"### Left field" has {len(left)} linked stories, expected 1 or 2')

    def bullets(title: str, most: int) -> int:
        lines = re.findall(r"^- .*", texts[title] or "", re.M)
        if texts[title] and not 1 <= len(lines) <= most:
            problems.append(f'"### {title}" has {len(lines)} items, expected 1 to {most}')
        unlinked = [line for line in lines if not re.match(r"- \*\*\[.+?\]\(https?://", line)]
        if unlinked:
            problems.append(f'"### {title}" has items without a linked headline, such as: {unlinked[0][:60]}')
        return len(lines)

    quick = bullets("Quick hits", 20)
    bullets("Creator Economy & Marketing", 3)
    counts = f"{len(big)} of 10 big, {len(left)} left field, {quick} of 20 quick hits"
    if f"- Stories: {counts}" not in notes:
        problems.append(f'system notes need the line "- Stories: {counts}"')
    return problems


def check_tools(section: str) -> list[str]:
    problems = []
    for title, most, labels in TOOL_SECTIONS:
        text = subsection(section, title)
        if text is None:
            continue
        items = [item.strip() for item in re.split(r"^- ", text, flags=re.M)[1:]]
        if not 1 <= len(items) <= most:
            problems.append(f'"### {title}" has {len(items)} items, expected 1 to {most}')
        for item in items:
            name = item[:60].splitlines()[0]
            what = re.match(r"\*\*\[.+?\]\(https?://\S+\)\*\*[ \t]*—[ \t]*[^*\s]", item)
            if not what:
                problems.append(f'"### {title}" item does not start "**[Name](URL)** — what it does": {name}')
            for label in labels:
                if not re.search(rf"\*{label}:\*[ \t]*\S", item):
                    problems.append(f'"### {title}" item has no "*{label}:*": {name}')
    return problems


def check_notes(notes: str, status: str) -> list[str]:
    """The lines about the direct checks and searches that the notes must hold."""
    problems = []
    anthropic = re.search(r"^- Anthropic check: (ok|fallback|failed)\b", notes, re.M)
    if not anthropic:
        problems.append('system notes need a line "- Anthropic check: ok", "fallback" or "failed"')
    elif anthropic.group(1) == "failed" and status != "partial":
        problems.append("the Anthropic check failed, so status must be partial")
    for label, most in SEARCH_NOTES:
        count = re.search(rf"^- {label}: (\d+) of {most}\b", notes, re.M)
        if not count:
            problems.append(f'system notes need a line "- {label}: N of {most}"')
        elif int(count.group(1)) > most:
            problems.append(f"{label} is {count.group(1)}, over the limit of {most}")
    pages = r"^- Brand stack pages: TikTok (loaded|failed), Klaviyo (loaded|failed)\b"
    if not re.search(pages, notes, re.M):
        problems.append('system notes need a line "- Brand stack pages: TikTok loaded, Klaviyo loaded" (or failed)')
    return problems


def check_used_links(day: str, section: str) -> list[str]:
    if not STAGED.exists():
        return [f"{STAGED} does not exist; run publish_daily.py"]
    try:
        staged = json.loads(STAGED.read_text())
        known = {key for record in staged["links"] for key in record["keys"]}
    except (ValueError, KeyError, TypeError) as error:
        return [f"{STAGED} is not valid: {error!r}"]
    if staged.get("updated") != day:
        return [f"{STAGED} is for {staged.get('updated')!r}, expected {day}; run publish_daily.py"]
    missing = [link["url"] for link in digest_links(section) if not known & set(keys(link["url"]))]
    return [f"{STAGED} is missing links from the digest: {', '.join(missing[:3])}"] if missing else []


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
    notes = section_text(body, "System notes")
    if notes:
        problems += check_notes(notes, fields.get("status", ""))
    else:
        problems.append('"## System notes" is missing or empty')

    span = find_digest(body, day)
    if not span:
        return problems + [f'"## {day}" digest section is missing']
    section = body[span[0]:].strip()
    problems += check_stories(section, notes or "")
    length = minutes(body)
    if length > MOST_MINUTES:
        problems.append(f"the brief is about a {length:.0f} minute read, over 20; trim the longest stories")
    if not FOOTER.search(section):
        problems.append('footer line ("X items across Y topics") is missing')
    problems += check_tools(section)
    problems += check_used_links(day, section)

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

    def changed(path: str) -> bool:
        status = ["git", "status", "--porcelain", "--", path]
        return bool(subprocess.run(status, capture_output=True, text=True, check=True).stdout.strip())

    if changed("07_Context"):
        problems.append("the weekly run changed 07_Context/, which only approved promotions may do")
    if changed(f"{STATE.parent}"):
        problems.append(f"the weekly run changed {STATE}, which only daily runs may do")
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
        if args.kind == "daily":
            text = split_frontmatter((DAILY_DIR / f"{args.date}.md").read_text())[1]
            print(f"Reading time: about {minutes(text):.0f} minutes")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
