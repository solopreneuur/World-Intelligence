#!/usr/bin/env python3
"""World Intel RSS ingest.
Downloads every feed in .claude/scripts/feeds.txt plus the Anthropic news page, and
prints the recent items under their group:
  source | date | title | description | link
Items an earlier day's brief already used are left out (see used_links.py). Lines
starting with WARN or NOTE say what went wrong. It never changes a committed file.
Usage:  python3 .claude/scripts/rss_ingest.py --days 1
"""
import argparse, calendar, gzip, html, json, re, sys, time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlencode, urljoin
from urllib.request import Request, urlopen

import feedparser

from used_links import INGEST, REVIEWED, keys, today, used_on_other_days

FEEDS = Path(__file__).parent / "feeds.txt"
TIMEOUT = 20
RETRY_WAIT = 2

# Hours to look back, by feed name or group. A feed uses the longest of its own, its
# group's and the coverage window. Items already used are dropped, so a longer
# lookback only gives late or slow items another chance.
LOOKBACK_HOURS = {
    # Dated midnight on the publication day, though a document can appear later.
    "Federal Register BIS and USTR": 96,
    # Dated when posted, but a post can take days to pass 20 points.
    "Show HN": 72,
    # Some feeds here date everything midnight.
    "Tech & AI": 48,
    "Brand Stack": 48,
}

SHOW_HN = "Show HN"
SHOW_HN_FALLBACK = "https://hn.algolia.com/api/v1/search_by_date"
ANTHROPIC = "Anthropic News"
ANTHROPIC_URL = "https://www.anthropic.com/news"
ANTHROPIC_DAYS = 3


class Feed(NamedTuple):
    name: str
    url: str
    group: str


class Item(NamedTuple):
    when: datetime
    source: str
    group: str
    title: str
    desc: str
    link: str
    keys: list


def clean(text, limit=300):
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = re.sub(r"\s+", " ", html.unescape(text)).strip()
    return text[:limit]


def load_feeds(path):
    """Read "Name | URL" lines. "# Name" starts a group, "## Name" a subgroup."""
    feeds, group, subgroup = [], "", ""
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line.startswith("#"):
            if "|" in line:  # a feed that is switched off
                continue
            title = line.lstrip("#").strip()
            if line.startswith("##"):
                subgroup = title
            else:
                group, subgroup = title, ""
        elif "|" in line:
            name, url = (part.strip() for part in line.split("|", 1))
            if url.startswith("http"):
                feeds.append(Feed(name, url, f"{group} > {subgroup}" if subgroup else group))
    return feeds


def download(url):
    """(status, content type, body), following redirects."""
    request = Request(url, headers={
        "User-Agent": feedparser.USER_AGENT,
        "Accept": "application/atom+xml,application/rss+xml,application/xml;q=0.9,text/html;q=0.8,*/*;q=0.5",
        "Accept-Encoding": "gzip",
    })
    with urlopen(request, timeout=TIMEOUT) as response:
        body = response.read()
        if response.headers.get("Content-Encoding", "").lower() == "gzip":
            body = gzip.decompress(body)
        return response.status, response.headers.get("Content-Type", ""), body


def with_retry(attempt):
    """Run attempt() up to twice. Returns (result, error): one of them is None."""
    for last in (False, True):
        try:
            return attempt(), None
        except Exception as error:  # any one source may fail in any way
            if last:
                return None, f"{type(error).__name__}: {error}"
            time.sleep(RETRY_WAIT)


def entry_date(entry):
    stamp = entry.get("published_parsed") or entry.get("updated_parsed")
    return datetime.fromtimestamp(calendar.timegm(stamp), timezone.utc) if stamp else None


def read_feed(feed):
    """All entries of a feed. Raises when it cannot be read or holds nothing."""
    _, content_type, body = download(feed.url)
    parsed = feedparser.parse(body, response_headers={"content-type": content_type, "content-location": feed.url})
    if not parsed.entries:
        raise ValueError("feed returned 0 entries")
    if feed.name == SHOW_HN and not any(entry_date(e) and e.get("link") for e in parsed.entries):
        raise ValueError("feed returned no usable entries")
    return parsed.entries


