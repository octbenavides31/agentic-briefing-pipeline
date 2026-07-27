"""
The agent stage.

This is the part of the pipeline that costs money and can fail in ways a parser
can't, so it gets treated differently from the rest. Three ideas here:

  Least privilege. The orchestrator runs as the user and can read anything the
  user can. The agent should not inherit that. Instead of pointing the agent at
  a home directory and hoping the prompt keeps it in bounds, this stage reads
  the context files itself, writes exactly what the agent needs into a single
  file inside a scratch working directory, and runs the agent with that
  directory as its cwd and an explicit allowlist of tools. A prompt is not an
  access control mechanism.

  Bounded batches. Candidates are ranked and capped. Anything over the cap is
  deferred to the next run rather than silently dropped, so an unusually heavy
  day costs a known amount instead of an unknown one.

  Fail soft. If the agent is missing, times out, crashes, or returns something
  that isn't valid JSON, this stage logs it and returns empty. The pipeline
  still produces a briefing, just without the analysis layer. A scheduled job
  that dies completely because its most expensive stage had a bad day is a
  scheduled job you will stop trusting.
"""

import json
import shlex
import subprocess

ALLOWED_TOOLS = ["Read", "Write", "Glob", "Grep"]

DEFAULT_TIMEOUT = 600


class AgentUnavailable(Exception):
    """The agent could not be run at all. Caught by the stage, never raised out."""


