"""
Incremental item store.

The reason this module exists: a scheduled pipeline that reprocesses everything
on every run is a pipeline you can't afford to run often. This keeps a durable
record of what has been seen before, so each run only pays for what changed.

Three behaviors do most of the work:

  first_seen is written once and never rewritten. It is the only field that can
  tell you how long something has been around, and an update that overwrites it
  destroys that permanently.

  is_new is a per-run flag, not a property of the item. It gets cleared at the
  start of every run and set only by this run's fetches, so downstream stages
  can ask "what changed since last time" without diffing anything.

  Items that fall out of the active window are archived, never deleted. If a
  source republishes one later it comes back with its original first_seen
  intact instead of masquerading as a brand new item.
"""

from datetime import datetime, timedelta

ISO = "%Y-%m-%dT%H:%M:%S"


def iso(dt):
    return dt.strftime(ISO)


def parse_iso(text):
    return datetime.strptime(text, ISO)


class ItemStore:
    """Keyed on URL. Holds an active set and an archive."""

    def __init__(self, active=None, archive=None, active_days=21):
        self.active = dict(active or {})
        self.archive = dict(archive or {})
        self.active_days = active_days

    # ---- run lifecycle ----------------------------------------------------

    def begin_run(self):
        """Clear the per-run flag. Call once before any fetching."""
        for rec in self.active.values():
            rec["is_new"] = False

    def upsert(self, item, now):
        """
        Fold one fetched item into the store.

        Returns "new", "relisted", "updated", or None if the item had no URL to
        key on. The caller uses the return value for run accounting; nothing
        downstream depends on it.
        """
        url = item.get("url")
        if not url:
            return None

        stamp = iso(now)

        if url in self.active:
            rec = self.active[url]
            rec["title"] = item.get("title", rec["title"])
            rec["summary"] = item.get("summary", rec["summary"])
            rec["last_seen"] = stamp
            rec["times_seen"] = rec.get("times_seen", 1) + 1
            if item.get("published"):
                rec["published"] = item["published"]
            if item.get("points"):
                rec["points"] = int(item["points"])
            return "updated"

        if url in self.archive:
            rec = self.archive.pop(url)
            rec.pop("archive_reason", None)
            rec["title"] = item.get("title", rec["title"])
            rec["summary"] = item.get("summary", rec["summary"])
            rec["last_seen"] = stamp
            rec["times_seen"] = rec.get("times_seen", 1) + 1
            rec["is_new"] = True
            rec["relisted"] = True
            self.active[url] = rec
            return "relisted"

        self.active[url] = {
            "url": url,
            "title": item.get("title", ""),
            "summary": item.get("summary", ""),
            "source": item.get("source", ""),
            "published": item.get("published", stamp),
            "points": int(item.get("points") or 0),
            "first_seen": stamp,
            "last_seen": stamp,
            "times_seen": 1,
            "is_new": True,
        }
        return "new"

    def age_out(self, now):
        """
        Move anything not seen inside the active window to the archive.

        Ages on last_seen rather than published on purpose. A source that keeps
        surfacing an old post is telling you the post is still live, and an item
        with a missing or wrong published date would otherwise vanish instantly.
        """
        cutoff = now - timedelta(days=self.active_days)
        moved = []
        for url in list(self.active):
            rec = self.active[url]
            try:
                last = parse_iso(rec["last_seen"])
            except (KeyError, ValueError):
                continue
            if last < cutoff:
                rec["archive_reason"] = "aged"
                self.archive[url] = self.active.pop(url)
                moved.append(url)
        return moved

    # ---- queries ----------------------------------------------------------

    def new_items(self):
        return [r for r in self.active.values() if r.get("is_new")]

    def ranked(self):
        """New first, then by score, then newest. Ties break on URL so two runs
        over unchanged data produce byte-identical output and a diff means
        something actually moved."""
        return sorted(
            self.active.values(),
            key=lambda r: (
                not r.get("is_new"),
                -int(r.get("points") or 0),
                _neg_time(r.get("published")),
                r["url"],
            ),
        )

    # ---- serialization ----------------------------------------------------

    def to_dict(self):
        return {"active": self.active, "archive": self.archive}

    @classmethod
    def from_dict(cls, data, active_days=21):
        data = data or {}
        return cls(data.get("active"), data.get("archive"), active_days)


def _neg_time(published):
    """Sort key that puts newer first, tolerating a missing or malformed date."""
    try:
        return -parse_iso(published).timestamp()
    except (TypeError, ValueError):
        return 0.0