def read_show_hn_fallback(since):
    """The same posts from Hacker News search, in the shape of feed entries."""
    entries = []
    for page in range(5):
        query = urlencode({
            "tags": "show_hn",
            "numericFilters": f"points>20,created_at_i>{int(since.timestamp())}",
            "hitsPerPage": 100,
            "page": page,
        })
        data = json.loads(download(f"{SHOW_HN_FALLBACK}?{query}")[2])
        for hit in data["hits"]:
            discussion = f"https://news.ycombinator.com/item?id={hit['objectID']}"
            entries.append({
                "title": hit.get("title") or "",
                "link": hit.get("url") or discussion,
                "comments": discussion,
                "summary": hit.get("story_text") or "",
                "published_parsed": time.gmtime(hit["created_at_i"]),
            })
        if page + 1 >= data.get("nbPages", 1):
            break
    return entries


class Node:
    def __init__(self, tag, attrs=(), parent=None):
        self.tag, self.attrs, self.parent, self.children = tag, dict(attrs), parent, []

    def walk(self):
        yield self
        for child in self.children:
            if isinstance(child, Node):
                yield from child.walk()

    def text(self):
        return " ".join(c.text() if isinstance(c, Node) else c for c in self.children)


class Tree(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr", "use"}

    def __init__(self, page):
        super().__init__()
        self.root = self.here = Node("root")
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.here)
        self.here.children.append(node)
        if tag not in self.VOID:
            self.here = node

    def handle_startendtag(self, tag, attrs):
        self.here.children.append(Node(tag, attrs, self.here))

    def handle_endtag(self, tag):
        node = self.here
        while node.parent and node.tag != tag:
            node = node.parent
        if node.parent:
            self.here = node.parent

    def handle_data(self, data):
        self.here.children.append(data)


def parse_anthropic(page):
    """Articles on the Anthropic news page as (day, title, category, link).

    Each date belongs to the nearest block around it that holds a heading, which
    works for the featured stories and the list below them. Neither the order nor
    the link path says anything: featured stories are out of date order, and some
    releases live outside /news/."""
    articles = {}
    for stamp in (n for n in Tree(page).root.walk() if n.tag == "time"):
        match = re.search(r"([A-Z][a-z]{2})[a-z]*\.? (\d{1,2}), (\d{4})", stamp.text())
        block, headings = stamp.parent, []
        while block and not headings:
            headings = [n for n in block.walk() if n.tag in ("h1", "h2", "h3", "h4")]
            if not headings:
                block = block.parent
        if not match or not headings:
            continue
        link = headings[0]
        while link and not (link.tag == "a" and link.attrs.get("href")):
            link = link.parent
        if not link:
            continue
        day = datetime.strptime(" ".join(match.groups()), "%b %d %Y").date()
        category = next((clean(n.text()) for n in block.walk()
                         if n.tag == "a" and n.attrs.get("href") != link.attrs["href"] and clean(n.text())), "")
        url = urljoin(ANTHROPIC_URL, link.attrs["href"])
        articles.setdefault(url, (day, clean(headings[0].text(), 200), category, url))
    return list(articles.values())


def read_anthropic():
    articles = parse_anthropic(download(ANTHROPIC_URL)[2].decode("utf-8", "replace"))
    if not articles:
        raise ValueError("no dated articles found on the page")
    return articles


def feed_items(feed, entries, since):
    items = []
    for entry in entries:
        when, link = entry_date(entry), entry.get("link", "")
        if not when or not link or when < since:
            continue
        # Hacker News descriptions are only a comments link. Show HN ones can say more.
        desc = "" if "news.ycombinator.com" in feed.url else clean(entry.get("summary", ""))
        if feed.name == SHOW_HN:
            desc = desc.partition("Article URL:")[0].partition("Comments URL:")[0].strip()
        ids = keys(link)
        if feed.name in (SHOW_HN, "Hacker News"):
            ids += [k for k in keys(entry.get("comments", "")) if k not in ids]
        items.append(Item(when, feed.name, feed.group, clean(entry.get("title", ""), 200), desc, link, ids))
    return items


