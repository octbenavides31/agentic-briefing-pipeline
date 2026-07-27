import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from render import render  # noqa: E402
from state import ItemStore  # noqa: E402

T0 = datetime(2026, 3, 2, 8, 0, 0)
META = {"generated": "2026-03-02 08:00", "sources_total": 5, "sources_ok": 3}


def store_with(title="A title", url="https://example.com/a"):
    store = ItemStore()
    store.upsert({"url": url, "title": title, "summary": "s", "source": "Lab",
                  "published": "2026-03-01T08:00:00"}, T0)
    return store


class TestEscaping(unittest.TestCase):
    def test_a_hostile_title_from_a_feed_cannot_inject_markup(self):
        """Feeds are untrusted input. A title containing a script tag is not a
        hypothetical, and this output gets opened in a browser."""
        html = render(store_with(title="<script>alert(1)</script>"), {}, "", META)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_a_hostile_url_is_escaped_in_the_href(self):
        html = render(store_with(url='https://example.com/"><script>x</script>'),
                      {}, "", META)
        self.assertNotIn('"><script>', html)

    def test_briefing_text_is_escaped_before_the_tiny_markdown_pass(self):
        html = render(store_with(), {}, "# Head\n\n- <img onerror=x>", META)
        self.assertNotIn("<img onerror", html)
        self.assertIn("<h2>Head</h2>", html)


class TestDegradedMode(unittest.TestCase):
    def test_empty_analysis_renders_the_degraded_banner(self):
        html = render(store_with(), {}, "", META)
        self.assertIn("degraded mode", html)

    def test_analysis_present_removes_the_banner(self):
        html = render(store_with(), {"https://example.com/a": {"score": 80, "why": "w"}},
                      "# B", META)
        self.assertNotIn("degraded mode", html)
        self.assertIn(">80<", html)


class TestSelfContained(unittest.TestCase):
    def test_output_references_no_external_assets(self):
        """The whole reason this renders to one file is that it has to open
        from disk on a machine with no network."""
        html = render(store_with(), {}, "# B", META,
                      deeplinks=[("No Feed", "https://example.com/news")])
        for marker in ("<script src", "<link rel=\"stylesheet\"", "@import", "cdn."):
            self.assertNotIn(marker, html)

    def test_deeplink_sources_stay_visible_in_the_output(self):
        html = render(store_with(), {}, "", META,
                      deeplinks=[("No Feed", "https://example.com/news")])
        self.assertIn("No Feed", html)
        self.assertIn("check manually", html)

    def test_markdown_bold_survives_the_escaping_pass(self):
        html = render(store_with(), {}, "- **bolded** rest", META)
        self.assertIn("<strong>bolded</strong>", html)


if __name__ == "__main__":
    unittest.main()
