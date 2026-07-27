import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from state import ItemStore, iso, parse_iso  # noqa: E402

T0 = datetime(2026, 3, 2, 8, 0, 0)


def item(url="https://example.com/a", title="A", **extra):
    base = {"url": url, "title": title, "summary": "s", "source": "src",
            "published": iso(T0)}
    base.update(extra)
    return base


class TestUpsert(unittest.TestCase):
    def test_new_item_is_flagged_new(self):
        store = ItemStore()
        self.assertEqual(store.upsert(item(), T0), "new")
        self.assertTrue(store.active["https://example.com/a"]["is_new"])

    def test_item_without_url_is_dropped_not_stored(self):
        store = ItemStore()
        self.assertIsNone(store.upsert({"title": "no url"}, T0))
        self.assertEqual(len(store.active), 0)

    def test_first_seen_survives_reupsert(self):
        """The one field that must never be rewritten. It is the only record of
        how long something has been around."""
        store = ItemStore()
        store.upsert(item(), T0)
        later = T0 + timedelta(days=3)
        store.upsert(item(title="A, edited"), later)

        rec = store.active["https://example.com/a"]
        self.assertEqual(rec["first_seen"], iso(T0))
        self.assertEqual(rec["last_seen"], iso(later))
        self.assertEqual(rec["title"], "A, edited")
        self.assertEqual(rec["times_seen"], 2)

    def test_begin_run_clears_the_per_run_flag(self):
        store = ItemStore()
        store.upsert(item(), T0)
        store.begin_run()
        self.assertFalse(store.active["https://example.com/a"]["is_new"])
        self.assertEqual(store.new_items(), [])

    def test_second_run_over_identical_data_produces_no_new_items(self):
        store = ItemStore()
        store.upsert(item(), T0)
        store.begin_run()
        self.assertEqual(store.upsert(item(), T0 + timedelta(hours=2)), "updated")
        self.assertEqual(len(store.new_items()), 0)


class TestAgeOut(unittest.TestCase):
    def test_ages_on_last_seen_not_published(self):
        """An old post a source keeps surfacing is still live. Ageing on
        published would drop it while the source is still serving it."""
        store = ItemStore(active_days=21)
        store.upsert(item(published=iso(T0 - timedelta(days=400))), T0)
        self.assertEqual(store.age_out(T0 + timedelta(days=5)), [])
        self.assertEqual(len(store.active), 1)

    def test_archives_rather_than_deletes(self):
        store = ItemStore(active_days=21)
        store.upsert(item(), T0)
        aged = store.age_out(T0 + timedelta(days=30))
        self.assertEqual(len(aged), 1)
        self.assertEqual(len(store.active), 0)
        self.assertEqual(store.archive["https://example.com/a"]["archive_reason"], "aged")

    def test_unparseable_last_seen_is_left_alone(self):
        store = ItemStore(active_days=21)
        store.upsert(item(), T0)
        store.active["https://example.com/a"]["last_seen"] = "garbage"
        self.assertEqual(store.age_out(T0 + timedelta(days=99)), [])
        self.assertEqual(len(store.active), 1)


class TestRelist(unittest.TestCase):
    def test_returning_item_keeps_original_first_seen(self):
        """Without this a source hiccup makes month old items look brand new,
        and every downstream recency signal is wrong for a day."""
        store = ItemStore(active_days=21)
        store.upsert(item(), T0)
        store.age_out(T0 + timedelta(days=30))

        back = T0 + timedelta(days=31)
        self.assertEqual(store.upsert(item(), back), "relisted")

        rec = store.active["https://example.com/a"]
        self.assertEqual(rec["first_seen"], iso(T0))
        self.assertTrue(rec["is_new"])
        self.assertTrue(rec["relisted"])
        self.assertNotIn("archive_reason", rec)
        self.assertNotIn("https://example.com/a", store.archive)


class TestRanking(unittest.TestCase):
    def test_new_items_outrank_higher_scoring_old_ones(self):
        store = ItemStore()
        store.upsert(item(url="https://example.com/old", points=500), T0)
        store.begin_run()
        store.upsert(item(url="https://example.com/new", points=1), T0)
        self.assertEqual(store.ranked()[0]["url"], "https://example.com/new")

    def test_ties_break_on_url_so_output_is_diffable(self):
        store = ItemStore()
        for url in ("https://example.com/c", "https://example.com/a", "https://example.com/b"):
            store.upsert(item(url=url), T0)
        first = [r["url"] for r in store.ranked()]
        self.assertEqual(first, sorted(first))
        self.assertEqual(first, [r["url"] for r in store.ranked()])

    def test_malformed_published_date_does_not_break_sorting(self):
        store = ItemStore()
        store.upsert(item(url="https://example.com/a", published="whenever"), T0)
        store.upsert(item(url="https://example.com/b"), T0)
        self.assertEqual(len(store.ranked()), 2)


class TestRoundTrip(unittest.TestCase):
    def test_state_survives_serialization(self):
        store = ItemStore(active_days=7)
        store.upsert(item(), T0)
        store.upsert(item(url="https://example.com/z"), T0)
        store.age_out(T0 + timedelta(days=90))

        restored = ItemStore.from_dict(store.to_dict(), active_days=7)
        self.assertEqual(restored.active, store.active)
        self.assertEqual(restored.archive, store.archive)

    def test_parse_iso_round_trips(self):
        self.assertEqual(parse_iso(iso(T0)), T0)


if __name__ == "__main__":
    unittest.main()