def collect(feeds, days, now, used):
    """Read everything. Returns (items, notes), without anything in `used`."""
    window = timedelta(days=days)

    def since(feed):
        hours = [LOOKBACK_HOURS.get(name, 0) for name in (feed.name, feed.group)]
        return now - max(window, timedelta(hours=max(hours)))

    def read(feed):
        entries, error = with_retry(lambda: read_feed(feed))
        if not error:
            return feed_items(feed, entries, since(feed)), []
        if feed.name != SHOW_HN:
            return [], [f"WARN | {feed.name} | {error}"]
        entries, second = with_retry(lambda: read_show_hn_fallback(since(feed)))
        if second:
            return [], [f"WARN | {feed.name} | {error}; the Hacker News search fallback also failed: {second}"]
        return feed_items(feed, entries, since(feed)), [
            f"NOTE | {feed.name} | feed failed ({error}), so the Hacker News search fallback was used"]

    def anthropic():
        articles, error = with_retry(read_anthropic)
        if error:
            return [], [f"WARN | {ANTHROPIC} | {error}. Use the search fallback in the skill."]
        first = date.fromisoformat(today()) - timedelta(days=max(days, ANTHROPIC_DAYS))
        return [
            Item(datetime(d.year, d.month, d.day, tzinfo=timezone.utc), ANTHROPIC, ANTHROPIC, title, category, url, keys(url))
            for d, title, category, url in articles if d >= first
        ], [f"NOTE | {ANTHROPIC} | page read, {len(articles)} dated articles on it"]

    with ThreadPoolExecutor(8) as pool:
        news = pool.submit(anthropic)
        results = [*pool.map(read, feeds), news.result()]

    # The front page repeats other feeds' stories, so it gives way to all of them.
    results = [r for f, r in zip([*feeds, None], results) if not f or f.name != "Hacker News"] + [
        r for f, r in zip(feeds, results) if f.name == "Hacker News"]
    items, notes, seen = [], [], set(used)
    for found, said in results:
        notes += said
        for item in found:
            if not seen & set(item.keys):
                seen |= set(item.keys)
                items.append(item)
    return items, notes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=1)
    ap.add_argument("--feeds", default=str(FEEDS))
    args = ap.parse_args()

    feeds = load_feeds(args.feeds)
    if not feeds:
        sys.exit("ERROR | no feeds found in feeds.txt")

    day = today()
    items, notes = collect(feeds, args.days, datetime.now(timezone.utc), used_on_other_days(day))

    # Lets used_links.py match the finished brief back to these items.
    INGEST.parent.mkdir(exist_ok=True)
    REVIEWED.unlink(missing_ok=True)
    INGEST.write_text(json.dumps({"date": day, "items": [{"source": i.source, "keys": i.keys} for i in items]}))

    for group in dict.fromkeys([ANTHROPIC, *(feed.group for feed in feeds)]):
        rows = sorted((i for i in items if i.group == group), key=lambda i: i.when, reverse=True)
        if rows:
            print(f"\n== {group}")
        for i in rows:
            print(f"{i.source} | {i.when:%Y-%m-%d} | {i.title} | {i.desc} | {i.link}")
    print()
    heard = {i.source for i in items} | {note.split(" | ")[1] for note in notes if note.startswith("WARN")}
    quiet = [feed.name for feed in feeds if feed.name not in heard]
    if quiet:
        print(f"NOTE | Nothing new from: {', '.join(quiet)}")
    for note in notes:
        print(note)
    print(f"TOTAL | {len(items)} items from {len(feeds)} feeds, last {args.days} day(s)")


if __name__ == "__main__":
    main()
