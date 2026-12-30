#!/usr/bin/env python3
"""Build a GitHub issue body for weekly trend promotions.

The weekly issue must stay under GitHub's 65,536-character body limit.
This script reads the compact pending file, reports its size, and if the
body would still be too long it truncates and links to the full content.

Usage:
  python3 .claude/scripts/promotions_issue.py --dry-run
  python3 .claude/scripts/promotions_issue.py --out _run/promotions-issue.md
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

GITHUB_LIMIT = 65536
SAFE_LIMIT = 60000
PENDING = Path("02_Areas/World-Intelligence/_Pending-Promotions.md")
PROMOTIONS_DIR = "02_Areas/World-Intelligence/_Promotions"


def repo_base() -> str:
    repo = os.environ.get("GITHUB_REPOSITORY", "solopreneuur/World-Intelligence")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    ref = os.environ.get("GITHUB_REF_NAME", "main")
    return f"{server}/{repo}/blob/{ref}"


def fallback_links() -> str:
    base = repo_base()
    return (
        f"Full pending file: {base}/{PENDING.as_posix()}\n"
        f"Per-trend evidence: {base.rsplit('/blob/', 1)[0]}/tree/"
        f"{os.environ.get('GITHUB_REF_NAME', 'main')}/{PROMOTIONS_DIR}"
    )


def truncate(body: str) -> str:
    notice = (
        "\n\n---\n"
        "This issue body was truncated so it stays under GitHub's "
        f"{GITHUB_LIMIT}-character limit.\n\n"
        f"{fallback_links()}\n"
    )
    budget = SAFE_LIMIT - len(notice)
    cut = body[: max(budget, 0)]
    if "\n" in cut:
        cut = cut.rsplit("\n", 1)[0]
    return cut.rstrip() + notice


def build_body(source: Path) -> tuple[str, bool]:
    if not source.exists():
        return "", False
    body = source.read_text()
    if not body.strip():
        return "", False
    if len(body) <= SAFE_LIMIT:
        return body, False
    return truncate(body), True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=PENDING)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    body, truncated = build_body(args.source)
    source_chars = len(args.source.read_text()) if args.source.exists() else 0
    print(f"source: {args.source}")
    print(f"source_characters: {source_chars}")
    print(f"issue_characters: {len(body)}")
    print(f"github_limit: {GITHUB_LIMIT}")
    print(f"safe_limit: {SAFE_LIMIT}")
    print(f"truncated: {'yes' if truncated else 'no'}")
    print(f"under_limit: {'yes' if len(body) < GITHUB_LIMIT else 'no'}")

    if args.dry_run:
        return 0 if len(body) < GITHUB_LIMIT else 1

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(body)
        print(f"wrote: {args.out}")
    else:
        sys.stdout.write(body)
    return 0 if len(body) < GITHUB_LIMIT else 1


if __name__ == "__main__":
    raise SystemExit(main())