class StubAgentRunner:
    """
    Deterministic offline agent.

    Same interface as the real one, no network, no key, no spend. It scores each
    item with a transparent keyword rule so the repo is runnable by anyone and
    the tests never flake on a model's mood.
    """

    SIGNALS = {
        "release": 30, "launch": 30, "available": 20, "benchmark": 25,
        "open source": 25, "pricing": 20, "deprecat": 20, "agent": 15,
        "outage": 15, "context window": 15,
    }

    def __init__(self, fail=False):
        self.fail = fail
        self.calls = 0

    def run(self, prompt, workdir, allowed_tools, timeout):
        self.calls += 1
        if self.fail:
            raise AgentUnavailable("stub configured to fail")

        items = json.loads((workdir / "_input.json").read_text(encoding="utf-8"))
        analysis = {}
        for item in items:
            text = (item["title"] + " " + item.get("summary", "")).lower()
            hits = [(word, pts) for word, pts in self.SIGNALS.items() if word in text]
            score = min(100, sum(pts for _, pts in hits) + min(int(item.get("points") or 0) // 10, 20))
            analysis[item["url"]] = {
                "score": score,
                "why": ", ".join(word for word, _ in hits) or "no strong signal",
                "action": _action_for(score),
            }

        ranked = sorted(analysis.items(), key=lambda kv: -kv[1]["score"])[:3]
        titles = {i["url"]: i["title"] for i in items}
        lines = ["# Briefing", "", f"{len(items)} items analyzed. Top of the list:", ""]
        lines += [f"- **{titles[url]}** ({a['score']}) {a['why']}" for url, a in ranked]

        (workdir / "_analysis.json").write_text(json.dumps(analysis, indent=2), encoding="utf-8")
        (workdir / "_briefing.md").write_text("\n".join(lines), encoding="utf-8")
        return 0


class SubprocessAgentRunner:
    """
    Runs a real headless agent CLI as a subprocess.

    Not exercised by the demo or the tests, which is the point of keeping it
    behind the same interface as the stub. What matters here is the argv: the
    tool allowlist and the working directory are passed explicitly, and cwd is
    the scratch directory rather than the repo.
    """

    def __init__(self, executable="claude"):
        self.executable = executable

    def build_command(self, allowed_tools):
        return [
            self.executable, "-p",
            "--permission-mode", "acceptEdits",
            "--allowedTools", " ".join(allowed_tools),
        ]

    def run(self, prompt, workdir, allowed_tools, timeout):
        cmd = self.build_command(allowed_tools)
        try:
            done = subprocess.run(
                cmd, input=prompt, cwd=str(workdir), timeout=timeout,
                capture_output=True, text=True,
            )
        except FileNotFoundError as exc:
            raise AgentUnavailable(f"{self.executable} not found on PATH") from exc
        except subprocess.TimeoutExpired as exc:
            raise AgentUnavailable(f"agent exceeded {timeout}s") from exc
        (workdir / "_agent.log").write_text(
            (done.stdout or "") + (done.stderr or ""), encoding="utf-8")
        return done.returncode


class AgentStage:
    def __init__(self, runner, workdir, max_items=50, timeout=DEFAULT_TIMEOUT, log=None):
        self.runner = runner
        self.workdir = workdir
        self.max_items = max_items
        self.timeout = timeout
        self.log = log or (lambda msg: None)
        self.deferred = 0

    # ---- selection --------------------------------------------------------

    def select(self, store, analyzed, reanalyze_all=False):
        """
        Pick what this run pays for.

        Anything new, plus anything that has never been analyzed. The second
        half matters more than it looks: without it, an item that arrived
        during a run where the agent was down would never be analyzed again,
        because it stops being new after exactly one run.
        """
        candidates = [
            rec for rec in store.ranked()
            if reanalyze_all or rec.get("is_new") or rec["url"] not in analyzed
        ]
        self.deferred = max(0, len(candidates) - self.max_items)
        if self.deferred:
            self.log(f"{self.deferred} items over the cap of {self.max_items}, deferred to next run")
        return candidates[: self.max_items]

    # ---- least privilege --------------------------------------------------

    def bundle_context(self, profile, items):
        """
        Write the agent's entire world into the working directory.

        Everything the agent is allowed to know goes through here, which means
        the set of things it can read is a list in this function rather than
        whatever happens to be on disk near it.
        """
        self.workdir.mkdir(parents=True, exist_ok=True)

        # Clear last run's outputs first. An agent that exits clean without
        # writing anything would otherwise have its predecessor's analysis read
        # back as if it were fresh, which is the worst kind of silent failure.
        for stale in ("_analysis.json", "_briefing.md"):
            (self.workdir / stale).unlink(missing_ok=True)

        trimmed = [
            {k: item.get(k) for k in ("url", "title", "summary", "source", "published", "points")}
            for item in items
        ]
        (self.workdir / "_input.json").write_text(
            json.dumps(trimmed, indent=2), encoding="utf-8")

        lines = ["# Operator context", ""]
        lines += ["## Priorities", ""] + [f"- {p}" for p in profile.get("priorities", [])]
        lines += ["", "## Stack and constraints", ""] + [f"- {s}" for s in profile.get("stack", [])]
        lines += ["", "## Out of scope", ""] + [f"- {s}" for s in profile.get("out_of_scope", [])]
        (self.workdir / "_context.md").write_text("\n".join(lines), encoding="utf-8")
        return self.workdir

    # ---- execution --------------------------------------------------------

    def run(self, store, profile, analyzed, prompt_template, reanalyze_all=False):
        """Returns (analysis, briefing). Both empty if the stage could not run."""
        selected = self.select(store, analyzed, reanalyze_all)
        if not selected:
            self.log("nothing new to analyze, skipping the agent stage")
            return {}, "# Briefing\n\nQuiet since the last run. Nothing new to report."

        self.bundle_context(profile, selected)
        prompt = prompt_template.replace("__COUNT__", str(len(selected)))

        try:
            code = self.runner.run(prompt, self.workdir, ALLOWED_TOOLS, self.timeout)
        except AgentUnavailable as exc:
            self.log(f"agent unavailable ({exc}), continuing without analysis")
            return {}, ""
        except Exception as exc:  # noqa: BLE001 - this stage must never take the run down
            self.log(f"agent raised {type(exc).__name__}: {exc}, continuing without analysis")
            return {}, ""

        if code != 0:
            self.log(f"agent exited {code}, continuing without analysis")

        return self._read_outputs()

    def _read_outputs(self):
        """The agent writes files. Files can be missing or malformed, and an
        agent that returned prose where JSON was expected must not corrupt the
        state a later run reads back."""
        analysis = {}
        path = self.workdir / "_analysis.json"
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    analysis = {k: v for k, v in loaded.items() if _valid_entry(v)}
                    dropped = len(loaded) - len(analysis)
                    if dropped:
                        self.log(f"dropped {dropped} malformed analysis entries")
                else:
                    self.log("analysis was not an object, ignoring it")
            except json.JSONDecodeError as exc:
                self.log(f"analysis was not valid JSON ({exc.msg}), ignoring it")
        else:
            self.log("agent wrote no analysis file")

        briefing_path = self.workdir / "_briefing.md"
        briefing = briefing_path.read_text(encoding="utf-8") if briefing_path.exists() else ""
        return analysis, briefing


def _valid_entry(entry):
    return (
        isinstance(entry, dict)
        and isinstance(entry.get("score"), (int, float))
        and 0 <= entry["score"] <= 100
    )


def _action_for(score):
    if score >= 60:
        return "act now"
    if score >= 30:
        return "worth reading"
    return "skim"


def describe_sandbox(runner):
    """Printed by the CLI. The security posture should be visible in the output,
    not buried in a comment."""
    if isinstance(runner, SubprocessAgentRunner):
        return "  " + shlex.join(runner.build_command(ALLOWED_TOOLS))
    return "  stub runner, no subprocess, no network"
