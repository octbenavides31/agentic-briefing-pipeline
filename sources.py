"""
Source adapters and the cadence gate.

Every source is a class with the same two methods, fetch and parse. Adding a
source means adding one object to SOURCES. It does not touch, and cannot break,
the sources that already work.

The cadence gate is the part that isn't obvious. Sources do not all move at the
same speed, and polling a monthly blog every fifteen minutes is a good way to
get rate limited on the feeds you actually care about. Each source declares a
tier, the tier maps to a minimum gap, and a source that isn't due is skipped
without a request going out.
"""

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

from state import ISO, parse_iso

# Minimum hours between fetches, by tier. Tier 1 is "every run".
TIER_HOURS = {1: 0, 2: 4, 3: 24}

MAX_PER_SOURCE = 30

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def clean_text(raw, limit=400):
    """Feeds ship HTML inside summary fields. Strip it, collapse whitespace,
    and cap the length so one verbose source can't dominate a payload that
    later gets handed to a model priced per token."""
    if not raw:
        return ""
    text = _WS.sub(" ", _TAG.sub(" ", raw)).strip()
    return text[: limit - 1] + "…" if len(text) > limit else text


def to_iso(value, fallback):
    """Feed dates are a mess. Try the formats that actually show up, then give
    up gracefully instead of dropping the record."""
    if not value:
        return fallback
    value = value.strip()
    for fmt in (ISO, "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z",
                "%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z",
                "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=None).strftime(ISO)
        except ValueError:
            continue
    return fallback


class Source:
    """Base adapter. Subclasses implement parse."""

    kind = "base"

    def __init__(self, name, path, tier=1):
        self.name = name
        self.path = path
        self.tier = tier

    def fetch(self):
        """Reads a bundled fixture. In production this is an HTTP GET behind a
        rate limiter and bounded retry; the seam is here so the whole pipeline
        is runnable offline and the tests never touch the network."""
        with open(self.path, "r", encoding="utf-8") as fh:
            return fh.read()

    def parse(self, payload, now):
        raise NotImplementedError

    def collect(self, now):
        items = self.parse(self.fetch(), now)
        for item in items:
            item["source"] = self.name
        items.sort(key=lambda i: i.get("published", ""), reverse=True)
        return items[:MAX_PER_SOURCE]


class RssSource(Source):
    """RSS 2.0 and Atom. They are different enough to need both branches and
    similar enough that one adapter is the right call."""

    kind = "rss"

    def parse(self, payload, now):
        fallback = now.strftime(ISO)
        root = ET.fromstring(payload)
        out = []

        for item in root.iter("item"):
            link = item.findtext("link")
            if not link:
                continue  # no URL means no dedup key, so it cannot be stored
            out.append({
                "title": (item.findtext("title") or "").strip(),
                "url": link.strip(),
                "summary": clean_text(item.findtext("description")),
                "published": to_iso(item.findtext("pubDate"), fallback),
            })

        ns = "{http://www.w3.org/2005/Atom}"
        for entry in root.iter(ns + "entry"):
            link = None
            for node in entry.findall(ns + "link"):
                if node.get("rel") in (None, "alternate"):
                    link = node.get("href")
                    break
            link = link or entry.findtext(ns + "id")
            if not link or not link.startswith("http"):
                continue
            published = entry.findtext(ns + "published") or entry.findtext(ns + "updated")
            out.append({
                "title": _WS.sub(" ", (entry.findtext(ns + "title") or "")).strip(),
                "url": link.strip(),
                "summary": clean_text(entry.findtext(ns + "summary")
                                      or entry.findtext(ns + "content")),
                "published": to_iso(published, fallback),
            })
        return out


class JsonApiSource(Source):
    """A scored community feed. Carries points, which the ranking uses."""

    kind = "json"

    def parse(self, payload, now):
        fallback = now.strftime(ISO)
        data = json.loads(payload)
        out = []
        for hit in data.get("hits", []):
            if not hit.get("title") or not hit.get("url"):
                continue
            out.append({
                "title": hit["title"].strip(),
                "url": hit["url"].strip(),
                "summary": clean_text(hit.get("summary")),
                "published": to_iso(hit.get("created_at"), fallback),
                "points": int(hit.get("points") or 0),
            })
        return out


class DeeplinkSource(Source):
    """A source with no usable feed.

    It contributes no items. It exists so the surface stays visible in the
    output as a card a human can click, instead of silently disappearing from
    coverage because nobody noticed the feed was never there. Pretending a
    source doesn't exist is worse than admitting you can't parse it.
    """

    kind = "deeplink"

    def fetch(self):
        return ""

    def parse(self, payload, now):
        return []


def is_due(source, now, schedule, force=False):
    """True if this source's cadence gap has elapsed since its last success."""
    if force:
        return True
    gap = TIER_HOURS.get(source.tier, 0)
    if not gap:
        return True
    last = schedule.get(source.name)
    if not last:
        return True
    try:
        return now - parse_iso(last) >= timedelta(hours=gap)
    except ValueError:
        return True  # unreadable state should mean "fetch", never "skip forever"


def default_sources(fixture_dir):
    """The demo source set: two feed formats, a scored API, and one surface
    with no feed at all."""
    join = lambda name: str(fixture_dir / name)
    return [
        RssSource("Sample Lab Blog", join("lab_rss.xml"), tier=1),
        RssSource("Sample Papers", join("papers_atom.xml"), tier=2),
        JsonApiSource("Sample Forum", join("forum_api.json"), tier=1),
        RssSource("Sample Broken Feed", join("does_not_exist.xml"), tier=2),
        DeeplinkSource("Sample No Feed Site", "https://example.com/news", tier=3),
    ]
