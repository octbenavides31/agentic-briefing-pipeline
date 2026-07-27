# agentic-briefing-pipeline

[![tests](https://github.com/octbenavides31/agentic-briefing-pipeline/actions/workflows/tests.yml/badge.svg)](https://github.com/octbenavides31/agentic-briefing-pipeline/actions/workflows/tests.yml)

A scheduled pipeline with a headless LLM agent as one of its stages, built so that the agent is the part that's allowed to fail.

```bash
python pipeline.py                  # one run against the bundled fixtures
python pipeline.py --demo-state     # four runs, showing the state machine
python pipeline.py --degraded       # the same run with the agent stage failing
python pipeline.py --show-command   # the argv a real agent subprocess gets
python -m unittest discover -s tests
```

Standard library only. No dependencies, no network, no API key, no spend.

## Why this exists

This is a sanitized version of a system I run every morning. The production version pulls AI news from **36 configured sources**, hands the genuinely new items to a headless agent for ranking, and writes a briefing I read with coffee. As of its most recent run it was holding **656 items** inside a 21 day active window, **203** of them analyzed.

That system is PowerShell, and its source list, prompt, and personal context aren't public. This repo is the same architecture in Python on invented data.

The interesting problem was never the scraping. It's that the most expensive stage is also the least reliable one, and the whole thing has to run unattended before I'm awake.

## Two layers, and why they are separate

**Layer 1 is mechanical.** Fetch, parse, fold results into a durable store. Cheap, deterministic, always runs.

**Layer 2 is the agent.** Expensive, non-deterministic, and by far the most likely thing to break.

Keeping them apart buys two things. A bad day for the model degrades the briefing instead of cancelling it. And the expensive stage only ever sees items that layer 1 has already established are new, so the cost of a run tracks how much actually changed rather than how much exists.

```
$ python pipeline.py
run 1
  ok   Sample Lab Blog: 4
  ok   Sample Papers: 3
  ok   Sample Forum: 4
  FAIL Sample Broken Feed: FileNotFoundError

11 items analyzed, 11 new
wrote out\briefing.html
```

One source is broken on purpose. The run completes and ships anyway.

## The state machine is the cost control

Everything expensive downstream keys off one question: what is actually new? Getting that wrong in either direction is costly, so `--demo-state` runs four simulated days and shows the answer changing.

```
$ python pipeline.py --demo-state
                                   when               what changed
----------------------------------------------------------------------------------------------------------------------
1 first ever run                   2026-03-02 07:30  new 11  updated  0  relisted  0  aged  0  active 11  archive  0
2 two hours later                  2026-03-02 09:30  new  0  updated  8  relisted  0  aged  0  active 11  archive  0
                                   tier 2 sources skipped by the cadence gate, nothing refetched
3 lab feed dark for 25 days        2026-03-27 07:30  new  0  updated  4  relisted  0  aged  7  active  4  archive  7
                                   archived, not deleted
4 lab feed comes back              2026-03-28 07:30  new  0  updated  4  relisted  7  aged  0  active 11  archive  0

relisted item kept its original first_seen: 2026-03-02, not 2026-03-28
without that, a source hiccup would make month-old items look brand new.
```

Four decisions are visible in that table.

**`is_new` is a per-run flag, not a property of the item.** It's cleared at the start of every run and set only by that run's fetches. Downstream stages ask "what changed since last time" without diffing anything.

**`first_seen` is written once and never rewritten.** It's the only field that can tell you how long something has been around, and an update that overwrites it destroys that permanently.

**Age out to an archive, never delete.** Row 4 is the reason. When the dead feed comes back, its items return with their original `first_seen` intact rather than arriving as eleven brand new stories. Delete instead of archive and every recency signal downstream is wrong for a day, on exactly the day a source misbehaved.

**Ageing keys off `last_seen`, not `published`.** A source that keeps surfacing an old post is telling you the post is still live. Ageing on `published` would drop it while the source is still serving it, and would delete anything whose date failed to parse.

The cadence gate on row 2 is the same idea one level up. Sources declare a tier, tiers map to a minimum gap, and a source that isn't due is skipped before a request goes out. Polling a monthly blog every fifteen minutes is a good way to get rate limited on the feeds you actually care about.

## The agent stage is sandboxed by construction

The orchestrator runs as me and can read anything I can. The agent should not inherit that.

So instead of pointing the agent at a home directory and hoping the prompt keeps it in bounds, this stage reads the context files itself, writes exactly what the agent needs into a scratch directory, and runs the agent with that directory as its working directory and an explicit tool allowlist.

```
$ python pipeline.py --show-command
agent subprocess would run:
  claude -p --permission-mode acceptEdits --allowedTools 'Read Write Glob Grep'

cwd is the scratch working directory, not the repo.
the agent sees only the files this stage wrote there.
```

Two files go in, `_input.json` and `_context.md`, and both are written by `bundle_context`. The set of things the agent can read is a list in one function rather than whatever happens to be on disk near it. The item records are trimmed on the way in, so internal bookkeeping like `first_seen` and `times_seen` never reaches the model at all. There is a test asserting that specifically.

No `Bash`, and no network tools. If a claim can't be grounded in the text it was handed, the prompt says not to make it, and the allowlist means it couldn't go looking anyway.

**A prompt is not an access control mechanism.** It's a request. The allowlist and the working directory are the actual boundary, and they belong in argv where you can read them.

## Fail soft, everywhere

| What goes wrong | What happens |
|---|---|
| A source is down | Logged, that source contributes nothing, the run continues |
| A feed item has no URL | Dropped at parse time, never stored under a synthetic key that would duplicate next run |
| A date won't parse | Falls back to run time, record kept |
| The agent binary is missing | Briefing ships without the analysis layer |
| The agent times out | Same, with the timeout logged |
| The agent returns invalid JSON | Ignored entirely, stored state untouched |
| One analysis entry is malformed | That entry is dropped, the other forty nine are kept |
| The agent exits clean but writes nothing | Logged, and last run's output is deleted up front so it can't be read back as fresh |
| Nothing is new | The agent is never invoked |

Every row has a test.

The last two are the ones that took a real incident to learn. A stage that exits zero and writes nothing is the worst failure mode there is, because everything downstream looks healthy while quietly serving stale data. Alerting on errors will never catch it. You have to alert on absent output.

```
$ python pipeline.py --degraded
  agent unavailable (stub configured to fail), continuing without analysis

0 items analyzed, 11 new
wrote out\briefing.html
agent stage failed and the briefing shipped anyway. that is the design.
```

The rendered page says so too, rather than looking identical to a healthy run. Degraded and healthy should never be indistinguishable to whoever opens it.

## Runnable by anyone

`StubAgentRunner` implements the same interface as the real subprocess runner and scores items with a transparent keyword rule. It's deterministic, so the tests never flake on a model's mood and the repo works with no key and no spend. `SubprocessAgentRunner` is the real one, and the demo never executes it.

The output is a single self-contained HTML file. No build step, no bundler, no CDN. It opens from a `file://` URL on a machine with no network, because the people who read these are not going to run a dev server, and a briefing that depends on a CDN being up is a briefing that eventually shows up blank. Everything from a source is escaped before it lands in the document, since a feed is untrusted input and a title containing a script tag is not hypothetical.

## What this demonstrates

Pipeline orchestration with an unreliable stage, incremental state design, idempotent scheduled jobs, least privilege for LLM agents and tool allowlisting, subprocess isolation, graceful degradation and its visibility, adapter pattern across heterogeneous feeds, cadence based polling, defensive parsing, dependency injection for time and for the agent runner, output escaping, and deterministic output for diffable runs.

## Layout

```
pipeline.py            # orchestrator, CLI, the two layer split
state.py               # incremental store: is_new, first_seen, archive, age out
sources.py             # feed adapters and the tier cadence gate
agent.py               # context bundling, allowlist, batch caps, fail soft
render.py              # one self contained HTML file, everything escaped
prompt.md              # the agent stage instructions
fixtures/              # three feed formats plus a synthetic operator profile
tests/                 # 63 tests
```

All data is invented. Any resemblance to a real post, publication, or person is coincidental.

## License

MIT
