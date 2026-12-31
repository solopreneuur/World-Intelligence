"""Offline tests for the feed list, ingestion, used links and run checks.

Run: python3 -m unittest discover -s .claude/scripts/tests
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import publish_daily
import rss_ingest
import used_links
import validate_run

NOW = datetime(2027, 1, 10, 10, 45, tzinfo=timezone.utc)  # 5:45 AM in New York
DAY = "2027-01-10"
FR_LINK = "https://www.federalregister.gov/documents/2027/01/07/2027-00123/export-controls"

# The feeds he approved adding and dropping on Dec 29 to 31, 2026.
ADDED = {
    "Federal Register BIS and USTR", "SCMP China", "Guardian China", "FT China", "BBC World", "OpenAI News",
    "Google AI", "Simon Willison", "Federal Reserve Monetary Policy", "Bureau of Economic Analysis",
    "Permanent Style", "The City Reporter", "Gothamist", "Platformer",
    "IEEE Spectrum Semiconductors", "Show HN", "Hugging Face Blog", "TLDR AI", "Jon Loomer", "Meta for Business",
    "Google Ads & Commerce", "Shopify Changelog", "Practical Ecommerce", "The Interline", "Retail Brew",
    "The Robot Report", "IEEE Spectrum Robotics",
}
REMOVED = [
    "chamath.substack.com", "fabricatedknowledge.com", "scmp.com/rss/91", "feeds.bloomberg.com",
    "liahaberman.substack.com", "businessoffashion.com",
]
OPTIONAL = [
    "theverge.com", "nytimes.com", "foreignaffairs.com", "latent.space", "news.smol.ai", "producthunt.com",
    "deepmind", "anthropic.com", "socialmediatoday.com", "tldr.tech/api/rss/marketing", "retaildive.com",
    "developers.facebook.com", "shopify.dev", "ecomemailmarketer.com", "2pml.com", "futurecommerce.com",
    "newconsumer.com", "nik.co", "consumerdecoded",
]


def entry(link, hours_ago, title="Title", **more):
    when = NOW - timedelta(hours=hours_ago)
    return {"title": title, "link": link, "published_parsed": when.timetuple(), **more}


class InTempRepo(unittest.TestCase):
    def setUp(self):
        self.home = os.getcwd()
        self.folder = tempfile.TemporaryDirectory()
        os.chdir(self.folder.name)
        for patch in (
            mock.patch.object(rss_ingest, "today", return_value=DAY),
            mock.patch.object(rss_ingest, "RETRY_WAIT", 0),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        os.chdir(self.home)
        self.folder.cleanup()

    def ingest(self, entries, feeds, days=1, day=DAY):
        """Run collect() on made-up entries, and record what it offered."""
        def read(feed):
            found = entries[feed.name]
            if isinstance(found, Exception):
                raise found
            return found

        with mock.patch.object(rss_ingest, "read_feed", side_effect=read), \
                mock.patch.object(rss_ingest, "read_anthropic", return_value=[]):
            items, notes = rss_ingest.collect(feeds, days, NOW, used_links.used_on_other_days(day))
        Path("_run").mkdir(exist_ok=True)
        used_links.INGEST.write_text(json.dumps(
            {"date": day, "items": [{"source": i.source, "keys": i.keys} for i in items]}))
        return items, notes


class FeedList(unittest.TestCase):
    feeds = rss_ingest.load_feeds(rss_ingest.FEEDS)
    text = rss_ingest.FEEDS.read_text()

    def test_unique_feeds(self):
        self.assertEqual(len(self.feeds), 49)
        self.assertEqual(len({used_links.normalize(f.url) for f in self.feeds}), 49)
        self.assertEqual(len({f.name for f in self.feeds}), 49)

    def test_additions_and_removals(self):
        self.assertEqual(len(ADDED), 27)
        self.assertEqual(ADDED - {f.name for f in self.feeds}, set())
        for gone in REMOVED + OPTIONAL:
            self.assertNotIn(gone, self.text)

    def test_groups(self):
        group = {f.name: f.group for f in self.feeds}
        for name in ("Modern Retail", "Glossy", "Permanent Style"):
            self.assertEqual(group[name], "Apparel & Retail")
        for name in ("Digiday", "Tubefilter", "Platformer"):
            self.assertEqual(group[name], "Creator Economy & Marketing > Creator news")
        self.assertEqual(group["Link in Bio by Rachel Karten"],
                         "Creator Economy & Marketing > Social and brand strategy")
        self.assertEqual(group["BBC World"], "Wire")
        self.assertEqual(sum(g == "Brand Stack" for g in group.values()), 7)
        self.assertEqual(sum(g == "Robotics" for g in group.values()), 2)

    def test_lookback_names_exist(self):
        known = {f.name for f in self.feeds} | {f.group for f in self.feeds}
        self.assertEqual(set(rss_ingest.LOOKBACK_HOURS) - known, set())

    def test_switched_off_feed_is_not_a_group(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as f:
            f.write("# Wire\n# Off | PASTE_URL\nOn | https://a.example/feed\nAlso off | not-a-url\n")
            f.flush()
            self.assertEqual(rss_ingest.load_feeds(f.name), [("On", "https://a.example/feed", "Wire")])


class Normalizing(unittest.TestCase):
    def test_same_page(self):
        for a, b in [
            ("https://www.a.com/x/?utm_source=rss&utm_medium=feed#top", "http://a.com/x"),
            ("https://www.wsj.com/world/y?mod=rss_worldnews", "https://www.wsj.com/world/y"),
            ("https://www.aljazeera.com/z?traffic_source=rss", "https://www.aljazeera.com/z"),
            ("https://www.ft.com/content/1?syn-25a6b1a6=1", "https://www.ft.com/content/1"),
            ("https://www.bbc.co.uk/news/1?at_medium=RSS&at_campaign=rss", "https://www.bbc.co.uk/news/1"),
        ]:
            self.assertEqual(used_links.normalize(a), used_links.normalize(b))

    def test_different_pages(self):
        for a, b in [
            ("https://news.ycombinator.com/item?id=1", "https://news.ycombinator.com/item?id=2"),
            ("https://a.com/p?mod=1", "https://a.com/p?mod=2"),
            ("https://a.com/p?page=1", "https://a.com/p"),
        ]:
            self.assertNotEqual(used_links.normalize(a), used_links.normalize(b))

    def test_federal_register_number(self):
        short = "https://www.federalregister.gov/d/2027-00123"
        self.assertEqual(set(used_links.keys(FR_LINK)) & set(used_links.keys(short)), {"FR 2027-00123"})

    def test_links_with_brackets(self):
        text = "### T\n**[A](https://a.com/x_(y))** — *S*\n*Read:* [B](https://b.com/1) · [C](https://c.com)"
        links = used_links.digest_links(text)
        self.assertEqual([x["url"] for x in links], ["https://a.com/x_(y)", "https://b.com/1", "https://c.com"])
        self.assertEqual([x["source"] for x in links], ["S", "", ""])


class Ingesting(InTempRepo):
    register = rss_ingest.Feed("Federal Register BIS and USTR", "https://fr.example/feed", "US-China")
    show = rss_ingest.Feed("Show HN", "https://hnrss.org/show", "Tech & AI")
    front = rss_ingest.Feed("Hacker News", "https://news.ycombinator.com/rss", "Tech & AI")
    blog = rss_ingest.Feed("Hugging Face Blog", "https://hf.example/feed", "Tech & AI")
    wire = rss_ingest.Feed("BBC World", "https://bbc.example/feed", "Wire")

    def links(self, *args, **kwargs):
        return [i.link for i in self.ingest(*args, **kwargs)[0]]

    def test_lookback_per_feed(self):
        ages = {self.wire: (23, 25), self.blog: (47, 49), self.show: (71, 73), self.register: (95, 97)}
        for feed, (inside, outside) in ages.items():
            entries = {feed.name: [entry("https://x.example/in", inside), entry("https://x.example/out", outside)]}
            self.assertEqual(self.links(entries, [feed]), ["https://x.example/in"], feed.name)

    def test_longer_coverage_window_wins(self):
        entries = {"Show HN": [entry("https://x.example/a", 100)]}
        self.assertEqual(self.links(entries, [self.show], days=5), ["https://x.example/a"])

    def test_register_document_from_three_days_ago(self):
        entries = {self.register.name: [entry(FR_LINK, 78)]}
        self.assertEqual(self.links(entries, [self.register]), [FR_LINK])
        # Published yesterday, by its short address, as an additional Read link.
        used_links.dump(used_links.STATE, [{
            "date": "2027-01-09", "source": "x", "how": "published",
            "keys": used_links.keys("https://www.federalregister.gov/d/2027-00123")}], "2027-01-09")
        self.assertEqual(self.links(entries, [self.register]), [])

    def test_missing_summary_and_date(self):
        entries = {"Hugging Face Blog": [entry("https://x.example/a", 1), {"title": "No date", "link": "https://x.example/b"}]}
        items, _ = self.ingest(entries, [self.blog])
        self.assertEqual([(i.link, i.desc) for i in items], [("https://x.example/a", "")])

    def test_failed_feed_does_not_stop_the_others(self):
        entries = {"BBC World": OSError("timed out"), "Hugging Face Blog": [entry("https://x.example/a", 1)]}
        items, notes = self.ingest(entries, [self.wire, self.blog])
        self.assertEqual(len(items), 1)
        self.assertTrue(any(n.startswith("WARN | BBC World") for n in notes))

    def test_front_page_gives_way(self):
        talk = "https://news.ycombinator.com/item?id=9"
        entries = {"Hacker News": [entry("https://tool.example", 1, comments=talk)],
                   "Show HN": [entry("https://tool.example/", 1, comments=talk, summary="What it does<hr>Article URL: x Points: 9")]}
        items, _ = self.ingest(entries, [self.front, self.show])
        self.assertEqual([(i.source, i.desc) for i in items], [("Show HN", "What it does")])
        self.assertIn("news.ycombinator.com/item?id=9", items[0].keys)

    def test_show_hn_fallback(self):
        asked = []

        def download(url):
            asked.append(url)
            if "hnrss" in url:
                raise OSError("down")
            page = 1 if "page=1" in url else 0
            hit = {"objectID": str(page), "title": f"Show HN: {page}", "url": None if page else "https://tool.example",
                   "created_at_i": int((NOW - timedelta(hours=60)).timestamp()), "story_text": "<p>Hi</p>"}
            return 200, "application/json", json.dumps({"hits": [hit], "nbPages": 2}).encode()

        with mock.patch.object(rss_ingest, "download", side_effect=download), \
                mock.patch.object(rss_ingest, "read_anthropic", return_value=[]):
            items, notes = rss_ingest.collect([self.show], 1, NOW, set())
        self.assertEqual([("hnrss" in u) for u in asked], [True, True, False, False])
        self.assertIn(f"created_at_i%3E{int((NOW - timedelta(hours=72)).timestamp())}", asked[2])
        self.assertEqual({i.link for i in items}, {"https://tool.example", "https://news.ycombinator.com/item?id=1"})
        self.assertTrue(notes[0].startswith("NOTE | Show HN"))

    def test_empty_show_hn_counts_as_failed(self):
        with mock.patch.object(rss_ingest, "download", return_value=(200, "application/xml", b"<rss><channel></channel></rss>")):
            with self.assertRaises(ValueError):
                rss_ingest.read_feed(self.show)


class Anthropic(InTempRepo):
    page = (Path(__file__).parent / "anthropic-news.html").read_bytes()

    def collect(self, page, days=1):
        effect = page if isinstance(page, Exception) else None
        with mock.patch.object(rss_ingest, "download", return_value=(200, "text/html", page), side_effect=effect):
            return rss_ingest.collect([], days, NOW, set())

    def test_reads_featured_and_listed_articles(self):
        found = {link: (str(day), title, category) for day, title, category, link in rss_ingest.parse_anthropic(self.page.decode())}
        base = "https://www.anthropic.com"
        self.assertEqual(found, {
            f"{base}/claude-opus-5-6-and-sonnet-5-6":
                ("2026-12-21", "Introducing Claude Opus 5.6 and Claude Sonnet 5.6", "Announcements"),
            f"{base}/news/joint-statement-cryptography":
                ("2026-12-05", "Joint statement on cryptography", "Announcements"),
            f"{base}/news/piloting-a-speed-limit":
                ("2026-12-30", "Piloting a speed limit on AI self-improvement", "Policy"),
        })

    def test_three_calendar_days_or_the_window(self):
        page = self.page.replace(b"Dec 30, 2026", b"Jan 7, 2027")
        self.assertEqual(len(self.collect(page)[0]), 1)
        self.assertEqual(len(self.collect(page.replace(b"Jan 7", b"Jan 6"))[0]), 0)
        self.assertEqual(len(self.collect(page.replace(b"Jan 7", b"Jan 6"), days=4)[0]), 1)

    def test_failure_asks_for_the_search_fallback(self):
        for page in (OSError("down"), b"<html><p>Redesigned</p></html>"):
            items, notes = self.collect(page)
            self.assertEqual(items, [])
            self.assertRegex(notes[0], r"^WARN \| Anthropic News .*search fallback")


def digest(day, *items):
    return f"## {day} — Daily Sweep\n\n### Tech\n\n" + "\n\n".join(f"**[T]({u})** — *S*\n*Signal:* x" for u in items)


class UsedLinks(InTempRepo):
    show = Ingesting.show
    tldr = rss_ingest.Feed("TLDR AI", "https://tldr.example/feed", "Tech & AI")
    entries = {"Show HN": [entry("https://one.example", 5), entry("https://two.example", 5)],
               "TLDR AI": [entry("https://tldr.example/issue", 5)]}

    def offered(self, day=DAY):
        return sorted(i.link for i in self.ingest(self.entries, [self.show, self.tldr], day=day)[0])

    def state(self):
        return used_links.STATE.read_text() if used_links.STATE.exists() else None

    def finish(self, *published, day=DAY):
        used_links.stage(day, digest(day, *published))
        self.assertEqual(used_links.save(day), 0)

    def test_failed_run_changes_nothing(self):
        self.offered()
        used_links.stage(DAY, digest(DAY, "https://one.example"))
        self.assertIsNone(self.state())  # staged only, until `save`
        self.assertEqual(len(self.offered()), 3)

    def test_save_refuses_another_days_file(self):
        self.offered()
        used_links.stage("2027-01-09", digest("2027-01-09", "https://one.example"))
        self.assertEqual(used_links.save(DAY), 1)
        self.assertIsNone(self.state())

    def test_published_and_reviewed_items_stay_away(self):
        self.offered(day="2027-01-09")
        used_links.REVIEWED.write_text("https://tldr.example/issue\nhttps://never-offered.example\n")
        self.finish("https://one.example/?utm_source=x", day="2027-01-09")
        records = {r["keys"][0]: (r["source"], r["how"]) for r in used_links.load()}
        self.assertEqual(records, {"one.example": ("Show HN", "published"), "tldr.example/issue": ("TLDR AI", "reviewed")})
        self.assertEqual(self.offered(), ["https://two.example"])

    def test_all_show_hn_reviewed(self):
        self.offered(day="2027-01-09")
        used_links.REVIEWED.write_text("Show HN: all\nTLDR AI: all\n")
        self.finish("https://one.example", day="2027-01-09")
        self.assertEqual(self.offered(), ["https://tldr.example/issue"])

    def test_forced_rerun(self):
        used_links.dump(used_links.STATE, [{"date": "2027-01-09", "source": "S", "how": "published", "keys": ["two.example"]}], "2027-01-09")
        self.assertEqual(self.offered(), ["https://one.example", "https://tldr.example/issue"])
        self.finish("https://one.example")
        # The rerun gets that day's items back, though not the day before's.
        self.assertEqual(self.offered(), ["https://one.example", "https://tldr.example/issue"])
        self.finish("https://tldr.example/issue")
        self.assertEqual([(r["date"], r["keys"]) for r in used_links.load()],
                         [("2027-01-09", ["two.example"]), (DAY, ["tldr.example/issue"])])

    def test_old_records_are_pruned(self):
        old = [{"date": d, "source": "S", "how": "published", "keys": [d]} for d in ("2026-12-05", "2026-12-06")]
        used_links.dump(used_links.STATE, old, "2026-12-06")
        self.finish("https://one.example")
        self.assertEqual([r["date"] for r in used_links.load()], ["2026-12-06", DAY])

    def test_ingest_leaves_the_record_alone(self):
        self.offered(day="2027-01-09")
        self.finish("https://one.example", day="2027-01-09")
        before = self.state()
        feeds = Path("feeds.txt")
        feeds.write_text("# Tech & AI\nShow HN | https://hnrss.org/show\n")
        with mock.patch.object(rss_ingest, "read_feed", return_value=self.entries["Show HN"]), \
                mock.patch.object(rss_ingest, "read_anthropic", return_value=[]), \
                mock.patch.object(sys, "argv", ["rss_ingest.py", "--feeds", str(feeds)]), mock.patch("builtins.print"):
            rss_ingest.main()
        self.assertEqual(self.state(), before)


SAMPLE = (Path(__file__).parent / "sample-daily.md").read_text()


class DailyChecks(InTempRepo):
    def check(self, text):
        for folder in (publish_daily.DAILY_DIR, publish_daily.LIVE.parent):
            folder.mkdir(parents=True, exist_ok=True)
        publish_daily.LIVE.write_text("Last Digest: 2027-01-09\n")
        (publish_daily.DAILY_DIR / f"{DAY}.md").write_text(text)
        with mock.patch.object(sys, "argv", ["publish_daily.py", "--date", DAY]), mock.patch("builtins.print"):
            self.assertEqual(publish_daily.main(), 0)
        return validate_run.check_daily(DAY)

    def without(self, heading):
        start = SAMPLE.index(f"### {heading}")
        return SAMPLE[:start] + SAMPLE[min(i for i in (SAMPLE.find("\n### ", start), SAMPLE.find("\n---", start)) if i > 0):]

    def test_sample_passes_with_and_without_tool_sections(self):
        self.assertEqual(self.check(SAMPLE), [])
        for heading in ("New AI tools", "Brand stack", "Creator Economy"):
            self.assertEqual(self.check(self.without(heading)), [])

    def test_problems_are_caught(self):
        tool = next(line for line in SAMPLE.splitlines() if "*Availability:*" in line)
        for old, new, expected in [
            (tool, "\n".join([tool] * 4), "expected 1 to 3"),
            ("*Availability:*", "Availability:", 'has no "*Availability:*"'),
            ("*Use:*", "Use", 'has no "*Use:*"'),
            (tool, tool.replace("](https", "](ftp"), "does not start"),
            ("- Anthropic check: ok\n", "", "Anthropic check"),
            ("Anthropic check: ok", "Anthropic check: failed", "status must be partial"),
            ("AI tool searches: 3 of 6", "AI tool searches: 7 of 6", "over the limit"),
            ("- Brand stack pages: TikTok loaded, Klaviyo loaded\n", "", "Brand stack pages"),
            ("**10. [", "**11. [", "big story 10 does not start"),
            ("*Why it matters:*", "*So what:*", 'big story 1 has no "*Why it matters:*"'),
            ("### Left field", "### Odd ones", "not a section"),
            ("Nothing major was released. The next jobs report is due on February 5.", "", '"### Econ" is missing'),
            ("- **[Example hit 1](https://news.example/hit-1)**", "- Example hit 1", "without a linked headline"),
            ("- **[Example hit 20]", "- **[Extra](https://news.example/x)** — more.\n- **[Example hit 20]", "has 21 items"),
            ("- **[Example hit 20]", "**[Example hit 20]", "10 of 10 big, 1 left field, 19 of 20 quick hits"),
            ("A short story.", "word " * 5000, "minute read, over 20"),
            ("format_version: 2", "format_version: 1", "expected 2"),
        ]:
            self.assertIn(old, SAMPLE)
            problems = " ".join(self.check(SAMPLE.replace(old, new, 1)))
            self.assertIn(expected, problems)

    def test_slow_day(self):
        """Fewer stories pass as long as the notes give the true count."""
        text = SAMPLE[:SAMPLE.index("**9. [")] + SAMPLE[SAMPLE.index("---\n\n### Left field"):]
        self.assertIn("8 of 10 big", " ".join(self.check(text)))
        self.assertEqual(self.check(text.replace("10 of 10 big", "8 of 10 big")), [])

    def test_section_order(self):
        econ = SAMPLE[SAMPLE.index("### Econ"):SAMPLE.index("### Brand stack")]
        text = SAMPLE.replace(econ, "").replace("### Quick hits", econ + "### Quick hits")
        self.assertIn("out of order", " ".join(self.check(text)))

    def test_failed_anthropic_check_passes_as_partial(self):
        text = SAMPLE.replace("Anthropic check: ok", "Anthropic check: failed").replace("status: complete", "status: partial")
        self.assertEqual(self.check(text), [])

    def test_used_links_are_checked(self):
        self.assertEqual(self.check(SAMPLE), [])
        good = used_links.STAGED.read_text()
        for bad, expected in [("{", "is not valid"), ('{"updated": "2027-01-09", "links": []}', "expected 2027-01-10"),
                              (f'{{"updated": "{DAY}", "links": []}}', "missing links")]:
            used_links.STAGED.write_text(bad)
            self.assertIn(expected, " ".join(validate_run.check_daily(DAY)))
        used_links.STAGED.write_text(good)
        self.assertEqual(validate_run.check_daily(DAY), [])


class WeeklyReset(InTempRepo):
    def test_weekly_run_may_not_touch_the_record(self):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True, capture_output=True)

        used_links.dump(used_links.STATE, [], DAY)
        git("init")
        git("add", ".")
        git("commit", "-m", "x")
        self.assertNotIn("only daily runs may do", " ".join(validate_run.check_weekly(DAY)))
        used_links.dump(used_links.STATE, [], "2027-01-11")
        self.assertIn("only daily runs may do", " ".join(validate_run.check_weekly(DAY)))


if __name__ == "__main__":
    unittest.main()
