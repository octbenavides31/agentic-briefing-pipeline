import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sources import (DeeplinkSource, JsonApiSource, RssSource,  # noqa: E402
                     clean_text, default_sources, is_due, to_iso)
from state import iso  # noqa: E402

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
T0 = datetime(2026, 3, 2, 8, 0, 0)


class TestRssParsing(unittest.TestCase):
    def setUp(self):
        self.items = RssSource("Lab", str(FIXTURES / "lab_rss.xml")).collect(T0)

    def test_skips_the_item_with_no_link(self):
        """No URL means no dedup key, so there is nothing to store it under."""
        self.assertTrue(all(i["url"] for i in self.items))
        self.assertNotIn("This item has no link and must be skipped",
                         [i["title"] for i in self.items])

    def test_strips_html_out_of_summaries(self):
        ga = next(i for i in self.items if "generally available" in i["title"])
        self.assertNotIn("<", ga["summary"])
        self.assertIn("400k context window", ga["summary"])

    def test_unparseable_date_falls_back_instead_of_dropping_the_record(self):
        toolkit = next(i for i in self.items if "Toolkit" in i["title"])
        self.assertEqual(toolkit["published"], iso(T0))

    def test_stamps_the_source_name_on_every_item(self):
        self.assertTrue(all(i["source"] == "Lab" for i in self.items))


class TestAtomParsing(unittest.TestCase):
    def setUp(self):
        self.items = RssSource("Papers", str(FIXTURES / "papers_atom.xml")).collect(T0)

    def test_reads_atom_entries(self):
        self.assertEqual(len(self.items), 3)

    def test_collapses_whitespace_in_wrapped_titles(self):
        """Atom titles are frequently hard wrapped across several lines."""
        title = next(i["title"] for i in self.items if "Calibration" in i["title"])
        self.assertEqual(title, "Measuring Calibration Drift in Long Running "
                                "Retrieval Pipelines")

    def test_skips_entry_whose_id_is_not_a_url(self):
        self.assertTrue(all(i["url"].startswith("http") for i in self.items))

    def test_falls_back_to_updated_when_published_is_absent(self):
        compression = next(i for i in self.items if "Compression" in i["title"])
        self.assertEqual(compression["published"][:10], "2026-02-26")


class TestJsonParsing(unittest.TestCase):
    def setUp(self):
        self.items = JsonApiSource("Forum", str(FIXTURES / "forum_api.json")).collect(T0)

    def test_skips_the_entry_with_no_url(self):
        self.assertEqual(len(self.items), 4)

    def test_carries_points_through(self):
        top = max(self.items, key=lambda i: i["points"])
        self.assertEqual(top["points"], 412)

    def test_sorts_newest_first(self):
        dates = [i["published"] for i in self.items]
        self.assertEqual(dates, sorted(dates, reverse=True))


class TestFailureIsolation(unittest.TestCase):
    def test_a_missing_source_raises_rather_than_returning_empty(self):
        """The orchestrator needs to tell "source is down" from "source had
        nothing new". Swallowing this here would erase that distinction."""
        source = RssSource("Gone", str(FIXTURES / "does_not_exist.xml"))
        with self.assertRaises(FileNotFoundError):
            source.collect(T0)

    def test_deeplink_source_contributes_no_items_but_stays_in_the_source_list(self):
        """A surface with no parseable feed should stay visible as a card
        somebody can click, not quietly drop out of coverage."""
        self.assertEqual(DeeplinkSource("No Feed", "https://example.com/news").collect(T0), [])
        deeplinks = [s for s in default_sources(FIXTURES) if isinstance(s, DeeplinkSource)]
        self.assertEqual(len(deeplinks), 1)


class TestCadenceGate(unittest.TestCase):
    def test_tier_one_is_always_due(self):
        source = RssSource("Fast", "x", tier=1)
        self.assertTrue(is_due(source, T0, {"Fast": iso(T0)}))

    def test_tier_two_is_skipped_inside_its_window(self):
        source = RssSource("Slow", "x", tier=2)
        schedule = {"Slow": iso(T0)}
        self.assertFalse(is_due(source, T0 + timedelta(hours=1), schedule))
        self.assertTrue(is_due(source, T0 + timedelta(hours=5), schedule))

    def test_force_overrides_the_gate(self):
        source = RssSource("Slow", "x", tier=3)
        schedule = {"Slow": iso(T0)}
        self.assertFalse(is_due(source, T0, schedule))
        self.assertTrue(is_due(source, T0, schedule, force=True))

    def test_unreadable_schedule_means_fetch_not_skip_forever(self):
        source = RssSource("Slow", "x", tier=2)
        self.assertTrue(is_due(source, T0, {"Slow": "corrupted"}))

    def test_never_seen_source_is_due(self):
        self.assertTrue(is_due(RssSource("Newish", "x", tier=3), T0, {}))


class TestHelpers(unittest.TestCase):
    def test_clean_text_truncates_verbose_sources(self):
        out = clean_text("word " * 500, limit=50)
        self.assertEqual(len(out), 50)
        self.assertTrue(out.endswith("…"))

    def test_clean_text_handles_empty_input(self):
        self.assertEqual(clean_text(None), "")

    def test_to_iso_returns_fallback_for_junk(self):
        self.assertEqual(to_iso("not a date", "FALLBACK"), "FALLBACK")


if __name__ == "__main__":
    unittest.main()
