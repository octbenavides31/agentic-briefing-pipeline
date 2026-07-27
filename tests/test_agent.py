import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import (ALLOWED_TOOLS, AgentStage, AgentUnavailable,  # noqa: E402
                   StubAgentRunner, SubprocessAgentRunner, describe_sandbox)
from state import ItemStore  # noqa: E402

T0 = datetime(2026, 3, 2, 8, 0, 0)

PROFILE = {
    "priorities": ["Scheduled pipelines"],
    "stack": ["Python, standard library only"],
    "out_of_scope": ["Funding rounds"],
}


def store_with(n=3, **extra):
    store = ItemStore()
    for i in range(n):
        store.upsert({"url": f"https://example.com/{i}",
                      "title": f"Sample release {i}", "summary": "launch",
                      "source": "Lab", "published": "2026-03-01T08:00:00",
                      **extra}, T0)
    return store


class WritesGarbage:
    def run(self, prompt, workdir, allowed_tools, timeout):
        (workdir / "_analysis.json").write_text("{not json at all", encoding="utf-8")
        return 0


class WritesWrongShape:
    def run(self, prompt, workdir, allowed_tools, timeout):
        (workdir / "_analysis.json").write_text('["a list, not an object"]', encoding="utf-8")
        return 0


class WritesPartlyInvalid:
    def run(self, prompt, workdir, allowed_tools, timeout):
        (workdir / "_analysis.json").write_text(json.dumps({
            "https://example.com/0": {"score": 70, "why": "ok"},
            "https://example.com/1": {"score": 900, "why": "out of range"},
            "https://example.com/2": {"why": "no score at all"},
        }), encoding="utf-8")
        return 0


class WritesNothing:
    def run(self, prompt, workdir, allowed_tools, timeout):
        return 0


class Explodes:
    def run(self, prompt, workdir, allowed_tools, timeout):
        raise ValueError("something nobody anticipated")


class StageCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.workdir = Path(self._tmp.name) / "work"

    def tearDown(self):
        self._tmp.cleanup()

    def stage(self, runner, **kw):
        self.logged = []
        return AgentStage(runner, self.workdir, log=self.logged.append, **kw)


class TestSelection(StageCase):
    def test_selects_new_items(self):
        stage = self.stage(StubAgentRunner())
        self.assertEqual(len(stage.select(store_with(3), analyzed={})), 3)

    def test_selects_items_that_were_never_analyzed_even_when_not_new(self):
        """An item that arrived during a run where the agent was down stops
        being new after exactly one run. Without this it is never analyzed."""
        store = store_with(3)
        store.begin_run()
        self.assertEqual(len(store.new_items()), 0)

        stage = self.stage(StubAgentRunner())
        selected = stage.select(store, analyzed={"https://example.com/0": {}})
        self.assertEqual(len(selected), 2)

    def test_skips_items_already_analyzed(self):
        store = store_with(3)
        store.begin_run()
        analyzed = {f"https://example.com/{i}": {} for i in range(3)}
        self.assertEqual(self.stage(StubAgentRunner()).select(store, analyzed), [])

    def test_defers_over_the_cap_rather_than_dropping(self):
        stage = self.stage(StubAgentRunner(), max_items=2)
        selected = stage.select(store_with(5), analyzed={})
        self.assertEqual(len(selected), 2)
        self.assertEqual(stage.deferred, 3)
        self.assertTrue(any("deferred" in m for m in self.logged))

    def test_reanalyze_all_ignores_the_analyzed_set(self):
        store = store_with(3)
        store.begin_run()
        analyzed = {f"https://example.com/{i}": {} for i in range(3)}
        stage = self.stage(StubAgentRunner())
        self.assertEqual(len(stage.select(store, analyzed, reanalyze_all=True)), 3)


class TestLeastPrivilege(StageCase):
    def test_bundle_writes_exactly_two_files(self):
        stage = self.stage(StubAgentRunner())
        stage.bundle_context(PROFILE, list(store_with(2).active.values()))
        self.assertEqual(sorted(p.name for p in self.workdir.iterdir()),
                         ["_context.md", "_input.json"])

    def test_internal_state_fields_are_not_handed_to_the_agent(self):
        """The agent gets what it needs to do the job and nothing about how the
        pipeline tracks it."""
        stage = self.stage(StubAgentRunner())
        stage.bundle_context(PROFILE, list(store_with(2).active.values()))
        payload = json.loads((self.workdir / "_input.json").read_text(encoding="utf-8"))
        for record in payload:
            self.assertNotIn("first_seen", record)
            self.assertNotIn("is_new", record)
            self.assertNotIn("times_seen", record)

    def test_context_file_carries_the_profile(self):
        stage = self.stage(StubAgentRunner())
        stage.bundle_context(PROFILE, list(store_with(1).active.values()))
        text = (self.workdir / "_context.md").read_text(encoding="utf-8")
        self.assertIn("Scheduled pipelines", text)
        self.assertIn("Funding rounds", text)

    def test_subprocess_argv_pins_the_tool_allowlist(self):
        cmd = SubprocessAgentRunner().build_command(ALLOWED_TOOLS)
        self.assertIn("--allowedTools", cmd)
        allowed = cmd[cmd.index("--allowedTools") + 1].split()
        self.assertEqual(allowed, ALLOWED_TOOLS)
        self.assertNotIn("Bash", allowed)
        self.assertNotIn("WebFetch", allowed)

    def test_describe_sandbox_reports_the_stub_honestly(self):
        self.assertIn("no network", describe_sandbox(StubAgentRunner()))
        self.assertIn("--allowedTools", describe_sandbox(SubprocessAgentRunner()))


class TestFailSoft(StageCase):
    def run_stage(self, runner, store=None, analyzed=None):
        stage = self.stage(runner)
        return stage.run(store or store_with(3), PROFILE,
                         analyzed if analyzed is not None else {}, "prompt __COUNT__")

    def test_unavailable_agent_does_not_take_the_run_down(self):
        analysis, briefing = self.run_stage(StubAgentRunner(fail=True))
        self.assertEqual(analysis, {})
        self.assertEqual(briefing, "")
        self.assertTrue(any("unavailable" in m for m in self.logged))

    def test_unexpected_exception_is_contained(self):
        analysis, _ = self.run_stage(Explodes())
        self.assertEqual(analysis, {})
        self.assertTrue(any("ValueError" in m for m in self.logged))

    def test_malformed_json_is_ignored_not_partially_applied(self):
        analysis, _ = self.run_stage(WritesGarbage())
        self.assertEqual(analysis, {})
        self.assertTrue(any("not valid JSON" in m for m in self.logged))

    def test_wrong_top_level_shape_is_ignored(self):
        analysis, _ = self.run_stage(WritesWrongShape())
        self.assertEqual(analysis, {})

    def test_invalid_entries_are_dropped_and_valid_ones_kept(self):
        """A model that gets one entry wrong should not cost you the other
        forty nine."""
        analysis, _ = self.run_stage(WritesPartlyInvalid())
        self.assertEqual(list(analysis), ["https://example.com/0"])
        self.assertTrue(any("dropped 2" in m for m in self.logged))

    def test_missing_output_file_is_reported_not_raised(self):
        analysis, briefing = self.run_stage(WritesNothing())
        self.assertEqual(analysis, {})
        self.assertTrue(any("no analysis file" in m for m in self.logged))

    def test_nothing_new_skips_the_agent_entirely(self):
        store = store_with(2)
        store.begin_run()
        analyzed = {f"https://example.com/{i}": {} for i in range(2)}
        runner = StubAgentRunner()
        analysis, briefing = self.run_stage(runner, store, analyzed)
        self.assertEqual(runner.calls, 0)
        self.assertIn("Quiet", briefing)


class TestStubRunner(StageCase):
    def test_produces_scored_analysis_for_every_selected_item(self):
        store = store_with(3)
        analysis, briefing = self.stage(StubAgentRunner()).run(
            store, PROFILE, {}, "prompt __COUNT__")
        self.assertEqual(len(analysis), 3)
        self.assertTrue(all(0 <= a["score"] <= 100 for a in analysis.values()))
        self.assertIn("Briefing", briefing)

    def test_is_deterministic_across_runs(self):
        first = self.stage(StubAgentRunner()).run(store_with(3), PROFILE, {}, "p")[0]
        second = self.stage(StubAgentRunner()).run(store_with(3), PROFILE, {}, "p")[0]
        self.assertEqual(first, second)

    def test_prompt_count_placeholder_is_filled(self):
        captured = {}

        class Capturing(StubAgentRunner):
            def run(self, prompt, workdir, allowed_tools, timeout):
                captured["prompt"] = prompt
                return super().run(prompt, workdir, allowed_tools, timeout)

        self.stage(Capturing()).run(store_with(4), PROFILE, {}, "analyze __COUNT__ items")
        self.assertEqual(captured["prompt"], "analyze 4 items")


if __name__ == "__main__":
    unittest.main()
